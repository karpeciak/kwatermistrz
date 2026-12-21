"""S22IT1S0P2-239: odległość trasy w km na podstawie współrzędnych z usługi mapowej.

Usługa mapowa (Photon) zastąpiona atrapą – w `conftest.py` współrzędne miejscowości z danych przykładowych,
tu dodatkowo atrapa odpowiedzi HTTP Photon dla `wspolrzedne_miejscowosci`.
"""

import json
from io import BytesIO
from urllib.error import URLError

import pytest
from conftest import atrapa_wspolrzednych
from fastapi.testclient import TestClient
from pomoc_brokera import BrokerTestowy
from pomoc_sesji import zaloguj_z_csrf
from pydantic import SecretStr
from sqlalchemy import select
from test_rozklad_plk import AtrapaPlk, przyjmij_polaczenie_kolejowe, wybor, zakoncz, zatwierdzona_delegacja

from kwatermistrz import miejscowosci as m
from kwatermistrz import odleglosci as o
from kwatermistrz import rozklad_plk
from kwatermistrz.agents.transport import TYP_ODLEGLOSCI
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.config import settings
from kwatermistrz.db import sesja
from kwatermistrz.models import LogDecyzji, LogOperacji, Przejazd, Zolnierz

# Szacunek z usługi mapowej – bez tabeli odległości miast (migracja 0017)
pytestmark = pytest.mark.usefixtures("bez_tabeli_odleglosci")

WARSZAWA, TORUN = (52.2297, 21.0122), (53.0138, 18.5984)


# ---------------------------------------------------------------- wyliczenie


def test_odleglosc_w_linii_prostej_i_dlugosc_trasy():
    prosta = o.odleglosc_prosta_km(WARSZAWA, TORUN)
    assert round(prosta) == 185
    assert o.odleglosc_prosta_km(WARSZAWA, WARSZAWA) == 0
    assert o.km_trasy(prosta, "kolej") == 231  # × 1,25
    assert o.km_trasy(prosta, "autobus") == o.km_trasy(prosta, "samochód prywatny") == 240  # × 1,3
    assert o.km_trasy(0.2, "pojazd służbowy") == 1  # co najmniej 1 km
    assert o.opis_szacunku("kolej") == "szacunek: linia prosta × 1,25 (trasa kolejowa)"
    assert o.opis_szacunku("transport wojskowy") == "szacunek: linia prosta × 1,3 (trasa drogowa)"


# ---------------------------------------------------------------- współrzędne z Photon (atrapa HTTP)


def cecha(nazwa, dlugosc, szerokosc, kraj="PL"):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [dlugosc, szerokosc]},
        "properties": {"name": nazwa, "countrycode": kraj, "state": "województwo"},
    }


class AtrapaPhoton:
    def __init__(self, cechy=None, blad=None):
        self.cechy, self.blad, self.zapytania = cechy or [], blad, []

    def __call__(self, request, timeout):
        self.zapytania.append(request.full_url)
        if self.blad:
            raise self.blad
        return BytesIO(json.dumps({"type": "FeatureCollection", "features": self.cechy}).encode())


@pytest.fixture
def czyste_wspolrzedne(monkeypatch):
    m._wspolrzedne.clear()
    monkeypatch.setattr(m, "_ostatnie", float("-inf"))
    pauzy = []
    monkeypatch.setattr(m, "sleep", pauzy.append)
    return pauzy


def test_wspolrzedne_z_photon_dokladna_nazwa_przed_trafnoscia_i_bufor(monkeypatch, czyste_wspolrzedne):
    atrapa = AtrapaPhoton(
        [cecha("Toruńska Wieś", 19.0, 52.0), cecha("Toruń", 18.5984, 53.0138), cecha("Torun", 1.0, 1.0, "DE")]
    )
    monkeypatch.setattr(m, "urlopen", atrapa)
    assert m.wspolrzedne_miejscowosci(" Toruń ") == (53.0138, 18.5984)
    assert m.wspolrzedne_miejscowosci("toruń") == (53.0138, 18.5984)
    assert len(atrapa.zapytania) == 1  # bufor – ta sama miejscowość bez nowego zapytania
    assert "q=Toru%C5%84" in atrapa.zapytania[0] and "countrycode=PL" in atrapa.zapytania[0]
    assert "lang=" not in atrapa.zapytania[0]  # S22IT1S0P2-245: Photon odrzuca lang=pl (HTTP 400)


def test_wspolrzedne_czekaja_na_limit_zamiast_bledu(monkeypatch, czyste_wspolrzedne):
    monkeypatch.setattr(m, "urlopen", AtrapaPhoton([cecha("Warszawa", 21.0122, 52.2297), cecha("Toruń", 18.6, 53.0)]))
    m.wspolrzedne_miejscowosci("Warszawa")
    m.wspolrzedne_miejscowosci("Toruń")
    assert len(czyste_wspolrzedne) == 1 and 0 < czyste_wspolrzedne[0] <= 1


@pytest.mark.parametrize(
    ("atrapa", "blad"),
    [
        (AtrapaPhoton(blad=URLError("timeout")), m.ZrodloNiedostepne),
        (AtrapaPhoton([cecha("Berlin", 13.4, 52.5, "DE")]), m.BladMiejscowosci),
        (AtrapaPhoton([]), m.BladMiejscowosci),
    ],
)
def test_niedostepna_usluga_lub_nieznana_miejscowosc(monkeypatch, czyste_wspolrzedne, atrapa, blad):
    monkeypatch.setattr(m, "urlopen", atrapa)
    with pytest.raises(blad):
        m.wspolrzedne_miejscowosci("Toruń")
    with pytest.raises(o.OdlegloscNiedostepna):
        monkeypatch.setattr(o, "wspolrzedne_miejscowosci", m.wspolrzedne_miejscowosci)
        o.odleglosc_miejscowosci("Warszawa", "Toruń")


# ---------------------------------------------------------------- Agent Transportu


def warianty(ident) -> list[Przejazd]:
    with sesja() as s:
        return list(s.scalars(select(Przejazd).where(Przejazd.id_delegacji == ident)))


def test_agent_zapisuje_odleglosc_przy_kazdym_wariancie():
    ident = zatwierdzona_delegacja(BrokerTestowy())
    rows = warianty(ident)
    assert rows and all(r.odleglosc_km == (231 if r.srodek_transportu == "kolej" else 240) for r in rows)
    assert {r.zrodlo_odleglosci for r in rows} >= {"szacunek: linia prosta × 1,25 (trasa kolejowa)"}
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_ODLEGLOSCI))
        assert decyzja.wybrany_wariant == "185 km w linii prostej"
        assert "drogowa ≈ 240 km, kolejowa ≈ 231 km" in decyzja.uzasadnienie


def niedostepna(nazwa):
    raise m.ZrodloNiedostepne("Usługa mapowa jest niedostępna – nie wyznaczono odległości trasy.")


def test_niedostepna_usluga_nie_zatrzymuje_wariantow(monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    ident = zatwierdzona_delegacja(BrokerTestowy())
    rows = warianty(ident)
    assert rows and all(r.odleglosc_km is None for r in rows)  # warianty są, odległość do uzupełnienia
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_ODLEGLOSCI))
        assert decyzja.wybrany_wariant == "do uzupełnienia" and "niedostępna" in decyzja.uzasadnienie


# ---------------------------------------------------------------- scenariusz 2a: ekran i API


@pytest.fixture
def klient():
    broker = BrokerTestowy()
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        c.broker = broker
        yield c
    app.dependency_overrides.clear()


def test_ponowienie_wyznaczenia_po_powrocie_uslugi(klient, monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-003")
    strona = klient.get(f"/app/wnioski/{ident}/podroz").text
    assert "Odległość trasy do uzupełnienia" in strona and "odległość do uzupełnienia" in strona
    csrf = klient.headers["X-CSRF-Token"]

    nadal = klient.post(f"/app/wnioski/{ident}/podroz/odleglosc", data={"csrf": csrf, "akcja": "ponow"})
    assert nadal.status_code == 503 and "wpisz liczbę km" in nadal.text

    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", atrapa_wspolrzednych)
    odp = klient.post(f"/app/wnioski/{ident}/podroz/odleglosc", data={"csrf": csrf, "akcja": "ponow"})
    assert odp.status_code == 303
    assert all(r.odleglosc_km in (231, 240) for r in warianty(ident))
    strona = klient.get(f"/app/wnioski/{ident}/podroz").text
    assert "Odległość trasy do uzupełnienia" not in strona and "≈ 231 km" in strona


def test_odleglosc_wpisana_recznie_obejmuje_tez_nowy_wariant(klient, monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    monkeypatch.setattr(rozklad_plk, "urlopen", AtrapaPlk())
    monkeypatch.setattr(settings, "klucz_api_plk", SecretStr("klucz-testowy"))
    rozklad_plk._bufor.clear()
    monkeypatch.setattr(rozklad_plk, "_ostatnie", float("-inf"))
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-001")
    csrf = klient.headers["X-CSRF-Token"]
    zle = klient.post(f"/app/wnioski/{ident}/podroz/odleglosc", data={"csrf": csrf, "akcja": "recznie", "km": "0"})
    assert zle.status_code == 422 and "od 1 do 5000" in zle.text

    odp = klient.post(f"/app/wnioski/{ident}/podroz/odleglosc", data={"csrf": csrf, "akcja": "recznie", "km": "250"})
    assert odp.status_code == 303
    assert {(r.odleglosc_km, r.zrodlo_odleglosci) for r in warianty(ident)} == {(250, "wpisane ręcznie przez ZOL-001")}
    with sesja() as s:
        assert s.scalar(select(LogOperacji).where(LogOperacji.operacja == "Uzupełnienie odległości trasy"))
        zakoncz(przyjmij_polaczenie_kolejowe(s, klient.broker, ident, s.get(Zolnierz, "ZOL-003"), wybor()))
    nowy = next(r for r in warianty(ident) if r.numer_kursu == "R 38100")
    assert (nowy.odleglosc_km, nowy.zrodlo_odleglosci) == (250, "wpisane ręcznie przez ZOL-001")


def test_api_odleglosci_uprawnienia_i_walidacja(klient, monkeypatch):
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-004")
    assert klient.post(f"/delegacje/{ident}/odleglosc", json={"km": 100}).status_code == 404
    zaloguj_z_csrf(klient, "ZOL-003")
    assert klient.post(f"/delegacje/{ident}/odleglosc", json={"km": 0}).status_code == 422
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    assert klient.post(f"/delegacje/{ident}/odleglosc", json={}).status_code == 503
    odp = klient.post(f"/delegacje/{ident}/odleglosc", json={"km": 300})
    assert odp.status_code == 200 and all(km == 300 for _, km in odp.json()["warianty"])
