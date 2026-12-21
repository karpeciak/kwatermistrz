from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj, zaloguj_z_csrf

from kwatermistrz.api.main import app
from kwatermistrz.db import sesja
from kwatermistrz.models import Jednostka, Zolnierz
from kwatermistrz.seed import zaladuj_dane_poczatkowe


def test_rejestracja_jednostki():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")

        dane = {
            "id_jednostki": "JW-2002",
            "nazwa": "Jednostka Testowa",
            "miejscowosc": "Kraków",
            "budzet_delegacji": "1000.00",
        }

        wynik = klient.post("/jednostki", json=dane)

        assert wynik.status_code == 201
        assert wynik.json()["id_jednostki"] == "JW-2002"

        duplikat = klient.post("/jednostki", json=dane)
        assert duplikat.status_code == 409


@pytest.mark.parametrize("sciezka", ["/jednostki", "/app/jednostki"])
def test_rejestracja_odrzuca_duplikaty_id_i_nazwy_w_miejscowosci(sciezka):
    dane = {"id_jednostki": "Jw-C1", "nazwa": "Pułk Duplikat", "miejscowosc": "Kraków", "budzet_delegacji": "10"}
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")

        def rejestruj(**zmiany):
            rekord = {**dane, **zmiany}
            if sciezka == "/jednostki":
                return klient.post(sciezka, json=rekord)
            return klient.post(sciezka, data={**rekord, "csrf": klient.headers["X-CSRF-Token"]})

        sukces = 201 if sciezka == "/jednostki" else 303
        assert rejestruj().status_code == sukces
        konflikt_id = rejestruj(id_jednostki="jw-c1", nazwa="Inna jednostka")
        assert konflikt_id.status_code == 409
        assert "Jednostka o podanym identyfikatorze już istnieje" in konflikt_id.text
        konflikt_nazwy = rejestruj(id_jednostki="JW-B1", nazwa="PUŁK DUPLIKAT", miejscowosc="KRAKÓW")
        assert konflikt_nazwy.status_code == 409
        assert "Jednostka o tej nazwie w tej miejscowości już istnieje" in konflikt_nazwy.text
        assert rejestruj(id_jednostki="JW-B1", miejscowosc="Poznań").status_code == sukces

    with sesja() as s:
        assert s.get(Jednostka, "jw-c1") is None
        assert s.get(Jednostka, "Jw-C1").nazwa == "Pułk Duplikat"


def test_wybor_jednostki_rozroznia_wczesniejsze_wpisy_o_tej_samej_nazwie():
    with sesja() as s:
        for identyfikator in ("JW-A1", "JW-B1"):
            s.add(Jednostka(id_jednostki=identyfikator, nazwa="Pułk Duplikat", miejscowosc="Kraków"))

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")  # S22IT1S0P2-167: formularz zmiany ma ewidencja osobowa
        strona = klient.get("/app/zolnierze/ZOL-003/przynaleznosc")
        assert strona.status_code == 200
        for identyfikator in ("JW-A1", "JW-B1"):
            assert f"Pułk Duplikat - Kraków ({identyfikator})</option>" in strona.text


def test_brak_sesji():
    with TestClient(app) as klient:
        wynik = klient.post(
            "/jednostki",
            json={
                "id_jednostki": "JW-3003",
                "nazwa": "Jednostka Testowa",
                "miejscowosc": "Warszawa",
            },
        )
        assert wynik.status_code == 401


@pytest.mark.parametrize(
    "zmiana",
    [
        {"id_jednostki": "   "},
        {"nazwa": "   "},
        {"miejscowosc": "   "},
        {"id_jednostki": "JW 2002"},
        {"id_jednostki": "J" * 21},
        {"nazwa": "N" * 201},
        {"miejscowosc": "M" * 101},
        {"budzet_delegacji": "-0.01"},
    ],
)
def test_walidacja_nieprawidlowych_danych(zmiana):
    dane = {
        "id_jednostki": "JW-2002",
        "nazwa": "Jednostka Testowa",
        "miejscowosc": "Kraków",
        "budzet_delegacji": "1000.00",
    }
    dane.update(zmiana)

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        wynik = klient.post("/jednostki", json=dane)

    assert wynik.status_code == 422
    pole = next(iter(zmiana))
    assert any(blad["loc"][-1] == pole for blad in wynik.json()["detail"])


@pytest.mark.parametrize(
    "pole",
    ["id_jednostki", "nazwa", "miejscowosc", "budzet_delegacji"],
)
def test_brak_wymaganego_pola(pole):
    dane = {
        "id_jednostki": "JW-2002",
        "nazwa": "Jednostka Testowa",
        "miejscowosc": "Kraków",
        "budzet_delegacji": "1000.00",
    }
    del dane[pole]

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        wynik = klient.post("/jednostki", json=dane)

    assert wynik.status_code == 422
    assert any(blad["loc"][-1] == pole and blad["type"] == "missing" for blad in wynik.json()["detail"])


def test_usuwanie_zbednych_spacji():
    dane = {
        "id_jednostki": "  JW-2002  ",
        "nazwa": "  Jednostka Testowa  ",
        "miejscowosc": "  Kraków  ",
        "budzet_delegacji": "1000.00",
    }

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        wynik = klient.post("/jednostki", json=dane)

    assert wynik.status_code == 201
    assert wynik.json()["id_jednostki"] == "JW-2002"
    assert wynik.json()["nazwa"] == "Jednostka Testowa"
    assert wynik.json()["miejscowosc"] == "Kraków"


def test_lista_jednostek_zawiera_nowa_jednostke():
    dane = {
        "id_jednostki": "JW-2099",
        "nazwa": "Jednostka Testowa",
        "miejscowosc": "Kraków",
        "budzet_delegacji": "1000.00",
    }

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        zapis = klient.post("/jednostki", json=dane)
        assert zapis.status_code == 201

        zaloguj_z_csrf(klient, "ZOL-001")
        odpowiedz = klient.get("/jednostki")
        assert odpowiedz.status_code == 200
        assert any(
            jednostka["id_jednostki"] == "JW-2099" and jednostka["nazwa"] == "Jednostka Testowa"
            for jednostka in odpowiedz.json()
        )


def test_jednostka_pozostaje_po_zaladowaniu_danych_poczatkowych():
    with sesja() as s:
        s.add(
            Jednostka(
                id_jednostki="JW-9090",
                nazwa="Jednostka Integracyjna",
                miejscowosc="Kraków",
            )
        )

    with sesja() as s:
        zaladuj_dane_poczatkowe(s)

    with sesja() as s:
        jednostka = s.get(Jednostka, "JW-9090")

        assert jednostka is not None
        assert jednostka.nazwa == "Jednostka Integracyjna"
        assert jednostka.miejscowosc == "Kraków"


def test_przypisanie_zolnierza_do_nowej_jednostki():
    with sesja() as s:
        s.add(
            Jednostka(
                id_jednostki="JW-9091",
                nazwa="Jednostka Testowa",
                miejscowosc="Warszawa",
            )
        )
        s.flush()

        s.add(
            Zolnierz(
                id_zolnierza="ZOL-9091",
                stopien="kpr.",
                imie_nazwisko="Jan Testowy",
                id_jednostki="JW-9091",
            )
        )

    with sesja() as s:
        zolnierz = s.get(Zolnierz, "ZOL-9091")
        jednostka = s.get(Jednostka, "JW-9091")

        assert zolnierz is not None
        assert jednostka is not None
        assert zolnierz.id_jednostki == jednostka.id_jednostki


def test_strona_jednostek_wymaga_logowania():
    with TestClient(app, follow_redirects=False) as klient:
        odpowiedz = klient.get("/app/jednostki")

        assert odpowiedz.status_code == 303
        assert odpowiedz.headers["location"] == "/app/logowanie"


def test_formularz_rejestruje_nowa_jednostke():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")

        strona = klient.get("/app/jednostki")
        assert strona.status_code == 200
        assert "Ewidencja jednostek wojskowych" in strona.text

        dane = {
            "id_jednostki": "JW-8881",
            "nazwa": "Jednostka Formularza",
            "miejscowosc": "Kielce",
            "budzet_delegacji": "1250.75",
            "csrf": klient.headers["X-CSRF-Token"],
        }

        odpowiedz = klient.post("/app/jednostki", data=dane)

        assert odpowiedz.status_code == 303
        assert odpowiedz.headers["location"] == "/app/jednostki?dodano=true"

        lista = klient.get("/app/jednostki")
        assert "JW-8881" in lista.text
        assert "Jednostka Formularza" in lista.text

    with sesja() as s:
        jednostka = s.get(Jednostka, "JW-8881")
        assert jednostka is not None
        assert jednostka.budzet_delegacji == Decimal("1250.75")


def test_formularz_obsluguje_duplikaty_i_bledne_dane():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")

        dane = {
            "id_jednostki": "JW-8882",
            "nazwa": "Jednostka Testowa",
            "miejscowosc": "Kraków",
            "budzet_delegacji": "1000.00",
            "csrf": klient.headers["X-CSRF-Token"],
        }

        pierwszy = klient.post("/app/jednostki", data=dane)
        assert pierwszy.status_code == 303

        duplikat = klient.post("/app/jednostki", data=dane)
        assert duplikat.status_code == 409
        assert "już istnieje" in duplikat.text

        niepoprawne = {
            **dane,
            "id_jednostki": "JW-8883",
            "nazwa": "   ",
        }

        blad = klient.post("/app/jednostki", data=niepoprawne)
        assert blad.status_code == 422

        bledny_id = klient.post("/app/jednostki", data={**dane, "id_jednostki": "JW 8883"})
        assert bledny_id.status_code == 422
        assert "Identyfikator jednostki: Wpisz identyfikator bez spacji i innych białych znaków." in bledny_id.text

    with sesja() as s:
        assert s.get(Jednostka, "JW-8883") is None


def test_formularz_blokuje_brak_csrf():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj(klient, "ZOL-001")

        dane = {
            "id_jednostki": "JW-8884",
            "nazwa": "Jednostka Bez CSRF",
            "miejscowosc": "Warszawa",
        }

        odpowiedz = klient.post("/app/jednostki", data=dane)
        assert odpowiedz.status_code == 403

        niepoprawny_token = klient.post(
            "/app/jednostki",
            data={**dane, "csrf": "niepoprawny"},
        )
        assert niepoprawny_token.status_code == 403

    with sesja() as s:
        assert s.get(Jednostka, "JW-8884") is None


@pytest.mark.parametrize("konto", ["ZOL-001", "DEMO-EWIDENCJA"])
@pytest.mark.parametrize("sciezka", ["/jednostki", "/app/jednostki"])
def test_rejestracja_jednostki_bez_roli_kwatermistrza_zwraca_403(sciezka, konto):
    dane = {
        "id_jednostki": "JW-TEST-403",
        "nazwa": "Jednostka testowa",
        "miejscowosc": "Kraków",
        "budzet_delegacji": "1000.00",
    }

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, konto)
        if sciezka == "/app/jednostki":
            token = klient.headers.pop("X-CSRF-Token")
            odpowiedz = klient.post(sciezka, data={**dane, "csrf": token})
        else:
            odpowiedz = klient.post(sciezka, json=dane)

        assert odpowiedz.status_code == 403
        assert "Brak uprawnień do tej rejestracji." in odpowiedz.text

    with sesja() as s:
        assert s.get(Jednostka, dane["id_jednostki"]) is None


@pytest.mark.parametrize(
    ("budzet", "komunikat"),
    [
        (None, "Wpisz zatwierdzony budżet początkowy."),
        ("0.00", "Wpisz co najmniej 0,01 zł."),
        ("-0.01", "Wpisz co najmniej 0,01 zł."),
        ("0.01", None),
    ],
)
def test_budzet_poczatkowy_w_formularzu_kwatermistrza(budzet, komunikat):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        dane = {
            "id_jednostki": "JW-BUDZET",
            "nazwa": "Jednostka testowa",
            "miejscowosc": "Kraków",
            "csrf": klient.headers.pop("X-CSRF-Token"),
        }
        if budzet is not None:
            dane["budzet_delegacji"] = budzet

        odpowiedz = klient.post("/app/jednostki", data=dane)

        if komunikat is None:
            assert odpowiedz.status_code == 303
        else:
            assert odpowiedz.status_code == 422
            assert komunikat in odpowiedz.text

    with sesja() as s:
        jednostka = s.get(Jednostka, "JW-BUDZET")
        if komunikat is None:
            assert jednostka is not None
            assert jednostka.budzet_delegacji == Decimal("0.01")
        else:
            assert jednostka is None


@pytest.mark.parametrize(
    ("konto", "widzi_formularz"),
    [
        ("DEMO-KWATERMISTRZ", True),
        ("DEMO-EWIDENCJA", False),
        ("ZOL-001", False),
    ],
)
def test_lista_jednostek_i_widocznosc_formularza(konto, widzi_formularz):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, konto)
        odpowiedz = klient.get("/app/jednostki")

    assert odpowiedz.status_code == 200
    assert "Zarejestrowane jednostki wojskowe" in odpowiedz.text
    assert "JW-1001" in odpowiedz.text
    assert ('action="/app/jednostki"' in odpowiedz.text) == widzi_formularz
