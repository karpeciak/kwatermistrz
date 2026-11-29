"""S22IT1S0P2-116: model limitów finansowych jednostki i jego migracja."""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import inspect

from kwatermistrz.api.main import app
from kwatermistrz.db import engine, sesja
from kwatermistrz.models import Jednostka, LimitFinansowy, Zolnierz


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


def test_limit_api_okresy_i_odczyt():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        url = "/jednostki/JW-1001/limity"
        pierwszy = {"kwota": "12500.50", "obowiazuje_od": "2027-01-01", "obowiazuje_do": "2027-03-31"}
        wynik = klient.post(url, json=pierwszy)
        assert wynik.status_code == 201
        assert wynik.json()["id_jednostki"] == "JW-1001"
        assert wynik.json()["kwota"] == "12500.50"
        assert klient.post(url, json={**pierwszy, "obowiazuje_od": "2027-03-31"}).status_code == 409
        assert (
            klient.post(
                url, json={"kwota": "1500", "obowiazuje_od": "2027-04-01", "obowiazuje_do": "2027-05-31"}
            ).status_code
            == 201
        )
        assert [x["kwota"] for x in klient.get(url).json()] == ["12500.50", "1500.00"]


def test_limit_api_uprawnienia_csrf_i_bledy():
    url = "/jednostki/JW-1001/limity"
    poprawny = {"kwota": "10.00", "obowiazuje_od": "2027-01-01", "obowiazuje_do": "2027-01-02"}
    with TestClient(app, follow_redirects=False) as klient:
        assert klient.get(url).status_code == 401
        zaloguj_z_csrf(klient, "ZOL-003")
        assert klient.get(url).status_code == 403
        assert klient.post(url, json=poprawny).status_code == 403
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        assert klient.post(url, json=poprawny, headers={"X-CSRF-Token": "bledny"}).status_code == 403
        assert klient.get("/jednostki/NIE-MA/limity").status_code == 403
        assert klient.post(url, json={**poprawny, "kwota": "0"}).status_code == 422
        assert klient.post(url, json={**poprawny, "kwota": "1.001"}).status_code == 422
        assert klient.post(url, json={**poprawny, "obowiazuje_od": "2027-01-03"}).status_code == 422
        assert klient.get(url).json() == []


def test_formularz_limitow_od_wyswietlenia_do_zapisu():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        url = "/app/jednostki/JW-1001/limity"
        assert "Nowy limit" in klient.get(url).text
        dane = {
            "kwota": "3500.20",
            "obowiazuje_od": "2027-02-01",
            "obowiazuje_do": "2027-02-28",
            "csrf": klient.headers["X-CSRF-Token"],
        }
        assert klient.post(url, data=dane).status_code == 303
        assert "3500.20" in klient.get(url).text
        kolizja = klient.post(url, data=dane)
        assert kolizja.status_code == 409
        assert "obowiązuje już" in kolizja.text


def test_kwatermistrz_nie_moze_czytac_ani_zmieniac_limitow_innej_jednostki():
    with sesja() as s:
        s.add(
            Jednostka(
                id_jednostki="JW-2002",
                nazwa="Druga jednostka",
                miejscowosc="Poznań",
                budzet_delegacji=Decimal("10000"),
            )
        )
        s.add(
            Zolnierz(
                id_zolnierza="KW-2002",
                stopien="kpr.",
                imie_nazwisko="Kwatermistrz drugiej jednostki",
                id_jednostki="JW-2002",
                rola="kwatermistrz",
            )
        )
    dane = {"kwota": "1000", "obowiazuje_od": "2027-01-01", "obowiazuje_do": "2027-01-31"}
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        assert klient.get("/jednostki/JW-2002/limity").status_code == 403
        assert klient.post("/jednostki/JW-2002/limity", json=dane).status_code == 403
        assert klient.get("/app/jednostki/JW-2002/limity").status_code == 403
        assert (
            klient.post(
                "/app/jednostki/JW-2002/limity",
                data={**dane, "csrf": klient.headers["X-CSRF-Token"]},
            ).status_code
            == 403
        )
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "KW-2002")
        assert klient.get("/jednostki/JW-2002/limity").status_code == 200
        assert klient.get("/app/jednostki/JW-2002/limity").status_code == 200
        assert klient.post("/jednostki/JW-2002/limity", json=dane).status_code == 201
        assert klient.get("/jednostki/JW-1001/limity").status_code == 403
    with sesja() as s:
        assert len(s.query(LimitFinansowy).all()) == 1
