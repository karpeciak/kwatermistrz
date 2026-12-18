"""S22IT1S0P2-234 – dane oferty hotelowej przy delegacji."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"


def upgrade() -> None:
    op.add_column("zakwaterowanie", sa.Column("oferta_liteapi", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("zakwaterowanie", "oferta_liteapi")
