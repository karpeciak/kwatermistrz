"""S22IT1S0P2-203 – warianty zastępcze zmiany w podróży i pewność wyboru modelu AI."""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"


def upgrade() -> None:
    op.add_column("zmiana_uslugi", sa.Column("warianty_zastepcze", sa.JSON(), nullable=True))
    op.add_column("zmiana_uslugi", sa.Column("pewnosc_ai", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("zmiana_uslugi") as tabela:
        tabela.drop_column("pewnosc_ai")
        tabela.drop_column("warianty_zastepcze")
