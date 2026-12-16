"""S22IT1S0P2-176 konta logowania użytkowników

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-16 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "konto",
        sa.Column("id_zolnierza", sa.String(length=20), nullable=False),
        sa.Column("login", sa.String(length=50), nullable=False),
        sa.Column("skrot_hasla", sa.String(length=255), nullable=False),
        sa.Column("wymaga_zmiany_hasla", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("aktywne", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("nieudane_proby", sa.Integer(), server_default="0", nullable=False),
        sa.Column("zablokowane_do", sa.DateTime(), nullable=True),
        sa.Column("wersja_sesji", sa.Integer(), server_default="1", nullable=False),
        sa.Column("data_zmiany_hasla", sa.DateTime(), nullable=False),
        sa.Column("ostatnie_logowanie", sa.DateTime(), nullable=True),
        sa.Column("data_utworzenia", sa.DateTime(), nullable=False),
        sa.Column("id_tworzacego", sa.String(length=20), nullable=True),
        sa.ForeignKeyConstraint(["id_zolnierza"], ["zolnierz.id_zolnierza"]),
        sa.PrimaryKeyConstraint("id_zolnierza"),
        sa.UniqueConstraint("login", name="uq_konto_login"),
    )


def downgrade() -> None:
    op.drop_table("konto")
