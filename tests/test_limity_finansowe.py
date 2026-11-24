"""S22IT1S0P2-116: model limitów finansowych jednostki i jego migracja."""

from datetime import date
from decimal import Decimal

from sqlalchemy import inspect

from kwatermistrz.db import engine, sesja
from kwatermistrz.models import LimitFinansowy


def test_limit_finansowy_przechowuje_jednostke_kwote_i_okres():
    with sesja() as s:
        limit = LimitFinansowy(
            id_jednostki="JW-1001",
            kwota=Decimal("125000.50"),
            obowiazuje_od=date(2027, 1, 1),
            obowiazuje_do=date(2027, 3, 31),
        )
        s.add(limit)
        s.flush()
        id_limitu = limit.id_limitu

    with sesja() as s:
        zapisany = s.get(LimitFinansowy, id_limitu)
        assert zapisany is not None
        assert zapisany.id_jednostki == "JW-1001"
        assert zapisany.kwota == Decimal("125000.50")
        assert zapisany.obowiazuje_od == date(2027, 1, 1)
        assert zapisany.obowiazuje_do == date(2027, 3, 31)


def test_limit_finansowy_jest_powiazany_z_jednostka():
    [klucz] = inspect(engine).get_foreign_keys("limit_finansowy")
    assert klucz["constrained_columns"] == ["id_jednostki"]
    assert klucz["referred_table"] == "jednostka"
    assert klucz["referred_columns"] == ["id_jednostki"]
