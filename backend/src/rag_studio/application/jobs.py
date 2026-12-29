"""Job 러너(ADR 0003). 인터페이스 하나, 백엔드는 로컬 worker(이 모듈) / Vercel Queues(STEP 14).

- 상태: queued · running · succeeded · partial · failed · cancelled · interrupted
- 작업은 항목(문서·문항 등) 단위로 처리하고, 항목마다 진행률·heartbeat, N개마다 체크포인트를 남긴다.
- 취소는 플래그 → 다음 항목 경계에서 멈춘다(처리된 결과는 보존).
- 앱이 강제 종료되면 다음 시작 때 running 작업을 interrupted로 표시한다.
- 재시도는 항상 새 Job(새 ID, retry_of로 연결).
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..errors import DomainError, NotFoundError
from ..storage.db import Database
from ..storage.files import FileStore
from ..storage.models_data import EvaluationRow, ExperimentCandidateRow, Job, JobCheckpointRow, JobEvent
from . import final_test

log = logging.getLogger("rag_studio.jobs")
TERMINAL = {"succeeded", "partial", "failed", "cancelled", "interrupted"}
CHECKPOINT_EVERY = 5


def new_id(prefix: str) -> str:
    return f"{prefix}_" + secrets.token_hex(6)


def now() -> datetime:
    return datetime.now(UTC)


class Cancelled(Exception):
    pass


class PolicyStopped(Exception):
    """정책 한도로 중단: 완료한 결과가 있으면 partial, 없으면 failed."""

    def __init__(self, error: DomainError, *, completed: bool) -> None:
        super().__init__(error.message)
        self.error = error
        self.completed = completed


@dataclass
class JobContext:
    db: Database
    files: FileStore | None
    job_id: str
    project_id: str
    params: dict[str, Any]

    def event(self, type_: str, message: str, data: dict[str, Any] | None = None) -> None:
        with self.db.session() as s:
            s.add(JobEvent(job_id=self.job_id, project_id=self.project_id, type=type_, message=message, data=data))

    def items(self, keys: Iterable[str]) -> Iterator[str]:
        """항목 순회: 취소 확인 → 처리(yield) → 진행률·heartbeat·체크포인트."""
        keys = list(keys)
        with self.db.session() as s:
            s.execute(update(Job).where(Job.id == self.job_id).values(progress_total=len(keys)))
        done: list[str] = []
        for i, key in enumerate(keys, start=1):
            with self.db.session() as s:
                cancel = s.scalar(select(Job.cancel_requested).where(Job.id == self.job_id))
            if cancel:
                raise Cancelled()
            yield key
            done.append(key)
            with self.db.session() as s:
                s.execute(update(Job).where(Job.id == self.job_id).values(progress_done=i, heartbeat_at=now()))
                if i % CHECKPOINT_EVERY == 0 or i == len(keys):
                    s.add(
                        JobCheckpointRow(
                            job_id=self.job_id,
                            seq=i,
                            project_id=self.project_id,
                            cursor=keys[i] if i < len(keys) else None,
                            done_keys=list(done),
                        )
                    )
            self.event("progress", f"{i} / {len(keys)}", {"done": i, "total": len(keys)})

    def item_failed(self) -> None:
        with self.db.session() as s:
            s.execute(update(Job).where(Job.id == self.job_id).values(failed_items=Job.failed_items + 1))


Handler = Callable[[JobContext], None]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


# ---------------------------------------------------------------- 제출·조회·취소·재시도


def submit(s: Session, project_id: str, kind: str, params: dict[str, Any], retry_of: str | None = None) -> Job:
    if s.info.get("remote") and kind != "evaluation.run":
        raise DomainError(
            "REMOTE_LOCAL_REQUIRED",
            "이 작업은 현재 로컬에서 실행한 뒤 .rsproj로 가져오세요",
            status_code=409,
        )
    if kind not in HANDLERS:
        raise DomainError("JOB_KIND_UNKNOWN", f"알 수 없는 작업 종류: {kind}", status_code=422)
    job = Job(
        id=new_id("job"),
        project_id=project_id,
        kind=kind,
        status="queued",
        params=params,
        retry_of=retry_of,
        progress_done=0,
        progress_total=0,
        failed_items=0,
        cancel_requested=False,
    )
    s.add(job)
    s.flush()
    s.add(JobEvent(job_id=job.id, project_id=project_id, type="status", message="queued"))
    return job


def get_job(s: Session, job_id: str, project_id: str | None = None) -> Job:
    j = s.get(Job, job_id)
    if j is None or (project_id is not None and j.project_id != project_id):
        raise NotFoundError("작업")
    return j


def cancel(s: Session, job_id: str) -> Job:
    if s.info.get("remote"):
        j = s.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if j is None:
            raise NotFoundError("작업")
    else:
        j = get_job(s, job_id)
    if j.status == "queued":
        j.status, j.ended_at = "cancelled", now()
        s.add(JobEvent(job_id=j.id, project_id=j.project_id, type="status", message="cancelled"))
    elif j.status == "running":
        j.cancel_requested = True
        s.add(
            JobEvent(job_id=j.id, project_id=j.project_id, type="log", message="취소 요청 — 다음 항목 경계에서 멈춰요")
        )
    else:
        raise DomainError("JOB_NOT_RUNNING", "이미 끝난 작업이라 취소할 수 없어요", status_code=409)
    return j


def retry(s: Session, job_id: str, *, final_of_research: bool = False) -> Job:
    """final_of_research: 자동 최적화가 앱 종료로 멈춘 자기 최종 평가를 이어서 할 때만. 끝난 문항은 다시 하지 않는다."""
    # 접수/재시도 동시 요청은 같은 DB 잠금으로 직렬화한다.
    final_test.lock(s)
    old = get_job(s, job_id)
    ev = None
    if old.params.get("imported_history"):
        raise DomainError(
            "JOB_IMPORTED_HISTORY", "가져온 실행 이력은 다시 실행하지 않아요 — 새 작업을 시작하세요", status_code=409
        )
    if old.status not in TERMINAL:
        raise DomainError(
            "JOB_STILL_RUNNING", "아직 끝나지 않은 작업이에요 — 끝나거나 취소한 뒤 다시 실행하세요", status_code=409
        )
    if old.kind in (
        "optimization.run",
        "external.evaluate",
        "questions.batch",
        "questions.semantic_scan",
        "learning.chunk_compare",
        "learning.cycle_step",
        "research.step",
        "feed.sync",
    ):
        raise DomainError("JOB_NOT_RETRYABLE", "새 실행으로 시작하세요 — 기존 결과는 보존돼요", status_code=409)
    if old.kind == "evaluation.run":
        ev = s.get(EvaluationRow, old.params.get("evaluation_id"))
        if ev is None or ev.project_id != old.project_id:
            raise NotFoundError("평가")
        if ev.split == "test" and not (final_of_research and old.status == "interrupted"):
            raise DomainError(
                "FINAL_TEST_USED", "최종 평가는 재시도하지 않아요 — 새 test 세트를 사용하세요", status_code=409
            )
        if ev.job_id != old.id:
            raise DomainError("JOB_RETRY_SUPERSEDED", "이미 새 재시도 작업이 접수됐어요", status_code=409)
    if old.error and not old.error.get("retryable", True):
        raise DomainError(
            "JOB_NOT_RETRYABLE", f"다시 실행해도 같은 이유로 실패해요: {old.error.get('message', '')}", status_code=409
        )
    # v6 C06: 두 창에서 '다시 실행'을 함께 누르면 같은 작업을 이어 가는 작업이 둘 생겼다(평가 밖의 종류).
    # 위 final_test.lock으로 직렬화되므로, 이미 이어 가는 작업이 있으면 두 번째 요청을 거절한다.
    if s.scalar(select(Job.id).where(Job.retry_of == old.id).limit(1)) is not None:
        raise DomainError("JOB_RETRY_SUPERSEDED", "이미 새 재시도 작업이 접수됐어요", status_code=409)
    new = submit(s, old.project_id, old.kind, dict(old.params), retry_of=old.id)
    if ev is not None:
        ev.job_id = new.id
    return new


def mark_interrupted(db: Database) -> int:
    """시작 시 호출: 이전 실행에서 running이던 작업을 interrupted로."""
    with db.session() as s:
        rows = list(s.scalars(select(Job).where(Job.status == "running")))
        for j in rows:
            j.status, j.ended_at = "interrupted", now()
            j.error = {
                "code": "APP_STOPPED",
                "message": f"앱이 종료돼 작업이 중단됐어요 ({j.progress_done}/{j.progress_total})",
                "stage": j.kind,
                "retryable": True,
            }
            s.add(JobEvent(job_id=j.id, project_id=j.project_id, type="status", message="interrupted"))
        return len(rows)


# ---------------------------------------------------------------- 실행


def _claim(db: Database) -> Job | None:
    with db.session() as s:
        # 비교 준비는 색인 작업과 같은 시각에 접수될 수 있어 ID 순서에 의존하지 않는다.
        j = None
        for candidate in s.scalars(select(Job).where(Job.status == "queued").order_by(Job.created_at, Job.id)):
            if candidate.kind in ("learning.compare", "learning.chunk_compare"):
                dependencies = candidate.params.get("index_job_ids", candidate.params.get("snapshot_jobs", []))
                pending = s.scalar(
                    select(Job.id)
                    .where(
                        Job.id.in_(dependencies),
                        Job.project_id == candidate.project_id,
                        Job.status.in_(("queued", "running")),
                    )
                    .limit(1)
                )
                if pending is not None:
                    continue
            waits = candidate.params.get("job_ids") if candidate.kind in ("research.step", "tool.run") else None
            if waits:
                pending = s.scalar(
                    select(Job.id).where(Job.id.in_(waits), Job.status.in_(("queued", "running"))).limit(1)
                )
                if pending is not None:
                    continue
            if (candidate.kind, candidate.params.get("phase")) in (
                ("learning.cycle_step", "select"),
                ("research.step", "measure"),
                ("research.step", "opt_measure"),
            ):
                compare = candidate.params.get("compare_job_id")
                eid = candidate.params.get("experiment_id")
                dependency = s.get(Job, compare) if compare else None
                if dependency is not None and dependency.status in ("queued", "running"):
                    continue
                evaluation_jobs = (
                    select(EvaluationRow.job_id)
                    .join(ExperimentCandidateRow, ExperimentCandidateRow.evaluation_id == EvaluationRow.id)
                    .where(ExperimentCandidateRow.experiment_id == eid)
                )
                pending = s.scalar(
                    select(Job.id).where(Job.id.in_(evaluation_jobs), Job.status.in_(("queued", "running"))).limit(1)
                )
                if pending is not None:
                    continue
            j = candidate
            break
        if j is None:
            return None
        res = s.execute(
            update(Job)
            .where(Job.id == j.id, Job.status == "queued")
            .values(status="running", started_at=now(), heartbeat_at=now())
        )
        if res.rowcount != 1:  # type: ignore[attr-defined]
            return None
        s.add(JobEvent(job_id=j.id, project_id=j.project_id, type="status", message="running"))
        s.expunge(j)
        return j


def run_one(db: Database, files: FileStore | None) -> str | None:
    job = _claim(db)
    if job is None:
        return None
    ctx = JobContext(db=db, files=files, job_id=job.id, project_id=job.project_id, params=dict(job.params))
    status, error = "succeeded", None
    try:
        HANDLERS[job.kind](ctx)
    except Cancelled:
        status = "cancelled"
    except PolicyStopped as stop:
        e = stop.error
        status, error = (
            "partial" if stop.completed else "failed",
            {
                "code": e.code,
                "message": e.message,
                "stage": e.stage or job.kind,
                "retryable": e.retryable,
            },
        )
    except DomainError as e:
        status, error = (
            "failed",
            {"code": e.code, "message": e.message, "stage": e.stage or job.kind, "retryable": e.retryable},
        )
    except Exception as e:  # noqa: BLE001 — 작업 실패는 기록하고 worker는 계속 돈다
        log.exception("job %s failed", job.id)
        status, error = (
            "failed",
            {
                "code": "INTERNAL",
                "message": f"예상하지 못한 오류: {type(e).__name__}",
                "stage": job.kind,
                "retryable": True,
            },
        )
    with db.session() as s:
        j = s.get(Job, job.id)
        assert j is not None
        if status == "succeeded" and j.failed_items:
            status = "failed" if j.failed_items >= max(j.progress_total, 1) else "partial"
            error = {
                "code": "ITEMS_FAILED",
                "message": f"{j.progress_total}개 중 {j.failed_items}개를 처리하지 못했어요",
                "stage": j.kind,
                "retryable": True,
            }
        j.status, j.error, j.ended_at = status, error, now()
        s.add(JobEvent(job_id=j.id, project_id=j.project_id, type="status", message=status, data=error))
    return job.id


def run_pending(db: Database, files: FileStore | None, limit: int = 100) -> list[str]:
    """큐의 작업을 모두 처리(테스트·CLI용 동기 실행)."""
    out = []
    for _ in range(limit):
        jid = run_one(db, files)
        if jid is None:
            break
        out.append(jid)
    return out


class LocalWorker:
    """로컬 모드 worker: 앱 프로세스 안의 스레드 1개가 큐를 처리한다."""

    def __init__(self, db: Database, files: FileStore | None, interval: float = 0.5) -> None:
        self.db, self.files, self.interval = db, files, interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="rag-studio-worker", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if run_one(self.db, self.files) is None:
                    self._stop.wait(self.interval)
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
                self._stop.wait(self.interval)

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
