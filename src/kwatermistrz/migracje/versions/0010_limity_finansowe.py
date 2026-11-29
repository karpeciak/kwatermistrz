"""S22IT1S0P2-116 limity finansowe jednostek

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-24 16:45:27.352427
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "limit_finansowy",
        sa.Column("id_limitu", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("id_jednostki", sa.String(length=20), nullable=False),
        sa.Column("kwota", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("obowiazuje_od", sa.Date(), nullable=False),
        sa.Column("obowiazuje_do", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["id_jednostki"], ["jednostka.id_jednostki"]),
        sa.PrimaryKeyConstraint("id_limitu"),
    )
    op.create_index("ix_limit_finansowy_id_jednostki", "limit_finansowy", ["id_jednostki"])


def downgrade() -> None:
    op.drop_index("ix_limit_finansowy_id_jednostki", table_name="limit_finansowy")
    op.drop_table("limit_finansowy")
