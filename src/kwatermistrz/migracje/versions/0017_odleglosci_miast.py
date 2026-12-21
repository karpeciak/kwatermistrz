"""Tabela odległości drogowych między miastami (zestawienie PO) – pierwszeństwo przed szacunkiem z mapy

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-21 12:00:00
"""

import csv
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from unicodedata import normalize

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLIK = Path(__file__).resolve().parents[2] / "dane" / "odleglosci_miast.csv"
ZRODLO = "zestawienie odległości miast (PO, 21.12.2026)"


def _nazwa(wartosc: str) -> str:
    # Kopia reguły z `odleglosci.klucz_pary` – migracja nie zależy od kodu, który może się później zmienić
    return " ".join(normalize("NFC", wartosc).split()).casefold()


def upgrade() -> None:
    tabela = op.create_table(
        "odleglosc_miast",
        sa.Column("klucz", sa.String(length=210), nullable=False),
        sa.Column("skad", sa.String(length=100), nullable=False),
        sa.Column("dokad", sa.String(length=100), nullable=False),
        sa.Column("km", sa.Numeric(precision=7, scale=1), nullable=False),
        sa.Column("zrodlo", sa.String(length=120), nullable=False),
        sa.PrimaryKeyConstraint("klucz"),
    )
    with PLIK.open(encoding="utf-8", newline="") as f:
        wiersze = [
            {
                "klucz": "|".join(sorted((_nazwa(w["skad"]), _nazwa(w["dokad"])))),
                "skad": w["skad"],
                "dokad": w["dokad"],
                "km": Decimal(w["km"]),
                "zrodlo": ZRODLO,
            }
            for w in csv.DictReader(f)
        ]
    op.bulk_insert(tabela, wiersze)


def downgrade() -> None:
    op.drop_table("odleglosc_miast")
