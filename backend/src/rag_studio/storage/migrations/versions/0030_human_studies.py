"""v6 사람 참여 평가(인수 측정): 연구 프로토콜과 가명 참여자 응답.

0029 뒤에 잇는다.
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "human_studies",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("kit", sa.String(8), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("protocol", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("real_people", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_human_studies_project_id", "human_studies", ["project_id"])
    op.create_table(
        "human_responses",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("study_id", sa.String(40), sa.ForeignKey("human_studies.id"), nullable=False),
        sa.Column("participant", sa.String(64), nullable=False),
        sa.Column("item_id", sa.String(80), nullable=False),
        sa.Column("rater", sa.String(8), nullable=False),
        sa.Column("answer", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("study_id", "participant", "item_id", "rater", name="uq_human_response"),
    )
    op.create_index("ix_human_responses_project_id", "human_responses", ["project_id"])
    op.create_index("ix_human_responses_study_id", "human_responses", ["study_id"])


def downgrade() -> None:
    op.drop_index("ix_human_responses_study_id", "human_responses")
    op.drop_index("ix_human_responses_project_id", "human_responses")
    op.drop_table("human_responses")
    op.drop_index("ix_human_studies_project_id", "human_studies")
    op.drop_table("human_studies")
