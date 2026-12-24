"""RAG Studio에서 내보낸 패키지를 파이썬 코드와 명령줄에서 쓰는 입구.

파이썬:
    from rag import Rag
    rag = Rag()
    rag.search("연차는 며칠인가요?", top_k=5)["results"]
    rag.answer("연차는 며칠인가요?")["answer"]

명령줄:
    python rag.py search "연차는 며칠인가요?" --top-k 5
    python rag.py answer "연차는 며칠인가요?" --json
    python rag.py info
    python rag.py verify

HTTP 서버(server.py)·MCP 서버(mcp_server.py)와 같은 색인과 같은 코드를 쓴다. 외부로 보내지 않고
유료 모델도 부르지 않는다. E5 같은 모델을 쓰는 구성은 처음 한 번
모델 파일을 공개 저장소에서 내려받는다. verify는 Studio에서 저장한 결과(fixtures/expected.json)와 비교한다.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import mcp_server  # pyright: ignore[reportMissingImports] — 패키지 폴더에서 나란히 있다

CONTRACT = "rag-studio-package/1"
ROOT = Path(__file__).resolve().parent


# 답을 보류한 이유. 이 밖의 코드는 보류가 아니라 실패(빈 질문, 깨진 패키지, 꺼진 모델 등)라 오류로 끝낸다.
DECLINED = {"INSUFFICIENT_EVIDENCE", "NO_GROUNDED_TEXT", "EXTERNAL_LLM_NOT_RUN"}
DECLINED |= {"CITATION_INVALID", "CITATION_MISSING", "CITATION_FORGED"}  # 근거 번호가 없거나 틀려 답을 막은 경우


class RagError(RuntimeError):
    """검색하거나 답하지 못했을 때. code로 원인을 구분한다."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{message} ({code})")
        self.code = code
        self.message = message


class Rag:
    """이 폴더의 색인과 구성으로 검색하고 답한다."""

    def search(self, question: str, top_k: int = 5, history: list[str] | None = None) -> dict[str, Any]:
        """{contract, query, top_k, count, results: [{rank, chunk_id, score, citation, text?}]}"""
        out = mcp_server.search_knowledge(question, top_k, history)
        if "error" in out:
            raise RagError(out["error"]["code"], out["error"]["message"])
        return {"contract": CONTRACT, **out}

    def answer(self, question: str, history: list[str] | None = None) -> dict[str, Any]:
        """{contract, query, answer, citations, abstained, answer_status, abstain_code, reason, ...}

        근거가 부족하면 지어내지 않고 abstained=True, answer=None을 돌려준다.
        질문이 비었거나 패키지·모델을 읽지 못하면 RagError를 낸다.
        """
        out = mcp_server.answer_question(question, history)
        if out["abstain_code"] and out["abstain_code"] not in DECLINED:
            raise RagError(out["abstain_code"], out["reason"])
        return {"contract": CONTRACT, **out}

    def info(self) -> dict[str, Any]:
        """구성 해시, 검색 방식, 문서 수. 비밀값은 없다."""
        return {"contract": CONTRACT, **mcp_server.package_info()}


def _expected() -> list[dict[str, Any]]:
    return json.loads((ROOT / "fixtures" / "expected.json").read_text(encoding="utf-8"))["questions"]


def verify() -> dict[str, Any]:
    """Studio에서 저장한 순위·근거 위치·답변·인용과 이 폴더의 결과를 비교한다."""
    rag = Rag()
    info = rag.info()
    differences: list[dict[str, Any]] = []
    checked = {"ranking": 0, "evidence": 0, "answer": 0, "citation": 0}

    def compare(kind: str, question: str, expected: Any, actual: Any) -> None:
        checked[kind] += 1
        if expected != actual:
            differences.append({"question": question, "kind": kind})

    if "error" in info:
        differences.append({"question": "", "kind": "package", "message": info["error"]["message"]})
        fixtures = []
    else:
        fixtures = _expected()
    for row in fixtures:
        question = row["question"]
        history = row.get("history") or None
        ranking = row["ranking"]
        try:
            found = rag.search(question, top_k=max(1, len(ranking)), history=history)["results"]
        except RagError as exc:
            differences.append({"question": question, "kind": "search", "message": exc.message})
            continue
        compare("ranking", question, ranking[: mcp_server.MAX_TOP_K], [r["chunk_id"] for r in found])
        if "evidence" in row:
            compare("evidence", question, row["evidence"][: mcp_server.MAX_TOP_K], [r["citation"] for r in found])
        if "answer_result" in row:
            try:
                out = rag.answer(question, history=history)
            except RagError as exc:
                differences.append({"question": question, "kind": "answer", "message": exc.message})
                continue
            want = row["answer_result"]
            compare("answer", question, (want["answer"], want["answer_status"]), (out["answer"], out["answer_status"]))
            if "answer_citations" in row:
                compare("citation", question, row["answer_citations"], out["citations"])
    # 이 폴더만으로 돌고 있는지: Studio의 업무 코드나 데이터베이스를 불러올 수 있으면 독립 실행이 아니다.
    studio_free = importlib.util.find_spec("rag_studio.application") is None and not list(ROOT.glob("*.db"))
    if not studio_free:
        differences.append({"question": "", "kind": "studio_code_found"})
    return {
        "contract": CONTRACT,
        "ok": not differences and bool(fixtures),
        "questions": len(fixtures),
        "checked": checked,
        "studio_free": studio_free,
        "config_hash": info.get("config_hash"),
        "differences": differences,
    }


def _place(citation: dict[str, Any]) -> str:
    page = f" {citation['page']}쪽" if citation.get("page") is not None else ""
    span = f" {citation['char_start']}–{citation['char_end']}" if citation.get("char_start") is not None else ""
    return f"{citation.get('document') or citation['chunk_id']}{page}{span}"


def _text(command: str, out: dict[str, Any]) -> str:
    if command == "search":
        lines = []
        for r in out["results"]:
            lines.append(f"{r['rank']}. {_place(r['citation'])}")
            if r.get("text"):
                lines.append("   " + " ".join(r["text"].split())[:200])
        return "\n".join(lines) or "찾은 자료가 없어요."
    if command == "answer":
        if out["abstained"]:
            return f"답하지 않았어요: {out['reason']}"
        return "\n".join([out["answer"], "", *(f"[{c['evidence_no']}] {_place(c)}" for c in out["citations"])])
    if command == "verify":
        c = out["checked"]
        head = "Studio와 같아요" if out["ok"] else "Studio와 다르거나 확인하지 못했어요"
        counts = f"순위 {c['ranking']} · 근거 위치 {c['evidence']} · 답변 {c['answer']} · 인용 {c['citation']}"
        return "\n".join([f"{head} ({counts})", *(f"- {d['kind']}: {d['question']}" for d in out["differences"])])
    return json.dumps(out, ensure_ascii=False, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rag.py", description="내보낸 RAG 패키지로 검색하고 답한다")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("search", "가까운 자료 찾기"), ("answer", "근거로 답하기")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("question")
        sub.add_argument("--history", action="append", default=[], metavar="질문", help="앞선 질문(여러 번 가능)")
        if name == "search":
            sub.add_argument("--top-k", type=int, default=5)
        sub.add_argument("--json", action="store_true")
    for name, text in (("info", "구성과 해시 보기"), ("verify", "Studio 결과와 비교하기")):
        commands.add_parser(name, help=text).add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rag = Rag()
    try:
        if args.command == "search":
            out = rag.search(args.question, args.top_k, args.history or None)
        elif args.command == "answer":
            out = rag.answer(args.question, args.history or None)
        else:
            out = rag.info() if args.command == "info" else verify()
    except RagError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False) if args.json else _text(args.command, out))
    return 1 if out.get("error") or out.get("ok") is False else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):  # Windows 기본 문자표에서도 한글이 깨지지 않게
        getattr(stream, "reconfigure", lambda **_: None)(encoding="utf-8")
    raise SystemExit(main())
