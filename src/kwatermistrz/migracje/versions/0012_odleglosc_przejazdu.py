"""S22IT1S0P2-239 odległość trasy w km przy wariancie przejazdu

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-16 22:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("przejazd") as tabela:
        tabela.add_column(sa.Column("odleglosc_km", sa.Integer(), nullable=True))
        tabela.add_column(sa.Column("zrodlo_odleglosci", sa.String(length=120), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("przejazd") as tabela:
        tabela.drop_column("zrodlo_odleglosci")
        tabela.drop_column("odleglosc_km")
