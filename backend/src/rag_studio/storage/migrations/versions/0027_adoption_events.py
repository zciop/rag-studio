"""구성 적용의 감사 기록. 지금 쓰고 있는 버전은 되돌릴 수 있는 버전으로 먼저 적어 둔다."""

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    events = op.create_table(
        "adoption_events",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("version_id", sa.String(40), nullable=True),
        sa.Column("previous_version_id", sa.String(40), nullable=True),
        sa.Column("config_hash", sa.String(64), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_adoption_events_project_id", "adoption_events", ["project_id"])
    bind = op.get_bind()
    current = bind.execute(
        sa.text(
            "SELECT p.project_id, v.id, v.config_hash FROM pipelines p "
            "JOIN pipeline_versions v ON v.id = p.active_version_id"
        )
    ).all()
    rows = [
        {
            "id": f"adp_{uuid.uuid4().hex[:20]}",
            "project_id": pid,
            "action": "baseline",
            "source": "migration",
            "version_id": vid,
            "previous_version_id": None,
            "config_hash": config_hash,
            "detail": {},
            "created_at": datetime.now(UTC),
        }
        for pid, vid, config_hash in current
    ]
    if rows:
        op.bulk_insert(events, rows)


def downgrade() -> None:
    op.drop_table("adoption_events")
