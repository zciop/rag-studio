"""자동 구성(P4-02): 설정을 묻지 않고 자료를 준비하고, 후보를 같은 조건에서 비교해 첫 구성을 만든다.

- 비교는 이 컴퓨터에서만 한다. 외부 호출과 비용은 0이다.
- 이미 만든 구성이 있으면 바꾸지 않는다. 고른 구성은 적용하지 않은 새 버전으로만 남긴다.
- 비교에 쓴 문서는 최종 시험(test)에 넣지 않도록 프로젝트에 적어 둔다(datasets.plan_splits가 읽는다).
"""

from __future__ import annotations

import copy
import hashlib
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.schemas import PipelineSpec
from ..errors import DomainError
from ..runtime import answer_match, local_runner, question_design, route
from ..runtime.chunking import ChunkConfig
from ..storage.files import FileStore
from ..storage.models_data import (
    DocumentRevision,
    IndexRow,
    Job,
    JobEvent,
    Pipeline,
    PipelineVersion,
    Snapshot,
)
from . import auto_evaluation, datasets, final_test, jobs, learning, pipelines, reader_compare, snapshots
from .projects import get_project

KIND = "auto.design"
QUESTIONS = 40
MIN_ANSWERABLE = 8  # 이보다 적으면 후보를 고르지 않고 추천 규칙을 따른다
LARGE_CHUNKS = 5000
DENSE_CHUNKS = 2000
OTHER_CHUNK = ChunkConfig(max_chars=400, overlap_chars=50)
STAGES = ("snapshot", "questions", "candidates", "chunking", "answer", "reading", "apply")


class _Step(jobs.JobContext):
    """다른 작업 처리기를 이 작업 안에서 부른다. 진행률은 이 작업의 단계로만 센다."""

    def halt(self) -> None:
        """취소를 눌렀으면 여기서 멈춘다."""
        with self.db.session() as s:
            if jobs.get_job(s, self.job_id).cancel_requested:
                raise jobs.Cancelled()

    def items(self, keys: Iterable[str]) -> Iterator[str]:
        for key in keys:
            self.halt()
            yield key


def pristine(s: Session, p: Pipeline) -> bool:
    """사람이 손댄 적 없는 구성인지. 초안을 고쳤거나 버전이 하나라도 있으면 아니다."""
    made = s.scalar(select(PipelineVersion.id).where(PipelineVersion.pipeline_id == p.id).limit(1))
    return p.active_version_id is None and p.draft_etag == 1 and made is None


def _revisions(s: Session, pid: str) -> list[DocumentRevision]:
    from ..storage.models_data import Document

    return list(
        s.scalars(
            select(DocumentRevision)
            .join(Document, Document.current_revision_id == DocumentRevision.id)
            .where(Document.project_id == pid, Document.deleted_at.is_(None))
        )
    )


def start(s: Session, pid: str, body: dict[str, Any]) -> Job:
    """이미 하고 있으면 그 작업을 돌려준다. 두 번 눌러도 하나만 만든다."""
    get_project(s, pid)
    final_test.lock(s)
    if (running := auto_evaluation.active(s, pid, KIND)) is not None:
        return running
    found = _revisions(s, pid)
    if any(r.parse_status == "pending" for r in found):
        raise DomainError(
            "SNAPSHOT_NOT_READY", "아직 처리 중인 자료가 있어요 — 처리가 끝난 뒤 만드세요", status_code=409
        )
    if not any(r.block_count and r.parse_status != "error" for r in found):
        raise DomainError(
            "SNAPSHOT_EMPTY", "읽을 수 있는 자료가 없어요 — 자료를 추가하거나 복구하세요", status_code=422
        )
    keep = not pristine(s, pipelines.get_pipeline(s, pid))
    # 기존 구성이 있으면 새 스냅샷을 실험용으로 만들어, 그 구성이 쓰던 '최신 자료'가 바뀌지 않게 한다.
    return jobs.submit(s, pid, KIND, {**body, "experimental": keep})


def view(s: Session, pid: str) -> dict[str, Any] | None:
    """가장 최근 자동 구성의 단계별 결과. 화면을 새로 열어도 같은 작업을 이어 본다."""
    get_project(s, pid)
    job = s.scalars(
        select(Job).where(Job.project_id == pid, Job.kind == KIND).order_by(Job.created_at.desc(), Job.id.desc())
    ).first()
    if job is None:
        return None
    done: dict[str, Any] = {}
    result = None
    for e in s.scalars(select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.id)):
        if e.type == "stage" and e.data:
            done[e.data["stage"]] = e.data
        elif e.type == "result":
            result = e.data
    # 단계가 늘기 전에 끝난 작업에는 새 단계의 기록이 없다. 하다 만 것처럼 보이지 않게 뺀다.
    stages = [x for x in STAGES if x in done or job.status != "succeeded"]
    return {
        "job_id": job.id,
        "status": job.status,
        "cancel_requested": job.cancel_requested,
        "error": job.error,
        "created_at": job.created_at,
        "ended_at": job.ended_at,
        "progress": {"done": job.progress_done, "total": len(stages)},
        "stages": [{"stage": x, "done": x in done, **done.get(x, {})} for x in stages],
        "result": result,
    }


def estimate(s: Session, pid: str) -> dict[str, Any]:
    """실행 전에 보여 줄 조건. 걸리는 시간은 이 프로젝트에서 잰 적이 있을 때만 말한다."""
    get_project(s, pid)
    last = s.scalars(
        select(Job)
        .where(Job.project_id == pid, Job.kind == KIND, Job.status == "succeeded")
        .order_by(Job.created_at.desc())
    ).first()
    seconds = (last.ended_at - last.started_at).total_seconds() if last and last.ended_at and last.started_at else None
    ready = sum(bool(r.block_count) and r.parse_status != "error" for r in _revisions(s, pid))
    return {
        "documents": ready,
        "seconds": round(seconds, 1) if seconds is not None else None,
        "cost": 0,
        "external_calls": 0,
        "keeps_existing": not pristine(s, pipelines.get_pipeline(s, pid)),
        "dense_ready": pipelines.local_embedding_revision() is not None,
    }


# ---------------------------------------------------------------- 단계


def _create(ctx: _Step, revision_ids: list[str], cfg: ChunkConfig) -> str:
    sub = replace(ctx, params={"revision_ids": sorted(revision_ids), "chunk_config": asdict(cfg)})
    jobs.HANDLERS["snapshot.create"](sub)
    with ctx.db.session() as s:
        snap = s.scalars(
            select(Snapshot)
            .where(Snapshot.job_id == ctx.job_id, Snapshot.chunk_config_hash == cfg.hash())
            .order_by(Snapshot.seq.desc())
        ).first()
        assert snap is not None
        return snap.id


def _snapshot(ctx: _Step, cfg: ChunkConfig) -> tuple[str, bool]:
    """지금 자료를 모두 담은 스냅샷. 있으면 다시 만들지 않는다."""
    with ctx.db.session() as s:
        mine = [r for r in _revisions(s, ctx.project_id) if r.parse_status not in ("pending", "error")]
        wanted = sorted(r.id for r in mine if r.block_count)
        for snap in s.scalars(
            select(Snapshot)
            .where(Snapshot.project_id == ctx.project_id, Snapshot.chunk_config_hash == cfg.hash())
            .order_by(Snapshot.seq.desc())
        ):
            if sorted(snap.revision_ids) == wanted:
                return snap.id, True
    return _create(ctx, wanted, cfg), False


def compare_groups(groups: Sequence[str]) -> set[str]:
    """비교에 쓸 유사 문서 묶음. 묶음이 셋 이상이면 60%만 써서 나머지를 최종 시험 몫으로 남긴다."""
    order = sorted(set(groups), key=lambda g: hashlib.sha256(f"compare:{g}".encode()).hexdigest())
    return set(order if len(order) < 3 else order[: max(1, int(len(order) * 0.6))])


def _questions(ctx: _Step, files: FileStore, snapshot_id: str) -> tuple[list[question_design.Draft], dict[str, Any]]:
    """비교용 문항. 저장하지 않으며, 원문과 어긋난 문항은 쓰지 않는다.

    기준 답변기가 못 푼 문항은 빼지 않는다. 빼면 그 답변기와 비슷한 구성이 유리해진다."""
    with ctx.db.session() as s:
        final_test.lock(s)
        snap = s.get(Snapshot, snapshot_id)
        assert snap is not None
        material = auto_evaluation.Material.load(s, files, snap)
        chosen = compare_groups([x.group for x in material.sources])
        used = datasets.used_test_documents(s, ctx.project_id)
        blocked = {x.group for x in material.sources if x.document_id in used}
        chosen -= blocked  # 이미 최종 시험에 든 문서로는 구성을 고르지 않는다
        sources = [x for x in material.sources if x.group in chosen]
        made = question_design.design(sources, material.corpus, QUESTIONS, 7, (), material.other_tables)
        checked = [d for d in made.drafts if not material.check(d)]
        documents = sorted({x.document_id for x in sources})
        p = get_project(s, ctx.project_id)
        before = set((p.settings or {}).get(datasets.DESIGNED, []))
        p.settings = {**(p.settings or {}), datasets.DESIGNED: sorted(before | set(documents))}
    return checked, {
        "questions": len(checked),
        "answerable": sum(d.answerable for d in checked),
        "unanswerable": sum(not d.answerable for d in checked),
        "dropped": len(made.drafts) - len(checked),
        "documents": len(documents),
        "types": {x["type"]: x["made"] for x in made.plan if x["made"]},
    }


def _spoken(got: local_runner.Outcome) -> local_runner.Outcome:
    """표에서 계산한 답은 결과 값만 채점한다. 뒤에 붙인 계산 과정은 섞인 다른 값이 아니다(평가·실패 분석과 같다)."""
    table = got.result.notes.get("table") or {}
    return replace(got, result=replace(got.result, answer=table["result"])) if table.get("result") else got


def measure(
    runner: local_runner.Runner,
    drafts: Sequence[question_design.Draft],
    spans: dict[str, tuple[str, int, int]],
    stop: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """정답·값 섞임·오답·보류·근거 없는 답·다른 문서 인용을 따로 센다. 합쳐서 한 점수로 만들지 않는다."""
    n = dict.fromkeys(("right", "mixed", "wrong", "held", "unsupported", "refused", "gold_found", "other_document"), 0)
    times = []
    marks = []  # 문항마다 한 글자. 합계가 같아도 맞던 문항을 잃었는지 본다
    if drafts:
        runner.ask(drafts[0].question)  # 형태소 사전을 처음 읽는 시간이 첫 후보의 지연으로 잡히지 않게 한다
    for i, d in enumerate(drafts):
        if i % 10 == 0:
            stop()
        t0 = time.perf_counter()
        got = _spoken(runner.ask(d.question))
        times.append((time.perf_counter() - t0) * 1000)
        answered = got.result.status == "answered"
        if not d.answerable:
            n["unsupported" if answered else "refused"] += 1
            marks.append("u" if answered else "f")
            continue
        seen = [spans[c] for c in got.evidence if c in spans]
        n["gold_found"] += all(
            any(r == g.revision_id and a < g.end and g.start < b for r, a, b in seen) for g in d.golds
        )
        if not answered:
            n["held"] += 1
            marks.append("h")
            continue
        grade = answer_match.grade(got.result.answer, d.answer, d.question) or "wrong"
        n[grade] += 1
        marks.append(grade[0])
        cited = {spans[c][0] for c in got.cited if c in spans}
        n["other_document"] += bool(cited - {g.revision_id for g in d.golds})
    times.sort()

    def at(q: float) -> float | None:
        return round(times[min(len(times) - 1, int(len(times) * q))], 1) if times else None

    return {
        **n,
        "marks": "".join(marks),
        "answerable": sum(d.answerable for d in drafts),
        "unanswerable": sum(not d.answerable for d in drafts),
        "p50_ms": at(0.5),
        "p95_ms": at(0.95),
        "cost": 0,
        "external_calls": 0,
    }


def _judged(m: dict[str, Any]) -> dict[str, Any]:
    """route.adoptable이 견주는 값. 값이 섞인 답은 맞음이 아니라 틀림과 같이 본다."""
    return {
        "correct": m["right"],
        "wrong": m["wrong"] + m["mixed"],
        "abstained": m["held"],
        "unsupported": m["unsupported"],
        "total": m["answerable"] + m["unanswerable"],
    }


def pick(rows: Sequence[dict[str, Any]], recommended: str) -> tuple[str, str]:
    """(고른 후보, 이유). 추천한 후보보다 더 맞히거나, 같게 맞히고 정답 근거를 더 찾으면서
    오답·보류·근거 없는 답이 하나도 늘지 않을 때만 바꾼다."""
    by_id = {r["id"]: r for r in rows if r.get("measured")}
    base = by_id[recommended]
    if base["measured"]["answerable"] < MIN_ANSWERABLE:
        return recommended, "TOO_FEW_QUESTIONS"
    better = [r for r in by_id.values() if _better(base["measured"], r["measured"])]
    if not better:
        keys = ("right", "mixed", "wrong", "held", "unsupported", "gold_found")
        same = len({tuple(r["measured"].get(k) for k in keys) for r in by_id.values()}) == 1
        # 모두 같으면 '추천안이 낫다'는 뜻이 아니다. 이 문항으로는 후보를 가를 수 없었다.
        return recommended, "NOT_SEPARATED" if same and len(by_id) > 1 else "RECOMMENDED_HELD"
    top = max(better, key=lambda r: _gain(r["measured"]))
    return top["id"], "MEASURED_BETTER"


def _gain(m: dict[str, Any]) -> tuple[int, int]:
    return m["right"], m["gold_found"]


def lost_right(base: dict[str, Any], new: dict[str, Any]) -> int:
    """기준은 맞혔는데 후보가 맞히지 못한 문항 수. 예전 기록에는 문항별 표시가 없다."""
    a, b = base.get("marks") or "", new.get("marks") or ""
    return sum(x == "r" != y for x, y in zip(a, b, strict=True)) if len(a) == len(b) else 0


def _better(base: dict[str, Any], new: dict[str, Any]) -> bool:
    return (
        _gain(new) > _gain(base)
        and not lost_right(base, new)
        and route.adoptable(_judged(base), _judged(new))["ok"] is True
    )


def _dense(balanced: dict[str, Any]) -> dict[str, Any]:
    raw = copy.deepcopy(balanced)
    for node in raw["nodes"]:
        if node["type"] == "index.sparse":
            node.update(type="index.dense", params={"embedder": "onnx.e5_small_q8"})
        elif node["type"] == "retrieve.sparse":
            node["type"] = "retrieve.dense"
    return raw


def _run_one(
    ctx: _Step, raw: dict[str, Any], corpus: Sequence[Any], drafts: Sequence[question_design.Draft], spans: Any
) -> dict[str, Any]:
    spec: PipelineSpec = pipelines.parse_spec(raw)
    t0 = time.perf_counter()
    art = local_runner.build(spec, corpus, pipelines.embedder_factory)
    built = time.perf_counter() - t0
    runner = local_runner.Runner(spec, art, pipelines.embedder_factory, pipelines.cross_factory)
    return {
        **measure(runner, drafts, spans, ctx.halt),
        "build_s": round(built, 2),
    }


def _spans(s: Session, snap: Snapshot) -> dict[str, tuple[str, int, int]]:
    from ..storage.models_data import Chunk

    rows = s.execute(
        select(Chunk.id, Chunk.revision_id, Chunk.char_start, Chunk.char_end).where(
            Chunk.revision_id.in_(snap.revision_ids), Chunk.config_hash == snap.chunk_config_hash
        )
    )
    return {cid: (rev, a, b) for cid, rev, a, b in rows}


def _other_chunks(ctx: _Step, files: FileStore, snapshot_id: str) -> tuple[list[Any], dict[str, tuple[str, int, int]]]:
    """크기가 다른 조각. 고르기 전에는 스냅샷으로 남기지 않는다."""
    with ctx.db.session() as s:
        snap = s.get(Snapshot, snapshot_id)
        assert snap is not None
        for rid in snap.revision_ids:
            rev = s.get(DocumentRevision, rid)
            assert rev is not None
            snapshots.ensure_chunks(s, files, rev, OTHER_CHUNK)
        draft = Snapshot(
            project_id=ctx.project_id, revision_ids=list(snap.revision_ids), chunk_config_hash=OTHER_CHUNK.hash()
        )
        return pipelines.corpus_of(s, draft, files), _spans(s, draft)


def _reading(
    ctx: _Step, files: FileStore, snapshot_id: str, cfg: ChunkConfig, raw: dict[str, Any], corpus: Any, spans: Any
) -> dict[str, Any]:
    """PDF 읽기 방법만 바꿔 같은 문항으로 잰다. 제안만 하고 자료를 다시 읽지는 않는다."""
    with ctx.db.session() as s:
        snap = s.get(Snapshot, snapshot_id)
        assert snap is not None
        material = auto_evaluation.Material.load(s, files, snap)
        used = datasets.used_test_documents(s, ctx.project_id)
        blocked = {x.group for x in material.sources if x.document_id in used}
        groups = compare_groups([x.group for x in material.sources]) - blocked
        items, why = reader_compare.targets(s, files, snap, material, groups)
    if not items:
        return {"reason": why}

    def run(chunks: Any, drafts: Any, where: Any) -> dict[str, Any]:
        return _run_one(ctx, raw, chunks, drafts, where)

    got = reader_compare.compare(items, cfg, corpus, spans, run, ctx.halt)
    out = {**got, "documents": len(items), "names": sorted(t.name for t in items)}
    if sum("measured" in r for r in got["rows"]) < 2:
        return {**out, "reason": "READ_FAILED"}
    picked, decision = pick(got["rows"], got["current"])
    if decision == "TOO_FEW_QUESTIONS":
        return {**out, "reason": decision}
    return {**out, "picked": picked, "decision": decision}


def _with_snapshot(raw: dict[str, Any], snapshot_id: str) -> dict[str, Any]:
    out = copy.deepcopy(raw)
    for node in out["nodes"]:
        if node["type"] == "source.snapshot":
            node["params"]["snapshot_id"] = snapshot_id
    return out


def _apply(ctx: _Step, raw: dict[str, Any], snapshot_id: str) -> dict[str, Any]:
    """색인을 만들고 버전으로 남긴다. 손댄 적 없는 프로젝트에서만 바로 쓴다."""
    pipelines.refuse_experimental(None, raw)
    spec = pipelines.parse_spec(raw)
    with ctx.db.session() as s:
        ready = pipelines.find_index(s, ctx.project_id, snapshot_id, spec.config_hash("offline"))
        index_id = ready.id if ready is not None else jobs.new_id("idx")
        if ready is None:
            s.add(
                IndexRow(
                    id=index_id,
                    project_id=ctx.project_id,
                    snapshot_id=snapshot_id,
                    offline_hash=spec.config_hash("offline"),
                    offline_spec=raw,
                    status="building",
                    models=[],
                    chunk_count=0,
                    job_id=ctx.job_id,
                )
            )
    if ready is None:
        jobs.HANDLERS["index.build"](replace(ctx, params={"index_id": index_id}))
    note = "자동 구성 · 초안 문항으로 비교 · 품질 미확정"
    with ctx.db.session() as s:
        final_test.lock(s)
        p = pipelines.get_pipeline(s, ctx.project_id)
        same = s.scalars(
            select(PipelineVersion).where(
                PipelineVersion.pipeline_id == p.id, PipelineVersion.config_hash == spec.config_hash()
            )
        ).first()
        if pristine(s, p):
            pipelines.put_draft(s, ctx.project_id, p.id, raw, p.draft_etag)
            version = pipelines.freeze(s, ctx.project_id, p.id, note)
            pipelines.activate(s, ctx.project_id, p.id, version.id, source="auto_design")
        elif same is not None:
            version = same
        else:
            version = pipelines.add_version(s, p, raw, f"{note} · 적용 안 함")
        return {"version_id": version.id, "index_id": index_id, "active": p.active_version_id == version.id}


@jobs.handler(KIND)
def _run(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if files is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", stage="design")
    step = _Step(ctx.db, ctx.files, ctx.job_id, ctx.project_id, ctx.params)
    base_cfg = ChunkConfig()
    snapshot_id = ""
    drafts: list[question_design.Draft] = []
    corpus: list[Any] = []
    spans: dict[str, tuple[str, int, int]] = {}
    rec: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    dims: list[dict[str, Any]] = []
    chosen: dict[str, Any] = {}
    reason, has_tables, alternative, other = "", False, False, None
    scanned, reading = 0, {}

    def said(stage: str, message: str, **data: Any) -> None:
        ctx.event("stage", message, {"stage": stage, **data})

    for stage in ctx.items(STAGES):
        if stage == "snapshot":
            snapshot_id, reused = _snapshot(step, base_cfg)
            with ctx.db.session() as s:
                snap = s.get(Snapshot, snapshot_id)
                assert snap is not None
                corpus, spans = pipelines.corpus_of(s, snap, files), _spans(s, snap)
                rec = learning.recommend(
                    s,
                    ctx.project_id,
                    snapshot_id,
                    "unknown",
                    ctx.params.get("purpose", ""),
                    ctx.params.get("task", "auto"),
                    ctx.params.get("priority", "balanced"),
                )
                scanned = sum(len((r.parse_error or {}).get("pages") or []) for r in _revisions(s, ctx.project_id))
            has_tables = rec["stats"]["table_signal"]
            said(stage, "자료 준비", documents=rec["stats"]["documents"], chunks=len(corpus), reused=reused)
        elif stage == "questions":
            drafts, info = _questions(step, files, snapshot_id)
            said(stage, "비교용 문항", **info)
        elif stage == "candidates":
            plans = [
                {k: c[k] for k in ("id", "label", "reasons", "tradeoffs")}
                | {"spec": local_runner.with_answer(c["spec"], tables=has_tables)}
                for c in rec["candidates"]
            ]
            types = {n["type"] for c in rec["candidates"] for n in c["spec"]["nodes"]}
            dense = rec["stats"]["dense_ready"]
            if len(corpus) > LARGE_CHUNKS:
                plans = plans[:2]
            elif dense and "index.dense" not in types and len(corpus) <= DENSE_CHUNKS:
                balanced = next(c for c in rec["candidates"] if c["id"] == "balanced")
                plans.append(
                    {
                        "id": "meaning",
                        "label": "의미 검색",
                        "reasons": ["설치된 E5 모델의 의미 검색과 BM25를 함께 사용"],
                        "tradeoffs": ["색인을 만드는 시간이 길어져요"],
                        "spec": local_runner.with_answer(_dense(balanced["spec"]), tables=has_tables),
                    }
                )
            recommended = rec["recommended"] if any(p["id"] == rec["recommended"] for p in plans) else "balanced"
            for plan in plans:
                step.halt()
                rows.append({**plan, "measured": _run_one(step, plan["spec"], corpus, drafts, spans)})
            picked, reason = pick(rows, recommended)
            chosen = next(r for r in rows if r["id"] == picked)
            compared_dense = any(n["type"] == "index.dense" for p in plans for n in p["spec"]["nodes"])
            dims += [
                {"name": "retrieval", "compared": True, "reason": "SAME_QUESTIONS", "count": len(rows)},
                {
                    "name": "embedding",
                    "compared": compared_dense,
                    "reason": "SAME_QUESTIONS"
                    if compared_dense
                    else "LARGE_CORPUS"
                    if dense
                    else "MODEL_NOT_INSTALLED",
                },
                {
                    "name": "rerank",
                    "compared": any(n["type"].startswith("rerank.") for p in plans for n in p["spec"]["nodes"]),
                    "reason": "LARGE_CORPUS" if len(corpus) > LARGE_CHUNKS else "SAME_QUESTIONS",
                },
            ]
            if reason == "TOO_FEW_QUESTIONS":  # 후보를 실행했어도 문항이 모자라 우열을 보지 않았다
                dims = [d | {"compared": False, "reason": reason} if d["compared"] else d for d in dims]
            said(
                stage,
                "후보 비교",
                recommended=recommended,
                picked=picked,
                rows=[{k: r[k] for k in ("id", "label", "measured")} for r in rows],
            )
        elif stage == "chunking":
            if len(corpus) > LARGE_CHUNKS or chosen["measured"]["answerable"] < MIN_ANSWERABLE:
                why = "LARGE_CORPUS" if len(corpus) > LARGE_CHUNKS else "TOO_FEW_QUESTIONS"
                dims.append({"name": "chunking", "compared": False, "reason": why})
                said(stage, "조각 크기 비교 안 함", reason=why)
                continue
            other_corpus, other_spans = _other_chunks(step, files, snapshot_id)
            other = _run_one(step, chosen["spec"], other_corpus, drafts, other_spans)
            alternative = _better(chosen["measured"], other)
            dims.append({"name": "chunking", "compared": True, "reason": "SAME_QUESTIONS", "count": 2})
            said(
                stage,
                "조각 크기 비교",
                rows=[
                    {"id": str(base_cfg.max_chars), "measured": chosen["measured"]},
                    {"id": str(OTHER_CHUNK.max_chars), "measured": other},
                ],
                picked=str((OTHER_CHUNK if alternative else base_cfg).max_chars),
            )
            if alternative and other is not None:
                chosen = {**chosen, "measured": other}
                corpus, spans = other_corpus, other_spans
        elif stage == "answer":
            if not has_tables:
                dims.append({"name": "answer", "compared": False, "reason": "NO_TABLE"})
                said(stage, "답변 방식 비교 안 함", reason="NO_TABLE")
                continue
            plain = copy.deepcopy(chosen["spec"])
            next(n for n in plain["nodes"] if n["type"] == "answer.extractive")["params"]["tables"] = False
            without = _run_one(step, plain, corpus, drafts, spans)
            better = _better(chosen["measured"], without)
            dims.append({"name": "answer", "compared": True, "reason": "SAME_QUESTIONS", "count": 2})
            said(
                stage,
                "답변 방식 비교",
                rows=[{"id": "tables", "measured": chosen["measured"]}, {"id": "sentences", "measured": without}],
                picked="sentences" if better else "tables",
            )
            if better:
                chosen = {**chosen, "spec": plain, "measured": without}
        elif stage == "reading":
            raw = copy.deepcopy(chosen["spec"])
            if not has_tables:  # 지금 읽기가 표를 못 찾았어도, 표를 되살리는 읽기가 그 표로 답할 수 있어야 한다
                next(n for n in raw["nodes"] if n["type"] == "answer.extractive")["params"]["tables"] = True
            if len(corpus) > LARGE_CHUNKS:
                reading = {"reason": "LARGE_CORPUS"}
            else:
                cfg = OTHER_CHUNK if alternative else base_cfg
                reading = _reading(step, files, snapshot_id, cfg, raw, corpus, spans)
            compared = "decision" in reading
            # 글자가 없는 쪽은 여기서 비교한 방법으로 풀리지 않는다. 비교 여부와 따로 알린다.
            why = "SAME_QUESTIONS" if compared else "PAGES_NEED_OCR" if scanned else reading["reason"]
            count = scanned if why == "PAGES_NEED_OCR" else reading.get("documents")
            dims.insert(0, {"name": "parsing", "compared": compared, "reason": why, "count": count, "scanned": scanned})
            said(stage, "읽기 방법 비교", **reading)
        else:
            if alternative:
                snapshot_id, _ = _snapshot(step, OTHER_CHUNK)
            applied = _apply(step, _with_snapshot(chosen["spec"], snapshot_id), snapshot_id)
            said(stage, "구성 저장", **applied)
            ctx.event(
                "result",
                "자동 구성 완료",
                {
                    **applied,
                    "snapshot_id": snapshot_id,
                    "picked": chosen["id"],
                    "label": chosen["label"],
                    "reasons": chosen["reasons"],
                    "tradeoffs": chosen["tradeoffs"],
                    "decision": reason,
                    "chunk_chars": (OTHER_CHUNK if alternative else base_cfg).max_chars,
                    "measured": chosen["measured"],
                    "alternatives": [{k: r[k] for k in ("id", "label", "tradeoffs", "measured")} for r in rows],
                    "dimensions": dims,
                    "reading": reading,
                    "basis": "draft",
                    "cost": 0,
                    "external_calls": 0,
                },
            )
