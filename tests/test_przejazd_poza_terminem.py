"""S22IT1S0P2-249: przejazd poza terminem delegacji – dozwolony (242), ale bez rekomendacji i z oznaczeniem.

DEL-2026-C0B3F4 (20–21.12): rekomendowany był powrót 25.12.2026 dodany z rozkładu PKP PLK.
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from pomoc_brokera import BrokerTestowy
from pomoc_sesji import zaloguj_z_csrf
from test_rozklad_plk import zakoncz

from kwatermistrz.api.main import app, get_broker
from kwatermistrz.api.schemas import WniosekIn
from kwatermistrz.api.wnioski import zarejestruj_wniosek
from kwatermistrz.db import sesja
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import Delegacja, Przejazd
from kwatermistrz.podroze import poza_terminem_delegacji, zestawienie


@pytest.fixture
def klient():
    broker = BrokerTestowy()
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        c.broker = broker
        yield c
    app.dependency_overrides.clear()


def zatwierdzona_delegacja(broker) -> str:
    """Warszawa → Toruń 07–11.12, kolej, bez przedsięwzięcia – każdy przejazd Tam zdąży."""
    with sesja() as s:
        d = zakoncz(
            zarejestruj_wniosek(
                s,
                broker,
                WniosekIn(
                    id_zolnierza="ZOL-003",
                    cel_wyjazdu="Szkolenie z logistyki",
                    miejsce_docelowe="Toruń",
                    data_wyjazdu="2026-12-07",
                    data_powrotu="2026-12-11",
                    srodek_transportu="kolej",
                    podstawa_numer_rozkazu="Rozkaz dzienny nr 1/2026",
                    podstawa_data_rozkazu="2026-11-30",
                    potrzeba_zakwaterowania=False,
                ),
            )
        )
        ident = d.id_delegacji
    zakoncz(
        broker.publikuj(
            Komunikat(
                typ=Typ.DECYZJA_PRZELOZONEGO, id_delegacji=ident, dane={"id_osoby": "ZOL-001", "decyzja": "Zgoda"}
            )
        )
    )
    return ident


def rekomendowany_powrot(ident) -> dict:
    with sesja() as s:
        (w,) = [
            w
            for w in zestawienie(s, s.get(Delegacja, ident))["warianty"]
            if w["rekomendowany"] and w["kierunek"] == "Powrót"
        ]
        return w


def przesun_na_po_terminie(id_przejazdu) -> None:
    with sesja() as s:
        s.get(Przejazd, id_przejazdu).data_przejazdu = date(2026, 12, 15)  # delegacja 07–11.12


def test_powrot_po_terminie_traci_rekomendacje_i_jest_oznaczony():
    ident = zatwierdzona_delegacja(BrokerTestowy())
    poprzedni = rekomendowany_powrot(ident)
    assert not poprzedni["poza_terminem"]
    przesun_na_po_terminie(poprzedni["id_przejazdu"])
    with sesja() as s:
        warianty = {w["id_przejazdu"]: w for w in zestawienie(s, s.get(Delegacja, ident))["warianty"]}
    przesuniety = warianty[poprzedni["id_przejazdu"]]
    assert przesuniety["poza_terminem"] and not przesuniety["rekomendowany"]
    nowy = rekomendowany_powrot(ident)
    assert nowy["id_przejazdu"] != poprzedni["id_przejazdu"] and not nowy["poza_terminem"]


def test_przejazdy_w_terminie_rekomendacja_bez_zmian():
    ident = zatwierdzona_delegacja(BrokerTestowy())
    with sesja() as s:
        warianty = zestawienie(s, s.get(Delegacja, ident))["warianty"]
    assert not any(w["poza_terminem"] for w in warianty)
    assert {w["kierunek"] for w in warianty if w["rekomendowany"]} == {"Tam", "Powrót"}


def test_poza_terminem_delegacji_granice_i_brak_dat():
    d = Delegacja(data_wyjazdu=date(2026, 12, 20), data_powrotu=date(2026, 12, 21))
    assert not poza_terminem_delegacji(d, date(2026, 12, 20))
    assert not poza_terminem_delegacji(d, date(2026, 12, 21))
    assert poza_terminem_delegacji(d, date(2026, 12, 25))
    assert poza_terminem_delegacji(d, date(2026, 12, 19))
    assert not poza_terminem_delegacji(Delegacja(), date(2026, 12, 25))


def test_ekrany_wyboru_oznaczaja_przejazd_poza_terminem(klient):
    ident = zatwierdzona_delegacja(klient.broker)
    przesun_na_po_terminie(rekomendowany_powrot(ident)["id_przejazdu"])
    zaloguj_z_csrf(klient, "ZOL-003")
    for adres in (f"/app/wnioski/{ident}/podroz", f"/app/wnioski/{ident}/przejazd"):
        strona = klient.get(adres)
        assert strona.status_code == 200
        assert "Poza terminem delegacji (07.12–11.12)" in strona.text, adres
