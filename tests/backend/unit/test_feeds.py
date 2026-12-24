"""P1-02: 외부 자료 동기화. 요청은 전부 127.0.0.1의 시험 서버로만 간다. 실제 외부 호출 0회."""

from __future__ import annotations

import http.client
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from rag_studio.adapters import connectors, html_text
from rag_studio.adapters.redact import redact
from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.domain.feeds import ToolSpec
from rag_studio.errors import DomainError
from rag_studio.runtime import external
from rag_studio.settings import Settings
from rag_studio.storage.models_data import Document, DocumentRevision, SourceChange

HOST = "docs.example.com"


class Site:
    """고정 웹 자료. 경로마다 (상태, 형식, 본문)이나 요청을 받아 답하는 함수를 둔다."""

    def __init__(self) -> None:
        self.pages: dict[str, Any] = {}
        self.requests: list[dict[str, Any]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                seen = {
                    "method": self.command,
                    "path": self.path,
                    "body": self.rfile.read(size),
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "host": self.headers.get("Host"),
                }
                site.requests.append(seen)
                page: Any = site.pages.get(self.path, (404, "text/plain", ""))
                answer: Any = page(seen) if callable(page) else page
                status, kind, text, *more = answer
                data = text if isinstance(text, bytes) else text.encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for k, v in (more[0] if more else {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _answer  # noqa: N815

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def paths(self, prefix: str = "/") -> list[str]:
        return [r["path"] for r in self.requests if r["path"].startswith(prefix) and r["path"] != "/robots.txt"]


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch):
    site = Site()
    port = site.server.server_address[1]
    real = socket.socket.connect

    class Local(http.client.HTTPConnection):
        """TLS만 뺀 같은 전송. 검사한 주소로만 연결한다는 계약(host, ip, timeout)은 그대로다."""

        def __init__(self, host: str, ip: str, timeout: float) -> None:
            assert ip == "93.184.216.34"
            super().__init__("127.0.0.1", port, timeout=timeout)
            self.name = host

        def putrequest(self, method: str, url: str, **kw: Any) -> None:  # type: ignore[override]
            super().putrequest(method, url, skip_host=True, **{k: v for k, v in kw.items() if k != "skip_host"})
            self.putheader("Host", self.name)

    def connect(self: socket.socket, address: Any) -> Any:
        assert address[0] == "127.0.0.1", f"외부 연결 시도: {address}"
        return real(self, address)

    monkeypatch.setattr(external, "resolve_public", lambda host: "93.184.216.34")
    monkeypatch.setattr(external, "PinnedHTTPS", Local)
    monkeypatch.setattr(socket.socket, "connect", connect)
    yield site
    site.server.shutdown()
    site.server.server_close()


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(Settings(data_dir=tmp_path / "d", database_url=migrated_url, run_worker=False))


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def data(r) -> Any:
    assert r.status_code < 300, r.text
    return r.json()["data"]


def code(r) -> str:
    assert r.status_code >= 400, r.text
    return r.json()["error"]["code"]


def drain(app) -> None:
    while jobs.run_one(app.state.db, app.state.files):
        pass


def project(client: TestClient, **security: Any) -> str:
    settings = {"external_transfer": "ask", "url_allowlist": [HOST, "api.tavily.com", "backend.composio.dev"]}
    data(client.patch("/api/v1/settings/security", json={**settings, **security}))
    return f"/api/v1/projects/{data(client.post('/api/v1/projects', json={'name': '외부 자료'}))['id']}"


def html(body: str, title: str = "안내") -> tuple[int, str, str]:
    return 200, "text/html; charset=utf-8", f"<html><head><title>{title}</title></head><body>{body}</body></html>"


def web(client: TestClient, base: str, *paths: str) -> str:
    body = {"provider": "web", "name": "안내 사이트", "urls": [f"https://{HOST}{p}" for p in paths]}
    return data(client.post(f"{base}/feeds", json=body))["id"]


def sync(client: TestClient, app, base: str, fid: str, **over: Any) -> dict[str, Any]:
    data(client.post(f"{base}/feeds/{fid}:sync", json={"confirm_external": True, "confirm_credits": True, **over}))
    drain(app)
    return data(client.get(f"{base}/feeds/{fid}"))


def texts(client: TestClient, base: str) -> dict[str, str]:
    out = {}
    for d in data(client.get(f"{base}/sources")):
        rev = d["current_revision"]
        body = data(client.get(f"{base}/sources/{d['id']}/revisions/{rev['id']}"))
        out[d["name"]] = json.dumps(body, ensure_ascii=False)
    return out


# ---------------------------------------------------------------- 웹


def test_web_pages_become_sources_with_origin_and_only_changes_are_stored(client: TestClient, app, site: Site):
    base = project(client)
    site.pages["/a"] = html("<nav>메뉴</nav><h1>휴가</h1><p>연차는 15일이다.</p><script>x()</script>")
    site.pages["/b?lang=ko"] = html("<p>출장비는 하루 3만원이다.</p>")
    fid = web(client, base, "/a", "/b?lang=ko")
    first = sync(client, app, base, fid)
    assert first["last_sync"]["counts"] == {"new": 2} and first["last_sync"]["error"] is None
    docs = data(client.get(f"{base}/sources"))
    assert {d["origin"]["origin"] for d in docs} == {f"https://{HOST}/a", f"https://{HOST}/b?lang=ko"}
    assert all(d["status"] == "parsed" and d["origin"]["fetched_at"] for d in docs)
    entry = first["entries"][0]
    assert len(entry["sha256"]) == 64 and entry["title"] == "안내" and entry["state"] == "current"

    again = sync(client, app, base, fid)
    assert again["last_sync"]["counts"] == {"unchanged": 2} and again["last_sync"]["ingest_job_id"] is None
    assert [c["kind"] for c in again["changes"]] == ["new", "new"]

    site.pages["/a"] = html("<h1>휴가</h1><p>연차는 20일이다.</p>")
    changed = sync(client, app, base, fid)
    assert changed["last_sync"]["counts"] == {"changed": 1, "unchanged": 1}
    row = next(c for c in changed["changes"] if c["kind"] == "changed")
    assert row["before_sha256"] == entry["sha256"] != row["after_sha256"]
    with app.state.db.session() as s:
        doc = s.get(Document, next(e for e in changed["entries"] if e["origin"].endswith("/a"))["document_id"])
        assert doc is not None
        revs = s.scalars(select(DocumentRevision).where(DocumentRevision.document_id == doc.id)).all()
        assert len(revs) == 2 and all(r.parse_status == "parsed" for r in revs)

    # 예전 내용으로 되돌아오면 예전 리비전을 다시 쓴다. 같은 내용을 또 저장하지 않는다.
    site.pages["/a"] = html("<nav>메뉴</nav><h1>휴가</h1><p>연차는 15일이다.</p>")
    back = sync(client, app, base, fid)
    assert back["last_sync"]["counts"] == {"reverted": 1, "unchanged": 1}
    current = next(d for d in data(client.get(f"{base}/sources")) if d["origin"]["origin"].endswith("/a"))
    assert current["current_revision"]["sha256"] == entry["sha256"] and current["revision_count"] == 2


def test_page_text_keeps_structure_and_drops_scripts_and_menus():
    page = (
        "<title>규정</title><nav><a>홈</a></nav><h2>1. 휴가</h2><p>연차는<br>15일.</p><ul><li>반차</li><li>병가</li></ul>"
        "<table><tr><th>항목</th><th>일수</th></tr><tr><td>연차</td><td>15</td></tr></table>"
        "<div hidden>숨김</div><style>p{}</style><script>alert('x')</script><footer>회사</footer>"
    )
    title, text = html_text.to_markdown("text/html; charset=utf-8", page.encode())
    assert title == "규정"
    expected = "## 1. 휴가\n\n연차는 15일.\n\n- 반차\n\n- 병가\n\n| 항목 | 일수 |\n| --- | --- |\n| 연차 | 15 |\n"
    assert text == expected
    assert html_text.to_markdown("text/html", "<meta charset=euc-kr><p>한글</p>".encode("cp949"))[1] == "한글\n"


def test_missing_page_keeps_the_document_and_says_so(client: TestClient, app, site: Site):
    base = project(client)
    site.pages["/a"] = html("<p>남는 문서</p>")
    fid = web(client, base, "/a")
    sync(client, app, base, fid)
    del site.pages["/a"]
    gone = sync(client, app, base, fid)
    assert gone["last_sync"]["counts"] == {"missing": 1} and gone["entries"][0]["state"] == "missing"
    assert len(data(client.get(f"{base}/sources"))) == 1
    site.pages["/a"] = html("<p>남는 문서</p>")
    assert sync(client, app, base, fid)["last_sync"]["counts"] == {"returned": 1}


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ((500, "text/html", "x"), "EXTERNAL_HTTP"),
        ((403, "text/html", "x"), None),
        ((200, "application/zip", b"PK"), "PAGE_TYPE"),
        (html("<script>render()</script>"), "PAGE_EMPTY"),
        ((200, "text/plain", b"x" * (external.PAGE_BYTES + 1)), "EXTERNAL_SIZE"),
        ((302, "text/html", "", {"Location": "https://internal.example.net/admin"}), "EXTERNAL_URL"),
        ((302, "text/html", "", {"Location": "http://docs.example.com/b"}), "EXTERNAL_URL"),
        ((302, "text/html", "", {"Location": "/a"}), "SSRF_REDIRECT"),
    ],
)
def test_bad_pages_fail_alone_and_unsafe_redirects_are_refused(client: TestClient, app, site: Site, page, expected):
    base = project(client)
    site.pages |= {"/a": page, "/ok": html("<p>정상</p>")}
    fid = web(client, base, "/a", "/ok")
    out = sync(client, app, base, fid)
    if expected is None:  # 로그인이 필요한 사이트는 동기화를 멈추고 권한 문제로 표시한다
        assert out["status"] == "permission" and out["last_sync"]["error"]["code"] == "EXTERNAL_AUTH"
        return
    states = {e["origin"].rsplit("/", 1)[1]: e for e in out["entries"]}
    assert states["a"]["error"]["code"] == expected and states["ok"]["state"] == "current"
    assert out["last_sync"]["counts"] == {"error": 1, "new": 1}
    assert all(r["host"] == HOST for r in site.requests)


def test_redirect_inside_the_site_is_followed_and_robots_is_respected(client: TestClient, app, site: Site):
    base = project(client)
    site.pages |= {
        "/old": (301, "text/html", "", {"Location": "/new"}),
        "/new": html("<p>옮긴 문서</p>"),
        "/private/x": html("<p>비공개</p>"),
        "/robots.txt": (200, "text/plain", "User-agent: *\nDisallow: /private/\n"),
    }
    out = sync(client, app, base, web(client, base, "/old", "/private/x"))
    states = {e["origin"].split(HOST)[1]: e for e in out["entries"]}
    assert states["/old"]["state"] == "current" and states["/private/x"]["error"]["code"] == "PAGE_ROBOTS"
    assert site.paths("/private") == []


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.8", "169.254.169.254", "::1", "::ffff:10.0.0.1"])
def test_private_addresses_are_never_contacted(client: TestClient, app, monkeypatch: pytest.MonkeyPatch, ip: str):
    """허용 목록에 있는 이름이라도 사설 주소로 풀리면 연결하지 않는다."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 443))])
    monkeypatch.setattr(external, "PinnedHTTPS", lambda *a: pytest.fail("연결하면 안 된다"))
    base = project(client)
    out = sync(client, app, base, web(client, base, "/a"))
    assert out["entries"][0]["error"]["code"] == "SSRF_BLOCKED" and data(client.get(f"{base}/sources")) == []


def test_external_sync_needs_settings_consent_and_allowed_host(client: TestClient, app, site: Site):
    base = project(client)
    fid = web(client, base, "/a")
    assert code(client.post(f"{base}/feeds/{fid}:sync", json={})) == "EXTERNAL_CONFIRM"
    data(client.patch("/api/v1/settings/security", json={"external_transfer": "block"}))
    assert code(client.post(f"{base}/feeds/{fid}:sync", json={"confirm_external": True})) == "EXTERNAL_BLOCKED"
    data(client.patch("/api/v1/settings/security", json={"external_transfer": "ask", "url_allowlist": []}))
    out = sync(client, app, base, fid)
    assert out["last_sync"]["error"]["code"] == "EXTERNAL_URL" and site.requests == []
    for bad in ("http://docs.example.com/a", "https://user:pw@docs.example.com/a", "file:///etc/passwd"):
        assert client.post(f"{base}/feeds", json={"provider": "web", "name": "x", "urls": [bad]}).status_code == 422


# ---------------------------------------------------------------- 한 번에 하나, 해제, 중단


def test_only_one_sync_at_a_time_and_disconnect_keeps_documents(client: TestClient, app, site: Site):
    base = project(client)
    site.pages["/a"] = html("<p>문서</p>")
    fid = web(client, base, "/a")
    data(client.post(f"{base}/feeds/{fid}:sync", json={"confirm_external": True}))
    assert code(client.post(f"{base}/feeds/{fid}:sync", json={"confirm_external": True})) == "FEED_BUSY"
    drain(app)
    assert data(client.post(f"{base}/feeds/{fid}:disconnect"))["status"] == "disconnected"
    count = len(site.requests)
    assert code(client.post(f"{base}/feeds/{fid}:sync", json={"confirm_external": True})) == "FEED_DISCONNECTED"
    assert len(data(client.get(f"{base}/sources"))) == 1 and len(site.requests) == count
    data(client.post(f"{base}/feeds/{fid}:connect"))
    assert sync(client, app, base, fid)["last_sync"]["counts"] == {"unchanged": 1}


def test_disconnect_while_syncing_stops_and_a_crash_loses_nothing(client: TestClient, app, site: Site):
    base = project(client)
    fid = web(client, base, "/a", "/b", "/c")
    site.pages |= {"/a": html("<p>하나</p>"), "/c": html("<p>셋</p>")}

    def stop(_: Any) -> tuple[int, str, str]:
        data(client.post(f"{base}/feeds/{fid}:disconnect"))
        return html("<p>둘</p>")

    site.pages["/b"] = stop
    out = sync(client, app, base, fid)
    assert out["status"] == "disconnected" and "/c" not in site.paths()
    assert out["last_sync"]["error"]["code"] == "CANCELLED"
    data(client.post(f"{base}/feeds/{fid}:connect"))
    site.pages["/b"] = html("<p>둘</p>")

    # 읽기 작업을 접수하기 전에 꺼진 상황: 저장은 됐지만 읽지 않은 리비전이 남는다.
    with app.state.db.session() as s:
        for rev in s.scalars(select(DocumentRevision)):
            rev.parse_status, rev.parser = "pending", None
            rev.block_count = None
    again = sync(client, app, base, fid)
    assert again["last_sync"]["ingest_job_id"]
    assert all(d["status"] == "parsed" for d in data(client.get(f"{base}/sources")))
    assert len(data(client.get(f"{base}/sources"))) == 3


def test_deleted_document_is_not_brought_back(client: TestClient, app, site: Site):
    base = project(client)
    site.pages["/a"] = html("<p>지울 문서</p>")
    fid = web(client, base, "/a")
    sync(client, app, base, fid)
    doc = data(client.get(f"{base}/sources"))[0]["id"]
    with app.state.db.session() as s:
        row = s.get(Document, doc)
        assert row is not None
        row.deleted_at = jobs.now()
    site.pages["/a"] = html("<p>바뀐 문서</p>")
    out = sync(client, app, base, fid)
    assert out["entries"][0]["state"] == "removed" and data(client.get(f"{base}/sources")) == []


def test_same_name_does_not_overwrite_an_uploaded_file(client: TestClient, app, site: Site):
    base = project(client)
    name = connectors.web_name(f"https://{HOST}/a")
    client.post(f"{base}/sources", files={"files": (name, "직접 올린 문서".encode())}).raise_for_status()
    drain(app)
    site.pages["/a"] = html("<p>웹 문서</p>")
    sync(client, app, base, web(client, base, "/a"))
    names = {d["name"]: d["revision_count"] for d in data(client.get(f"{base}/sources"))}
    assert len(names) == 2 and names[name] == 1


# ---------------------------------------------------------------- 내 PC 폴더


def test_folder_reads_only_allowed_places_and_skips_unchanged_files(client: TestClient, app, tmp_path: Path):
    root, outside = tmp_path / "docs", tmp_path / "secret"
    (root / "sub").mkdir(parents=True)
    outside.mkdir()
    (outside / "key.txt").write_text("비밀", encoding="utf-8")
    (root / "a.txt").write_text("첫 문서", encoding="utf-8")
    (root / "sub" / "b.md").write_text("둘째 문서", encoding="utf-8")
    (root / "c.exe").write_bytes(b"MZ")
    if os.name != "nt":
        (root / "link").symlink_to(outside)
    base = project(client, external_transfer="block", folder_roots=[str(root)])
    body = {"provider": "folder", "name": "규정 폴더", "folder": str(root)}
    assert code(client.post(f"{base}/feeds", json={**body, "folder": str(outside)})) == "FOLDER_BLOCKED"
    escape = str(root / ".." / "secret")
    assert code(client.post(f"{base}/feeds", json={**body, "folder": escape})) == "FOLDER_BLOCKED"
    fid = data(client.post(f"{base}/feeds", json=body))["id"]
    out = sync(client, app, base, fid, confirm_external=False, confirm_credits=False)
    assert [e["origin"] for e in out["entries"]] == ["a.txt", "sub/b.md"] and out["last_sync"]["counts"] == {"new": 2}
    real, reads = connectors.Folder.read, []
    connectors.Folder.read = lambda self, e: reads.append(e.origin) or real(self, e)  # type: ignore[method-assign]
    try:
        (root / "a.txt").write_text("첫 문서 고침", encoding="utf-8")
        assert sync(client, app, base, fid)["last_sync"]["counts"] == {"changed": 1, "unchanged": 1}
        assert reads == ["a.txt"]
    finally:
        connectors.Folder.read = real  # type: ignore[method-assign]
    (root / "sub" / "b.md").unlink()
    assert sync(client, app, base, fid)["last_sync"]["counts"] == {"unchanged": 1, "missing": 1}
    data(client.patch("/api/v1/settings/security", json={"folder_roots": []}))
    assert code(client.post(f"{base}/feeds/{fid}:sync", json={})) == "FOLDER_BLOCKED"
    assert client.patch("/api/v1/settings/security", json={"folder_roots": ["/"]}).status_code == 422
    assert client.patch("/api/v1/settings/security", json={"folder_roots": ["relative"]}).status_code == 422


# ---------------------------------------------------------------- Tavily 계약(시험 서버)


def tavily(client: TestClient, base: str, *paths: str) -> str:
    urls = [f"https://{HOST}{p}" for p in paths]
    body = {"provider": "tavily", "name": "Tavily", "urls": urls, "api_key_env": "RS_TAVILY_KEY"}
    return data(client.post(f"{base}/feeds", json=body))["id"]


def test_tavily_contract_batches_and_reports_failed_pages(client: TestClient, app, site: Site, monkeypatch):
    monkeypatch.setenv("RS_TAVILY_KEY", "tvly-test")
    base = project(client)

    def extract(seen: dict[str, Any]) -> tuple[int, str, str]:
        urls = json.loads(seen["body"])["urls"]
        ok = [{"url": u, "raw_content": f"본문 {u}"} for u in urls if not u.endswith("/bad")]
        failed = [{"url": u, "error": "timeout"} for u in urls if u.endswith("/bad")]
        # 묻지 않은 주소가 섞여 와도 받지 않는다.
        ok.append({"url": "https://evil.example/", "raw_content": "x"})
        return 200, "application/json", json.dumps({"results": ok, "failed_results": failed})

    site.pages["/extract"] = extract
    fid = tavily(client, base, *[f"/p{i}" for i in range(22)], "/bad")
    assert code(client.post(f"{base}/feeds/{fid}:sync", json={"confirm_external": True})) == "CREDITS_CONFIRM"
    out = sync(client, app, base, fid)
    assert out["last_sync"]["counts"] == {"new": 22, "error": 1} and len(site.requests) == 2
    assert [len(json.loads(r["body"])["urls"]) for r in site.requests] == [20, 3]
    assert site.requests[0]["headers"]["authorization"] == "Bearer tvly-test"
    assert not any("evil" in e["origin"] for e in out["entries"])
    assert "tvly-test" not in json.dumps(out)


@pytest.mark.parametrize(
    ("status", "expected", "state"),
    [
        (401, "EXTERNAL_AUTH", "permission"),
        (429, "EXTERNAL_RATE_LIMIT", "active"),
        (432, "EXTERNAL_CREDITS", "active"),
        (500, None, "active"),
    ],
)
def test_tavily_errors_stop_without_touching_documents(
    client: TestClient, app, site: Site, monkeypatch, status, expected, state
):
    monkeypatch.setenv("RS_TAVILY_KEY", "tvly-test")
    base = project(client)
    site.pages["/extract"] = (status, "application/json", '{"detail":{"error":"x"}}', {"Retry-After": "7"})
    fid = tavily(client, base, "/a", "/b")
    out = sync(client, app, base, fid)
    assert out["status"] == state and data(client.get(f"{base}/sources")) == []
    if expected:
        assert out["last_sync"]["error"]["code"] == expected and len(site.requests) == 1
        assert status != 429 or "7초" in out["last_sync"]["error"]["message"]
    monkeypatch.delenv("RS_TAVILY_KEY")
    sent = {"confirm_external": True, "confirm_credits": True}
    assert code(client.post(f"{base}/feeds/{fid}:sync", json=sent)) == "EXTERNAL_KEY"


# ---------------------------------------------------------------- Composio 계약(시험 서버)


class Drive:
    def __init__(self, site: Site) -> None:
        self.status = "ACTIVE"
        self.files = {f"f{i}": (f"문서{i}.txt", "v1", f"내용 {i}") for i in range(3)}
        site.pages["/api/v3.1/connected_accounts/ca_1"] = lambda _: self.json({"id": "ca_1", "status": self.status})
        site.pages["/api/v3.1/tools/execute/GOOGLEDRIVE_FIND_FILE"] = self.list
        site.pages["/api/v3.1/tools/execute/GOOGLEDRIVE_DOWNLOAD_FILE"] = self.read

    @staticmethod
    def json(value: Any, status: int = 200) -> tuple[int, str, str]:
        return status, "application/json", json.dumps(value)

    def list(self, seen: dict[str, Any]) -> tuple[int, str, str]:
        token = json.loads(seen["body"])["arguments"].get("pageToken")
        at = int(token or 0)
        ids = sorted(self.files)
        rows = [{"id": i, "name": self.files[i][0], "modifiedTime": self.files[i][1]} for i in ids[at : at + 2]]
        more = {"nextPageToken": str(at + 2)} if at + 2 < len(ids) else {}
        return self.json({"successful": True, "data": {"files": rows, **more}})

    def read(self, seen: dict[str, Any]) -> tuple[int, str, str]:
        fid = json.loads(seen["body"])["arguments"]["file_id"]
        return self.json({"successful": True, "data": {"content": self.files[fid][2]}})


def composio(client: TestClient, base: str) -> str:
    body = {
        "provider": "composio",
        "name": "드라이브",
        "connected_account_id": "ca_1",
        "user_id": "me",
        "api_key_env": "RS_COMPOSIO_KEY",
        "list_tool": {"slug": "GOOGLEDRIVE_FIND_FILE"},
        "read_tool": {"slug": "GOOGLEDRIVE_DOWNLOAD_FILE"},
        "read_id_argument": "file_id",
    }
    return data(client.post(f"{base}/feeds", json=body))["id"]


def test_composio_contract_pages_versions_and_disconnection(client: TestClient, app, site: Site, monkeypatch):
    monkeypatch.setenv("RS_COMPOSIO_KEY", "ck-test")
    base = project(client)
    drive = Drive(site)
    fid = composio(client, base)
    assert sync(client, app, base, fid)["last_sync"]["counts"] == {"new": 3}
    drive.files["f1"] = ("문서1.txt", "v2", "내용 1 고침")
    del drive.files["f2"]
    site.requests.clear()
    out = sync(client, app, base, fid)
    assert out["last_sync"]["counts"] == {"changed": 1, "unchanged": 1, "missing": 1}
    assert len(site.paths("/api/v3.1/tools/execute/GOOGLEDRIVE_DOWNLOAD_FILE")) == 1  # 바뀐 것만 읽는다
    assert all(r["headers"]["x-api-key"] == "ck-test" for r in site.requests)

    # 연결이 끊기면 목록을 보지 못한 것이다. 아무 문서도 '사라짐'으로 바꾸지 않는다.
    drive.status = "EXPIRED"
    lost = sync(client, app, base, fid)
    assert lost["status"] == "permission" and lost["last_sync"]["error"]["code"] == "CONNECTOR_DISCONNECTED"
    assert [e["state"] for e in lost["entries"]] == ["current", "current", "missing"]
    drive.status = "ACTIVE"
    assert sync(client, app, base, fid)["status"] == "active"


def test_composio_partial_listing_and_tool_failure_change_nothing(client: TestClient, app, site: Site, monkeypatch):
    monkeypatch.setenv("RS_COMPOSIO_KEY", "ck-test")
    base = project(client)
    drive = Drive(site)
    fid = composio(client, base)
    sync(client, app, base, fid)
    path = "/api/v3.1/tools/execute/GOOGLEDRIVE_FIND_FILE"
    first = drive.list

    def broken(seen: dict[str, Any]) -> tuple[int, str, str]:
        paged = "pageToken" in json.loads(seen["body"])["arguments"]
        return drive.json({"successful": False, "error": "x"}) if paged else first(seen)

    site.pages[path] = broken
    out = sync(client, app, base, fid)
    assert out["last_sync"]["error"]["code"] == "CONNECTOR_TOOL"
    assert {e["state"] for e in out["entries"]} == {"current"}
    site.pages[path] = lambda _: drive.json({"successful": True, "data": {"files": [], "nextPageToken": "same"}})
    assert sync(client, app, base, fid)["last_sync"]["error"]["code"] == "CONNECTOR_MAPPING"
    site.pages[path] = (403, "application/json", "{}")
    assert sync(client, app, base, fid)["status"] == "permission"


@pytest.mark.parametrize(
    "slug", ["GMAIL_SEND_EMAIL", "GOOGLEDRIVE_DELETE_FILE", "NOTION_GET_AND_UPDATE_PAGE", "DRIVE_X"]
)
def test_only_read_tools_are_accepted(slug: str):
    with pytest.raises(ValidationError):
        ToolSpec(slug=slug)


# ---------------------------------------------------------------- 백업·가리기


def test_restored_feeds_are_disconnected_and_keep_history(client: TestClient, app, site: Site):
    base = project(client)
    site.pages["/a"] = html("<p>문서</p>")
    sync(client, app, base, web(client, base, "/a"))
    raw = client.post(f"{base}:export-project").content
    new = data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw)}))["project_id"]
    feeds = data(client.get(f"/api/v1/projects/{new}/feeds"))
    assert feeds[0]["status"] == "disconnected" and feeds[0]["items"] == {"current": 1}
    with app.state.db.session() as s:
        assert len(s.scalars(select(SourceChange).where(SourceChange.project_id == new)).all()) == 1


def test_feeds_of_another_project_are_not_found(client: TestClient, app, site: Site):
    base = project(client)
    fid = web(client, base, "/a")
    other = f"/api/v1/projects/{data(client.post('/api/v1/projects', json={'name': '다른'}))['id']}"
    for r in (client.get(f"{other}/feeds/{fid}"), client.post(f"{other}/feeds/{fid}:disconnect")):
        assert r.status_code == 404


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("문의: hong.gd@example.co.kr", "이메일"),
        ("연락처 010-1234-5678 로", "전화번호"),
        ("01012345678", "전화번호"),
        ("+82 10-1234-5678", "전화번호"),
        ("주민번호 900101-1234567", "주민등록번호"),
        ("카드 4111 1111 1111 1111", "카드 번호"),
        ("https://user:secret@example.com/x", "주소 속 인증정보"),
        ("ghp_" + "a" * 36, "GitHub 토큰"),
    ],
)
def test_personal_information_is_hidden(text: str, hidden: str):
    out, counts = redact(text)
    assert counts == {hidden: 1} and f"[{hidden}]" in out


@pytest.mark.parametrize("text", ["2025-12-24", "1,234,567원", "버전 1.2.3", "문항 1234567890123", "연차 15일"])
def test_ordinary_numbers_are_kept(text: str):
    assert redact(text) == (text, {})


def test_send_refuses_unlisted_hosts():
    with pytest.raises(DomainError) as err:
        external.send("https://api.tavily.com/extract", ["example.com"])
    assert err.value.code == "EXTERNAL_URL"
