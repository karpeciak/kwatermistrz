"""S22IT1S0P2-181: role i uprawnienia – dostęp każdej roli, 403 ze zdarzeniem, nadawanie ról (187)."""

from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select

from kwatermistrz.api.main import app
from kwatermistrz.db import sesja
from kwatermistrz.konta import main as konta
from kwatermistrz.models import (
    Delegacja,
    Jednostka,
    Rozliczenie,
    Status,
    StatusRozliczenia,
    ZdarzenieBezpieczenstwa,
    Zolnierz,
)
from kwatermistrz.uprawnienia import UPRAWNIENIA, Operacja, Rola, moze
from kwatermistrz.zdarzenia import ODMOWA_DOSTEPU, ZMIANA_ROLI

KONTA = {
    "delegowany": "ZOL-003",
    "przełożony": "ZOL-001",
    "zastępca": "ZOL-002",
    "kwatermistrz": "DEMO-KWATERMISTRZ",
    "ewidencja": "DEMO-EWIDENCJA",
    "księgowy": "DEMO-KSIEGOWY",
    "administrator": "DEMO-ADMIN",
}
LIMITY = "/app/jednostki/JW-1001/limity"
DLA_KAZDEGO = [
    "/app/pulpit",
    "/app/podroze",
    "/app/jednostki",
    "/app/przedsiewziecia",
    "/app/wnioski/nowy",
    "/app/zolnierze",
]
# Ekran → kto ma do niego dostęp (macierz S22IT1S0P2-184)
EKRANY = {
    "/app/do-zatwierdzenia": {"przełożony", "zastępca"},
    LIMITY: {"kwatermistrz", "księgowy"},
    "/app/rozliczenia": {"księgowy"},
    "/app/role": {"administrator"},
    "/app/dziennik": {"administrator"},
}


@pytest.fixture
def klient():
    with TestClient(app, follow_redirects=False) as k:
        yield k


def zdarzenia(rodzaj: str) -> list[ZdarzenieBezpieczenstwa]:
    with sesja() as s:
        return list(
            s.scalars(
                select(ZdarzenieBezpieczenstwa)
                .where(ZdarzenieBezpieczenstwa.rodzaj == rodzaj)
                .order_by(ZdarzenieBezpieczenstwa.id_zdarzenia)
            )
        )


# ---------------------------------------------------------------- ekrany i menu


@pytest.mark.parametrize("osoba", KONTA)
def test_rola_widzi_w_menu_tylko_swoje_ekrany_i_tylko_je_otworzy(klient, osoba):
    zaloguj_z_csrf(klient, KONTA[osoba])
    menu = klient.get("/app/pulpit").text.split("</nav>")[0]
    for adres in DLA_KAZDEGO:
        assert f'href="{adres}"' in menu
        assert klient.get(adres).status_code == 200
    for adres, dozwolone in EKRANY.items():
        wolno = osoba in dozwolone
        assert (f'href="{adres}"' in menu) == wolno, adres
        assert klient.get(adres).status_code == (200 if wolno else 403), adres


def test_niedozwolony_adres_daje_strone_403_i_zdarzenie(klient):
    zaloguj_z_csrf(klient, "ZOL-003")
    r = klient.get("/app/role?x=tajne", headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.7"})
    assert r.status_code == 403
    assert "Brak dostępu" in r.text and "Role nadaje administrator" in r.text
    (zdarzenie,) = zdarzenia(ODMOWA_DOSTEPU)
    assert zdarzenie.id_uzytkownika == "ZOL-003"
    assert zdarzenie.adres_ip == "203.0.113.7"
    assert "403 GET /app/role" in zdarzenie.szczegoly and "tajne" not in zdarzenie.szczegoly


def test_cudzy_wniosek_daje_404_i_zdarzenie(klient):
    with sesja() as s:
        s.add(Delegacja(id_delegacji="DEL-CUDZA", id_zolnierza="ZOL-004", dane_wniosku={}, status=Status.ZLOZONY))
    for login in ("ZOL-003", "DEMO-ADMIN", "DEMO-KSIEGOWY", "DEMO-KWATERMISTRZ"):
        zaloguj_z_csrf(klient, login)
        assert klient.get("/app/wnioski/DEL-CUDZA").status_code == 404
    assert [z.id_uzytkownika for z in zdarzenia(ODMOWA_DOSTEPU)] == [
        "ZOL-003",
        "DEMO-ADMIN",
        "DEMO-KSIEGOWY",
        "DEMO-KWATERMISTRZ",
    ]


# ---------------------------------------------------------------- operacje


@pytest.mark.parametrize("osoba", KONTA)
def test_zapis_tylko_dla_wlasciwej_roli(klient, osoba):
    zaloguj_z_csrf(klient, KONTA[osoba])
    limit = {"kwota": "100", "obowiazuje_od": "2031-01-01", "obowiazuje_do": "2031-02-01"}
    zapisy = {
        "/jednostki": ("kwatermistrz", dict(id_jednostki="JW-9", nazwa="N", miejscowosc="M", budzet_delegacji="5")),
        "/jednostki/JW-1001/limity": ("kwatermistrz", limit),
        "/przedsiewziecia": (
            "kwatermistrz",
            dict(nazwa="Kurs", miejscowosc="Toruń", data_rozpoczecia="2031-03-01", data_zakonczenia="2031-03-02"),
        ),
        "/zolnierze": (
            "ewidencja",
            dict(id_zolnierza="ZOL-900", stopien="szer.", imie_nazwisko="Jan Nowy", id_jednostki="JW-1001"),
        ),
    }
    for adres, (wlasciwa, dane) in zapisy.items():
        assert klient.post(adres, json=dane).status_code == (201 if osoba == wlasciwa else 403), adres


def test_ksiegowy_oglada_limity_ale_ich_nie_dodaje(klient):
    zaloguj_z_csrf(klient, "DEMO-KSIEGOWY")
    strona = klient.get(LIMITY).text
    assert "Limity jednostki" in strona and "Zapisz limit" not in strona
    dane = {"kwota": "100", "obowiazuje_od": "2031-01-01", "obowiazuje_do": "2031-02-01"}
    assert klient.post(LIMITY, data=dane).status_code == 403


def test_uprawnienie_do_swojej_jednostki_nie_dziala_w_innej(klient):
    with sesja() as s:
        s.add(Jednostka(id_jednostki="JW-2", nazwa="Druga", miejscowosc="Kraków", budzet_delegacji=Decimal(1)))
        s.flush()
        s.add(Zolnierz(id_zolnierza="OBCY", stopien="kpr.", imie_nazwisko="Obcy Żołnierz", id_jednostki="JW-2"))
    for login in ("DEMO-KWATERMISTRZ", "DEMO-KSIEGOWY"):
        zaloguj_z_csrf(klient, login)
        assert klient.get("/app/jednostki/JW-2/limity").status_code == 403
        assert "Obcy Żołnierz" not in klient.get("/app/zolnierze").text
    zaloguj_z_csrf(klient, "DEMO-EWIDENCJA")
    assert klient.get("/app/zolnierze/OBCY/przynaleznosc").status_code == 403
    # S22IT1S0P2-167: ewidencja przenosi żołnierzy swojej jednostki, ale nie innej
    profil = klient.get("/app/zolnierze/ZOL-003/przynaleznosc")
    assert profil.status_code == 200 and "Zapisz zmianę jednostki" in profil.text
    zmiana = {"id_jednostki": "JW-1001", "data_od": "2026-12-10"}
    assert klient.post("/app/zolnierze/OBCY/przynaleznosc", data=zmiana).status_code == 403
    # Administrator widzi żołnierzy wszystkich jednostek
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    assert "Obcy Żołnierz" in klient.get("/app/zolnierze").text


# ---------------------------------------------------------------- rozliczenia u księgowego


def _rozliczenie(s, id_delegacji: str, status: str, id_jednostki: str = "JW-1001") -> None:
    s.add(
        Delegacja(
            id_delegacji=id_delegacji,
            id_zolnierza="ZOL-003",
            id_jednostki=id_jednostki,
            dane_wniosku={},
            status=Status.ROZLICZONY,
        )
    )
    s.flush()
    s.add(
        Rozliczenie(
            id_delegacji=id_delegacji,
            status=status,
            zastrzezenia="Brakuje biletu",
            kwota_naleznosci=Decimal("321.50"),
            data_przekazania=datetime(2026, 12, 10, 9, 0),
        )
    )


def test_ksiegowy_widzi_tylko_przekazane_rozliczenia_swojej_jednostki(klient):
    with sesja() as s:
        s.add(Jednostka(id_jednostki="JW-2", nazwa="Druga", miejscowosc="Kraków", budzet_delegacji=Decimal(1)))
        s.flush()
        _rozliczenie(s, "DEL-OK", StatusRozliczenia.PRZEKAZANE_Z_ZASTRZEZENIAMI)
        _rozliczenie(s, "DEL-WCZESNIE", StatusRozliczenia.ZWERYFIKOWANE)
        _rozliczenie(s, "DEL-OBCA", StatusRozliczenia.PRZEKAZANE, "JW-2")
    zaloguj_z_csrf(klient, "DEMO-KSIEGOWY")
    lista = klient.get("/app/rozliczenia").text
    assert "DEL-OK" in lista and "DEL-WCZESNIE" not in lista and "DEL-OBCA" not in lista
    podglad = klient.get("/app/rozliczenia/DEL-OK")
    assert podglad.status_code == 200
    assert "Magdalena Szewczyk" in podglad.text and "Zastrzeżenia delegowanego" in podglad.text
    assert "/app/wnioski/DEL-OK" not in podglad.text  # tylko odczyt, bez formularzy delegowanego
    for adres in ("DEL-WCZESNIE", "DEL-OBCA", "DEL-NIE-MA"):
        assert klient.get(f"/app/rozliczenia/{adres}").status_code == 404
    assert klient.get("/app/wnioski/DEL-OK/rozliczenie").status_code == 404


# ---------------------------------------------------------------- nadawanie ról


def test_administrator_nadaje_i_odbiera_role(klient):
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    r = klient.post("/app/role/ZOL-004", data={"rola": "ksiegowy"})
    assert r.status_code == 303
    assert "Bartosz Wójcik – rola: Księgowy" in klient.get(r.headers["location"]).text
    (zdarzenie,) = zdarzenia(ZMIANA_ROLI)
    assert zdarzenie.id_uzytkownika == "DEMO-ADMIN"
    assert zdarzenie.szczegoly == "ZOL-004: brak → Księgowy"

    with TestClient(app, follow_redirects=False) as drugi:
        zaloguj_z_csrf(drugi, "ZOL-004")
        assert drugi.get("/app/rozliczenia").status_code == 200
        klient.post("/app/role/ZOL-004", data={"rola": ""})
        assert drugi.get("/app/rozliczenia").status_code == 403  # od razu, w tej samej sesji


@pytest.mark.parametrize("login, rola", [("DEMO-ADMIN", ""), ("ZOL-004", "generał")])
def test_wlasna_i_nieznana_rola_sa_odrzucane(klient, login, rola):
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    r = klient.post(f"/app/role/{login}", data={"rola": rola})
    assert r.status_code == 422 and 'role="alert"' in r.text
    with sesja() as s:
        assert s.get(Zolnierz, "DEMO-ADMIN").rola == "administrator"
        assert s.get(Zolnierz, "ZOL-004").rola is None
    assert zdarzenia(ZMIANA_ROLI) == []


def test_nie_administrator_nie_nada_roli(klient):
    zaloguj_z_csrf(klient, "ZOL-003")
    assert klient.post("/app/role/ZOL-003", data={"rola": "administrator"}).status_code == 403
    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-003").rola is None


def test_zmiana_roli_bez_tokenu_formularza_jest_odrzucana(klient):
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    del klient.headers["X-CSRF-Token"]
    assert klient.post("/app/role/ZOL-004", data={"rola": "ksiegowy"}).status_code == 403
    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-004").rola is None


def test_pierwszy_administrator_z_terminala(klient, capsys):
    assert konta(["rola", "ZOL-001", "administrator"]) == 0
    assert "ZOL-001 ppłk Michał Stępień – rola: Administrator" in capsys.readouterr().out
    with sesja() as s:
        assert s.get(Zolnierz, "ZOL-001").rola == "administrator"
    assert len(zdarzenia(ZMIANA_ROLI)) == 1
    assert konta(["rola", "NIE-MA", "administrator"]) == 1


# ---------------------------------------------------------------- macierz


def test_kazda_operacja_jest_przypisana_do_roli_a_nieznana_jest_bledem():
    przypisane = {operacja for prawa in UPRAWNIENIA.values() for operacja in prawa}
    assert przypisane == set(Operacja)
    assert set(UPRAWNIENIA) == set(Rola)
    with pytest.raises(ValueError):  # literówka w szablonie nie ukrywa się jako brak uprawnień
        moze(Zolnierz(rola="administrator"), "role.literowka")
