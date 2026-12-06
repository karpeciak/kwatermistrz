"""Klucze unikalności niezależne od wielkości liter Unicode.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-07
"""

from collections import defaultdict
from collections.abc import Hashable, Iterable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

jednostka = sa.table(
    "jednostka",
    sa.column("id_jednostki", sa.String),
    sa.column("nazwa", sa.String),
    sa.column("miejscowosc", sa.String),
    sa.column("klucz_id", sa.String),
    sa.column("klucz_nazwy", sa.String),
)
zolnierz = sa.table(
    "zolnierz",
    sa.column("id_zolnierza", sa.String),
    sa.column("klucz_id", sa.String),
)
przedsiewziecie = sa.table(
    "przedsiewziecie",
    sa.column("id_przedsiewziecia", sa.String),
    sa.column("nazwa", sa.String),
    sa.column("miejscowosc", sa.String),
    sa.column("data_rozpoczecia", sa.Date),
    sa.column("klucz_nazwy", sa.String),
)


def _klucz_tekstu(wartosc: str) -> str:
    return wartosc.strip().casefold()


def _klucz_zlozony(*wartosci: str) -> str:
    znormalizowane = [_klucz_tekstu(wartosc) for wartosc in wartosci]
    return "|".join(f"{len(wartosc)}:{wartosc}" for wartosc in znormalizowane)


def _znajdz_kolizje(pary: Iterable[tuple[Hashable, str]]) -> dict[Hashable, list[str]]:
    rekordy_wedlug_klucza: dict[Hashable, list[str]] = defaultdict(list)
    for klucz, identyfikator in pary:
        rekordy_wedlug_klucza[klucz].append(identyfikator)
    return {klucz: ids for klucz, ids in rekordy_wedlug_klucza.items() if len(ids) > 1}


def _sprawdz_kolizje(polaczenie) -> tuple[list, list, list]:
    jednostki = polaczenie.execute(
        sa.select(jednostka.c.id_jednostki, jednostka.c.nazwa, jednostka.c.miejscowosc)
    ).all()
    zolnierze = polaczenie.execute(sa.select(zolnierz.c.id_zolnierza)).all()
    przedsiewziecia = polaczenie.execute(
        sa.select(
            przedsiewziecie.c.id_przedsiewziecia,
            przedsiewziecie.c.nazwa,
            przedsiewziecie.c.miejscowosc,
            przedsiewziecie.c.data_rozpoczecia,
        )
    ).all()

    grupy = {
        "identyfikatorów jednostek": _znajdz_kolizje(
            (_klucz_tekstu(wiersz.id_jednostki), wiersz.id_jednostki) for wiersz in jednostki
        ),
        "nazw i miejscowości jednostek": _znajdz_kolizje(
            (_klucz_zlozony(wiersz.nazwa, wiersz.miejscowosc), wiersz.id_jednostki) for wiersz in jednostki
        ),
        "identyfikatorów żołnierzy": _znajdz_kolizje(
            (_klucz_tekstu(wiersz.id_zolnierza), wiersz.id_zolnierza) for wiersz in zolnierze
        ),
        "przedsięwzięć": _znajdz_kolizje(
            (
                (_klucz_zlozony(wiersz.nazwa, wiersz.miejscowosc), wiersz.data_rozpoczecia),
                wiersz.id_przedsiewziecia,
            )
            for wiersz in przedsiewziecia
        ),
    }
    opisy = []
    for rodzaj, kolizje in grupy.items():
        for ids in kolizje.values():
            opisy.append(f"{rodzaj}: {', '.join(ids)}")
    if opisy:
        raise RuntimeError(
            "Wykryto kolizje kluczy normalizacji; uzgodnij duplikaty przed migracją: " + "; ".join(opisy)
        )
    return jednostki, zolnierze, przedsiewziecia


def upgrade() -> None:
    polaczenie = op.get_bind()
    jednostki, zolnierze, przedsiewziecia = _sprawdz_kolizje(polaczenie)

    op.add_column("jednostka", sa.Column("klucz_id", sa.String(length=60), nullable=True))
    op.add_column("jednostka", sa.Column("klucz_nazwy", sa.String(length=1000), nullable=True))
    op.add_column("zolnierz", sa.Column("klucz_id", sa.String(length=60), nullable=True))
    op.add_column("przedsiewziecie", sa.Column("klucz_nazwy", sa.String(length=1000), nullable=True))

    for wiersz in jednostki:
        polaczenie.execute(
            jednostka.update()
            .where(jednostka.c.id_jednostki == wiersz.id_jednostki)
            .values(
                klucz_id=_klucz_tekstu(wiersz.id_jednostki),
                klucz_nazwy=_klucz_zlozony(wiersz.nazwa, wiersz.miejscowosc),
            )
        )
    for wiersz in zolnierze:
        polaczenie.execute(
            zolnierz.update()
            .where(zolnierz.c.id_zolnierza == wiersz.id_zolnierza)
            .values(klucz_id=_klucz_tekstu(wiersz.id_zolnierza))
        )
    for wiersz in przedsiewziecia:
        polaczenie.execute(
            przedsiewziecie.update()
            .where(przedsiewziecie.c.id_przedsiewziecia == wiersz.id_przedsiewziecia)
            .values(klucz_nazwy=_klucz_zlozony(wiersz.nazwa, wiersz.miejscowosc))
        )

    with op.batch_alter_table("jednostka") as batch_op:
        batch_op.alter_column("klucz_id", existing_type=sa.String(length=60), nullable=False)
        batch_op.alter_column("klucz_nazwy", existing_type=sa.String(length=1000), nullable=False)
    with op.batch_alter_table("zolnierz") as batch_op:
        batch_op.alter_column("klucz_id", existing_type=sa.String(length=60), nullable=False)
    with op.batch_alter_table("przedsiewziecie") as batch_op:
        batch_op.alter_column("klucz_nazwy", existing_type=sa.String(length=1000), nullable=False)

    op.create_index("ux_jednostka_klucz_id", "jednostka", ["klucz_id"], unique=True)
    op.create_index("ux_jednostka_klucz_nazwy", "jednostka", ["klucz_nazwy"], unique=True)
    op.create_index("ux_zolnierz_klucz_id", "zolnierz", ["klucz_id"], unique=True)
    op.create_index(
        "ux_przedsiewziecie_klucz_nazwy_data",
        "przedsiewziecie",
        ["klucz_nazwy", "data_rozpoczecia"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ux_przedsiewziecie_klucz_nazwy_data", table_name="przedsiewziecie")
    op.drop_index("ux_zolnierz_klucz_id", table_name="zolnierz")
    op.drop_index("ux_jednostka_klucz_nazwy", table_name="jednostka")
    op.drop_index("ux_jednostka_klucz_id", table_name="jednostka")
    with op.batch_alter_table("przedsiewziecie") as batch_op:
        batch_op.drop_column("klucz_nazwy")
    with op.batch_alter_table("zolnierz") as batch_op:
        batch_op.drop_column("klucz_id")
    with op.batch_alter_table("jednostka") as batch_op:
        batch_op.drop_column("klucz_nazwy")
        batch_op.drop_column("klucz_id")
