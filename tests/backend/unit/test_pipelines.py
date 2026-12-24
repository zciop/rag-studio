"""STEP 04b: 노드 레지스트리 검증, 실행 엔진, 초안·버전·색인 API, dry-run 스냅샷(골든)·설정 반영, 모델 불일치 차단."""

from __future__ import annotations

import copy
import json
import re
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_studio.app import create_app
from rag_studio.application import jobs
from rag_studio.application import pipelines as svc
from rag_studio.domain.schemas import PipelineSpec
from rag_studio.runtime import engine
from rag_studio.runtime.dense import HashEmbedder
from rag_studio.runtime.nodes import REGISTRY, SpecError, validate_spec
from rag_studio.settings import Settings

GOLDEN = Path(__file__).resolve().parents[2] / "fixtures" / "dryrun" / "hash_template.json"
DOCS = {
    "휴가.md": "# 휴가 규정\n직원은 매년 15일의 연차 유급휴가를 받는다.\n\n## 이월\n사용하지 못한 연차는 이월하지 않는다.",
    "출장.md": "# 출장비\n숙박비는 1박 12만 원 한도에서 실비로 정산한다.\n\n일비는 하루 2만 원이다.",
    "보안.md": "# 보안\n외부 저장 장치(USB)는 보안팀 승인 없이 쓸 수 없다.\n\n비밀번호는 12자 이상.",
}


def hash_spec(**online: dict) -> dict:
    spec = svc.guided_template(embedder="hash")
    for n in spec["nodes"]:
        if n["id"] in online:
            n["params"].update(online[n["id"]])
    return spec


# ---------------------------------------------------------------- 레지스트리


def test_guided_template_is_valid_and_node_types_have_schema():
    assert validate_spec(PipelineSpec.model_validate(svc.guided_template())) == []
    nt = {n["type"]: n for n in svc.node_types()}
    assert set(nt) == set(REGISTRY)
    k = nt["retrieve.bm25"]["params_schema"]["properties"]["k"]
    assert k["title"] == "후보 수 (Top-K)" and k["minimum"] == 1


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (
            lambda s: (
                s["nodes"].append({"id": "x", "type": "retrieve.magic", "params": {}})
                or s["lanes"]["online"].append("x")
            ),
            "NODE_TYPE_UNKNOWN",
        ),
        (lambda s: s["nodes"][4]["params"].update(k=0), "PARAM_INVALID"),
        (lambda s: s["nodes"][4]["params"].update(unknown=1), "PARAM_INVALID"),
        (lambda s: s["edges"].remove(["bm25_idx", "bm25"]), "INPUT_MISSING"),
        (lambda s: s["edges"].append(["bm25_idx", "dense"]), "PORT_MISMATCH"),
        (lambda s: (s["lanes"]["online"].remove("bm25"), s["lanes"]["offline"].append("bm25")), "NODE_LANE"),
    ],
)
def test_registry_rejects(mutate, code):
    spec = svc.guided_template()
    mutate(spec)
    issues = validate_spec(PipelineSpec.model_validate(spec))
    assert code in {i["code"] for i in issues}, issues


# ---------------------------------------------------------------- 엔진


def corpus() -> list[engine.ChunkRecord]:
    return [
        engine.ChunkRecord(f"c{i}", t, {"document": d, "year": 2025 if i % 2 == 0 else 2024})
        for i, (d, t) in enumerate(
            [
                ("휴가", "직원은 매년 15일의 연차 유급휴가를 받는다."),
                ("휴가", "연차는 이월하지 않는다."),
                ("출장", "숙박비는 1박 12만 원 한도"),
                ("보안", "USB는 승인 없이 쓸 수 없다."),
            ]
        )
    ]


def factory(name: str):
    return HashEmbedder()


def test_engine_offline_online_trace_and_stale():
    spec = PipelineSpec.model_validate(hash_spec())
    art = engine.build_offline(spec, corpus(), factory)
    cands, stages, dropped = engine.run_online(spec, art, "연차 휴가 며칠", factory)
    assert [st.name for st in stages] == ["bm25:retrieve.bm25", "dense:retrieve.dense", "fuse:fuse.rrf"]
    assert cands[0].chunk_id == "c0" and cands[0].score_type.value == "rrf" and dropped == []
    changed = PipelineSpec.model_validate(hash_spec(bm25_idx={"k1": 2.0}))
    with pytest.raises(SpecError, match="재색인"):
        engine.run_online(changed, art, "연차", factory)


def test_engine_filter_records_dropped():
    raw = hash_spec()
    raw["nodes"].append({"id": "flt", "type": "filter.meta", "params": {"expr": {"year": {"gte": 2025}}}})
    raw["edges"].append(["fuse", "flt"])
    raw["lanes"]["online"].append("flt")
    spec = PipelineSpec.model_validate(raw)
    art = engine.build_offline(spec, corpus(), factory)
    cands, stages, dropped = engine.run_online(spec, art, "연차", factory)
    assert stages[-1].name == "flt:filter.meta"
    assert all(art.corpus[c.chunk_id].meta["year"] == 2025 for c in cands)
    assert dropped and all("year" in d["reason"] and d["stage"] == "flt" for d in dropped)


# ---------------------------------------------------------------- API


@pytest.fixture
def app(tmp_path: Path, migrated_url: str):
    return create_app(
        Settings(data_dir=tmp_path / "d", database_url=migrated_url, static_dir=tmp_path, run_worker=False)
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def ready_project(client: TestClient, app) -> str:
    pid = client.post("/api/v1/projects", json={"name": "P"}).json()["data"]["id"]
    client.post(f"/api/v1/projects/{pid}/sources", files=[("files", (n, t.encode())) for n, t in DOCS.items()])
    jobs.run_pending(app.state.db, app.state.files)
    client.post(f"/api/v1/projects/{pid}/snapshots", json={"chunk_config": {"max_chars": 200}})
    jobs.run_pending(app.state.db, app.state.files)
    return pid


def put(client: TestClient, pid: str, spec: dict, etag: int | None = None):
    h = {"If-Match": str(etag)} if etag is not None else {}
    return client.put(f"/api/v1/projects/{pid}/pipelines/default/draft", json=spec, headers=h)


def build(client: TestClient, app, pid: str) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/indexes", json={}).json()["data"]
    jobs.run_pending(app.state.db, app.state.files)
    return r


def dry(client: TestClient, pid: str, q: str = "연차 휴가는 며칠인가요") -> dict:
    r = client.post(f"/api/v1/projects/{pid}/pipelines/default:dry-run", json={"question": q})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def stable(d: dict) -> dict:
    """ID(무작위)를 빼고 내용·점수만 남긴 dry-run 요약 — 골든 비교용."""
    return {
        "status": d["status"],
        "order": d["order"],
        "stages": [
            {
                "name": st["name"],
                "top": [[c["rank"], c["text"][:24], round(c["score"], 4)] for c in st["candidates"][:3]],
            }
            for st in d["stages"]
        ],
    }


def test_draft_etag_conflict_and_versions(client: TestClient, app):
    pid = client.post("/api/v1/projects", json={"name": "P"}).json()["data"]["id"]
    d = client.get(f"/api/v1/projects/{pid}/pipelines/default/draft").json()["data"]
    assert d["etag"] == 1 and d["issues"] == []
    ok = put(client, pid, hash_spec(), etag=1).json()["data"]
    assert ok["etag"] == 2
    stale = put(client, pid, hash_spec(fuse={"top": 3}), etag=1)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "DRAFT_CONFLICT"
    assert put(client, pid, {"schema_version": 1, "nodes": [], "edges": [["a", "b"]], "lanes": {}}).status_code == 422
    v = client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={"note": "기준"}).json()["data"]
    assert v["seq"] == 1 and v["config_hash"] == ok["config_hash"]
    client.post(f"/api/v1/projects/{pid}/pipelines/default/versions/{v['id']}:activate")
    vs = client.get(f"/api/v1/projects/{pid}/pipelines/default/versions").json()["data"]
    assert vs[0]["active"] is True
    bad = hash_spec(bm25={"k": 0})
    put(client, pid, bad)
    assert client.post(f"/api/v1/projects/{pid}/pipelines/default/versions", json={}).status_code == 422


def test_index_dry_run_golden_and_ui_change_reflected(client: TestClient, app):
    pid = ready_project(client, app)
    put(client, pid, hash_spec())
    assert dry(client, pid)["status"] == "needs_index"
    first = build(client, app, pid)
    assert first["reused"] is False
    idx = client.get(f"/api/v1/projects/{pid}/indexes").json()["data"][0]
    assert idx["status"] == "ready" and {m["kind"] for m in idx["models"]} == {"bm25", "dense"}
    assert build(client, app, pid)["reused"] is True  # 같은 스냅샷·구축 설정이면 다시 쓴다

    out = dry(client, pid)
    assert out["status"] == "ok"
    summary = stable(out)
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    assert summary == json.loads(GOLDEN.read_text(encoding="utf-8"))  # 스냅샷(골든) 테스트
    assert stable(dry(client, pid)) == summary  # 같은 입력 같은 결과

    # UI에서 질문 레인 설정을 바꾸면(재색인 없이) dry-run에 그대로 반영된다
    put(client, pid, hash_spec(fuse={"top": 2}, bm25={"k": 1}))
    changed = dry(client, pid)
    assert changed["status"] == "ok" and len(changed["candidates"]) == 2
    assert len(changed["stages"][0]["candidates"]) == 1
    # 구축 레인 설정을 바꾸면 색인이 맞지 않아 재색인을 요구한다
    put(client, pid, hash_spec(bm25_idx={"tokenizer": "char_bigram"}))
    assert dry(client, pid)["status"] == "needs_index"


def test_model_mismatch_blocks_dry_run(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    pid = ready_project(client, app)
    put(client, pid, hash_spec())
    build(client, app, pid)
    monkeypatch.setattr(svc, "embedder_factory", lambda name: HashEmbedder(dim=64))  # 모델이 바뀐 상황
    r = client.post(f"/api/v1/projects/{pid}/pipelines/default:dry-run", json={"question": "연차"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "INDEX_MODEL_MISMATCH"
    assert "재색인" in r.json()["error"]["message"]


def test_index_requires_snapshot_and_isolation(client: TestClient, app):
    pid = client.post("/api/v1/projects", json={"name": "E"}).json()["data"]["id"]
    r = client.post(f"/api/v1/projects/{pid}/indexes", json={"spec": hash_spec()})
    assert r.status_code == 422 and r.json()["error"]["code"] == "SNAPSHOT_REQUIRED"
    other = ready_project(client, app)
    snap = client.get(f"/api/v1/projects/{other}/snapshots").json()["data"][0]["id"]
    spec = copy.deepcopy(hash_spec())
    spec["nodes"][0]["params"]["snapshot_id"] = snap
    assert client.post(f"/api/v1/projects/{pid}/indexes", json={"spec": spec}).status_code == 404


def test_every_node_glossary_term_exists():
    import yaml  # noqa: PLC0415

    terms = yaml.safe_load((Path(__file__).resolve().parents[3] / "docs" / "glossary.yaml").read_text(encoding="utf-8"))
    missing = [n.type for n in REGISTRY.values() if n.glossary and n.glossary not in terms]
    assert missing == []
    for key, entry in terms.items():  # 영어 화면의 개념 도움말
        assert set(entry["en"]) == {"term", "short", "analogy", "when_to_change"}, key
        assert all(v and not re.search("[가-힣]", v) for v in entry["en"].values()), key


def test_changed_passages_only_reembedded(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    pid = ready_project(client, app)
    calls = []

    class CountingEmbedder(HashEmbedder):
        def embed(self, texts, kind="passage"):
            if kind == "passage":
                calls.extend(texts)
            return super().embed(texts, kind)

    monkeypatch.setattr(svc, "embedder_factory", lambda name: CountingEmbedder())
    assert put(client, pid, hash_spec()).is_success
    first = build(client, app, pid)
    before = len(calls)
    assert before > 1
    base = f"/api/v1/projects/{pid}"
    assert client.post(
        f"{base}/sources", files={"files": ("출장.md", DOCS["출장.md"].replace("12만 원", "15만 원").encode())}
    ).is_success
    jobs.run_pending(app.state.db, app.state.files)
    assert client.post(f"{base}/snapshots", json={"chunk_config": {"max_chars": 200}}).is_success
    jobs.run_pending(app.state.db, app.state.files)
    second = build(client, app, pid)
    assert first["index_id"] != second["index_id"]
    rows = client.get(f"{base}/indexes").json()["data"]
    row = next(r for r in rows if r["id"] == second["index_id"])
    assert row["status"] == "ready"
    dense = next(m for m in row["models"] if m["kind"] == "dense")
    assert dense["reused_passages"] > 0
    assert dense["embedded_unique_passages"] == len(calls) - before
    assert 0 < dense["embedded_unique_passages"] < before
    assert any("15만 원" in text for text in calls[before:])
    assert dry(client, pid)["status"] == "ok"


def test_incremental_model_identity_and_exact_text():
    import numpy as np

    from rag_studio.runtime.dense import VectorIndex
    from rag_studio.runtime.incremental import PassageReuse

    model = HashEmbedder()
    old = VectorIndex.build(["old"], ["동일 원문"], model)
    reuse = PassageReuse(model, {"동일 원문", "동일 원문 "})
    reuse.seed(old, {"old": "동일 원문"})
    changed = VectorIndex.build(["a", "b"], ["동일 원문", "동일 원문 "], reuse)
    full = VectorIndex.build(["a", "b"], ["동일 원문", "동일 원문 "], model)
    assert np.allclose(changed.matrix, full.matrix)
    assert reuse.stats() == {"reused_passages": 1, "embedded_unique_passages": 1}
    other = PassageReuse(HashEmbedder(dim=64), {"동일 원문"})
    other.seed(old, {"old": "동일 원문"})
    assert not other.cached


def test_legacy_batch_e5_cannot_be_reused(client: TestClient, app, monkeypatch: pytest.MonkeyPatch):
    from rag_studio.runtime.dense import OnnxE5Embedder

    pid = ready_project(client, app)

    def legacy(name):
        model = HashEmbedder()
        model.model_id = OnnxE5Embedder.LEGACY_MODEL_ID
        return model

    monkeypatch.setattr(svc, "embedder_factory", legacy)
    assert put(client, pid, hash_spec()).is_success
    first = build(client, app, pid)
    rows = client.get(f"/api/v1/projects/{pid}/indexes").json()["data"]
    assert next(r for r in rows if r["id"] == first["index_id"])["status"] == "model_missing"
    monkeypatch.setattr(svc, "embedder_factory", lambda name: HashEmbedder())
    second = build(client, app, pid)
    assert not second["reused"] and second["index_id"] != first["index_id"]
    assert dry(client, pid)["status"] == "ok"
