"""S22IT1S0P2-181 zdarzenia bezpieczeństwa

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-16 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "zdarzenie_bezpieczenstwa",
        sa.Column("id_zdarzenia", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("znacznik_czasu", sa.DateTime(), nullable=False),
        sa.Column("rodzaj", sa.String(length=40), nullable=False),
        sa.Column("id_uzytkownika", sa.String(length=50), nullable=True),
        sa.Column("adres_ip", sa.String(length=45), nullable=True),
        sa.Column("szczegoly", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id_zdarzenia"),
    )
    op.create_index(op.f("ix_zdarzenie_bezpieczenstwa_znacznik_czasu"), "zdarzenie_bezpieczenstwa", ["znacznik_czasu"])
    op.create_index(op.f("ix_zdarzenie_bezpieczenstwa_id_uzytkownika"), "zdarzenie_bezpieczenstwa", ["id_uzytkownika"])


def downgrade() -> None:
    op.drop_table("zdarzenie_bezpieczenstwa")
