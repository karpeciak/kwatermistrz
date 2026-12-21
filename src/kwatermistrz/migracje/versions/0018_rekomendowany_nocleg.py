"""S22IT1S0P2-208 – obiekt zakwaterowania rekomendowany przez reguły (z uzasadnieniem dla delegowanego)."""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"


def upgrade() -> None:
    op.add_column(
        "zakwaterowanie",
        sa.Column("rekomendowany", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("zakwaterowanie", "rekomendowany")
