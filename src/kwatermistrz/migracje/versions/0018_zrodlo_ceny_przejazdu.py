"""Źródło ceny biletu przejazdu (cena z e-IC albo komunikat o rezerwie stawki za km) – S22IT1S0P2-247

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-21 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("przejazd") as tabela:
        tabela.add_column(sa.Column("zrodlo_ceny", sa.String(length=200), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("przejazd") as tabela:
        tabela.drop_column("zrodlo_ceny")
