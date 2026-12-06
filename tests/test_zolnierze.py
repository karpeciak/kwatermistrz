"""Testy rejestracji żołnierzy – S22IT1S0P2-8."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf

from kwatermistrz.api.main import app
from kwatermistrz.db import sesja
from kwatermistrz.models import Jednostka, Zolnierz
from kwatermistrz.przynaleznosc import historia_przynaleznosci, jednostka_na_dzien, zmien_jednostke

DANE = {
    "id_zolnierza": "ZOL-8090",
    "stopien": "kpr.",
    "imie_nazwisko": "Jan Testowy",
    "id_jednostki": "JW-1001",
}


def test_rejestracja_zachowuje_historie_po_pierwszym_przeniesieniu(monkeypatch):
    moment_rejestracji = datetime(2025, 1, 10, 12)
    dzien_rejestracji = moment_rejestracji.date()
    dzien_przeniesienia = dzien_rejestracji + timedelta(days=2)
    dzien_przed_przeniesieniem = dzien_przeniesienia - timedelta(days=1)
    monkeypatch.setattr("kwatermistrz.api.zolnierze.teraz", lambda: moment_rejestracji)

    dane = {**DANE, "id_przelozonego": "ZOL-001"}
    id_zolnierza = dane["id_zolnierza"]
    nowa_jednostka = "JW-TEST-HIST"

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
        odpowiedz = klient.post("/zolnierze", json=dane)
        assert odpowiedz.status_code == 201, odpowiedz.text

    with sesja() as s:
        wpisy = historia_przynaleznosci(s, id_zolnierza)
        assert len(wpisy) == 1
        pierwszy = wpisy[0]
        assert pierwszy.id_jednostki == dane["id_jednostki"]
        assert pierwszy.data_od == dzien_rejestracji
        assert pierwszy.data_do is None
        assert pierwszy.id_operatora == "DEMO-EWIDENCJA"
        assert pierwszy.zrodlo == "ewidencja"

        s.add(Jednostka(id_jednostki=nowa_jednostka, nazwa="Jednostka testowa", miejscowosc="Kraków"))
        s.flush()
        przelozony = s.get(Zolnierz, "ZOL-001")
        assert przelozony is not None
        zmien_jednostke(s, id_zolnierza, nowa_jednostka, dzien_przeniesienia, operator=przelozony)

    with sesja() as s:
        przed = jednostka_na_dzien(s, id_zolnierza, dzien_przed_przeniesieniem)
        po = jednostka_na_dzien(s, id_zolnierza, dzien_przeniesienia)
        assert przed is not None
        assert przed.id_jednostki == dane["id_jednostki"]
        assert po is not None
        assert po.id_jednostki == nowa_jednostka


def test_poprawna_rejestracja_zolnierza():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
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
        assert zapis.headers["location"] == "/app/zolnierze?dodano=true"

        lista = klient.get(zapis.headers["location"])

        assert lista.status_code == 200
        assert '<p class="komunikat" role="status">' in lista.text
        assert "Żołnierz został zarejestrowany." in lista.text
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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
        formularz = {
            **DANE,
            "id_zolnierza": "ZOL-001",
            "csrf": klient.headers.pop("X-CSRF-Token"),
        }

        odpowiedz = klient.post("/app/zolnierze", data=formularz)

        assert odpowiedz.status_code == 409
        assert "Żołnierz o podanym identyfikatorze już istnieje" in odpowiedz.text
        assert "Żołnierz został zarejestrowany." not in odpowiedz.text
        assert 'value="ZOL-001"' in odpowiedz.text
        assert 'value="kpr."' in odpowiedz.text
        assert 'value="Jan Testowy"' in odpowiedz.text
        assert 'value="JW-1001" selected' in odpowiedz.text


def test_formularz_wyjasnia_spacje_w_identyfikatorze_zolnierza():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
        klient.headers.pop("X-CSRF-Token")

        odpowiedz = klient.post("/app/zolnierze", data=DANE)

        assert odpowiedz.status_code == 403

    with sesja() as s:
        assert s.get(Zolnierz, DANE["id_zolnierza"]) is None


@pytest.mark.parametrize(
    ("konto", "widzi_formularz"),
    [("ZOL-001", False), ("DEMO-KWATERMISTRZ", False), ("DEMO-EWIDENCJA", True)],
)
def test_ewidencja_pokazuje_tylko_zolnierzy_wlasnej_jednostki(konto, widzi_formularz):
    with sesja() as s:
        s.add(Jednostka(id_jednostki="JW-TEST-2", nazwa="Jednostka testowa", miejscowosc="Kielce"))
        s.flush()
        s.add(
            Zolnierz(
                id_zolnierza="ZOL-TEST-2",
                stopien="kpr.",
                imie_nazwisko="Adam Testowy",
                id_jednostki="JW-TEST-2",
            )
        )

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, konto)

        api = klient.get("/zolnierze")
        assert api.status_code == 200
        identyfikatory = {osoba["id_zolnierza"] for osoba in api.json()}
        assert "ZOL-001" in identyfikatory
        assert "ZOL-TEST-2" not in identyfikatory

        strona = klient.get("/app/zolnierze")
        assert strona.status_code == 200
        assert "<td>ZOL-001</td>" in strona.text
        assert "ZOL-TEST-2" not in strona.text
        assert "JW-TEST-2" not in strona.text
        assert ('action="/app/zolnierze"' in strona.text) == widzi_formularz


@pytest.mark.parametrize("sciezka", ["/zolnierze", "/app/zolnierze"])
def test_ewidencja_nie_moze_rejestrowac_w_obcej_jednostce(sciezka):
    with sesja() as s:
        s.add(Jednostka(id_jednostki="JW-TEST-2", nazwa="Jednostka testowa", miejscowosc="Kielce"))

    dane = {**DANE, "id_jednostki": "JW-TEST-2"}

    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
        if sciezka == "/app/zolnierze":
            token = klient.headers.pop("X-CSRF-Token")
            odpowiedz = klient.post(sciezka, data={**dane, "csrf": token})
        else:
            odpowiedz = klient.post(sciezka, json=dane)

        assert odpowiedz.status_code == 403
        assert "Brak uprawnień do tej rejestracji." in odpowiedz.text

    with sesja() as s:
        assert s.get(Zolnierz, dane["id_zolnierza"]) is None


@pytest.mark.parametrize("konto", ["ZOL-001", "DEMO-KWATERMISTRZ"])
@pytest.mark.parametrize("sciezka", ["/zolnierze", "/app/zolnierze"])
def test_rejestracja_zolnierza_wymaga_roli_ewidencji(konto, sciezka):
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, konto)
        if sciezka == "/app/zolnierze":
            token = klient.headers.pop("X-CSRF-Token")
            odpowiedz = klient.post(sciezka, data={**DANE, "csrf": token})
        else:
            odpowiedz = klient.post(sciezka, json=DANE)

        assert odpowiedz.status_code == 403
        assert "Brak uprawnień do tej rejestracji." in odpowiedz.text

    with sesja() as s:
        assert s.get(Zolnierz, DANE["id_zolnierza"]) is None


def test_ewidencja_wymaga_logowania():
    with TestClient(app, follow_redirects=False) as klient:
        api = klient.get("/zolnierze")
        assert api.status_code == 401

        strona = klient.get("/app/zolnierze")
        assert strona.status_code == 303
        assert strona.headers["location"] == "/app/logowanie"


def test_duplikat_identyfikatora():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

        pierwszy = klient.post("/zolnierze", json=DANE)
        drugi = klient.post("/zolnierze", json=DANE)

        assert pierwszy.status_code == 201
        assert drugi.status_code == 409


def test_api_odrzuca_id_zolnierza_rozniace_sie_tylko_wielkoscia_liter_bez_historii_duplikatu():
    pierwszy_zolnierz = {**DANE, "id_zolnierza": "ZOL-Ż1"}
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
        pierwszy = klient.post("/zolnierze", json=pierwszy_zolnierz)
        duplikat = klient.post(
            "/zolnierze",
            json={**DANE, "id_zolnierza": "  zol-ż1  ", "imie_nazwisko": "Druga Osoba"},
        )

    assert pierwszy.status_code == 201
    assert duplikat.status_code == 409
    assert duplikat.json()["detail"] == "Żołnierz o podanym identyfikatorze już istnieje"
    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-Ż1") is not None
        assert s.get(Zolnierz, "zol-ż1") is None
        assert historia_przynaleznosci(s, "zol-ż1") == []


def test_formularz_odrzuca_id_zolnierza_rozniace_sie_tylko_wielkoscia_liter():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
        token = klient.headers["X-CSRF-Token"]
        assert klient.post("/app/zolnierze", data={**DANE, "csrf": token}).status_code == 303

        duplikat = klient.post(
            "/app/zolnierze",
            data={**DANE, "id_zolnierza": "zol-8090", "imie_nazwisko": "Druga Osoba", "csrf": token},
        )

    assert duplikat.status_code == 409
    assert "Żołnierz o podanym identyfikatorze już istnieje" in duplikat.text
    assert "Żołnierz został zarejestrowany." not in duplikat.text
    with sesja() as s:
        assert s.get(Zolnierz, "zol-8090") is None
        assert historia_przynaleznosci(s, "zol-8090") == []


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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

        dane = DANE.copy()
        dane.pop(pole)

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422


def test_rejestracja_poza_wlasna_jednostka_odrzuca_rowniez_nieistniejaca_jednostke():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

        dane = {
            **DANE,
            "id_jednostki": "JW-9999",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 403

    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-8090") is None


def test_poprawne_powiazania_sluzbowe():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

        dane = {
            **DANE,
            "id_przelozonego": "ZOL-001",
            "id_zastepcy": "ZOL-002",
        }

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 201
        assert odpowiedz.json()["id_przelozonego"] == "ZOL-001"
        assert odpowiedz.json()["id_zastepcy"] == "ZOL-002"


@pytest.mark.parametrize("sciezka", ["/zolnierze", "/app/zolnierze"])
def test_rejestracja_odrzuca_te_sama_osobe_jako_przelozonego_i_zastepce(sciezka):
    dane = {**DANE, "id_przelozonego": "ZOL-001", "id_zastepcy": "ZOL-001"}
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
        if sciezka.startswith("/app/"):
            odpowiedz = klient.post(sciezka, data={**dane, "csrf": klient.headers["X-CSRF-Token"]})
        else:
            odpowiedz = klient.post(sciezka, json=dane)

    assert odpowiedz.status_code == 422
    assert "Przełożony i zastępca muszą być różnymi osobami" in odpowiedz.text
    assert "Żołnierz został zarejestrowany." not in odpowiedz.text
    with sesja() as s:
        assert s.get(Zolnierz, DANE["id_zolnierza"]) is None
        assert historia_przynaleznosci(s, DANE["id_zolnierza"]) == []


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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

        dane = {**DANE, pole: wartosc}

        odpowiedz = klient.post("/zolnierze", json=dane)

        assert odpowiedz.status_code == 422


def test_usuwanie_zbednych_spacji():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
        zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")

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
