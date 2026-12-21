"""S22IT1S0P2-241 przejechane km pojazdem prywatnym w rozliczeniu

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-17 16:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("rozliczenie") as tabela:
        tabela.add_column(sa.Column("km_pojazdu_prywatnego", sa.Integer(), nullable=True))
        tabela.add_column(sa.Column("zrodlo_km_pojazdu", sa.String(length=120), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("rozliczenie") as tabela:
        tabela.drop_column("zrodlo_km_pojazdu")
        tabela.drop_column("km_pojazdu_prywatnego")
