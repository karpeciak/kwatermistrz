"""Tabela odległości drogowych między miastami (zestawienie PO, migracja 0017).

Para z tabeli ma pierwszeństwo przed szacunkiem z usługi mapowej i daje tę samą liczbę km dla każdego środka
transportu. Miejscowości spoza tabeli – dalej linia prosta z mapy × współczynnik (S22IT1S0P2-239).
"""

from decimal import Decimal

import pytest
from conftest import WSPOLRZEDNE
from pomoc_brokera import BrokerTestowy
from sqlalchemy import func, select
from test_kilometrowka import ID, delegacja
from test_odleglosci import niedostepna, warianty
from test_rozklad_plk import zatwierdzona_delegacja

from kwatermistrz import odleglosci as o
from kwatermistrz.agents.transport import TYP_ODLEGLOSCI
from kwatermistrz.db import sesja
from kwatermistrz.kilometrowka import propozycja_km
from kwatermistrz.models import Delegacja, LogDecyzji, OdlegloscMiast


def test_migracja_wczytuje_wszystkie_pary_z_zestawienia():
    with sesja() as s:
        assert s.scalar(select(func.count()).select_from(OdlegloscMiast)) == 1225  # 50 miast, każda para raz
        para = s.get(OdlegloscMiast, "kraków|warszawa")
        assert (para.skad, para.dokad, para.km) == ("Warszawa", "Kraków", Decimal("294.9"))
        assert para.zrodlo == "zestawienie odległości miast (PO, 21.12.2026)"


@pytest.mark.parametrize("skad, dokad", [("Warszawa", "Kraków"), ("Kraków", "Warszawa"), ("  KRAKÓW ", "warszawa")])
def test_wyszukanie_w_obie_strony_bez_wzgledu_na_zapis(skad, dokad):
    with sesja() as s:
        assert o.odleglosc_z_tabeli(s, skad, dokad).km == Decimal("294.9")


def test_tabela_ma_pierwszenstwo_i_nie_pyta_uslugi_mapowej(monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    with sesja() as s:
        odleglosc = o.wyznacz_odleglosc(s, "Warszawa", "Toruń")
        assert odleglosc.prosta_km is None
        assert odleglosc.km("kolej") == odleglosc.km("transport wojskowy") == 233  # 233,1 km, ta sama dla kolei
        assert odleglosc.zrodlo("kolej") == "tabela odległości miast: Warszawa – Toruń"


def test_miejscowosc_spoza_tabeli_liczona_z_mapy():
    with sesja() as s:
        odleglosc = o.wyznacz_odleglosc(s, "Warszawa", "Zegrze")
    assert odleglosc.z_tabeli is None
    assert odleglosc.prosta_km == o.odleglosc_prosta_km(WSPOLRZEDNE["warszawa"], WSPOLRZEDNE["zegrze"])
    assert odleglosc.zrodlo("kolej") == "szacunek: linia prosta × 1,25 (trasa kolejowa)"


def test_agent_zapisuje_odleglosc_z_tabeli_przy_kazdym_wariancie(monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)  # tabela wystarcza bez usługi mapowej
    ident = zatwierdzona_delegacja(BrokerTestowy())
    rows = warianty(ident)
    assert rows and all(r.odleglosc_km == 233 for r in rows)
    assert {r.zrodlo_odleglosci for r in rows} == {"tabela odległości miast: Warszawa – Toruń"}
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_ODLEGLOSCI))
        assert decyzja.wybrany_wariant == "233 km z tabeli odległości miast"
        assert "Warszawa – Toruń z tabeli odległości miast" in decyzja.uzasadnienie


def test_kilometrowka_z_tabeli_tam_i_z_powrotem(monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    delegacja(miejsce="Gdańsk")  # brak wariantów z odległością – km z tabeli, nie z mapy
    with sesja() as s:
        assert propozycja_km(s, s.get(Delegacja, ID)) == 676  # 338,4 km → 338 km × 2
