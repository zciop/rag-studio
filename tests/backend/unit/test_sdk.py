"""Python SDK·`rag-studio api` 명령: 실제 uvicorn 서버(127.0.0.1, 임의 포트)를 띄워 HTTP로 부른다.

- 이 PC 주소만 받고, 프록시·리디렉션을 따르지 않는다.
- 프로젝트 격리(다른 프로젝트의 평가 404)와 오류 코드를 그대로 돌려준다.
- 비용 확인·외부 전송 승인을 보내지 않는다(외부 호출 0).
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as plsvc
from rag_studio.cli import api_cli
from rag_studio.sdk import StudioClient, StudioError
from rag_studio.settings import Settings


@pytest.fixture
def server(tmp_path: Path, migrated_url: str) -> Iterator[tuple[str, object]]:
    app = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", proxy_headers=False)
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not (srv.started and srv.servers):
        assert time.monotonic() < deadline, "서버가 뜨지 않았어요"
        time.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}", app
    finally:
        srv.should_exit = True
        thread.join(10)
        app.state.db.engine.dispose()


def drain(app) -> None:
    jobs.run_pending(app.state.db, app.state.files)


def prepared(base: str, app) -> tuple[str, str]:
    h = httpx.Client(base_url=f"{base}/api/v1", trust_env=False, timeout=60)
    pid = h.post("/projects:sample").json()["data"]["id"]
    drain(app)
    h.post(f"/projects/{pid}/snapshots", json={})
    drain(app)
    h.put(f"/projects/{pid}/pipelines/default/draft", json=plsvc.guided_template(embedder="hash"))
    h.post(f"/projects/{pid}/indexes", json={})
    drain(app)
    vid = h.post(f"/projects/{pid}/pipelines/default/versions", json={}).json()["data"]["id"]
    h.post(f"/projects/{pid}/pipelines/default/versions/{vid}:activate")
    did = h.post(f"/projects/{pid}/datasets", json={"name": "기준"}).json()["data"]["id"]
    h.post(f"/projects/{pid}/datasets/{did}:import-sample")
    for c in h.get(f"/projects/{pid}/datasets/{did}/cases").json()["data"]:
        h.patch(f"/projects/{pid}/cases/{c['id']}", json={"review_status": "reviewed"})
    eid = h.post(f"/projects/{pid}/evaluations", json={"dataset_id": did, "k": 5}).json()["data"]["evaluation_id"]
    drain(app)
    h.close()
    return pid, eid


def test_sdk_reads_and_asks_through_real_loopback_http(server):
    base, app = server
    pid, eid = prepared(base, app)
    with StudioClient(base) as c:
        assert any(p["id"] == pid for p in c.projects())
        assert c.project(pid)["id"] == pid
        assert any(e["id"] == eid for e in c.evaluations(pid))
        assert c.evaluation(pid, eid)["total"] == 20
        lang = c.breakdown(pid, eid, by="language")
        assert sum(g["n"] for g in lang["groups"]) == 20 and lang["external_calls"] == 0
        assert sum(t["n"] for t in c.breakdown(pid, eid)) == 20
        found = c.ask(pid, "국내 출장 숙박비 한도는 얼마인가요?", mode="retrieve")
        assert found["mode"] == "retrieve" and found["run"]["run_id"] and found["run"]["project_id"] == pid, found
        other = c._call("POST", "/projects", json={"name": "다른"})["id"]
        with pytest.raises(StudioError) as err:
            c.evaluation(other, eid)
        assert err.value.status == 404


def test_cli_prints_json_and_reports_errors(server, capsys):
    base, app = server
    pid, eid = prepared(base, app)
    assert api_cli(["--url", base, "breakdown", pid, eid, "--by", "language"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["labels"] == "DETECTED"
    assert api_cli(["--url", base, "evaluations", "prj_missing"]) == 1
    assert "error" in json.loads(capsys.readouterr().err)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:8765",
        "https://127.0.0.1:8765",
        "http://10.0.0.5:8765",
        "http://user:pw@127.0.0.1:8765",
        "http://127.0.0.1:8765/api",
        "http://127.0.0.1.evil.test:8765",
    ],
)
def test_sdk_refuses_addresses_outside_this_pc(url):
    with pytest.raises(ValueError):
        StudioClient(url)


def test_sdk_refuses_path_changing_ids_and_redirects():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://example.com/"})

    with StudioClient(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(ValueError):
            c.project("../settings")
        with pytest.raises(StudioError) as err:
            c.projects()
        assert err.value.code == "REDIRECT_REFUSED"
        with pytest.raises(ValueError):
            c.breakdown("prj_a", "ev_b", by="color")


def test_sdk_never_sends_cost_or_transfer_approval():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"ok": True}})

    with StudioClient(transport=httpx.MockTransport(handler)) as c:
        c.ask("prj_a", "질문", version_id="ver_1")
    assert seen == [{"question": "질문", "mode": "answer", "version_id": "ver_1"}]
