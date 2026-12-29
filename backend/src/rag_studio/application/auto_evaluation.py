"""자동 평가 설계(P4-03): 자료에 맞는 문항 초안을 만들고, 다른 길로 확인하고, 점수를 확정해도 되는지 알린다.

만든 정답은 초안이다. 사람이 검수한 문항만 split을 받고 독립 평가에 들어간다.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain.schemas import PipelineSpec
from ..errors import DomainError
from ..runtime import document_scope, local_runner, material_profile, question_design
from ..runtime.stats import SMALL_SAMPLE
from ..storage.files import FileStore
from ..storage.models_data import Chunk, Dataset, Document, DocumentRevision, Job, Snapshot
from . import datasets, jobs, pipelines, source_analysis
from .projects import get_project

KIND = "auto.questions"
NAME = "자동 평가 문항"
DEFAULT_COUNT, MAX_COUNT = 40, 100
MIN_GROUPS = 3  # train·dev·test가 서로 다른 문서를 갖는 최소 묶음


def active(s: Session, pid: str, kind: str) -> Job | None:
    return s.scalars(
        select(Job)
        .where(Job.project_id == pid, Job.kind == kind, Job.status.in_(("queued", "running")))
        .order_by(Job.created_at.desc())
    ).first()


def start(s: Session, pid: str, count: int, snapshot_id: str | None) -> Job:
    """이미 만드는 중이면 그 작업을 돌려준다."""
    get_project(s, pid)
    if not 1 <= count <= MAX_COUNT:
        raise DomainError("VALIDATION_ERROR", f"문항 수는 1~{MAX_COUNT}개예요", status_code=422)
    if (running := active(s, pid, KIND)) is not None:
        return running
    if snapshot_id is None:
        snapshot_id = pipelines.latest_snapshot(s, pid).id
    elif (snap := s.get(Snapshot, snapshot_id)) is None or snap.project_id != pid:
        raise DomainError("SNAPSHOT_REQUIRED", "검색할 자료를 먼저 준비하세요", status_code=422)
    return jobs.submit(s, pid, KIND, {"count": count, "snapshot_id": snapshot_id})


def _dataset(s: Session, pid: str) -> Dataset:
    """편집할 수 있는 자동 평가셋. 잠갔으면 그다음 버전을 이어 쓴다."""
    rows = s.scalars(
        select(Dataset)
        .where(Dataset.project_id == pid, Dataset.split_policy == "documents", Dataset.frozen.is_(False))
        .order_by(Dataset.version.desc())
    )
    if (d := rows.first()) is not None:
        return d
    taken = set(s.scalars(select(Dataset.name).where(Dataset.project_id == pid)))
    name = next(x for n in range(1, 1000) if (x := NAME if n == 1 else f"{NAME} {n}") not in taken)
    d = datasets.create_dataset(s, pid, name)
    d.split_policy = "documents"
    return d


def _sources(s: Session, snap: Snapshot) -> tuple[list[question_design.Source], int]:
    """문항을 만들 원문 조각과, 거의 같은 문서가 있어 뺀 문서 수. 묶음마다 문서 하나만 쓴다."""
    revisions = {r.id: r for r in s.scalars(select(DocumentRevision).where(DocumentRevision.id.in_(snap.revision_ids)))}
    group = source_analysis.clusters(list(revisions.values()))
    names = {
        d.id: d.name
        for d in s.scalars(select(Document).where(Document.id.in_({r.document_id for r in revisions.values()})))
    }
    # 묶음 안에서는 가장 나중에 올린 문서를 쓴다.
    pick: dict[str, DocumentRevision] = {}
    for r in sorted(revisions.values(), key=lambda x: (x.created_at, x.id)):
        pick[group[r.document_id]] = r
    chosen = {r.id for r in pick.values()}
    rows = list(
        s.scalars(
            select(Chunk)
            .where(Chunk.revision_id.in_(chosen), Chunk.config_hash == snap.chunk_config_hash)
            .order_by(Chunk.document_id, Chunk.seq)
        )
    )
    first: dict[str, str] = {}
    for c in rows:
        first.setdefault(c.document_id, c.text)
    titles = {d: document_scope.title_of(names.get(d, d), text) for d, text in first.items()}
    again = Counter(titles.values())
    titles = {d: t if again[t] == 1 else names.get(d, d) for d, t in titles.items()}
    out = [
        question_design.Source(
            c.id,
            c.document_id,
            c.revision_id,
            titles[c.document_id],
            c.page,
            c.char_start,
            c.text,
            group[c.document_id],
        )
        for c in rows
    ]
    return out, len({r.document_id for r in revisions.values()}) - len(chosen)


@dataclass
class Material:
    """스냅샷 하나에서 문항을 만들고 확인하는 데 필요한 것."""

    sources: list[question_design.Source]
    corpus: dict[str, Any]
    left_out: int  # 거의 같은 문서가 있어 뺀 문서 수
    other_tables: bool
    texts: dict[str, str]
    conflicted: set[str]

    @classmethod
    def load(cls, s: Session, files: FileStore, snap: Snapshot) -> Material:
        pid = snap.project_id
        sources, left_out = _sources(s, snap)
        revisions = list(s.scalars(select(DocumentRevision).where(DocumentRevision.id.in_(snap.revision_ids))))
        names = {x.id: x.name for x in s.scalars(select(Document).where(Document.project_id == pid))}
        profiles = {
            r.document_id: source_analysis.profile_of(files, pid, r, names.get(r.document_id, ""))
            for r in revisions
            if r.block_count
        }
        found = material_profile.conflicts(profiles, 500)
        return cls(
            sources=sources,
            corpus={c.id: c for c in pipelines.corpus_of(s, snap, files)},
            left_out=left_out,
            other_tables=any(r.kind == "csv" for r in revisions),
            texts={rid: datasets.read_text(files, pid, rid) for rid in {x.revision_id for x in sources}},
            conflicted={e[side]["quote"] for c in found for e in c["examples"] for side in "ab"},
        )

    def check(self, draft: question_design.Draft, answer: Callable[[str], str | None] | None = None) -> list[str]:
        about = next(x.revision_id for x in self.sources if x.group == draft.group)
        return question_design.check(draft, self.texts, about, self.conflicted, answer)


def make(s: Session, files: FileStore, pid: str, snapshot_id: str, count: int) -> dict[str, Any]:
    snap = s.get(Snapshot, snapshot_id)
    if snap is None or snap.project_id != pid:
        raise DomainError("SNAPSHOT_REQUIRED", "검색할 자료를 먼저 준비하세요", status_code=422)
    material = Material.load(s, files, snap)
    d = _dataset(s, pid)
    # 다른 평가셋의 문항과도 겹치지 않게 한다. 이미 쓴 최종 시험 문항이 초안으로 되돌아오면 안 된다.
    known = [
        q
        for x in s.scalars(select(Dataset).where(Dataset.project_id == pid))
        for q in (c.question for c in datasets.cases_of(s, x.id))
    ]
    made = question_design.design(material.sources, material.corpus, count, d.split_seed, known, material.other_tables)
    spec = PipelineSpec.model_validate(local_runner.bm25_spec("multilingual"))
    runner = local_runner.Runner(spec, local_runner.build(spec, list(material.corpus.values())))

    def reference(question: str) -> str | None:
        res = runner.ask(question).result
        return res.answer if res.status == "answered" else None

    flags: dict[str, list[str]] = {}
    difficulty: dict[str, str] = {}
    by_type: Counter[str] = Counter()
    ids = []
    document_of = {x.group: x.document_id for x in material.sources}
    for x in made.drafts:
        data = {
            "question": x.question,
            "qtype": x.kind,
            "answerable": x.answerable,
            "reference_answer": x.answer,
            "group_id": None if x.golds else f"d:{document_of[x.group]}",
            "gold_locators": [
                {
                    "document_id": g.document_id,
                    "revision_id": g.revision_id,
                    "page": g.page,
                    "char_start": g.start,
                    "char_end": g.end,
                }
                for g in x.golds
            ],
        }
        case = datasets.add_case(s, pid, d.id, data, origin="generated")
        ids.append(case.id)
        by_type[x.kind] += 1
        difficulty[case.id] = x.difficulty
        if found := material.check(x, reference):
            flags[case.id] = found
    record = {
        "mode": "generate",
        "status": "succeeded",
        "method": question_design.METHOD,
        "model": question_design.METHOD,
        "sample_ids": sorted({x.chunk_id for x in material.sources}),
        "snapshot_id": snap.id,
        "quota": {},
        "by_type": dict(by_type),
        "case_ids": ids,
        "quality_flags": flags,
        "difficulty": difficulty,
        "design": made.plan,
        "similar_left_out": material.left_out,
        "cost": 0,
        "created_at": jobs.now().isoformat(),
    }
    d.generation_history = [*d.generation_history, record]
    s.flush()
    return {
        "dataset_id": d.id,
        "added": len(ids),
        "requested": count,
        "flagged": len(flags),
        "plan": made.plan,
        "similar_left_out": material.left_out,
        "external_calls": 0,
    }


@jobs.handler(KIND)
def _run(ctx: jobs.JobContext) -> None:
    files = ctx.files
    if files is None:
        raise DomainError("STORAGE_NOT_CONFIGURED", "파일 저장소가 연결되지 않았어요", stage="questions")
    out: dict[str, Any] = {}
    for _ in ctx.items(["questions"]):
        with ctx.db.session() as s:
            out = make(s, files, ctx.project_id, ctx.params["snapshot_id"], int(ctx.params["count"]))
    ctx.event("result", f"문항 초안 {out['added']}개", out)


def readiness(s: Session, pid: str, did: str) -> dict[str, Any]:
    """이 평가셋으로 점수를 확정해도 되는지. 모자라면 무엇이 모자란지 알리고 확정하지 않는다."""
    d = datasets.get_dataset(s, pid, did)
    cases = datasets.cases_of(s, did)
    reviewed = [c for c in cases if c.review_status == "reviewed"]
    drafts = [c for c in cases if c.review_status == "draft"]
    flagged = {
        k: v
        for h in d.generation_history
        for k, v in (h.get("quality_flags") or {}).items()
        if v and any(c.id == k for c in drafts)
    }
    # 잠그기 전에는 지금 잠근다면 나뉠 모습을 보여 준다.
    planned = d.frozen or d.split_policy == "official"
    split = {c.id: c.split or "" for c in reviewed} if planned else datasets.plan_splits(s, d, reviewed)
    count = {x: sum(v == x for v in split.values()) for x in datasets.SPLITS}
    groups = {
        x: len(datasets.document_groups(s, d, [c for c in reviewed if split[c.id] == x])) for x in datasets.SPLITS
    }
    total = len(datasets.document_groups(s, d, reviewed))
    leaks = datasets.leak_report(s, pid, did)["leaks"]
    blockers: list[dict[str, Any]] = []
    if not reviewed:
        blockers.append({"code": "NO_REVIEWED", "count": len(drafts)})
    else:
        if total < MIN_GROUPS:
            blockers.append({"code": "FEW_DOCUMENTS", "count": total, "need": MIN_GROUPS})
        if count["test"] < SMALL_SAMPLE:
            blockers.append({"code": "TEST_SMALL", "count": count["test"], "need": SMALL_SAMPLE})
        test = [c for c in reviewed if split[c.id] == "test"]
        if seen := len(datasets.designed_cases(s, d, test)):
            blockers.append({"code": "SEEN_IN_DESIGN", "count": seen})
        if bulk := len({c.id for c in test} & datasets.bulk_reviewed(d)):
            blockers.append({"code": "BULK_APPROVED", "count": bulk})
    if leaks:
        blockers.append({"code": "LEAK", "count": leaks})
    return {
        "dataset_id": did,
        "can_confirm": not blockers,
        "blockers": blockers,
        "reviewed": len(reviewed),
        "drafts": len(drafts),
        "flagged": len(flagged),
        "flags": dict(Counter(f for v in flagged.values() for f in v).most_common()),
        "splits": count,
        "document_groups": {**groups, "total": total},
        "by_type": dict(Counter(c.qtype or "" for c in cases if c.review_status != "excluded").most_common()),
        "evaluator": "rule_bm25_extractive",
    }
