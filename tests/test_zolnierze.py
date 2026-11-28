"""Testy rejestracji żołnierzy – S22IT1S0P2-8."""

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf

from kwatermistrz.api.main import app
from kwatermistrz.db import sesja
from kwatermistrz.models import Zolnierz

DANE = {
    "id_zolnierza": "ZOL-8090",
    "stopien": "kpr.",
    "imie_nazwisko": "Jan Testowy",
    "id_jednostki": "JW-1001",
}


def test_poprawna_rejestracja_zolnierza():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        odpowiedz = klient.post("/zolnierze", json=DANE)

        assert odpowiedz.status_code == 201
        assert odpowiedz.json()["id_zolnierza"] == "ZOL-8090"
        assert odpowiedz.json()["imie_nazwisko"] == "Jan Testowy"
        assert odpowiedz.json()["id_jednostki"] == "JW-1001"

        lista = klient.get("/zolnierze")
        assert lista.status_code == 200
        assert any(z["id_zolnierza"] == "ZOL-8090" for z in lista.json())

    with sesja() as s:
        zolnierz = s.get(Zolnierz, "ZOL-8090")
        assert zolnierz is not None
        assert zolnierz.stopien == "kpr."


def test_formularz_rejestruje_zolnierza_i_pokazuje_go_na_liscie():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)
        token = klient.headers.pop("X-CSRF-Token")
        formularz = {
            **DANE,
            "csrf": token,
            "pododdzial": "Pluton testowy",
            "funkcja": "Kierowca",
            "id_przelozonego": "ZOL-001",
            "id_zastepcy": "ZOL-002",
        }

        zapis = klient.post("/app/zolnierze", data=formularz)

        assert zapis.status_code == 303
        assert zapis.headers["location"] == "/app/zolnierze"

        lista = klient.get(zapis.headers["location"])

        assert lista.status_code == 200
        assert f"<td>{DANE['id_zolnierza']}</td>" in lista.text
        assert f"<td>{DANE['imie_nazwisko']}</td>" in lista.text

    with sesja() as s:
        zolnierz = s.get(Zolnierz, DANE["id_zolnierza"])
        assert zolnierz is not None
        assert zolnierz.pododdzial == "Pluton testowy"
        assert zolnierz.funkcja == "Kierowca"
        assert zolnierz.id_przelozonego == "ZOL-001"
        assert zolnierz.id_zastepcy == "ZOL-002"


def test_formularz_odrzuca_duplikat_i_zachowuje_wpisane_dane():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)
        formularz = {
            **DANE,
            "id_zolnierza": "ZOL-001",
            "csrf": klient.headers.pop("X-CSRF-Token"),
        }

        odpowiedz = klient.post("/app/zolnierze", data=formularz)

        assert odpowiedz.status_code == 409
        assert "Żołnierz o podanym identyfikatorze już istnieje" in odpowiedz.text
        assert 'value="ZOL-001"' in odpowiedz.text
        assert 'value="kpr."' in odpowiedz.text
        assert 'value="Jan Testowy"' in odpowiedz.text
        assert 'value="JW-1001" selected' in odpowiedz.text


def test_formularz_wyjasnia_spacje_w_identyfikatorze_zolnierza():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)
        formularz = {
            **DANE,
            "id_zolnierza": "ZOL 008",
            "csrf": klient.headers.pop("X-CSRF-Token"),
        }

        odpowiedz = klient.post("/app/zolnierze", data=formularz)

        assert odpowiedz.status_code == 422
        assert "Identyfikator żołnierza: wpisz identyfikator bez spacji." in odpowiedz.text
        assert 'value="ZOL 008"' in odpowiedz.text


def test_formularz_bez_tokenu_csrf_odrzuca_zapis():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)
        klient.headers.pop("X-CSRF-Token")

        odpowiedz = klient.post("/app/zolnierze", data=DANE)

        assert odpowiedz.status_code == 403

    with sesja() as s:
        assert s.get(Zolnierz, DANE["id_zolnierza"]) is None


def test_duplikat_identyfikatora():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        pierwszy = klient.post("/zolnierze", json=DANE)
        drugi = klient.post("/zolnierze", json=DANE)

        assert pierwszy.status_code == 201
        assert drugi.status_code == 409


@pytest.mark.parametrize(
    "pole",
    [
        "id_zolnierza",
        "stopien",
        "imie_nazwisko",
        "id_jednostki",
    ],
)
def test_brak_wymaganego_pola(pole):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = DANE.copy()
        dane.pop(pole)

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422


def test_nieistniejaca_jednostka():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            "id_jednostki": "JW-9999",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422

    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-8090") is None


def test_poprawne_powiazania_sluzbowe():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            "id_przelozonego": "ZOL-001",
            "id_zastepcy": "ZOL-002",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 201
        assert odpowiedz.json()["id_przelozonego"] == "ZOL-001"
        assert odpowiedz.json()["id_zastepcy"] == "ZOL-002"


@pytest.mark.parametrize(
    "pole,identyfikator",
    [
        ("id_przelozonego", "ZOL-9999"),
        ("id_zastepcy", "ZOL-9999"),
        ("id_przelozonego", "ZOL-8090"),
        ("id_zastepcy", "ZOL-8090"),
    ],
)
def test_nieprawidlowe_powiazania(pole, identyfikator):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            pole: identyfikator,
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422

    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-8090") is None


def test_rejestracja_wymaga_logowania():
    with TestClient(app, follow_redirects=False) as klient:
        odpowiedz = klient.post("/zolnierze", json=DANE)

        assert odpowiedz.status_code == 401


def test_rejestracja_wymaga_csrf():
    with TestClient(app, follow_redirects=False) as klient:
        logowanie = klient.post(
            "/app/logowanie",
            data={"id_zolnierza": "ZOL-003"},
        )
        assert logowanie.status_code == 303

        odpowiedz = klient.post("/zolnierze", json=DANE)

        assert odpowiedz.status_code == 403

    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-8090") is None


@pytest.mark.parametrize(
    "pole,wartosc",
    [
        ("id_zolnierza", "   "),
        ("id_zolnierza", "ZOL 999"),
        ("id_zolnierza", "X" * 21),
        ("stopien", "   "),
        ("stopien", "X" * 31),
        ("imie_nazwisko", "   "),
        ("imie_nazwisko", "X" * 121),
        ("id_jednostki", "   "),
        ("id_jednostki", "JW 1001"),
        ("id_jednostki", "X" * 21),
    ],
)
def test_walidacja_nieprawidlowych_wartosci(pole, wartosc):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {**DANE, pole: wartosc}

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422


def test_usuwanie_zbednych_spacji():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            "id_zolnierza": "  ZOL-8090  ",
            "stopien": "  kpr.  ",
            "imie_nazwisko": "  Jan Testowy  ",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 201
        assert odpowiedz.json()["id_zolnierza"] == "ZOL-8090"
        assert odpowiedz.json()["stopien"] == "kpr."
        assert odpowiedz.json()["imie_nazwisko"] == "Jan Testowy"


def test_puste_pola_opcjonalne():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            "pododdzial": "   ",
            "funkcja": "   ",
            "id_przelozonego": "   ",
            "id_zastepcy": "   ",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 201
        assert odpowiedz.json()["id_przelozonego"] is None
        assert odpowiedz.json()["id_zastepcy"] is None

    with sesja() as s:
        zolnierz = s.get(Zolnierz, "ZOL-8090")
        assert zolnierz is not None
        assert zolnierz.pododdzial is None
        assert zolnierz.funkcja is None


def test_duplikat_po_usunieciu_spacji():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        pierwszy = klient.post("/zolnierze", json=DANE)

        drugi = klient.post(
            "/zolnierze",
            json={
                **DANE,
                "id_zolnierza": "  ZOL-8090  ",
            },
        )

        assert pierwszy.status_code == 201
        assert drugi.status_code == 409


@pytest.mark.parametrize(
    "pole,oczekiwany_tekst",
    [
        ("id_przelozonego", "przełożonym"),
        ("id_zastepcy", "zastępcą"),
    ],
)
def test_samodzielne_powiazanie_z_czytelnym_komunikatem(pole, oczekiwany_tekst):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            pole: DANE["id_zolnierza"],
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422
        assert oczekiwany_tekst in odpowiedz.json()["detail"]

    with sesja() as s:
        assert s.get(Zolnierz, DANE["id_zolnierza"]) is None


@pytest.mark.parametrize(
    "pole,oczekiwany_tekst",
    [
        ("id_przelozonego", "przełożony"),
        ("id_zastepcy", "zastępca"),
    ],
)
def test_nieistniejace_powiazanie_z_czytelnym_komunikatem(pole, oczekiwany_tekst):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            pole: "ZOL-9999",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422
        assert oczekiwany_tekst in odpowiedz.json()["detail"]

    with sesja() as s:
        assert s.get(Zolnierz, DANE["id_zolnierza"]) is None


def test_normalizacja_identyfikatorow_powiazan_sluzbowych():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient)

        dane = {
            **DANE,
            "id_jednostki": "  JW-1001  ",
            "id_przelozonego": "  ZOL-001  ",
            "id_zastepcy": "  ZOL-002  ",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 201

        wynik = odpowiedz.json()

        assert wynik["id_jednostki"] == "JW-1001"
        assert wynik["id_przelozonego"] == "ZOL-001"
        assert wynik["id_zastepcy"] == "ZOL-002"

    with sesja() as s:
        zolnierz = s.get(Zolnierz, DANE["id_zolnierza"])

        assert zolnierz is not None
        assert zolnierz.id_jednostki == "JW-1001"
        assert zolnierz.id_przelozonego == "ZOL-001"
        assert zolnierz.id_zastepcy == "ZOL-002"
