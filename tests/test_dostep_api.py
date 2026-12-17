"""S22IT1S0P2-182: API wymaga logowania i pokazuje tylko własne dane albo te, na które pozwala rola (190)."""

import re
from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select

from kwatermistrz.api.main import app, get_broker
from kwatermistrz.db import sesja
from kwatermistrz.models import (
    Delegacja,
    Jednostka,
    Rozliczenie,
    Status,
    StatusRozliczenia,
    ZdarzenieBezpieczenstwa,
    Zolnierz,
)
from kwatermistrz.zdarzenia import ODMOWA_DOSTEPU

PUBLICZNE = {("get", "/health")}
ENDPOINTY = sorted(
    (metoda, re.sub(r"\{[^}]+\}", "1", sciezka))
    for sciezka, metody in app.openapi()["paths"].items()
    for metoda in metody
    if (metoda, sciezka) not in PUBLICZNE
)
ID = "DEL-API-1"  # delegowany ZOL-003, zatwierdza ZOL-001
DECYZJA = {"decyzja": "Zgoda", "id_osoby": "ZOL-001"}
AKCEPTACJA = {"zastrzezenia": "nie"}
DOKUMENT = {"rodzaj": "Bilet", "numer": "1", "data": "2026-12-01", "kwota": "10"}

ODCZYT_WNIOSKU = ["", "/przebieg", "/polecenie", "/zakwaterowanie", "/warianty-podrozy", "/zmiany-w-podrozy"]
TYLKO_DELEGOWANY = [
    ("/wybor-zakwaterowania", {"id_zakwaterowania": 1}),
    ("/rozliczenie", {"faktyczny_wyjazd": "2026-12-01T08:00", "faktyczny_powrot": "2026-12-02T08:00"}),
    ("/rozliczenie/dokumenty", DOKUMENT),
    ("/rozliczenie/zatwierdzenie", None),
    ("/rozliczenie/przekazanie", None),
    ("/rozliczenie/akceptacja", AKCEPTACJA),
]


@pytest.fixture
def klient(broker):
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def delegacja():
    with sesja() as s:
        s.add(
            Delegacja(
                id_delegacji=ID,
                id_zolnierza="ZOL-003",
                id_jednostki="JW-1001",
                id_zatwierdzajacego="ZOL-001",
                dane_wniosku={},
                status=Status.DO_ROZLICZENIA,
            )
        )


def rozliczenie(status: str) -> None:
    with sesja() as s:
        s.add(
            Rozliczenie(
                id_delegacji=ID,
                status=status,
                kwota_naleznosci=Decimal("321.50"),
                data_przekazania=datetime(2026, 12, 10, 9),
            )
        )


def odmowy() -> list[ZdarzenieBezpieczenstwa]:
    with sesja() as s:
        return list(s.scalars(select(ZdarzenieBezpieczenstwa).filter_by(rodzaj=ODMOWA_DOSTEPU)))


# ---------------------------------------------------------------- 401


@pytest.mark.parametrize("metoda, sciezka", ENDPOINTY)
def test_bez_logowania_kazdy_endpoint_zwraca_401(klient, broker, metoda, sciezka):
    """Lista z dokumentacji OpenAPI – nowy endpoint bez ochrony od razu nie przejdzie tego testu."""
    r = klient.request(metoda, sciezka, json={} if metoda != "get" else None)
    assert r.status_code == 401, r.text
    assert broker.wyslane == []


def test_health_jest_publiczny(klient):
    assert klient.get("/health").status_code == 200


def test_zapis_bez_tokenu_formularza_jest_odrzucany(klient, broker):
    zaloguj_z_csrf(klient, "ZOL-001")
    del klient.headers["X-CSRF-Token"]
    assert klient.post(f"/delegacje/{ID}/decyzja", json=DECYZJA).status_code == 403
    assert broker.wyslane == []


# ---------------------------------------------------------------- cudze dane


@pytest.mark.parametrize("login", ["ZOL-004", "DEMO-ADMIN", "DEMO-KSIEGOWY", "DEMO-KWATERMISTRZ"])
def test_obcy_dostaje_404_jak_dla_nieistniejacej_delegacji(klient, broker, login):
    zaloguj_z_csrf(klient, login)
    for koncowka in [*ODCZYT_WNIOSKU, "/rozliczenie", "/rozliczenie/weryfikacja"]:
        cudza = klient.get(f"/delegacje/{ID}{koncowka}")
        brak = klient.get(f"/delegacje/NIE-MA{koncowka}")
        assert cudza.status_code == brak.status_code == 404, koncowka
        assert cudza.json()["detail"].replace(ID, "NIE-MA") == brak.json()["detail"]
    for koncowka, dane in [*TYLKO_DELEGOWANY, ("/decyzja", DECYZJA | {"id_osoby": login})]:
        assert klient.post(f"/delegacje/{ID}{koncowka}", json=dane).status_code == 404, koncowka
    assert broker.wyslane == []
    assert {z.id_uzytkownika for z in odmowy()} == {login}


def test_przelozony_oglada_wniosek_ale_nie_dziala_za_delegowanego(klient, broker):
    zaloguj_z_csrf(klient, "ZOL-001")
    for koncowka in ("", "/przebieg", "/zakwaterowanie", "/warianty-podrozy"):
        assert klient.get(f"/delegacje/{ID}{koncowka}").status_code == 200, koncowka
    for koncowka, dane in TYLKO_DELEGOWANY:
        assert klient.post(f"/delegacje/{ID}{koncowka}", json=dane).status_code == 403, koncowka
    assert klient.get(f"/delegacje/{ID}/rozliczenie").status_code == 404
    assert broker.wyslane == []


def test_delegowany_oglada_wlasny_wniosek_ale_o_nim_nie_decyduje(klient, broker):
    zaloguj_z_csrf(klient, "ZOL-003")
    assert klient.get(f"/delegacje/{ID}").json()["id_delegacji"] == ID
    assert klient.get(f"/delegacje/{ID}/przebieg").status_code == 200
    for osoba in ("ZOL-003", "ZOL-001"):
        assert klient.post(f"/delegacje/{ID}/decyzja", json=DECYZJA | {"id_osoby": osoba}).status_code == 403
    assert broker.wyslane == []


# ---------------------------------------------------------------- podszywanie się


def test_decyzja_tylko_we_wlasnym_imieniu(klient, broker):
    zaloguj_z_csrf(klient, "ZOL-001")
    assert klient.post(f"/delegacje/{ID}/decyzja", json=DECYZJA | {"id_osoby": "ZOL-002"}).status_code == 403
    zbiorcza = {"id_osoby": "ZOL-002", "wnioski": [ID], "decyzja": "Zgoda"}
    assert klient.post("/decyzje-zbiorcze", json=zbiorcza).status_code == 403
    assert klient.get("/przelozeni/ZOL-002/do-zatwierdzenia").status_code == 403
    assert broker.wyslane == []
    assert len(odmowy()) == 3
    assert klient.post(f"/delegacje/{ID}/decyzja", json=DECYZJA).status_code == 202
    assert klient.get("/przelozeni/ZOL-001/do-zatwierdzenia").status_code == 200


def test_zwykly_zolnierz_nie_ma_zestawienia_do_zatwierdzenia(klient):
    zaloguj_z_csrf(klient, "ZOL-003")
    assert klient.get("/przelozeni/ZOL-003/do-zatwierdzenia").status_code == 403


# ---------------------------------------------------------------- rozliczenie


@pytest.mark.parametrize("status, kod", [(StatusRozliczenia.ZWERYFIKOWANE, 404), (StatusRozliczenia.PRZEKAZANE, 200)])
def test_ksiegowy_czyta_rozliczenie_dopiero_po_przekazaniu(klient, status, kod):
    rozliczenie(status)
    zaloguj_z_csrf(klient, "DEMO-KSIEGOWY")
    assert klient.get(f"/delegacje/{ID}/rozliczenie").status_code == kod
    assert klient.get(f"/delegacje/{ID}/rozliczenie/weryfikacja").status_code == kod
    assert klient.get(f"/delegacje/{ID}").status_code == 404  # samego wniosku nie widzi
    assert klient.post(f"/delegacje/{ID}/rozliczenie/akceptacja", json=AKCEPTACJA).status_code == 404
    zaloguj_z_csrf(klient, "ZOL-003")
    assert klient.get(f"/delegacje/{ID}/rozliczenie").status_code == 200


def test_ksiegowy_innej_jednostki_nie_widzi_rozliczenia(klient):
    rozliczenie(StatusRozliczenia.PRZEKAZANE)
    with sesja() as s:
        s.add(Jednostka(id_jednostki="JW-2", nazwa="Druga", miejscowosc="Kraków", budzet_delegacji=Decimal(1)))
        s.flush()
        s.get(Zolnierz, "DEMO-KSIEGOWY").id_jednostki = "JW-2"
    zaloguj_z_csrf(klient, "DEMO-KSIEGOWY")
    assert klient.get(f"/delegacje/{ID}/rozliczenie").status_code == 404


# ---------------------------------------------------------------- dokumentacja API


def test_dokumentacja_api_tylko_dla_administratora(klient):
    for adres in ("/docs", "/openapi.json"):
        r = klient.get(adres)
        assert r.status_code == 303 and r.headers["location"] == "/app/logowanie"
    zaloguj_z_csrf(klient, "ZOL-003")
    for adres in ("/docs", "/openapi.json"):
        assert klient.get(adres).status_code == 403
    assert len(odmowy()) == 2
    assert 'href="/docs"' not in klient.get("/app/pulpit").text
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    assert "swagger-ui" in klient.get("/docs").text
    assert "/wnioski" in klient.get("/openapi.json").json()["paths"]
    assert 'href="/docs"' in klient.get("/app/pulpit").text
    assert klient.get("/redoc").status_code == 404
