"""STEP 09 통합: 실제 검색 탐색, 한도·승인, 외부 매핑/JSONL 및 DNS 차단."""

from __future__ import annotations

import io
import json
import os
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs, optimization
from rag_studio.application import pipelines as plsvc
from rag_studio.errors import DomainError
from rag_studio.runtime import engine, external
from rag_studio.settings import Settings
from rag_studio.storage.models_data import OptimizationRow


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    instance = create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )
    try:
        yield instance
    finally:
        instance.state.db.engine.dispose()


def setup(client: TestClient, app, with_reference: bool = False):
    pid = client.post("/api/v1/projects:sample").json()["data"]["id"]
    jobs.run_pending(app.state.db, app.state.files)
    base = f"/api/v1/projects/{pid}"
    client.post(f"{base}/snapshots", json={})
    jobs.run_pending(app.state.db, app.state.files)
    spec = plsvc.guided_template(embedder="hash")
    assert client.put(f"{base}/pipelines/default/draft", json=spec).is_success
    client.post(f"{base}/indexes", json={})
    jobs.run_pending(app.state.db, app.state.files)
    vid = client.post(f"{base}/pipelines/default/versions", json={}).json()["data"]["id"]
    client.post(f"{base}/pipelines/default/versions/{vid}:activate")
    did = client.post(f"{base}/datasets", json={"name": "기준"}).json()["data"]["id"]
    client.post(f"{base}/datasets/{did}:import-sample")
    for case in client.get(f"{base}/datasets/{did}/cases").json()["data"]:
        patch = {"review_status": "reviewed"}
        if with_reference and case["answerable"]:
            patch["reference_answer"] = "테스트용 검수 정답"
        assert client.patch(f"{base}/cases/{case['id']}", json=patch).is_success
    locked = client.post(f"{base}/datasets/{did}:freeze").json()["data"]["frozen"]
    return base, vid, locked["id"]


def test_grid_prune_and_approval(app):
    client = TestClient(app)
    base, vid, did = setup(client, app)
    body = {
        "dataset_id": did,
        "version_id": vid,
        "space": [{"node_id": "fuse", "parameter": "top", "values": [2, 5, 10]}],
        "max_case_runs": 100,
    }
    preview = client.post(f"{base}/optimizations:preview", json=body)
    assert preview.is_success, preview.text
    p = preview.json()["data"]
    assert p["candidates"] == 3 and p["survivors"] == 2 and p["estimated_cost"] == 0
    r = client.post(f"{base}/optimizations", json=body)
    assert r.status_code == 202, r.text
    oid = r.json()["data"]["id"]
    jobs.run_pending(app.state.db, app.state.files)
    result = client.get(f"{base}/optimizations/{oid}").json()["data"]
    assert result["status"] == "succeeded" and result["recommended"]
    assert result["executed_case_runs"] == p["planned_case_runs"]
    assert result["baseline"]["executed"] == result["dev_cases"]
    assert all(c["regression"]["passed"] for c in result["candidates"] if c["feasible"])
    assert sum(c["state"] == "pruned" for c in result["candidates"]) == 1
    before = client.get(f"{base}/pipelines/default/versions").json()["data"]
    assert [v["id"] for v in before if v["active"]] == [vid]
    approval = {"candidate_id": result["recommended"], "confirm": True}
    with app.state.db.session() as s:  # 실험 규칙을 켠 후보는 점수와 관계없이 자동으로 적용하지 않는다
        row = s.get(OptimizationRow, oid)
        kept = row.results
        node = {"id": "ans", "type": "answer.extractive", "params": {"other_topic": True}}
        changed = []
        for r in kept:
            lanes = r["spec"]["lanes"]
            lanes = lanes | {"online": [*lanes["online"], "ans"]}
            changed.append(r | {"spec": r["spec"] | {"nodes": [*r["spec"]["nodes"], node], "lanes": lanes}})
        row.results = changed
    refused = client.post(f"{base}/optimizations/{oid}:apply", json=approval)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "EXPERIMENTAL_NOT_ADOPTABLE", refused.text
    with app.state.db.session() as s:
        s.get(OptimizationRow, oid).results = kept
    applied = client.post(f"{base}/optimizations/{oid}:apply", json=approval)
    assert applied.is_success, applied.text
    assert client.post(f"{base}/optimizations/{oid}:apply", json=approval).status_code == 409
    short = client.post(f"{base}/optimizations", json=body | {"max_case_runs": 1}).json()["data"]["id"]
    jobs.run_pending(app.state.db, app.state.files)
    partial = client.get(f"{base}/optimizations/{short}").json()["data"]
    assert partial["status"] == "partial" and partial["executed_case_runs"] == 1
    assert partial["recommended"] is None


def test_external_jsonl_answer_only_is_na(app):
    client = TestClient(app)
    base, _, did = setup(client, app)
    cases = client.get(f"{base}/datasets/{did}/cases", params={"split": "dev"}).json()["data"]
    case = next(c for c in cases if c["answerable"])
    body = {
        "dataset_id": did,
        "text": json.dumps({"case_id": case["id"], "response": {"answer": "외부 응답"}}, ensure_ascii=False),
    }
    r = client.post(f"{base}/imports", json=body)
    assert r.status_code == 201, r.text
    result = client.get(f"{base}/evaluations/{r.json()['data']['evaluation_id']}").json()["data"]
    assert result["executed"] == 1 and result["metrics"]["recall"]["unsupported"] == 1
    assert result["metrics"]["recall"]["value"] is None
    assert result["metrics"]["abstention_accuracy"]["unsupported"] == 1
    assert result["external"] is True
    assert any("검색 지표는 N/A" in msg for msg in result["interpretation"]["sentences"])


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/query",
        "https://localhost/query",
        "https://example.com:444/query",
        "https://example.com@127.0.0.1/query",
        "https://example.com/query?key=hidden",
    ],
)
def test_external_endpoint_rejects_invalid_targets(url):
    with pytest.raises(DomainError):
        external.endpoint(url, ["example.com"])


def test_dns_rejects_private_and_metadata(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("169.254.169.254", 443))])
    with pytest.raises(DomainError) as err:
        external.resolve_public("example.com")
    assert err.value.code == "SSRF_BLOCKED"


def test_failed_search_candidates_never_recommended(app, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(app)
    base, vid, did = setup(client, app)

    def broken(*args, **kwargs):
        raise RuntimeError("fixture 검색 실패")

    monkeypatch.setattr(engine, "run_online", broken)
    body = {
        "dataset_id": did,
        "version_id": vid,
        "space": [{"node_id": "fuse", "parameter": "top", "values": [2, 5]}],
    }
    r = client.post(f"{base}/optimizations", json=body)
    assert r.status_code == 202, r.text
    oid = r.json()["data"]["id"]
    jobs.run_pending(app.state.db, app.state.files)
    result = client.get(f"{base}/optimizations/{oid}").json()["data"]
    assert result["executed_case_runs"] > 0
    assert result["recommended"] is None and result["pareto"] == []
    assert any(c["metric"]["failed"] > 0 for c in result["candidates"])


def test_bayesian_uses_real_tpe_and_same_grid_budget(app):
    client = TestClient(app)
    base, vid, did = setup(client, app)
    body = {
        "dataset_id": did,
        "version_id": vid,
        "space": [
            {"node_id": "fuse", "parameter": "top", "values": [2, 5, 10]},
            {"node_id": "bm25", "parameter": "k", "values": [5, 10]},
        ],
        "max_case_runs": 100,
        "seed": 42,
    }
    previews = {}
    results = {}
    for strategy in ("grid", "bayesian"):
        cfg = body | {"strategy": strategy}
        p = client.post(f"{base}/optimizations:preview", json=cfg)
        assert p.is_success, p.text
        previews[strategy] = p.json()["data"]
        for _ in range(2 if strategy == "bayesian" else 1):
            r = client.post(f"{base}/optimizations", json=cfg)
            assert r.status_code == 202, r.text
            oid = r.json()["data"]["id"]
            jobs.run_pending(app.state.db, app.state.files)
            result = client.get(f"{base}/optimizations/{oid}").json()["data"]
            assert result["status"] == "succeeded", result
            assert result["executed_case_runs"] <= p.json()["data"]["comparison_case_cap"]
            assert result["recommended"]
            if strategy in results:
                old = results[strategy]
                assert [(c["id"], c["trial"], c["metric"]) for c in old["candidates"]] == [
                    (c["id"], c["trial"], c["metric"]) for c in result["candidates"]
                ]
            results[strategy] = result
    assert previews["grid"]["comparison_case_cap"] == previews["bayesian"]["comparison_case_cap"]
    assert results["grid"]["comparison_key"]
    assert results["grid"]["comparison_key"] == results["bayesian"]["comparison_key"]
    tpe = results["bayesian"]
    complete = [c for c in tpe["candidates"] if c["state"] == "complete"]
    assert len(complete) == previews["bayesian"]["trial_limit"]
    assert len({c["trial"] for c in complete}) == len(complete)
    assert all(c["executed"] == tpe["dev_cases"] for c in complete)
    assert all(c["state"] in ("complete", "not_sampled") for c in tpe["candidates"])


@pytest.mark.parametrize(
    ("status", "data", "code"),
    [
        (302, b"", "SSRF_REDIRECT"),
        (401, b"", "EXTERNAL_AUTH"),
        (403, b"", "EXTERNAL_AUTH"),
        (500, b"", "EXTERNAL_HTTP"),
        (200, b"x" * (external.MAX_BYTES + 1), "EXTERNAL_SIZE"),
        (200, b"not json", "EXTERNAL_JSON"),
    ],
)
def test_external_transport_response_guards(monkeypatch: pytest.MonkeyPatch, status, data, code):
    calls = []

    class Response(io.BytesIO):
        status: int

        def getheader(self, name, default=None):
            return default

    class Connection:
        sock = None

        def __init__(self, host, ip, timeout):
            calls.append(("connect", host, ip))
            self.response = Response(data)
            self.response.status = status

        def request(self, method, path, **kwargs):
            calls.append(("request", method, path))

        def getresponse(self):
            return self.response

        def close(self):
            self.response.close()
            calls.append(("close",))

    monkeypatch.setattr(external, "resolve_public", lambda host: "8.8.8.8")
    monkeypatch.setattr(external, "PinnedHTTPS", Connection)
    with pytest.raises(DomainError) as err:
        external.request_json("https://example.com/query", ["example.com"], "question", "fixture", None, 5)
    assert err.value.code == code
    assert calls == [("connect", "example.com", "8.8.8.8"), ("request", "POST", "/query"), ("close",)]


@pytest.mark.parametrize("bad_ip", ["127.0.0.1", "::1", "10.0.0.1", "169.254.169.254", "fc00::1", "fe80::1"])
def test_external_mixed_dns_addresses_are_blocked(monkeypatch: pytest.MonkeyPatch, bad_ip):
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("8.8.8.8", 443)), (2, 1, 6, "", (bad_ip, 443))]
    )
    with pytest.raises(DomainError) as err:
        external.resolve_public("example.com")
    assert err.value.code == "SSRF_BLOCKED"


def test_bm25_reindex_candidates_keep_baseline_and_apply_ready_index(app):
    client = TestClient(app)
    base, vid, did = setup(client, app)
    body = {
        "dataset_id": did,
        "version_id": vid,
        "space": [{"node_id": "bm25_idx", "parameter": "b", "values": [0.25, 0.5, 0.75]}],
    }
    preview = client.post(f"{base}/optimizations:preview", json=body)
    assert preview.is_success, preview.text
    assert preview.json()["data"]["reindex_candidates"] == 2
    before = client.get(f"{base}/pipelines/default/versions").json()["data"]
    assert [v["id"] for v in before if v["active"]] == [vid]
    response = client.post(f"{base}/optimizations", json=body)
    assert response.status_code == 202, response.text
    oid = response.json()["data"]["id"]
    jobs.run_pending(app.state.db, app.state.files)
    result = client.get(f"{base}/optimizations/{oid}").json()["data"]
    assert result["status"] == "succeeded", result
    candidates = result["candidates"]
    assert len({c["index_id"] for c in candidates}) >= 2
    assert any(c["build_ms"] is not None for c in candidates)
    assert [v["id"] for v in client.get(f"{base}/pipelines/default/versions").json()["data"] if v["active"]] == [vid]
    approval = {"candidate_id": result["recommended"], "confirm": True}
    applied = client.post(f"{base}/optimizations/{oid}:apply", json=approval)
    assert applied.is_success, applied.text


def test_external_reference_answer_is_scored_without_retrieval(app):
    client = TestClient(app)
    base, _, did = setup(client, app, with_reference=True)
    cases = client.get(f"{base}/datasets/{did}/cases", params={"split": "dev"}).json()["data"]
    case = next(c for c in cases if c["answerable"] and c.get("reference_answer"))
    payload = {
        "dataset_id": did,
        "text": json.dumps(
            {"case_id": case["id"], "response": {"answer": case["reference_answer"]}}, ensure_ascii=False
        ),
    }
    r = client.post(f"{base}/imports", json=payload)
    assert r.status_code == 201, r.text
    result = client.get(f"{base}/evaluations/{r.json()['data']['evaluation_id']}").json()["data"]
    assert result["metrics"]["answer_exact_match"]["value"] == 1
    assert result["metrics"]["answer_char_f1"]["value"] == 1
    assert result["metrics"]["recall"]["value"] is None


def test_external_repeat_pins_dev_and_k(app):
    client = TestClient(app)
    base, _, did = setup(client, app, with_reference=True)
    cases = client.get(f"{base}/datasets/{did}/cases", params={"split": "dev"}).json()["data"]
    body = {
        "dataset_id": did,
        "k": 7,
        "text": "\n".join(
            json.dumps({"case_id": c["id"], "response": {"answer": "검토 대상 응답"}}, ensure_ascii=False)
            for c in cases
        ),
    }
    first = client.post(f"{base}/imports", json=body)
    assert first.status_code == 201, first.text
    eid = first.json()["data"]["evaluation_id"]
    assert client.post(f"{base}/imports", json=body | {"repeat_of": eid, "k": 5}).status_code == 422
    second = client.post(f"{base}/imports", json=body | {"repeat_of": eid, "revision_label": "수정 v2"})
    assert second.status_code == 201, second.text
    result = client.get(f"{base}/evaluations/{second.json()['data']['evaluation_id']}").json()["data"]
    assert result["conditions"]["repeat_of"] == eid
    assert result["conditions"]["revision_label"] == "수정 v2"
    assert eid in result["comparable_with"]


def test_rubric_original_import_and_external_result(app):
    client = TestClient(app)
    base, _, _ = setup(client, app)
    did = client.post(f"{base}/datasets", json={"name": "채점 기준 검증"}).json()["data"]["id"]
    path = f"{base}/datasets/{did}"
    source = [
        {
            "id": "DEV01",
            "question": "자료의 핵심 사실은?",
            "answer": "출장비 영수증",
            "key_facts": ["출장비", "영수증"],
            "gold_pages": [{"doc": "manual.pdf", "page": 1}],
        }
    ]
    pre = client.post(f"{path}:import-questions", json={"format": "json", "text": json.dumps(source), "preview": True})
    assert pre.is_success, pre.text
    assert client.post(
        f"{path}:commit-questions", json={"rows": pre.json()["data"]["rows"], "official_split": "dev"}
    ).is_success
    case = client.get(f"{path}/cases").json()["data"][0]
    assert client.patch(
        f"{base}/cases/{case['id']}", json={"answer_only": True, "review_status": "reviewed"}
    ).is_success
    assert client.post(f"{path}:freeze").is_success
    body = {"dataset_id": did, "k": 1, "text": json.dumps({"id": "DEV01", "response": {"answer": "출장비"}})}
    result = client.post(f"{base}/imports", json=body)
    assert result.status_code == 201, result.text
    url = f"{base}/evaluations/{result.json()['data']['evaluation_id']}/rubric-score"
    data = client.post(url, json={"answer_weight": 100, "evidence_weight": 0}).json()["data"]
    assert data["weighted_proxy"] == 50 and data["official_score"] is None
    assert data["answer"] == {"eligible": 1, "scored": 1, "value": 0.5}
    assert data["evidence"]["value"] is None and not data["organizer_verified"]
    assert client.post(url, json={"answer_weight": 70, "evidence_weight": 30}).json()["data"]["weighted_proxy"] is None


@pytest.mark.parametrize("strategy", ["grid", "bayesian"])
def test_cross_optimization_uses_installed_model_and_blocks_missing(app, monkeypatch, strategy):
    client = TestClient(app)
    base, _, did = setup(client, app)
    raw = plsvc.guided_template("hash")
    raw["nodes"].append({"id": "cross", "type": "rerank.cross", "params": {"prefix": 2, "weight": 1}})
    raw["lanes"]["online"].append("cross")
    raw["edges"] += [["q", "cross"], ["fuse", "cross"]]
    assert client.put(f"{base}/pipelines/default/draft", json=raw).is_success
    version = client.post(f"{base}/pipelines/default/versions", json={})
    assert version.is_success, version.text
    body = {
        "dataset_id": did,
        "version_id": version.json()["data"]["id"],
        "space": [{"node_id": "fuse", "parameter": "top", "values": [2, 5]}],
        "strategy": strategy,
    }
    monkeypatch.setattr(plsvc, "cross_available", lambda: False)
    assert client.post(f"{base}/optimizations:preview", json=body).status_code == 409
    assert client.post(f"{base}/optimizations", json=body).status_code == 409
    calls = []

    class FakeCross:
        REVISION = "fixture"

        def scores(self, question, passages):
            calls.append((question, len(passages)))
            return [float(i) for i in range(len(passages))]

    real_root = os.environ.get("RAG_STUDIO_TEST_CROSS_ROOT")
    if real_root:
        plsvc.configure_models(Path(real_root))
        monkeypatch.undo()
        assert plsvc.cross_available(), "pinned local model not installed or invalid"
        model = plsvc.cross_factory()

        class RealCross:
            REVISION = model.REVISION

            def scores(self, question, passages):
                calls.append((question, len(passages)))
                return model.scores(question, passages)

        monkeypatch.setattr(plsvc, "cross_factory", lambda: RealCross())
    else:
        monkeypatch.setattr(plsvc, "cross_available", lambda: True)
        monkeypatch.setattr(plsvc, "cross_factory", lambda: FakeCross())
    response = client.post(f"{base}/optimizations", json=body)
    assert response.status_code == 202, response.text
    oid = response.json()["data"]["id"]
    jobs.run_pending(app.state.db, app.state.files)
    result = client.get(f"{base}/optimizations/{oid}").json()["data"]
    assert result["status"] == "succeeded", result
    assert len(calls) == result["executed_case_runs"] > 0
    assert result["baseline"]["executed"] == result["dev_cases"]
    assert all(c["metric"]["failed"] == 0 for c in result["candidates"])


def test_regression_guard_rejects_average_improvement_with_one_lost_case():
    def record(values):
        return {
            "state": "complete",
            "cases": [
                {"case_id": cid, "metric": {"status": "scored", "value": value}} for cid, value in values.items()
            ],
        }

    reference = record({"a": 0.4, "b": 0.4})
    improved_average = record({"a": 0.3, "b": 0.9})
    guard = optimization.regression_guard(reference, improved_average, ["a", "b"])
    assert guard["complete"] and not guard["passed"]
    assert guard["worsened_ids"] == ["a"]
    assert optimization.regression_guard(reference, record({"a": 0.4, "b": 0.9}), ["a", "b"])["passed"]
    assert not optimization.regression_guard(None, improved_average, ["a", "b"])["passed"]
    assert not optimization.regression_guard(reference, record({"a": 0.5}), ["a", "b"])["passed"]


def test_regression_guard_rejects_failed_or_changed_eligibility():
    reference = {"state": "complete", "cases": [{"case_id": "a", "metric": {"status": "scored", "value": 0.0}}]}
    for metric in ({"status": "failed", "value": 0.0}, {"status": "excluded", "value": None}):
        candidate = {"state": "complete", "cases": [{"case_id": "a", "metric": metric}]}
        guard = optimization.regression_guard(reference, candidate, ["a"])
        assert not guard["passed"] and guard["invalid_ids"] == ["a"]
