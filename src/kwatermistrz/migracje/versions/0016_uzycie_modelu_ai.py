"""S22IT1S0P2-213 rejestr użycia modelu AI bez danych osobowych

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-18 17:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "uzycie_modelu_ai",
        sa.Column("id_uzycia", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("dzien", sa.Date(), nullable=False),
        sa.Column("numer_w_dniu", sa.Integer(), nullable=False),
        sa.Column("znacznik_czasu", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("tokeny", sa.Integer(), nullable=True),
        sa.Column("koszt", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("wersja_modelu", sa.String(length=40), nullable=True),
        sa.PrimaryKeyConstraint("id_uzycia"),
        sa.UniqueConstraint("dzien", "numer_w_dniu", name="uq_uzycie_modelu_ai_dzien_numer"),
    )
    op.create_index(op.f("ix_uzycie_modelu_ai_dzien"), "uzycie_modelu_ai", ["dzien"])


def downgrade() -> None:
    op.drop_table("uzycie_modelu_ai")
