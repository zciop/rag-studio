"""제품 계약(목적·사용자·자료·성공 조건·공식 평가 규격)의 추가 전용 버전 기록."""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "product_contracts",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("project_id", sa.String(40), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "seq", name="uq_product_contract_seq"),
    )
    op.create_index("ix_product_contracts_project_id", "product_contracts", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_product_contracts_project_id", table_name="product_contracts")
    op.drop_table("product_contracts")
