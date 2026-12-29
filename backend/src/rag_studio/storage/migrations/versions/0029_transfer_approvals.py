"""외부 모델 전송 승인·이력과 프로젝트 완전 삭제 기록.

0027·0028은 P4-04~06이 쓴다. 나중에 합치는 쪽이 down_revision을 먼저 합친 쪽의 마지막 번호로 바꾼다
(rag-v5/plans/P4-08-integration.md 1절).
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "transfer_approvals",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("purpose", sa.String(24), nullable=False),
        sa.Column("provider", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("price", sa.JSON(), nullable=False),
        sa.Column("estimate", sa.Float(), nullable=False),
        sa.Column("budget_cap", sa.Float(), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("sent", sa.Boolean(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("reservation_id", sa.String(40), nullable=True),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column("retry_of", sa.String(40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_transfer_approvals_project_id", "transfer_approvals", ["project_id"])
    op.create_index("ix_transfer_approvals_status", "transfer_approvals", ["status"])
    op.create_table(
        "transfer_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("transfer_id", sa.String(40), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_transfer_events_project_id", "transfer_events", ["project_id"])
    op.create_index("ix_transfer_events_transfer_id", "transfer_events", ["transfer_id"])
    op.create_table(
        "purge_records",
        sa.Column("project_id", sa.String(40), sa.ForeignKey("projects.id"), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("purge_records")
    op.drop_table("transfer_events")
    op.drop_table("transfer_approvals")
