"""P1-02: 내 PC의 외부 RAG 실행, 문서 이름·인용문 연결, 추적 내보내기, 여러 사람 평가. 외부 호출 0회."""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from rag_studio.application import jobs
from rag_studio.storage.models_data import CaseResultRow, RunRow

from .test_feeds import Site, app, client, code, data, drain, site  # noqa: F401  (고정 시험 서버와 앱)

ROOT = Path(__file__).resolve().parents[3]
DOCS = {
    "휴가.md": "# 휴가\n\n연차는 매년 15일을 준다.\n\n반차는 하루 두 번으로 나눈다.\n\n공통 문장이다.",
    "출장.md": "# 출장\n\n숙박비는 하루 9만원까지다.\n\n교통비는 실비로 준다.\n\n공통 문장이다.",
}
CASES = [
    ("연차는 며칠인가요?", "휴가.md", "연차는 매년 15일을 준다."),
    ("숙박비 한도는 얼마인가요?", "출장.md", "숙박비는 하루 9만원까지다."),
    ("교통비는 어떻게 주나요?", "출장.md", "교통비는 실비로 준다."),
]
# 정답을 받지 않고 스스로 찾는 진짜 외부 프로그램. 받은 줄을 그대로 남겨 무엇이 전달됐는지 확인한다.
RAG = """
import json, os, sys
sys.stdin.reconfigure(encoding="utf-8"); sys.stdout.reconfigure(encoding="utf-8")
DOCS = json.loads(open(sys.argv[1], encoding="utf-8").read())
log = open(sys.argv[2], "a", encoding="utf-8")
log.write(json.dumps({"env": sorted(os.environ), "cwd": os.getcwd()}) + "\\n")
for line in sys.stdin:
    log.write(line); log.flush()
    q = json.loads(line)["question"]
    rows = [(sum(c in p for c in set(q)), n, p) for n, t in DOCS.items() for p in t.split("\\n\\n")[1:]]
    rows.sort(reverse=True)
    hits = [{"source": n, "text": " ".join(p.split())} for _, n, p in rows[:2]]
    out = {"result": {"answer": hits[0]["text"], "state": "answered", "hits": hits}}
    print(json.dumps(out, ensure_ascii=False), flush=True)
"""
MAPPING = {
    "answer_path": "result.answer",
    "status_path": "result.state",
    "candidates_path": "result.hits",
    "candidate_document_path": "source",
    "candidate_quote_path": "text",
}


@pytest.fixture
def base(client: TestClient, app) -> str:  # noqa: F811
    data(client.patch("/api/v1/settings/security", json={"local_programs": "ask"}))
    base = f"/api/v1/projects/{data(client.post('/api/v1/projects', json={'name': '외부 RAG'}))['id']}"
    for name, text in DOCS.items():
        client.post(f"{base}/sources", files={"files": (name, text.encode())}).raise_for_status()
    drain(app)
    return base


def dataset(client: TestClient, base: str) -> str:  # noqa: F811
    did = data(client.post(f"{base}/datasets", json={"name": "문항"}))["id"]
    rows = [
        {"external_id": f"q{i}", "question": q, "reference_answer": a, "gold_quotes": [{"doc": d, "quote": a}]}
        for i, (q, d, a) in enumerate(CASES)
    ]
    data(client.post(f"{base}/datasets/{did}:commit-questions", json={"rows": rows, "official_split": "dev"}))
    for c in data(client.get(f"{base}/datasets/{did}/cases")):
        data(client.patch(f"{base}/cases/{c['id']}", json={"review_status": "reviewed"}))
    return data(client.post(f"{base}/datasets/{did}:freeze"))["frozen"]["id"]


def connect(client: TestClient, base: str, script: str, tmp_path: Path, *args: str, **over: Any) -> str:  # noqa: F811
    path = tmp_path / "rag.py"
    path.write_text(script, encoding="utf-8")
    body = {"kind": "program", "name": "내 RAG", "command": [sys.executable, str(path), *args], "timeout_s": 20}
    return data(client.post(f"{base}/connections", json={**body, **over}))["id"]


OK = {"confirm_external": True, "confirm_no_cost": True}


# ---------------------------------------------------------------- 프로그램 실행


def test_real_program_is_evaluated_with_only_the_question(client, app, base, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    docs, log = tmp_path / "docs.json", tmp_path / "seen.jsonl"
    docs.write_text(json.dumps(DOCS, ensure_ascii=False), encoding="utf-8")
    cid = connect(client, base, RAG, tmp_path, str(docs), str(log), mapping=MAPPING)
    test = data(client.post(f"{base}/connections/{cid}:test", json={"question": CASES[0][0], **OK}))
    assert test["mapped"]["answer"] == CASES[0][2] and test["capability"]["candidate_locators"]
    log.unlink()
    did = dataset(client, base)
    eid = data(client.post(f"{base}/connections/{cid}:evaluate", json={"dataset_id": did, "k": 2, **OK}))[
        "evaluation_id"
    ]
    drain(app)
    result = data(client.get(f"{base}/evaluations/{eid}"))
    assert result["executed"] == 3 and result["metrics"]["recall"]["value"] == 1
    assert result["metrics"]["answer_exact_match"]["value"] == 1
    assert result["metrics"]["citation_validity"]["unsupported"] == 3  # 생성에 쓴 근거를 모르면 0점이 아니라 해당 없음
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    start, *asked = lines  # 문항마다 켜지 않고 한 번만 켠다
    assert asked == [{"question": q} for q, _, _ in CASES]
    assert "OPENAI_API_KEY" not in start["env"] and not any(k.startswith("RS_") for k in start["env"])
    assert not Path(start["cwd"]).exists()  # 임시 폴더는 끝나면 지운다


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("import sys; sys.stdin.readline(); print('hello', flush=True); sys.stdin.read()", "EXTERNAL_JSON"),
        ("import sys; sys.stdin.readline(); print('[1]', flush=True); sys.stdin.read()", "EXTERNAL_JSON"),
        ("import sys; sys.stdin.readline(); print('{}'); print('{}', flush=True); sys.stdin.read()", None),
        ("import sys; sys.stdin.readline(); sys.exit('모델 파일이 없음 hong@example.com')", "PROGRAM_EXIT"),
        ("import sys; sys.stdin.readline(); print('{\"a\":\"' + 'x'*70000 + '\"}', flush=True)", "EXTERNAL_SIZE"),
        ("import time; time.sleep(60)", "EXTERNAL_TIMEOUT"),
    ],
)
def test_broken_programs_are_reported_not_scored(client, app, base, tmp_path, script, expected):  # noqa: F811
    cid = connect(client, base, script, tmp_path, timeout_s=1.5, mapping={"answer_path": None})
    t0 = time.monotonic()
    r = client.post(f"{base}/connections/{cid}:test", json={"question": "질문", **OK})
    assert time.monotonic() - t0 < 12
    if expected is None:
        assert r.is_success or code(r) == "EXTERNAL_JSON"
        return
    assert code(r) == expected
    if expected == "PROGRAM_EXIT":
        message = r.json()["error"]["message"]
        assert "모델 파일이 없음" in message and "hong@example.com" not in message


def test_child_processes_do_not_survive(client, base, tmp_path):  # noqa: F811
    marker = tmp_path / "alive"
    child = f"import time, pathlib\nfor i in range(100):\n    pathlib.Path({str(marker)!r}).write_text(str(i)); time.sleep(0.1)"
    script = f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\ntime.sleep(60)"
    cid = connect(client, base, script, tmp_path, timeout_s=1.5)
    assert code(client.post(f"{base}/connections/{cid}:test", json={"question": "질문", **OK})) == "EXTERNAL_TIMEOUT"
    time.sleep(0.5)
    before = marker.read_text() if marker.exists() else None
    time.sleep(0.5)
    assert (marker.read_text() if marker.exists() else None) == before


def test_one_failed_question_is_zero_and_the_next_one_continues(client, app, base, tmp_path):  # noqa: F811
    script = """
import json, sys
for line in sys.stdin:
    q = json.loads(line)["question"]
    if "숙박비" in q:
        sys.exit(1)
    print(json.dumps({"answer": "답", "status": "answered"}), flush=True)
"""
    cid = connect(client, base, script, tmp_path, mapping={"answer_path": "answer", "status_path": "status"})
    data(client.post(f"{base}/connections/{cid}:test", json={"question": "연차", **OK}))
    body = {"dataset_id": dataset(client, base), **OK}
    eid = data(client.post(f"{base}/connections/{cid}:evaluate", json=body))["evaluation_id"]
    drain(app)
    result = data(client.get(f"{base}/evaluations/{eid}"))
    assert result["executed"] == 3 and result["failures"]["system_error"]["count"] == 1
    assert result["metrics"]["recall"]["unsupported"] == 2 and result["metrics"]["recall"]["failed"] == 1


@pytest.mark.skipif(os.name == "nt", reason="/bin/sh")
def test_programs_that_answer_once_and_exit_lose_nothing(client, app, base, tmp_path):  # noqa: F811
    """질문 하나에 답하고 끝나는 프로그램. 끝나는 순간과 다음 질문이 겹쳐도 답을 잃지 않는다."""
    from rag_studio.adapters.local_program import LocalProgram

    with LocalProgram(["/bin/sh", "-c", 'read x; echo \'{"answer": "답"}\''], [], 10) as p:
        assert [p.ask(str(i)) for i in range(60)] == [{"answer": "답"}] * 60
    with LocalProgram(["/bin/sh", "-c", "read x; echo '{}'; echo '{}'; sleep 5"], [], 10) as p:
        time.sleep(0)
        for _ in range(3):
            try:
                assert p.ask("q") == {}
            except Exception as exc:
                assert getattr(exc, "code", None) == "EXTERNAL_JSON"


def test_a_program_that_never_reads_still_times_out(client, base, tmp_path):  # noqa: F811
    from rag_studio.adapters.local_program import LocalProgram
    from rag_studio.errors import DomainError

    start = time.monotonic()
    with (
        LocalProgram([sys.executable, "-c", "import time; time.sleep(30)"], [], 1) as p,
        pytest.raises(DomainError) as e,
    ):
        p.ask("긴 질문" * 50000)
    assert e.value.code == "EXTERNAL_TIMEOUT" and time.monotonic() - start < 10


def test_programs_are_off_by_default_and_need_consent(client, base, tmp_path):  # noqa: F811
    cid = connect(client, base, "print('{}')", tmp_path)
    url = f"{base}/connections/{cid}:test"
    assert code(client.post(url, json={"question": "q"})) == "EXTERNAL_CONFIRM"
    data(client.patch("/api/v1/settings/security", json={"local_programs": "block"}))
    assert code(client.post(url, json={"question": "q", **OK})) == "PROGRAM_BLOCKED"
    bad = {"kind": "program", "name": "x"}
    for more in ({}, {"command": ["a"], "url": "https://a.com/x"}, {"command": ["a"], "env_names": ["PATH"]}):
        assert client.post(f"{base}/connections", json={**bad, **more}).status_code == 422
    for secret in ("sk-proj-" + "a1" * 15, "tvly-" + "a1" * 8, "--api-key=abcd1234"):
        assert client.post(f"{base}/connections", json={**bad, "command": ["a", secret]}).status_code == 422
    cid = connect(client, base, "print('{}')", tmp_path, env_names=["RS_EXT_RAG_TOKEN"])
    data(client.patch("/api/v1/settings/security", json={"local_programs": "ask"}))
    assert code(client.post(f"{base}/connections/{cid}:test", json={"question": "q", **OK})) == "EXTERNAL_KEY"
    cid = data(client.post(f"{base}/connections", json={**bad, "command": ["/no/such/program"]}))["id"]
    assert code(client.post(f"{base}/connections/{cid}:test", json={"question": "q", **OK})) == "PROGRAM_START"


def test_template_script_works_as_documented(client, base):  # noqa: F811
    body = {
        "kind": "program",
        "name": "틀",
        "command": [sys.executable, str(ROOT / "scripts" / "external_rag_template.py")],
        "mapping": {
            "status_path": "status",
            "candidates_path": "documents",
            "candidate_document_path": "name",
            "candidate_quote_path": "quote",
        },
    }
    cid = data(client.post(f"{base}/connections", json=body))["id"]
    out = data(client.post(f"{base}/connections/{cid}:test", json={"question": "연차?", **OK}))
    assert out["mapped"] == {"answer": "질문을 받았어요: 연차?", "answer_status": "answered", "candidates": []}


# ---------------------------------------------------------------- 문서 이름·인용문 연결


def jsonl(client: TestClient, base: str, did: str, hits: list[Any], mapping: dict[str, Any]):  # noqa: F811
    cases = data(client.get(f"{base}/datasets/{did}/cases"))
    text = "\n".join(
        json.dumps({"case_id": c["id"], "response": {"answer": "답", "hits": hits}}, ensure_ascii=False) for c in cases
    )
    return client.post(f"{base}/imports", json={"dataset_id": did, "text": text, "mapping": mapping})


def test_quotes_must_match_one_place_exactly(client, app, base):  # noqa: F811
    did = dataset(client, base)
    mapping = {"candidates_path": "hits", "candidate_document_path": "doc", "candidate_quote_path": "quote"}
    good = jsonl(client, base, did, [{"doc": "휴가.md", "quote": "연차는  매년\n15일을 준다."}], mapping)
    eid = data(good)["evaluation_id"]
    values = data(client.get(f"{base}/evaluations/{eid}"))["metrics"]
    assert values["recall"]["eligible"] == 3 and values["recall"]["value"] == pytest.approx(1 / 3)
    for hit in (
        {"doc": "휴가.md", "quote": "연차는 매년 20일을 준다."},  # 비슷하지만 다른 문장
        {"doc": "없는 문서.md", "quote": "연차"},
        {"doc": "휴가.md", "quote": "다."},  # 여러 곳에 있는 글자
    ):
        r = jsonl(client, base, did, [hit], mapping)
        assert code(r) == "EXTERNAL_QUOTE_UNMAPPED", r.text


def test_one_wrong_quote_fails_one_question_only(client, app, base, tmp_path):  # noqa: F811
    script = """
import json, sys
QUOTES = {"연차": ("휴가.md", "연차는 매년 15일을 준다."), "숙박": ("출장.md", "숙박비는 9만원이다."), "교통": ("출장.md", "교통비는 실비로 준다.")}
for line in sys.stdin:
    doc, quote = next(v for k, v in QUOTES.items() if k in json.loads(line)["question"])
    print(json.dumps({"hits": [{"doc": doc, "quote": quote}]}), flush=True)
"""
    mapping = {"answer_path": None, "candidates_path": "hits", "candidate_document_path": "doc"}
    cid = connect(client, base, script, tmp_path, mapping={**mapping, "candidate_quote_path": "quote"})
    data(client.post(f"{base}/connections/{cid}:test", json={"question": "연차", **OK}))
    did = dataset(client, base)
    # 평가셋을 잠근 뒤 문서가 바뀌어도, 잠근 때의 원문에 있는 문장이면 같은 근거로 본다.
    client.post(f"{base}/sources", files={"files": ("휴가.md", (DOCS["휴가.md"] + "\n\n덧붙임").encode())})
    drain(app)
    body = {"dataset_id": did, **OK}
    eid = data(client.post(f"{base}/connections/{cid}:evaluate", json=body))["evaluation_id"]
    drain(app)
    recall = data(client.get(f"{base}/evaluations/{eid}"))["metrics"]["recall"]
    assert recall["value"] == pytest.approx(2 / 3) and recall["failed"] == 1 and recall["eligible"] == 3


def test_document_level_results_are_not_compared_with_quote_level(client, app, base):  # noqa: F811
    did = dataset(client, base)
    hits = [{"doc": "휴가.md", "quote": "연차는 매년 15일을 준다."}]
    mapping = {"candidates_path": "hits", "candidate_document_path": "doc"}
    a = data(jsonl(client, base, did, hits, {**mapping, "candidate_quote_path": "quote"}))["evaluation_id"]
    b = data(jsonl(client, base, did, hits, mapping))["evaluation_id"]
    assert data(client.get(f"{base}/evaluations/{a}"))["comparable_with"] == []
    card = data(client.get(f"{base}/evaluations:compare", params={"a": a, "b": b}))
    assert "검색 지표 단위" in json.dumps(card, ensure_ascii=False)
    assert "검색 지표 단위: 문서" in client.get(f"{base}/evaluations/{b}/report.md").text


def test_two_evidences_in_one_document_count_as_that_document(client, app, base):  # noqa: F811
    did = data(client.post(f"{base}/datasets", json={"name": "두 근거"}))["id"]
    quotes = [{"doc": "출장.md", "quote": CASES[1][2]}, {"doc": "출장.md", "quote": CASES[2][2]}]
    rows = [{"external_id": "q", "question": "출장비 규정은?", "gold_quotes": quotes}]
    data(client.post(f"{base}/datasets/{did}:commit-questions", json={"rows": rows, "official_split": "dev"}))
    case = data(client.get(f"{base}/datasets/{did}/cases"))[0]["id"]
    data(client.patch(f"{base}/cases/{case}", json={"review_status": "reviewed"}))
    did = data(client.post(f"{base}/datasets/{did}:freeze"))["frozen"]["id"]
    mapping = {"candidates_path": "hits", "candidate_document_path": "doc"}
    hits = [{"doc": "휴가.md"}, {"doc": "휴가.md"}, {"doc": "출장.md"}]
    eid = data(jsonl(client, base, did, hits, mapping))["evaluation_id"]
    out = data(client.get(f"{base}/evaluations/{eid}"))
    assert out["conditions"]["candidate_level"] == "document"
    assert out["metrics"]["recall"]["value"] == 1 and out["metrics"]["mrr"]["value"] == 0.5


def test_document_only_answers_are_scored_as_documents(client, base, tmp_path):  # noqa: F811
    """문서 이름만 주는 RAG는 문서 단위로만 본다. 원문 위치를 안다고 표시하지 않는다."""
    script = 'import sys\nfor _ in sys.stdin: print(\'{"hits": [{"doc": "\\\\ucd9c\\\\uc7a5.md"}]}\', flush=True)'
    mapping = {"answer_path": None, "candidates_path": "hits", "candidate_document_path": "doc"}
    cid = connect(client, base, script, tmp_path, mapping=mapping)
    out = data(client.post(f"{base}/connections/{cid}:test", json={"question": "q", **OK}))
    assert out["capability"]["candidate_documents"] and not out["capability"]["candidate_locators"]
    assert out["mapped"]["candidates"][0]["char_start"] == 0


# ---------------------------------------------------------------- 추적·사람 평가


def answered(client: TestClient, app, base: str) -> str:  # noqa: F811
    """실제 검색과 추출형 답변으로 평가 하나를 만든다. 질문 하나에는 개인정보가 들어 있다."""
    data(client.post(f"{base}/snapshots", json={}))
    drain(app)
    nodes = [
        {"id": "src", "type": "source.snapshot", "params": {}},
        {"id": "ix", "type": "index.bm25", "params": {}},
        {"id": "q", "type": "query.input", "params": {}},
        {"id": "bm", "type": "retrieve.bm25", "params": {"k": 3}},
        {"id": "ans", "type": "answer.extractive", "params": {"min_overlap": 0.1}},
    ]
    edges = [["src", "ix"], ["ix", "bm"], ["q", "bm"], ["bm", "ans"], ["q", "ans"]]
    lanes = {"offline": ["src", "ix"], "online": ["q", "bm", "ans"]}
    spec = {"schema_version": 1, "nodes": nodes, "edges": edges, "lanes": lanes}
    data(client.put(f"{base}/pipelines/default/draft", json=spec))
    data(client.post(f"{base}/indexes", json={}))
    drain(app)
    vid = data(client.post(f"{base}/pipelines/default/versions", json={}))["id"]
    global CASES
    kept, CASES = CASES, [("연차는 며칠인가요? 답은 kim@example.com 으로", *CASES[0][1:]), *CASES[1:]]
    try:
        did = dataset(client, base)
    finally:
        CASES = kept
    body = {"dataset_id": did, "version_id": vid, "split": "dev", "mode": "answer", "k": 3, "metrics": ["recall"]}
    eid = data(client.post(f"{base}/evaluations", json=body))["evaluation_id"]
    drain(app)
    return eid


def test_trace_preview_hides_text_and_sending_needs_the_same_preview(client, app, base, site: Site, monkeypatch):  # noqa: F811
    eid = answered(client, app, base)
    url = f"{base}/evaluations/{eid}"
    plain = data(client.post(f"{url}/trace:preview", json={}))
    assert plain["questions"] == 3 and plain["hidden"] == {} and "연차" not in json.dumps(plain, ensure_ascii=False)
    full = data(client.post(f"{url}/trace:preview", json={"include_text": True}))
    text = json.dumps(full, ensure_ascii=False)
    assert full["hidden"]["이메일"] >= 1 and "kim@example.com" not in text and "[이메일]" in text
    assert "휴가.md" not in text and "외부 RAG" not in text

    send = {"include_text": True, "preview_sha256": full["sha256"], "confirm_external": True}
    assert code(client.post(f"{url}/trace:send", json=send)) == "EXTERNAL_BLOCKED"  # 기본값은 차단
    hosts = {"external_transfer": "ask", "url_allowlist": ["api.smith.langchain.com"]}
    data(client.patch("/api/v1/settings/security", json=hosts))
    assert code(client.post(f"{url}/trace:send", json=send)) == "EXTERNAL_KEY"
    monkeypatch.setenv("RS_LANGSMITH_KEY", "lsv2-test")
    assert code(client.post(f"{url}/trace:send", json={**send, "confirm_external": False})) == "EXTERNAL_CONFIRM"
    assert code(client.post(f"{url}/trace:send", json={**send, "include_text": False})) == "PREVIEW_CHANGED"
    assert site.requests == []

    site.pages["/runs/multipart"] = (202, "application/json", "{}")
    out = data(client.post(f"{url}/trace:send", json=send))
    assert out["sent"] == 3 and len(site.requests) == 1
    request = site.requests[0]
    assert request["headers"]["x-api-key"] == "lsv2-test"
    edge = request["headers"]["content-type"].split("boundary=")[1]
    parts = [p.split(b"\r\n\r\n", 1) for p in request["body"].split(b"--" + edge.encode())[1:-1]]
    named = {h.split(b'name="')[1].split(b'"')[0].decode(): json.loads(b) for h, b in parts}
    runs = {k: v for k, v in named.items() if k.count(".") == 1}
    roots = [r for r in runs.values() if "parent_run_id" not in r]
    assert len(roots) == 3 and all(f"{k}.inputs" in named and f"{k}.outputs" in named for k in runs)
    for run in runs.values():
        assert run["dotted_order"].endswith(run["id"]) and run["session_name"] == "rag-studio"
        if "parent_run_id" in run:
            assert run["dotted_order"].startswith(next(r for r in roots if r["id"] == run["trace_id"])["dotted_order"])
    assert b"kim@example.com" not in request["body"]
    site.pages["/runs/multipart"] = (403, "application/json", "{}")
    assert code(client.post(f"{url}/trace:send", json=send)) == "EXTERNAL_AUTH"
    lines = client.get(f"{url}/trace.jsonl").text.splitlines()
    assert len(lines) == full["runs"] and "연차" not in "".join(lines)


def crowd_file(tasks: list[str], votes: list[tuple[int, str, str, str]]) -> str:
    buffer = io.StringIO()
    out = csv.writer(buffer, dialect="excel-tab", lineterminator="\n")
    out.writerow(["INPUT:task_id", "OUTPUT:verdict", "ASSIGNMENT:worker_id", "ASSIGNMENT:status", "GOLDEN:verdict"])
    out.writerows([tasks[i], v, w, status, ""] for i, v, w, status in votes)
    return buffer.getvalue()


def test_crowd_review_is_anonymous_and_kept_apart(client, app, base):  # noqa: F811
    eid = answered(client, app, base)
    url = f"{base}/evaluations/{eid}"
    before = data(client.get(url))
    preview = data(client.post(f"{url}/crowd:preview"))
    assert preview["tasks"] + preview["skipped"] == 3 and preview["hidden"]["이메일"] >= 1
    tsv = client.post(f"{url}/crowd:export", json={"preview_sha256": preview["sha256"]}).text
    rows = list(csv.DictReader(io.StringIO(tsv), dialect="excel-tab"))
    tasks = [r["INPUT:task_id"] for r in rows]
    assert len(rows) == preview["tasks"] >= 2 and all(r["INPUT:evidence"] and r["INPUT:answer"] for r in rows)
    with app.state.db.session() as s:
        ids = [x for r in s.scalars(select(CaseResultRow)) for x in (r.id, r.case_id, r.run_id or "")]
    for private in ("kim@example.com", "휴가.md", "외부 RAG", "reference", *ids):
        assert private not in tsv
    votes = [
        *((0, "맞음", w, "APPROVED") for w in ("w1", "w2")),
        (0, "wrong", "w3", "APPROVED"),
        (0, "wrong", "w4", "REJECTED"),
        (1, "partial", "w1", ""),
    ]
    out = data(client.post(f"{url}/crowd:import", json={"text": "\ufeff" + crowd_file(tasks, votes)}))
    assert out["tasks"] == 2 and out["rejected"] == 1 and out["single_rater"] == 1
    after = data(client.get(url))
    assert after["crowd"]["agreement"] == pytest.approx(2 / 3)  # 한 사람만 본 답은 일치율에서 뺀다
    assert after["crowd"]["rated"] == 2 and after["crowd"]["mean"] == pytest.approx((2 / 3 + 0.5) / 2)
    assert after["metrics"] == before["metrics"] and after["human"] == before["human"]
    with app.state.db.session() as s:
        assert '"w1"' not in json.dumps([r.diagnosis for r in s.scalars(select(CaseResultRow))])
    # 같은 파일을 다시 읽어도 표가 두 배가 되지 않는다.
    assert data(client.post(f"{url}/crowd:import", json={"text": crowd_file(tasks, votes)}))["mean"] == out["mean"]


def test_crowd_cells_are_not_formulas_and_hidden_before_cutting():
    from rag_studio.application.crowd_review import _cell

    assert [_cell(x) for x in ("=1+1", "+1", "-1", "@a", "답")] == ["'=1+1", "'+1", "'-1", "'@a", "답"]


def test_restored_program_connections_must_be_tested_again(client, base, tmp_path):  # noqa: F811
    cid = connect(client, base, 'import sys\nfor _ in sys.stdin: print(\'{"answer": "a"}\', flush=True)', tmp_path)
    data(client.post(f"{base}/connections/{cid}:test", json={"question": "q", **OK}))
    raw = client.post(f"{base}:export-project").content
    new = data(client.post("/api/v1/projects:import", files={"file": ("p.rsproj", raw)}))["project_id"]
    assert data(client.get(f"/api/v1/projects/{new}/connections"))[0]["capability"] is None


def test_bad_crowd_results_change_nothing(client, app, base):  # noqa: F811
    eid = answered(client, app, base)
    url = f"{base}/evaluations/{eid}"
    assert code(client.post(f"{url}/crowd:import", json={"text": "a\tb\n1\t2\n"})) == "REVIEW_NOT_EXPORTED"
    preview = data(client.post(f"{url}/crowd:preview"))
    tsv = client.post(f"{url}/crowd:export", json={"preview_sha256": preview["sha256"]}).text
    tasks = [line.split("\t")[0] for line in tsv.splitlines()[1:]]
    good = (0, "맞음", "w1", "APPROVED")
    for text, expected in (
        ("a\tb\n1\t2\n", "REVIEW_FORMAT"),
        (crowd_file(tasks, [good, (0, "좋음", "w2", "")]), "REVIEW_FORMAT"),
        (crowd_file([*tasks, "0" * 20], [good, (len(tasks), "맞음", "w2", "")]), "REVIEW_UNKNOWN_TASK"),
        (crowd_file(tasks, [(0, "맞음", "w1", "REJECTED")]), "REVIEW_EMPTY"),
    ):
        assert code(client.post(f"{url}/crowd:import", json={"text": text})) == expected
    assert data(client.get(url))["crowd"]["rated"] == 0
    assert code(client.post(f"{url}/crowd:export", json={"preview_sha256": "0" * 64})) == "PREVIEW_CHANGED"
    with app.state.db.session() as s:
        assert s.scalars(select(RunRow).where(RunRow.group_id == eid)).first() is not None
    jobs.run_pending(app.state.db, app.state.files)
