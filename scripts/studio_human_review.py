"""사람 검수 준비(P5-05): 공개 fixture에서 블라인드 양식을 만들고, 돌아온 응답을 센다. 어디에도 올리지 않는다.

  fixture  앱의 지어낸 샘플 문서로 두 구성을 이 컴퓨터에서 실제로 실행해 fixture.json을 다시 만든다(외부 호출 0회)
  forms    평가자마다 순서가 다른 양식(html·tsv)과, 따로 두는 풀이 열쇠를 만든다
  score    응답 파일을 읽어 평가자·응답·누락 수와 일치도를 낸다. 응답이 없으면 실제 참여자 0명·미측정이다

앱에서는 연구 상세 화면의 '사람 검수'가 같은 계산을 쓴다.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any

from rag_studio.application import blind_review
from rag_studio.errors import DomainError

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "docs/human-review/fixture.json"
SYSTEMS = {"baseline": 1, "candidate": 5}  # 검색 결과 수 k. 나머지 설정은 같다


def write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


def items_of(fixture: dict[str, Any]) -> list[blind_review.Item]:
    return [
        blind_review.Item(system, case["case"], case["question"], a["answer"], a["evidence"])
        for case in fixture["cases"]
        for system, a in case["answers"].items()
        if a is not None
    ]


def make_fixture() -> dict[str, Any]:
    """샘플 문서 색인 하나로 두 구성을 실행한다. 답은 실제 실행 결과이고 문서와 질문은 지어낸 것이다."""
    from fastapi.testclient import TestClient

    from rag_studio import samples
    from rag_studio.adapters.redact import redact
    from rag_studio.app import create_app
    from rag_studio.application import crowd_review, jobs, learning, research_plan
    from rag_studio.settings import Settings
    from rag_studio.storage.migrate import upgrade

    questions = json.loads((Path(samples.__file__).parent / "questions.json").read_text(encoding="utf-8"))["questions"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        settings = Settings(data_dir=Path(folder), run_worker=False)
        upgrade(settings.database_url)
        app = create_app(settings)
        client = TestClient(app, "http://127.0.0.1")

        def call(method: str, path: str, body: Any = None) -> Any:
            r = client.request(method, f"/api/v1{path}", json=body)
            if not r.is_success:
                raise SystemExit(f"{path}: {r.text}")
            return r.json()["data"]

        def drain() -> None:
            jobs.run_pending(app.state.db, app.state.files)

        pid = call("POST", "/projects:sample")["id"]
        base = f"/projects/{pid}"
        drain()
        call("POST", f"{base}/snapshots", {})
        drain()
        did = call("POST", f"{base}/datasets", {"name": "human-review"})["id"]
        rows = [
            {"external_id": q["id"], **{k: q[k] for k in ("question", "answerable", "type", "gold_quotes")}}
            for q in questions
        ]
        call("POST", f"{base}/datasets/{did}:commit-questions", {"rows": rows, "official_split": "dev"})
        for c in call("GET", f"{base}/datasets/{did}/cases"):
            call("PATCH", f"{base}/cases/{c['id']}", {"review_status": "reviewed"})
        did = call("POST", f"{base}/datasets/{did}:freeze", {})["frozen"]["id"]
        external = {c["id"]: c["external_id"] for c in call("GET", f"{base}/datasets/{did}/cases")}
        with app.state.db.session() as s:
            snapshot = call("GET", f"{base}/snapshots")[0]["id"]
            spec = learning.recommend(s, pid, snapshot, "unknown")["candidates"][0]["spec"]
        spec = research_plan.attach_answer(spec, {"id": "answer", "type": "answer.extractive", "params": {}})
        answers: dict[str, dict[str, Any]] = {}
        for system, k in SYSTEMS.items():
            next(n for n in spec["nodes"] if n["type"] == "retrieve.bm25")["params"]["k"] = k
            call("PUT", f"{base}/pipelines/default/draft", spec)
            client.post(f"/api/v1{base}/indexes", json={})
            drain()
            version = call("POST", f"{base}/pipelines/default/versions", {})["id"]
            body = {"dataset_id": did, "version_id": version, "split": "dev", "mode": "answer", "k": 5}
            made = call("POST", f"{base}/evaluations", body)
            drain()
            with app.state.db.session() as s:
                found, hidden, _ = crowd_review.answers(s, made["evaluation_id"])
            if hidden:
                raise SystemExit(f"개인정보처럼 보이는 글이 있어 멈췄어요: {hidden}")
            for a in found:
                answers.setdefault(external[a.case_id], {})[system] = {"answer": a.answer, "evidence": a.evidence}
        app.state.db.engine.dispose()
    out = {
        "format": 1,
        "name": "human-review-sample-v1",
        "source": "backend/src/rag_studio/samples (이 저장소에서 지어낸 회사 규정. 실제 회사·사람·자료가 아님)",
        "license": "저장소 LICENSE와 같음",
        "answers_are": "LOCAL: 추출형 답변기로 실제 실행한 결과. 유료·외부 호출 0회",
        "personal_data": "없음(지어낸 글이고, 만들 때 자동 검사도 통과함)",
        "systems": {name: {"retrieve.bm25.k": k, "answer": "answer.extractive"} for name, k in SYSTEMS.items()},
        # null: 그 구성이 답을 보류했다. 사람에게 묻지 않고 분모에서 따로 센다.
        "cases": [
            {
                "case": q["id"],
                "question": q["question"],
                "answers": {name: answers.get(q["id"], {}).get(name) for name in SYSTEMS},
            }
            for q in questions
        ],
    }
    if redact(json.dumps(out, ensure_ascii=False))[1]:
        raise SystemExit("개인정보처럼 보이는 글이 있어 멈췄어요")
    return out


def make_forms(fixture: dict[str, Any], kind: str, raters: int, out: Path) -> dict[str, Any]:
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out}: 비어 있는 폴더를 고르세요. 이미 나눠 준 양식의 열쇠를 덮어쓰지 않아요")
    items, salt = items_of(fixture), secrets.token_hex(32)
    codes = blind_review.rater_codes(kind, raters)
    for code in codes:
        rows = blind_review.tasks(items, salt, code)
        folder = out / "forms" / code
        folder.mkdir(parents=True)
        (folder / f"{code}.tsv").write_text(blind_review.tsv(rows, code), encoding="utf-8-sig", newline="")
        for lang in ("ko", "en"):
            page = blind_review.page(rows, code, kind, lang)
            (folder / f"{code}.{lang}.html").write_text(page, encoding="utf-8", newline="\n")
    key = {
        "kind": kind,
        "do_not_share_with_raters": True,
        "fixture": fixture["name"],
        "raters": codes,
        "key": blind_review.key(items, salt),
    }
    write(out / "key" / "answer-key.json", key)
    return key


def score(key: dict[str, Any] | None, files: list[Path], people: bool) -> dict[str, Any]:
    """실제 참여자와 예행 응답을 늘 따로 낸다."""
    empty = {"key": {}, "raters": [], "responses": {}}
    found = {k: dict(empty) for k in blind_review.PREFIX}
    if key is not None:
        votes: dict[str, dict[str, float]] = {}
        for path in files:
            text = path.read_text(encoding="utf-8-sig")
            _, got = blind_review.read(text, {key["kind"]: key["key"]}, {key["kind"]: key["raters"]})
            if twice := votes.keys() & got.keys():
                raise SystemExit(f"{path}: 같은 평가자의 파일이 두 개예요: {', '.join(sorted(twice))}")
            votes |= got
        if votes and key["kind"] == "study" and not people:
            raise SystemExit("실제 사람이 직접 채운 응답이면 --people을 붙이세요. 지어낸 응답은 예행 양식으로만 받아요")
        found[key["kind"]] = {"key": key["key"], "raters": key["raters"], "responses": votes}
    out = {k: blind_review.score(x["key"], x["responses"], len(x["raters"]), SYSTEMS) for k, x in found.items()}
    return {
        "real_participants": out["study"]["raters"],
        "status": "MEASURED" if out["study"]["raters"] else "NOT_MEASURED",
        "study": out["study"],
        "rehearsal": {"note": "지어낸 응답이나 예행. 실제 참여자가 아님", **out["rehearsal"]},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("fixture")
    p = sub.add_parser("forms")
    p.add_argument("--kind", choices=list(blind_review.PREFIX), required=True)
    p.add_argument("--raters", type=int, default=3, choices=range(1, 21), metavar="1-20")
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("score")
    p.add_argument("--key", type=Path)
    p.add_argument("--people", action="store_true", help="실제 사람이 직접 채운 응답임을 확인")
    p.add_argument("responses", type=Path, nargs="*")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    if args.command == "fixture":
        write(FIXTURE, make_fixture())
        print(FIXTURE)
    elif args.command == "forms":
        key = make_forms(json.loads(FIXTURE.read_text(encoding="utf-8")), args.kind, args.raters, args.out)
        print(f"양식 {len(key['raters'])}명분, 문항 {len(key['key'])}개. 풀이 열쇠: {args.out / 'key'}")
    else:
        if args.responses and args.key is None:
            ap.error("응답을 읽으려면 --key가 필요해요")
        key = json.loads(args.key.read_text(encoding="utf-8")) if args.key else None
        try:
            print(json.dumps(score(key, args.responses, args.people), ensure_ascii=False, indent=2))
        except DomainError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
