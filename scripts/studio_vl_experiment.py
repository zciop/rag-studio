"""비전 모델 복구 실험 v2의 실행기. 조건 A~E를 같은 문서·문항·채점으로 비교하고, 사람이 필요한 F는 미측정으로 둔다.

- dry-run : 자격증명 없이 보낼 양과 최대 비용, 막는 이유를 보여 준다. 네트워크를 쓰지 않는다
- rehearse: 합성 예행 문서와 MOCK 판독기로 전체 흐름을 돌린다. 실제 모델 성능이 아니다. 네트워크를 쓰지 않는다
- run     : 실제 판독기로 돌린다. ollama는 이 컴퓨터의 모델이고 예행 문서만 읽는다(탐색용).
            nebius는 유료다. 등록된 자료 목록, 이번 실행 승인, 비용 한도, 실행 모드, 키가 모두 있어야 시작한다.
            하나라도 없으면 연결을 하나도 만들지 않고 종료 코드 3으로 끝난다

같은 그림은 한 번만 읽고 조건끼리 나눠 쓴다.
'조건 하나만 돌릴 때의 비용'과 '이번에 실제로 쓴 비용'을 따로 적는다.
채점과 앱 실행은 scripts/studio_recovery_compare.py의 것을 그대로 쓴다.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import socket
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import studio_recovery_compare as compare  # noqa: E402
import studio_vl_manifest as material  # noqa: E402

from rag_studio.adapters import nemotron_vl, page_regions, parsers  # noqa: E402
from rag_studio.adapters.parsers import ParseError  # noqa: E402
from rag_studio.adapters.region_readers import FixtureReader, RegionImage, RegionReply  # noqa: E402
from rag_studio.application import budget, region_recovery, vision_parse  # noqa: E402
from rag_studio.domain import run_mode  # noqa: E402
from rag_studio.domain.providers import NEBIUS_API_KEY_ENV  # noqa: E402
from rag_studio.errors import DomainError  # noqa: E402
from rag_studio.runtime import llm, route  # noqa: E402
from rag_studio.runtime.generate import ANSWER_RULES_VERSION  # noqa: E402

RUN_ARMS = ("A", "B", "C", "D", "E")
RESAMPLES, BOOTSTRAP_SEED = 2000, 7
LOOPBACK = ("127.0.0.1", "::1", "localhost")
EXIT_BLOCKED, EXIT_STOPPED = 3, 4


# ---------------------------------------------------------------- 네트워크 차단


class NetworkBlocked(OSError):
    """예행 중에 이 컴퓨터 밖으로 연결하려 했다."""


@contextmanager
def offline() -> Iterator[list[str]]:
    """이 컴퓨터 밖으로 나가는 연결과 이름 조회를 소켓에서 막는다. 시도한 주소를 돌려준다."""
    tried: list[str] = []
    real = {name: getattr(socket.socket, name) for name in ("connect", "connect_ex", "sendto")}
    lookup = socket.getaddrinfo

    def check(host: Any) -> None:
        name = host.decode() if isinstance(host, bytes) else host
        if name is not None and str(name) not in LOOPBACK:
            tried.append(str(name))
            raise NetworkBlocked(f"예행에서는 밖으로 연결하지 않아요: {name}")

    def guard(name: str) -> Callable[..., Any]:
        def call(self: socket.socket, *args: Any) -> Any:
            if self.family in (socket.AF_INET, socket.AF_INET6):
                check(args[-1][0])
            return real[name](self, *args)

        return call

    def resolve(host: Any, *args: Any, **kw: Any) -> Any:
        check(host)
        return lookup(host, *args, **kw)

    for name in real:
        setattr(socket.socket, name, guard(name))
    socket.getaddrinfo = resolve
    try:
        yield tried
    finally:
        for name, fn in real.items():
            setattr(socket.socket, name, fn)
        socket.getaddrinfo = lookup


# ---------------------------------------------------------------- 읽기: 같은 그림은 한 번만


class BudgetStop(RuntimeError):
    """다음 호출이 승인한 한도를 넘을 수 있어 보내기 전에 멈췄다."""


def usd(tokens_in: int, tokens_out: int) -> float:
    price = compare.PRICE
    return (tokens_in * price["input"] + tokens_out * price["output"]) / 1e6


class Reads:
    """판독기 앞에 두는 장부. 조건이 바뀌어도 같은 그림의 응답을 다시 쓰고, 못 쓴 응답도 호출로 센다."""

    def __init__(self, reader_for: Callable[[dict[str, Any]], Any], cap_usd: float | None = None, saved: Any = None):
        self.reader_for, self.cap, self.saved = reader_for, cap_usd, saved
        self.kept: dict[str, dict[str, Any]] = {}
        if saved and saved.exists():
            self.kept = json.loads(saved.read_text(encoding="utf-8"))
        self.used: dict[str, bool] = {}  # 이번 조건이 쓴 응답 → 새로 읽었는지
        self.spent = sum(r["usd_at_most"] for r in self.kept.values())

    def begin(self) -> None:
        self.used = {}

    def read(self, d: dict[str, Any], region: RegionImage) -> dict[str, Any]:
        reader = self.reader_for(d)
        key = f"{material.sha(d['data'])}/{region.id}/{reader.name}-{reader.config}"
        if key in self.kept:
            self.used.setdefault(key, False)
            return self.kept[key]
        guess = nemotron_vl.estimate_image_tokens(region.png)
        most = usd(guess, nemotron_vl.MAX_TOKENS)
        if self.cap is not None and self.spent + most > self.cap:
            raise BudgetStop(f"{region.id}: 지금까지 ${self.spent:.4f}, 이번 호출 최대 ${most:.4f}, 한도 ${self.cap}")
        started = time.perf_counter()
        reply, error = RegionReply(""), None
        try:
            reply = reader.read(region)
            nemotron_vl.parse_page_output(reply.text, page=region.page)
        except ParseError as exc:  # 잘렸거나 형식이 틀린 응답. 다시 보내지 않고 읽지 못한 것으로 센다
            error = exc.code
        except llm.LLMError as exc:
            if exc.tokens is None:  # 과금 여부나 연결 상태를 모른다. 0점으로 채우지 않고 실행을 멈춘다
                raise
            error, reply = exc.code, RegionReply("", *exc.tokens)
        estimated = reply.tokens_in is None or reply.tokens_out is None
        got = {
            "text": reply.text,
            "error": error,
            "tokens_in": guess if reply.tokens_in is None else reply.tokens_in,
            "tokens_out": len(reply.text) // 3 if reply.tokens_out is None else reply.tokens_out,
            "tokens_estimated": estimated,
            "ms": None if reader.mode == "MOCK" else round((time.perf_counter() - started) * 1000, 1),
        }
        got["usd_at_most"] = most if estimated else usd(got["tokens_in"], got["tokens_out"])
        self.spent += got["usd_at_most"]
        self.kept[key], self.used[key] = got, True
        if reader.mode != "MOCK":  # 유휴 감시가 멈춘 것으로 보지 않게 읽을 때마다 알린다
            print(f"읽음 {len(self.kept)} {d['name']} {region.id} {got['ms']}ms", flush=True)
        if self.saved:
            self.saved.write_text(json.dumps(self.kept, ensure_ascii=False), encoding="utf-8")
        return got

    def bill(self, mode: str) -> dict[str, Any]:
        """이 조건만 돌릴 때의 비용(simulated)과, 앞 조건의 응답을 다시 써서 새로 생긴 몫(fresh)."""
        rows = [(self.kept[k], fresh) for k, fresh in self.used.items()]
        cost = lambda only: round(sum(usd(r["tokens_in"], r["tokens_out"]) for r, f in rows if f or not only), 6)  # noqa: E731
        times = [r["ms"] for r, _ in rows if r["ms"] is not None]
        fresh = sum(f for _, f in rows)
        return {
            "model_calls": len(rows),
            "fresh_calls": fresh,
            "reused_calls": len(rows) - fresh,
            "external_calls": fresh if mode == "LIVE" else 0,
            "failed_reads": sum(r["error"] is not None for r, _ in rows),
            "tokens_in": sum(r["tokens_in"] for r, _ in rows),
            "tokens_out": sum(r["tokens_out"] for r, _ in rows),
            "tokens_estimated": any(r["tokens_estimated"] for r, _ in rows),
            "simulated_cost_usd": cost(False),
            "simulated_fresh_cost_usd": cost(True),
            "model_ms": {"p50": compare.quantile(times, 0.5), "p95": compare.quantile(times, 0.95)},
        }


class Unread(Exception):
    def __init__(self, region_id: str) -> None:
        self.region_id = region_id


class Through:
    """복구 코드에 끼우는 판독기. 장부를 거쳐 읽는다."""

    def __init__(self, reads: Reads, d: dict[str, Any]) -> None:
        self.reads, self.d, inner = reads, d, reads.reader_for(d)
        self.name, self.mode, self.config = inner.name, inner.mode, inner.config
        self.model = getattr(inner, "model", None)

    def read(self, region: RegionImage) -> RegionReply:
        got = self.reads.read(self.d, region)
        if got["error"]:
            raise Unread(region.id)
        return RegionReply(got["text"], got["tokens_in"], got["tokens_out"])


def mock_reader(rate: float) -> Callable[[dict[str, Any]], FixtureReader]:
    """그린 값에 정해진 비율의 오류를 섞은 응답. 실제 모델이 아니다."""
    made: dict[str, FixtureReader] = {}

    def reader(d: dict[str, Any]) -> FixtureReader:
        if d["name"] not in made:
            gold = {r["page"]: r["output"] for r in d["regions"]}
            replies = {f"page-{n}": compare.misread(o, d["name"], rate) for n, o in d["pages"].items()}
            for page in page_regions.analyze(d["data"])["pages"]:
                for r in page["regions"]:
                    if r["need"] == "image":
                        replies[r["id"]] = compare.misread(gold[r["page"]], d["name"], rate)
            made[d["name"]] = FixtureReader(replies)
        return made[d["name"]]

    return reader


# ---------------------------------------------------------------- 조건


def read_local(d: dict[str, Any], reads: Reads) -> parsers.ParseResult:
    return region_recovery.restore(d["data"], page_regions.analyze(d["data"]), [], None)[0]


def read_pages(d: dict[str, Any], reads: Reads) -> parsers.ParseResult:
    """쪽 전체를 읽고 앱과 같은 방법으로 글자층에 견준다. 읽지 못한 쪽은 로컬 결과를 남긴다."""
    original = parsers.parse("pdf", d["data"], {})
    texts = nemotron_vl.page_texts(original)
    blocks = []
    for n, png in nemotron_vl.render_pdf_pages(d["data"], list(range(1, (original.page_count or 0) + 1))):
        got = reads.read(d, RegionImage(f"page-{n}", n, "scan", png))
        if got["error"]:
            blocks += [b for b in original.blocks if b.page == n]
        else:
            blocks += nemotron_vl.parse_page_output(got["text"], page=n, page_text=texts.get(n, ""))
    return parsers.assemble(blocks, "v2.every_page", page_count=original.page_count, needs_ocr_pages=[])


def read_regions(d: dict[str, Any], reads: Reads) -> parsers.ParseResult:
    """로컬에서 고치지 못하는 영역만 읽는다. 정상 문서는 판독기를 부르지 않는다."""
    found = page_regions.analyze(d["data"])
    ids = [r["id"] for p in found["pages"] for r in p["regions"] if r["need"] == "image"]
    while True:
        try:
            return region_recovery.restore(d["data"], found, ids, Through(reads, d) if ids else None)[0]
        except Unread as exc:
            ids.remove(exc.region_id)


READ = {"A": read_local, "B": read_pages, "C": read_regions, "D": read_regions, "E": read_pages}


def identity(book: Sequence[dict[str, Any]]) -> dict[str, str]:
    """무엇을 어떻게 채점했는지의 지문. 하나라도 다르면 두 조건을 견주지 않는다."""
    scoring = "".join(inspect.getsource(f) for f in (compare.judge, compare.ask)) + compare._NUMBER.pattern
    return {
        "documents": material.sha(b"".join(sorted(hashlib.sha256(d["data"]).digest() for d in book))),
        "questions": material.digest_of(sorted((d["name"], d["questions"]) for d in book)),
        "scoring": material.sha(scoring.encode()),
        "pipeline": material.digest_of(compare.SPEC),
        "answer_rules": ANSWER_RULES_VERSION,
    }


def run_arm(arm: str, book: list[dict[str, Any]], reads: Reads, folder: Path, repeat: int) -> dict[str, Any]:
    reads.begin()
    check = material.ARMS[arm]["cell_check"]
    ready = {}
    for d in book:
        result = READ[arm](d, reads)
        # 확인을 끄는 것은 비교에서만 한다. 앱에는 이 스위치가 없다.
        ready[material.sha(d["data"])] = compare.trusted(result) if check is False else result
    rows, times = compare.ask(f"arm {arm}", book, ready, folder, repeat)
    reader = reads.reader_for(book[0]) if material.ARMS[arm]["model"] else None
    mode = reader.mode if reader else "LOCAL"
    bill = reads.bill(mode)
    out = {
        "status": "MEASURED",
        "mode": mode,
        "identity": identity(book),
        "reader": f"{reader.name}:{reader.model}" if reader else None,
        **measures(rows),
        "query_ms": {"p50": compare.quantile(times, 0.5), "p95": compare.quantile(times, 0.95), "samples": len(times)},
        **bill,
    }
    right = out["counts"]["correct"]
    out["simulated_cost_per_correct_usd"] = round(bill["simulated_cost_usd"] / right, 6) if right else None
    # 답 원문은 틀린 것만 남긴다. 실패를 숨기지 않으면서 결과 파일을 작게 둔다.
    out["rows"] = [
        {k: v for k, v in r.items() if k not in ("alone", "found", "said")}
        | ({"said": r["said"].strip()[:300]} if r["state"] in ("wrong", "unsupported") else {})
        for r in rows
    ]
    return out


# ---------------------------------------------------------------- 집계


def rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _interval(num: Sequence[float], den: Sequence[float]) -> list[float] | None:
    """문서를 통째로 다시 뽑은 95% 구간. 문서가 둘보다 적거나 분모가 0이 되면 알 수 없다."""
    n, d = np.asarray(num, dtype=float), np.asarray(den, dtype=float)
    if len(n) < 2 or not d.sum():
        return None
    pick = np.random.default_rng(BOOTSTRAP_SEED).integers(0, len(n), size=(RESAMPLES, len(n)))
    top, bottom = n[pick].sum(axis=1), d[pick].sum(axis=1)
    kept = bottom > 0
    low, high = np.quantile(top[kept] / bottom[kept], [0.025, 0.975])
    return [round(float(low), 4), round(float(high), 4)]


def _by_document(rows: Sequence[Mapping[str, Any]], value: Callable[[Mapping[str, Any]], float]) -> list[float]:
    total: dict[str, float] = {}
    for r in rows:
        total[r["doc"]] = total.get(r["doc"], 0.0) + value(r)
    return [total[k] for k in sorted(total)]


def measures(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = Counter(r["state"] for r in rows)
    can = sum(r["answerable"] for r in rows)
    answered = n["correct"] + n["wrong"]
    every, answerable = _by_document(rows, lambda r: 1), _by_document(rows, lambda r: r["answerable"])
    return {
        "counts": {
            "total": len(rows),
            "answerable": can,
            "unanswerable": len(rows) - can,
            **{k: n[k] for k in ("correct", "wrong", "abstained", "unsupported", "right_hold")},
        },
        "documents": len(every),
        "wrong_per_question": rate(n["wrong"], len(rows)),
        "wrong_per_question_ci95": _interval(_by_document(rows, lambda r: r["state"] == "wrong"), every),
        "accuracy": rate(n["correct"], can),
        "accuracy_ci95": _interval(_by_document(rows, lambda r: r["state"] == "correct"), answerable),
        "over_abstention": rate(n["abstained"], can),
        "wrong_among_answered": rate(n["wrong"], answered),
        "unsupported_answers": rate(n["unsupported"], len(rows) - can),
    }


def _key(r: Mapping[str, Any]) -> tuple[str, int]:
    return r["doc"], r["q"]


def contrast(first: Mapping[str, Any], second: Mapping[str, Any]) -> dict[str, Any]:
    """두 조건의 차이(second - first). 조건이 다르면 이유만 돌려주고 우열을 말하지 않는다."""
    missing = [x["status"] for x in (first, second) if x["status"] != "MEASURED"]
    if missing:
        return {"comparable": False, "reasons": missing, "verdict": "NOT_MEASURED"}
    different = [k for k in first["identity"] if first["identity"][k] != second["identity"].get(k)]
    if first["reader"] and second["reader"] and (first["reader"], first["mode"]) != (second["reader"], second["mode"]):
        different.append("reader")
    old, new = ({_key(r): r for r in x["rows"]} for x in (first, second))
    if old.keys() != new.keys() or len(old) != len(first["rows"]) or len(new) != len(second["rows"]):
        different.append("question_set")
    if different:
        return {"comparable": False, "reasons": different, "verdict": "NOT_COMPARABLE"}
    rows = [{**new[k], "before": old[k]["state"]} for k in old]

    def change(state: str) -> list[float]:
        return _by_document(rows, lambda r: (r["state"] == state) - (r["before"] == state))

    every, can = _by_document(rows, lambda r: 1), _by_document(rows, lambda r: r["answerable"])
    wrong = _interval(change("wrong"), every)
    if wrong is None:
        verdict = "UNKNOWN"
    else:
        verdict = "FEWER_WRONG" if wrong[1] < 0 else "MORE_WRONG" if wrong[0] > 0 else "NO_DIFFERENCE_SHOWN"
    a, b = first["counts"], second["counts"]
    return {
        "comparable": True,
        "verdict": verdict,
        "wrong_per_question": {"change": rate(b["wrong"] - a["wrong"], a["total"]), "ci95": wrong},
        "accuracy": {
            "change": rate(b["correct"] - a["correct"], a["answerable"]),
            "ci95": _interval(change("correct"), can),
        },
        "over_abstention": {
            "change": rate(b["abstained"] - a["abstained"], a["answerable"]),
            "ci95": _interval(change("abstained"), can),
        },
        "new_wrong": sum(r["state"] == "wrong" != r["before"] for r in rows),
        "wrong_removed": sum(r["before"] == "wrong" != r["state"] for r in rows),
        "lost_correct": sum(r["before"] == "correct" != r["state"] for r in rows),
        "new_unsupported": sum(r["state"] == "unsupported" != r["before"] for r in rows),
        "simulated_cost_change_usd": round(second["simulated_cost_usd"] - first["simulated_cost_usd"], 6),
        # 정확도가 떨어지거나 보류·근거 없는 답이 늘면 오답이 줄어도 자동으로 채택하지 않는다.
        "adoptable": route.adoptable(a, b),
    }


def judge_targets(arms: Mapping[str, Mapping[str, Any]], judged: bool) -> list[dict[str, Any]]:
    """등록된 유료 실측일 때만 통과·미달을 적는다. 예행 결과로는 판정하지 않는다."""
    if not judged:
        return [{**t, "verdict": "NOT_JUDGED"} for t in material.TARGETS]
    b, d, e = arms["B"], arms["D"], arms["E"]
    met = {
        "V1": None if b["wrong_per_question"] is None else e["wrong_per_question"] <= b["wrong_per_question"] / 5,
        "V2": None if e["accuracy"] is None else e["accuracy"] >= 0.85,
        "V3": None if e["unsupported_answers"] is None else e["unsupported_answers"] <= 0.02,
        "V4": None if e["accuracy"] is None else e["accuracy"] - d["accuracy"] <= 0.05 + 1e-9,
    }
    words = {None: "N/A", True: "MET", False: "TARGET MISSED"}
    return [{**t, "verdict": words[met[t["id"]]]} for t in material.TARGETS]


def experiment(
    book: list[dict[str, Any]], reads: Reads, manifest: Mapping[str, Any], *, repeat: int = 1, registered: bool = False
) -> dict[str, Any]:
    arms: dict[str, dict[str, Any]] = {}
    for arm in RUN_ARMS:
        print(f"조건 {arm}: 문서 {len(book)}개", flush=True)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            arms[arm] = run_arm(arm, book, reads, Path(tmp), repeat)
    # F는 진짜 사람이 보류된 칸을 하나씩 정해야 잴 수 있다. 정답을 아는 가상의 검토자로 채우지 않는다.
    arms["F"] = {"status": "NOT_MEASURED", "reason": "NO_HUMAN_REVIEW"}
    mode = arms["B"]["mode"]
    parts = [arms[a] for a in RUN_ARMS]
    return {
        "schema_version": 1,
        "manifest": {"id": manifest["id"], "status": manifest["status"], "digest": material.digest(dict(manifest))},
        "mode": mode,
        "registered_result": registered and mode == "LIVE",
        "note": {
            "MOCK": "The reader returned drawn values with injected errors. "
            "This is not model performance. Tokens and costs are estimates.",
            "LOCAL": "A model on this computer read synthetic rehearsal pages. Exploratory, not a registered result.",
            "LIVE": "Read by the paid provider.",
        }[mode],
        "arms": arms,
        "contrasts": [{**c, **contrast(arms[c["from"]], arms[c["to"]])} for c in material.CONTRASTS],
        "against_local": {a: contrast(arms["A"], arms[a]) for a in ("B", "C", "D", "E")},
        "targets": judge_targets(arms, registered and mode == "LIVE"),
        "cost": {
            "external_calls": sum(a["external_calls"] for a in parts),
            "actual_usd": 0.0 if mode != "LIVE" else None,  # LIVE는 앱 원장의 금액을 부르는 쪽이 채운다
            "simulated_usd_each_arm_alone": round(sum(a["simulated_cost_usd"] for a in parts), 6),
            "simulated_usd_with_reuse": round(sum(a["simulated_fresh_cost_usd"] for a in parts), 6),
            "price_usd_per_million_tokens": compare.PRICE,
        },
    }


# ---------------------------------------------------------------- 보내기 전 확인


def workload(book: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """보낼 그림 수와 최대 비용. 출력은 한도까지 나온다고 보고, 재시도는 과금되지 않은 실패에만 있다."""
    calls, tokens_in = Counter(), 0
    for d in book:
        for p in page_regions.analyze(d["data"])["pages"]:
            width, height = p["size"] or (0, 0)
            calls["pages"] += 1
            tokens_in += compare.tokens(width, height)
            for r in p["regions"]:
                if r["need"] == "image":
                    x0, y0, x1, y1 = r["bbox"]
                    calls["regions"] += 1
                    tokens_in += compare.tokens(x1 - x0, y1 - y0)
    count = calls["pages"] + calls["regions"]
    return {
        "documents": len(book),
        "page_reads": calls["pages"],
        "region_reads": calls["regions"],
        "calls_at_most": count,
        "tokens_in_estimate": tokens_in,
        "cost_usd_at_most": round(usd(tokens_in, nemotron_vl.MAX_TOKENS * count), 4),
    }


def main_book(manifest: Mapping[str, Any], folder: Path | None) -> list[dict[str, Any]]:
    """본 결과에 넣기로 확정한 문서. 해시가 다르면 쓰지 않는다."""
    book = []
    for d in manifest["documents"]:
        if not d["counts_in_main_result"]:
            continue
        if folder is None:
            raise ValueError("자료 폴더(--material)가 필요해요")
        data = (folder / f"{d['id']}.pdf").read_bytes()
        questions = json.loads((folder / f"{d['id']}.questions.json").read_text(encoding="utf-8"))
        if material.sha(data) != d["sha256"] or material.digest_of(questions) != d["questions_sha256"]:
            raise ValueError(f"확정한 자료와 해시가 달라요: {d['id']}")
        book.append({"name": f"{d['id']}.pdf", "kind": d["class"], "data": data, "questions": questions})
    return book


def send_blockers(
    manifest: dict[str, Any], *, approved: str, max_usd: float, material_dir: Path | None, env: Mapping[str, str]
) -> list[str]:
    """유료 호출을 막는 이유. 키가 있어도 나머지가 하나라도 빠지면 보내지 않는다. 네트워크를 쓰지 않는다."""
    out = material.registration_blockers(manifest)
    if material.problems(manifest, regenerate=False):
        out.append("MANIFEST_INVALID")
    digest = material.digest(manifest)
    if len(approved) < 12 or not digest.startswith(approved):
        out.append("RUN_NOT_APPROVED")
    funded = 0 < max_usd <= manifest["budget"]["hard_cap_usd"]  # NaN도 여기서 막힌다
    if not funded:
        out.append("BUDGET_NOT_SET")
    try:
        book = main_book(manifest, material_dir)
        if not book:
            out.append("NO_MATERIAL")
        elif funded and workload(book)["cost_usd_at_most"] > max_usd:
            out.append("BUDGET_TOO_SMALL")
    except (OSError, ValueError):
        out.append("MATERIAL_UNREADABLE")
    if env.get(run_mode.ENV, "").strip().upper() != "LIVE":
        out.append("RUN_MODE_NOT_LIVE")
    if not env.get(NEBIUS_API_KEY_ENV):
        out.append("KEY_MISSING")
    return list(dict.fromkeys(out))


def _app_reader(name: str, database: Any, pid: str) -> tuple[Callable[[dict[str, Any]], Any], Any]:
    """앱의 판독기를 그대로 쓴다. 외부 전송 설정, 단가, 앱 한도, 원장은 앱의 관문이 다시 확인한다."""
    session = database._session()
    try:
        reader = region_recovery.reader_of(session, pid, name, "", name == "nebius")
        if name == "nebius":  # 첫 호출까지 가지 않고 앱의 관문을 먼저 확인한다
            page = nemotron_vl.PAGE_PIXEL_BUDGET // 750 + 1
            provider, prompt = vision_parse.direct_provider(session), nemotron_vl.SYSTEM_PROMPT
            budget.gate(
                session,
                pid,
                provider,
                nemotron_vl.MODEL,
                prompt,
                nemotron_vl.MAX_TOKENS,
                True,
                extra_input_tokens=page,
            )
    except Exception:
        session.close()
        raise
    return (lambda _d: reader), session


def execute(a: argparse.Namespace, manifest: dict[str, Any], env: Mapping[str, str]) -> int:
    from rag_studio.storage.db import Database
    from rag_studio.storage.migrate import upgrade

    if a.reader == "nebius":
        why = send_blockers(manifest, approved=a.approve, max_usd=a.max_usd, material_dir=a.material, env=env)
        if a.data is None or not (a.data / "app.db").is_file() or not a.project:
            why.append("APP_PROJECT_MISSING")
        if why:
            print("보내지 않았어요. 막는 이유: " + ", ".join(why))
            return EXIT_BLOCKED
        book, registered = main_book(manifest, a.material), True
    else:
        book, registered = material.rehearsal_book(), False
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = a.data if a.reader == "nebius" else Path(tmp)
        url = f"sqlite:///{(folder / 'app.db').as_posix()}"
        if a.reader != "nebius":
            upgrade(url)
        database = Database(url)
        try:
            try:
                reader_for, session = _app_reader(a.reader, database, a.project or "")
            except DomainError as exc:  # 앱의 외부 전송·한도·단가 확인. 여기까지 네트워크를 쓰지 않는다
                print(f"보내지 않았어요. 막는 이유: {exc.code}")
                return EXIT_BLOCKED
            try:
                before = budget.month_spend(session, a.project) if registered else 0.0
                reads = Reads(reader_for, a.max_usd if registered else None, a.out.with_suffix(".replies.json"))
                out = experiment(book, reads, manifest, repeat=a.repeat, registered=registered)
                if registered:
                    spent = budget.month_spend(session, a.project) - before
                    out["cost"] |= {"actual_krw": round(spent, 2), "actual_basis": "app ledger, settled from usage"}
            finally:
                session.close()
        except (BudgetStop, DomainError, llm.LLMError) as exc:
            print(f"끝까지 재지 못해 결과를 만들지 않았어요. 읽은 응답은 저장했어요. {getattr(exc, 'code', '')} {exc}")
            return EXIT_STOPPED
        finally:
            database.engine.dispose()
    save(a.out, out)
    return 0


def save(path: Path, out: dict[str, Any]) -> None:
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    for name, r in out["arms"].items():
        if r["status"] != "MEASURED":
            print(f"{name} {r['status']} ({r['reason']})")
            continue
        n = r["counts"]
        print(
            f"{name} {r['mode']:5} 맞음 {n['correct']:3} 틀림 {n['wrong']:3} 보류 {n['abstained']:3}"
            f" 근거 없는 답 {n['unsupported']}/{n['unanswerable']}"
            f" 문항당 오답 {r['wrong_per_question']} {r['wrong_per_question_ci95']}"
            f" 호출 {r['model_calls']}(새로 {r['fresh_calls']}) 추정 ${r['simulated_cost_usd']}"
        )
    for c in out["contrasts"]:
        extra = f" {c.get('reasons')}"
        if c["comparable"]:
            extra = f" 새 오답 {c['new_wrong']} 잃은 정답 {c['lost_correct']} 자동 채택 {c['adoptable']['ok']}"
        print(f"{c['from']}→{c['to']} {c['verdict']}{extra}")


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("dry-run", "rehearse", "run"))
    ap.add_argument("--manifest", type=Path, default=material.MANIFEST)
    ap.add_argument("--reader", choices=("ollama", "nebius"), default="ollama", help="run에서 쓸 판독기")
    ap.add_argument("--error-rate", type=float, default=0.1, help="rehearse: MOCK이 값을 틀리게 읽는 비율")
    ap.add_argument("--repeat", type=int, default=1, help="응답 시간을 재는 반복 횟수")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--material", type=Path, help="run nebius: 확정한 PDF와 문항이 든 폴더")
    ap.add_argument("--data", type=Path, help="run nebius: 외부 전송·단가·한도를 설정한 앱 데이터 폴더")
    ap.add_argument("--project", help="run nebius: 비용을 기록할 프로젝트 ID")
    ap.add_argument("--approve", default="", help="run nebius: 이번 실행을 승인하는 자료 목록 지문(앞 12자 이상)")
    ap.add_argument("--max-usd", type=float, default=0.0, help="run nebius: 이번 실행의 비용 한도")
    a = ap.parse_args(argv)
    env = os.environ if env is None else env
    manifest = material.load(a.manifest)
    if a.command == "dry-run":
        with offline() as tried:
            plan = {
                "manifest": {"status": manifest["status"], "digest": material.digest(manifest)},
                "main_result": workload(main_book(manifest, a.material)) if a.material else workload([]),
                "rehearsal_same_size": workload(material.rehearsal_book()),
                "shortfall": manifest["shortfall"],
                "budget": manifest["budget"],
                "key_present": bool(env.get(NEBIUS_API_KEY_ENV)),
                "blockers": send_blockers(
                    manifest, approved=a.approve, max_usd=a.max_usd, material_dir=a.material, env=env
                ),
            }
        plan["network_attempts"] = len(tried)
        text = json.dumps(plan, ensure_ascii=False, indent=1)
        if a.out:
            a.out.write_text(text + "\n", encoding="utf-8", newline="\n")
        print(text)
        return 0
    if a.out is None:
        ap.error("--out이 필요해요")
    if a.command == "rehearse":
        with offline() as tried:
            out = experiment(material.rehearsal_book(), Reads(mock_reader(a.error_rate)), manifest, repeat=a.repeat)
        out["cost"]["network_attempts"] = len(tried)
        out["reader_error_rate"] = a.error_rate
        save(a.out, out)
        return 0
    return execute(a, manifest, env)


if __name__ == "__main__":
    raise SystemExit(main())
