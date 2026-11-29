"""S22IT1S0P2-120: okresowy limit ogranicza dostępny budżet zatwierdzania."""

from datetime import date
from decimal import Decimal

from kwatermistrz.api.limity import LimitIn, zarejestruj_limit
from kwatermistrz.api.zatwierdzenia import budzet_jednostki
from kwatermistrz.db import sesja
from kwatermistrz.models import Jednostka, Zolnierz


def test_limit_obowiazuje_tylko_w_dniu_wyjazdu_i_nie_zastepuje_budzetu():
    with sesja() as s:
        z = s.get(Zolnierz, "ZOL-001")
        jednostka = s.get(Jednostka, "JW-1001")
        jednostka.budzet_delegacji = Decimal("10000")
        jednostka.budzet_wykorzystany = Decimal("1000")
        zarejestruj_limit(
            s,
            "JW-1001",
            LimitIn(kwota=Decimal("4000"), obowiazuje_od=date(2027, 1, 1), obowiazuje_do=date(2027, 1, 31)),
        )
        assert budzet_jednostki(s, z, data_wyjazdu=date(2027, 1, 1)).pozostaly == Decimal("3000")
        assert budzet_jednostki(s, z, data_wyjazdu=date(2027, 2, 1)).pozostaly == Decimal("9000")
