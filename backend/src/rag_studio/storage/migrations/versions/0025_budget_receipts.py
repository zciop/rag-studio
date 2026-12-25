"""유료 호출 예약에 영수증(요청 ID·지연·재시도·지문)을 함께 남긴다."""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("budget_reservations", sa.Column("receipt", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("budget_reservations", "receipt")
