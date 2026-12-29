"""프로젝트 유스케이스: 생성·조회·수정·보관·복제·휴지통·개요(G01·G02·P01·P20)."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..domain.projects import (
    NameCheck,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    clean_name,
)
from ..errors import DomainError, NotFoundError
from ..storage.db import Project
from ..storage.files import FileStore
from .settings_service import app_budget

TRASH_DAYS = 30
ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"


def new_project_id() -> str:
    return "prj_" + "".join(secrets.choice(ALPHABET) for _ in range(10))


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def to_out(p: Project) -> ProjectOut:
    status: Literal["active", "archived", "deleted"] = (
        "deleted" if p.deleted_at else "archived" if p.archived_at else "active"
    )
    return ProjectOut(
        id=p.id,
        name=p.name,
        modes=list(p.modes or []),
        language=p.language,
        budget_limit=p.budget_limit,
        settings=dict(p.settings or {}),
        is_sample=p.is_sample,
        status=status,
        created_at=_aware(p.created_at),  # type: ignore[arg-type]
        updated_at=_aware(p.updated_at),  # type: ignore[arg-type]
        archived_at=_aware(p.archived_at),
        deleted_at=_aware(p.deleted_at),
    )


def get_project(s: Session, pid: str, *, include_deleted: bool = False) -> Project:
    """pid 존재·삭제 여부 확인. 없거나 휴지통이면 404(존재를 드러내지 않음)."""
    p = s.get(Project, pid)
    if p is None or (p.deleted_at is not None and not include_deleted):
        raise NotFoundError("프로젝트")
    return p


def _check_budget(s: Session, limit: float) -> None:
    app_limit = app_budget(s).app_limit
    if limit > app_limit:
        raise DomainError(
            "BUDGET_EXCEEDS_APP",
            f"프로젝트 한도({limit:,.0f}원)는 앱 한도({app_limit:,.0f}원)보다 클 수 없어요",
            status_code=422,
            details={"app_limit": app_limit},
        )


def check_name(s: Session, name: str, exclude_pid: str | None = None) -> NameCheck:
    try:
        cleaned = clean_name(name)
    except ValueError as e:
        return NameCheck(valid=False, duplicate=False, message=str(e))
    q = select(func.count()).select_from(Project).where(Project.name == cleaned, Project.deleted_at.is_(None))
    if exclude_pid:
        q = q.where(Project.id != exclude_pid)
    dup = (s.scalar(q) or 0) > 0
    msg = "같은 이름이 있어요 — 그래도 만들 수 있지만 내보내기 폴더명에 번호가 붙어요" if dup else None
    return NameCheck(valid=True, duplicate=dup, message=msg)


def create_project(s: Session, files: FileStore | None, data: ProjectCreate, *, is_sample: bool = False) -> Project:
    _check_budget(s, data.budget_limit)
    from . import templates

    template = None if is_sample else templates.get(s, data.template_id or templates.default_id(s))
    p = Project(
        id=new_project_id(),
        name=data.name,
        modes=list(data.modes),
        language=data.language,
        budget_limit=data.budget_limit,
        settings={"template_id": template["id"]} if template else {},
        is_sample=is_sample,
    )
    s.add(p)
    s.flush()
    if template is not None:
        templates.seed_pipeline(s, p.id, template["spec"])
    if files is not None:
        files.put(p.id, "project.json", f'{{"id":"{p.id}","schema_version":1}}'.encode())
    return p


def list_projects(
    s: Session, *, q: str | None = None, sort: str = "updated", include_archived: bool = False
) -> list[Project]:
    stmt = select(Project).where(Project.deleted_at.is_(None))
    if not include_archived:
        stmt = stmt.where(Project.archived_at.is_(None))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(Project.name.ilike(like) | Project.id.ilike(like))
    order = Project.name.asc() if sort == "name" else Project.updated_at.desc()
    return list(s.scalars(stmt.order_by(order, Project.id)))


def update_project(s: Session, pid: str, data: ProjectUpdate) -> Project:
    p = get_project(s, pid)
    patch = data.model_dump(exclude_unset=True)
    if "budget_limit" in patch:
        _check_budget(s, patch["budget_limit"])
    if "settings" in patch:
        patch["settings"] = {**(p.settings or {}), **patch["settings"]}
    for k, v in patch.items():
        setattr(p, k, v)
    p.updated_at = datetime.now(UTC)
    return p


def has_running_jobs(s: Session, pid: str) -> bool:
    from ..storage.models_data import Job

    q = select(func.count()).select_from(Job).where(Job.project_id == pid, Job.status.in_(("queued", "running")))
    return (s.scalar(q) or 0) > 0


def archive_project(s: Session, pid: str) -> Project:
    p = get_project(s, pid)
    if has_running_jobs(s, pid):
        raise DomainError(
            "PROJECT_BUSY", "실행 중인 작업이 있어 보관할 수 없어요 — 작업이 끝난 뒤 다시 시도하세요", status_code=423
        )
    p.archived_at = datetime.now(UTC)
    return p


def unarchive_project(s: Session, pid: str) -> Project:
    p = get_project(s, pid)
    p.archived_at = None
    return p


def delete_project(s: Session, pid: str) -> Project:
    """휴지통으로 이동(soft delete, 30일)."""
    p = get_project(s, pid)
    if has_running_jobs(s, pid):
        raise DomainError("PROJECT_BUSY", "실행 중인 작업이 있어 삭제할 수 없어요", status_code=423)
    p.deleted_at = datetime.now(UTC)
    return p


def restore_project(s: Session, pid: str) -> Project:
    p = get_project(s, pid, include_deleted=True)
    deleted = _aware(p.deleted_at)
    if deleted is None:
        return p
    if datetime.now(UTC) - deleted > timedelta(days=TRASH_DAYS):
        raise DomainError("TRASH_EXPIRED", f"휴지통 보관 기간({TRASH_DAYS}일)이 지나 되돌릴 수 없어요", status_code=410)
    p.deleted_at = None
    return p


def list_trash(s: Session) -> list[Project]:
    return list(
        s.scalars(
            select(Project)
            .where(Project.deleted_at.is_not(None), Project.status != "purged")
            .order_by(Project.deleted_at.desc())
        )
    )


def duplicate_project(s: Session, files: FileStore | None, pid: str) -> Project:
    """설정만 복제. 원문·비밀값·평가 결과는 복사하지 않는다."""
    src = get_project(s, pid)
    from . import pipelines, templates

    clean, _ = templates.portable(pipelines.get_pipeline(s, pid).draft_spec)
    copy = create_project(
        s,
        files,
        ProjectCreate.model_validate(
            {
                "name": f"{src.name} 사본"[:200],
                "modes": list(src.modes or ["build"]),
                "language": src.language,
                "budget_limit": src.budget_limit,
            }
        ),
    )
    copy.settings = {
        k: v
        for k, v in (src.settings or {}).items()
        if not k.endswith("_secret") and k not in ("template_id", "rag_brief", "design_documents")
    }
    p = pipelines.get_pipeline(s, copy.id)
    p.draft_spec = clean
    return copy


SAMPLE_PKG = "rag_studio.samples"


def create_sample(s: Session, files: FileStore | None, lang: str = "ko") -> Project:
    """샘플 프로젝트: 합성 사내 규정 문서 6개 + 평가 질문 20개(앱 번들). 명시적으로 눌렀을 때만 만든다.

    lang="en"이면 원본 6개에 더해 짧은 영문 규정 3개(합성)를 함께 넣는다(해외 심사위원용 기본 샘플).
    기본값 ko의 문서 수·이름은 그대로라 기존 동작과 테스트가 바뀌지 않는다.
    """
    if s.info.get("remote"):
        raise DomainError("REMOTE_LOCAL_REQUIRED", "샘플은 로컬에서 만든 뒤 가져오세요", status_code=409)
    english = lang == "en"
    p = create_project(
        s,
        files,
        ProjectCreate(
            name="Sample · Fictional company policies" if english else "샘플 · 가상 사내 규정",
            modes=["build"],
            language="en" if english else "ko",
        ),
        is_sample=True,
    )
    if files is not None:
        from .sources import upload_many

        root = resources.files(SAMPLE_PKG)
        docs = sorted(root.joinpath("docs").iterdir(), key=lambda x: x.name)
        if english:
            docs = docs + sorted(root.joinpath("docs_en").iterdir(), key=lambda x: x.name)
        upload_many(s, files, p.id, [(d.name, d.read_bytes()) for d in docs])
        files.put(p.id, "datasets/sample_questions.json", root.joinpath("questions.json").read_bytes())
    return p


def source_count(s: Session, pid: str) -> int:
    from .sources import document_count

    return document_count(s, pid)
