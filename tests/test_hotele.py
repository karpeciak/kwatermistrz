"""S22IT1S0P2-238. Wyszukiwanie i dodawanie hoteli bez połączenia z dostawcą."""

import asyncio
import json
import re
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from conftest import AtrapaBrokera
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf
from pydantic import SecretStr
from sqlalchemy import select

from kwatermistrz import liteapi
from kwatermistrz.agents import AGENCI
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.db import sesja, teraz
from kwatermistrz.models import Delegacja, ObiektZakwaterowania, Status, StatusRezerwacji, Zakwaterowanie

DEL = "DEL-HOTEL"
URL = f"/app/wnioski/{DEL}/zakwaterowanie/hotele"
DANE = {"miasto": "Gdańsk", "od": "2027-01-01", "do": "2027-01-03"}


@pytest.fixture
def klient(monkeypatch):
    broker = AtrapaBrokera()
    monkeypatch.setitem(app.dependency_overrides, get_broker, lambda: broker)
    with sesja() as s:
        s.add(
            Delegacja(
                id_delegacji=DEL,
                id_zolnierza="ZOL-003",
                id_przedsiewziecia="PRZ-01",
                dane_wniosku={},
                miejsce_docelowe="Toruń",
                data_wyjazdu=date(2027, 1, 1),
                data_powrotu=date(2027, 1, 3),
                status=Status.ZATWIERDZONY,
                id_zatwierdzajacego="ZOL-001",
                potrzeba_zakwaterowania=True,
                szacowany_koszt=Decimal("1200"),
            )
        )
    with TestClient(app, follow_redirects=False) as c:
        zaloguj_z_csrf(c, "ZOL-003")
        yield c, broker


def test_klient_liteapi(monkeypatch):
    monkeypatch.setattr(liteapi.settings, "klucz_api_liteapi", SecretStr("sand_test"))

    def odpowiedz(r):
        assert r.headers["X-API-Key"] == "sand_test"
        if r.method == "GET":
            assert r.url.path == "/v3.0/data/hotels"
            assert r.url.params["cityName"] == "Gdańsk"
            return httpx.Response(200, json={"data": [{"id": "h1", "name": "Port", "address": "Morska 1"}]})
        assert r.url.path == "/v3.0/hotels/rates"
        assert json.loads(r.content) == dict(
            hotelIds=["h1"],
            currency="PLN",
            checkin=DANE["od"],
            checkout=DANE["do"],
            occupancies=[{"adults": 1}],
            guestNationality="PL",
        )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "hotelId": "h1",
                        "roomTypes": [
                            {"offerRetailRate": {"amount": 790, "currency": "PLN"}},
                            {"rates": [{"retailRate": {"total": [{"amount": 600, "currency": "PLN"}]}}]},
                        ],
                    }
                ]
            },
        )

    (oferta,) = liteapi.szukaj(liteapi.Kryteria(**DANE), transport=httpx.MockTransport(odpowiedz))
    assert oferta.cena == 300 and not oferta.ponad_limit


@pytest.mark.parametrize("suma", [500, 750])
def test_dodanie_hotelu(klient, monkeypatch, suma):
    c, broker = klient
    strona = c.get(URL)
    assert "Toruń" in strona.text and DANE["od"] in strona.text
    oferta = liteapi.Oferta(**DANE, hotel="h1", nazwa="Port", adres="Morska 1", suma=suma, pobrano=teraz())
    monkeypatch.setattr(liteapi, "szukaj", lambda k: [oferta])
    wynik = c.post(URL, data=DANE)
    assert "Morska 1" in wynik.text
    assert ("Ponad limit" if suma > 600 else "W limicie") in wynik.text
    token = re.search('name="token" value="([^"]+)"', wynik.text)[1]
    assert c.post(URL + "/dodaj", data={"token": token + "x"}).status_code == 422
    if suma > 600:
        assert c.post(URL + "/dodaj", data={"token": token}).status_code == 422
    zapis = c.post(URL + "/dodaj", data={"token": token, "uzasadnienie": "Blisko celu"})
    assert zapis.status_code == 303
    asyncio.run(broker.dostarczaj([klasa(broker) for klasa in AGENCI.values()]))
    with sesja() as s:
        z = s.scalars(select(Zakwaterowanie).where(Zakwaterowanie.id_delegacji == DEL)).one()
        assert z.koszt_calkowity == suma and z.cena_za_dobe == suma // 2
        assert z.oferta_liteapi == dict(hotel="h1", adres="Morska 1", pobrano=oferta.pobrano.isoformat())
        assert z.status == (StatusRezerwacji.DO_DECYZJI_PRZELOZONEGO if suma > 600 else StatusRezerwacji.PROPOZYCJA)
        numer = z.id_zakwaterowania
    assert "Port" in c.get(zapis.headers["location"]).text
    if suma <= 600:
        assert c.post(URL + "/dodaj", data={"token": token}).status_code == 409
        wybor = c.post(URL.removesuffix("/hotele"), data={"id_zakwaterowania": numer})
        assert wybor.status_code == 303
        asyncio.run(broker.dostarczaj([klasa(broker) for klasa in AGENCI.values()]))
        with sesja() as s:
            z = s.get(Zakwaterowanie, numer)
            assert z.status == StatusRezerwacji.WYBRANA
            assert s.get(ObiektZakwaterowania, z.id_obiektu).liczba_wolnych_miejsc == 0


def test_niedostepna_usluga_i_termin(klient, monkeypatch):
    c, _ = klient
    monkeypatch.setattr(liteapi.settings, "klucz_api_liteapi", None)
    assert "Spróbuj ponownie" in c.post(URL, data=DANE).text
    assert "Wymeldowanie musi" in c.post(URL, data={**DANE, "do": DANE["od"]}).text
    monkeypatch.setattr(liteapi, "szukaj", lambda k: [])
    assert "Brak ofert" in c.post(URL, data=DANE).text


def test_ograniczenia_dostepu(klient):
    c, _ = klient
    with sesja() as s:
        s.get(Delegacja, DEL).status = Status.ROBOCZY
    assert c.post(URL, data=DANE).status_code == 409
    with sesja() as s:
        s.get(Delegacja, DEL).status = Status.ZATWIERDZONY
        s.get(Delegacja, DEL).potrzeba_zakwaterowania = False
    assert c.get(URL).status_code == 409
    zaloguj_z_csrf(c, "ZOL-001")
    assert c.get(URL).status_code == 404


def test_wygasla_oferta_nie_tworzona(klient, monkeypatch):
    c, _ = klient
    stara = teraz() - timedelta(minutes=16)
    oferta = liteapi.Oferta(**DANE, hotel="h1", nazwa="Port", adres="Morska 1", suma=500, pobrano=stara)
    monkeypatch.setattr(liteapi, "szukaj", lambda k: [oferta])
    token = re.search('name="token" value="([^"]+)"', c.post(URL, data=DANE).text)[1]
    wynik = c.post(URL + "/dodaj", data={"token": token})
    assert wynik.status_code == 409 and "Wycena wygasła" in wynik.text
    with sesja() as s:
        assert s.scalar(select(Zakwaterowanie).where(Zakwaterowanie.id_delegacji == DEL)) is None


@pytest.mark.parametrize("awaria", ["timeout", "503", "zly_json"])
def test_awaria_liteapi_bez_ujawnienia_klucza(klient, monkeypatch, awaria):
    c, _ = klient
    monkeypatch.setattr(liteapi.settings, "klucz_api_liteapi", SecretStr("sand_test"))

    def odpowiedz(r):
        if awaria == "timeout":
            raise httpx.ReadTimeout("sand_test")
        return httpx.Response(503 if awaria == "503" else 200, text="sand_test")

    szukaj = liteapi.szukaj
    monkeypatch.setattr(liteapi, "szukaj", lambda k: szukaj(k, transport=httpx.MockTransport(odpowiedz)))
    wynik = c.post(URL, data=DANE)
    assert "Spróbuj ponownie" in wynik.text and "sand_test" not in wynik.text
    assert "Gdańsk" in wynik.text and DANE["od"] in wynik.text
    monkeypatch.setattr(liteapi, "szukaj", lambda k: [])
    assert "Brak ofert" in c.post(URL, data=DANE).text
