"""S22IT1S0P2-194: dziennik zdarzeń bezpieczeństwa – zapis, filtry, dostęp i brak haseł (podzadanie 197)."""

import re
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import HASLO_TESTOWE, zaloguj_z_csrf, zaloz_konto
from sqlalchemy import select

from kwatermistrz.api.main import app
from kwatermistrz.db import sesja
from kwatermistrz.konta import resetuj_hasla, zaloz_konta_startowe
from kwatermistrz.logowanie import MAX_PROB
from kwatermistrz.models import Konto, ZdarzenieBezpieczenstwa
from kwatermistrz.sesje import CIASTECZKO
from kwatermistrz.web.dziennik import NA_STRONIE
from kwatermistrz.zdarzenia import (
    BLOKADA_KONTA,
    LOGOWANIE,
    NIEUDANE_LOGOWANIE,
    ZMIANA_HASLA,
    ZMIANA_ROLI,
    poczatek_dnia,
    znajdz_zdarzenia,
)

IP = {"X-Forwarded-For": "1.1.1.1, 203.0.113.7"}
BLEDNE = "bledne-haslo-123"


@pytest.fixture
def klient():
    with TestClient(app, follow_redirects=False) as k:
        yield k


def probuj(klient, login="ZOL-003", haslo=BLEDNE):
    return klient.post("/app/logowanie", data={"login": login, "haslo": haslo}, headers=IP)


def zapisane() -> list[tuple]:
    with sesja() as s:
        zdarzenia = s.scalars(select(ZdarzenieBezpieczenstwa).order_by(ZdarzenieBezpieczenstwa.id_zdarzenia))
        return [(z.rodzaj, z.id_uzytkownika, z.szczegoly) for z in zdarzenia]


def dodaj(*zdarzenia: tuple) -> None:
    with sesja() as s:
        for chwila, login, szczegoly in zdarzenia:
            s.add(
                ZdarzenieBezpieczenstwa(
                    znacznik_czasu=chwila, rodzaj=ZMIANA_ROLI, id_uzytkownika=login, szczegoly=szczegoly
                )
            )


def wiersze(klient, adres="/app/dziennik") -> list[str]:
    r = klient.get(adres)
    assert r.status_code == 200
    return re.findall(r"<tr>\s*<td>.*?</tr>", r.text, re.S)


# ---------------------------------------------------------------- zapis


def test_logowanie_zapisuje_uzytkownika_i_adres_ip(klient):
    zaloz_konto("ZOL-003")
    zaloz_konto("ZOL-004", wymaga_zmiany_hasla=True)
    assert probuj(klient, haslo=HASLO_TESTOWE).status_code == 303
    assert probuj(klient, "ZOL-004", HASLO_TESTOWE).status_code == 303
    assert zapisane() == [(LOGOWANIE, "ZOL-003", "hasłem"), (LOGOWANIE, "ZOL-004", "hasłem startowym")]
    with sesja() as s:
        assert set(s.scalars(select(ZdarzenieBezpieczenstwa.adres_ip))) == {"203.0.113.7"}


def test_seria_prob_konczy_sie_blokada(klient):
    zaloz_konto("ZOL-003")
    for _ in range(MAX_PROB + 1):
        assert probuj(klient).status_code == 401
    *proby, blokada, po_blokadzie = zapisane()
    assert proby == [
        (NIEUDANE_LOGOWANIE, "ZOL-003", f"błędne hasło, próba {nr} z {MAX_PROB}") for nr in range(1, MAX_PROB + 1)
    ]
    assert blokada[:2] == (BLOKADA_KONTA, "ZOL-003")
    assert po_blokadzie == (NIEUDANE_LOGOWANIE, "ZOL-003", "próba na zablokowanym koncie")


def test_nieznany_login_nie_trafia_do_dziennika(klient):
    """W pole identyfikatora ktoś mógł przez pomyłkę wpisać hasło."""
    zaloz_konto("ZOL-004", aktywne=False)
    for login in ("moje-tajne-haslo", "", "ZOL\x00003", "ZOL-001", "ZOL-004"):
        assert probuj(klient, login).status_code == 401
    assert zapisane() == [
        (NIEUDANE_LOGOWANIE, None, "nieznany identyfikator"),
        (NIEUDANE_LOGOWANIE, None, "nieznany identyfikator"),
        (NIEUDANE_LOGOWANIE, None, "nieznany identyfikator"),
        (NIEUDANE_LOGOWANIE, "ZOL-001", "brak konta"),
        (NIEUDANE_LOGOWANIE, "ZOL-004", "konto nieaktywne"),
    ]


def test_zmiana_wlasnego_hasla(klient):
    zaloguj_z_csrf(klient, "ZOL-003")
    csrf = klient.headers["X-CSRF-Token"]
    dane = {"csrf": csrf, "obecne": BLEDNE, "nowe": "calkiem-nowe-haslo", "powtorzone": "calkiem-nowe-haslo"}
    assert klient.post("/app/haslo", data=dane).status_code == 422
    assert klient.post("/app/haslo", data=dane | {"obecne": HASLO_TESTOWE}).status_code == 303
    assert zapisane()[1:] == [
        (NIEUDANE_LOGOWANIE, "ZOL-003", f"błędne hasło w formularzu zmiany hasła, próba 1 z {MAX_PROB}"),
        (ZMIANA_HASLA, "ZOL-003", "własne hasło"),
    ]


def test_konto_startowe_i_reset_hasla():
    with sesja() as s:
        zaloz_konta_startowe(s)
        resetuj_hasla(s, ["ZOL-003"], "DEMO-ADMIN")
    assert (ZMIANA_HASLA, None, "ZOL-003: konto założone, hasło startowe") in zapisane()
    assert zapisane()[-1] == (ZMIANA_HASLA, "DEMO-ADMIN", "ZOL-003: nowe hasło startowe")


def test_dziennik_nie_zawiera_hasel_ani_tokenow(klient):
    with sesja() as s:
        hasla = [h.haslo for h in zaloz_konta_startowe(s)]
        hasla += [h.haslo for h in resetuj_hasla(s, ["ZOL-004"])]
    with sesja() as s:
        s.delete(s.get(Konto, "ZOL-003"))
        s.delete(s.get(Konto, "DEMO-ADMIN"))
    probuj(klient, login=BLEDNE, haslo=BLEDNE)
    zaloz_konto("ZOL-003")
    probuj(klient)
    zaloguj_z_csrf(klient, "ZOL-003")
    csrf, ciasteczko = klient.headers["X-CSRF-Token"], klient.cookies[CIASTECZKO]
    klient.get(f"/app/role?token={csrf}")
    dane = {"csrf": csrf, "obecne": HASLO_TESTOWE, "nowe": "calkiem-nowe-haslo", "powtorzone": "calkiem-nowe-haslo"}
    klient.post("/app/haslo", data=dane)
    with sesja() as s:
        skroty = list(s.scalars(select(Konto.skrot_hasla)))
    tresc = repr(zapisane())
    for tajne in [*hasla, *skroty, BLEDNE, HASLO_TESTOWE, "calkiem-nowe-haslo", csrf, ciasteczko]:
        assert tajne not in tresc


# ---------------------------------------------------------------- ekran


def test_dziennik_tylko_dla_administratora(klient):
    assert klient.get("/app/dziennik").headers["location"] == "/app/logowanie"
    zaloguj_z_csrf(klient, "ZOL-001")
    r = klient.get("/app/dziennik")
    assert r.status_code == 403 and "Dziennik zdarzeń ogląda administrator" in r.text
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    najnowsze, odmowa, *_ = wiersze(klient)
    assert "Logowanie" in najnowsze and "DEMO-ADMIN" in najnowsze
    assert "Odmowa dostępu" in odmowa and "ZOL-001" in odmowa and "/app/dziennik" in odmowa


def test_seria_prob_dla_zablokowanego_konta(klient):
    """Scenariusz alternatywny 3a–4a."""
    zaloz_konto("ZOL-003")
    for _ in range(MAX_PROB):
        probuj(klient)
    probuj(klient, "ZOL-004")
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    blokada, *proby = wiersze(klient, "/app/dziennik?osoba=ZOL-003&od=&do=")
    assert "Blokada konta" in blokada and len(proby) == MAX_PROB
    assert all("Nieudane logowanie" in w and "203.0.113.7" in w for w in proby)


def test_filtr_uzytkownika_obejmuje_operacje_na_jego_koncie():
    chwila = datetime(2026, 12, 1, 12)
    dodaj(
        (chwila, "DEMO-ADMIN", "ZOL-003: brak → Księgowy"),
        (chwila, "DEMO-ADMIN", "ZOL-0031: brak → Księgowy"),
        (chwila, "ZOL-003", "hasłem"),
        (chwila, "ZOL-004", "403 GET /app/zolnierze/ZOL-003: brak"),
    )
    with sesja() as s:
        wynik = [z.szczegoly for z in znajdz_zdarzenia(s, id_uzytkownika="ZOL-003", limit=10)]
    assert wynik == ["hasłem", "ZOL-003: brak → Księgowy"]


def test_filtr_daty_liczy_dni_czasu_polskiego(klient):
    assert poczatek_dnia(date(2026, 12, 2)) == datetime(2026, 12, 1, 23)
    assert poczatek_dnia(date(2026, 7, 2)) == datetime(2026, 7, 1, 22)  # czas letni
    dodaj(
        (datetime(2026, 12, 1, 22, 59), None, "pierwszy"),
        (datetime(2026, 12, 1, 23, 0), None, "drugi-poczatek"),
        (datetime(2026, 12, 2, 22, 59), None, "drugi-koniec"),
        (datetime(2026, 12, 2, 23, 0), None, "trzeci"),
    )
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    koniec, poczatek = wiersze(klient, "/app/dziennik?od=2026-12-02&do=2026-12-02")
    assert "drugi-koniec" in koniec and "02.12.2026 23:59" in koniec
    assert "drugi-poczatek" in poczatek and "02.12.2026 00:00" in poczatek


@pytest.mark.parametrize(
    "zapytanie, komunikat",
    [
        ("od=2026-12-03&do=2026-12-02", "nie może być późniejsza"),
        ("od=wczoraj", "Podaj poprawną datę"),
        ("od=0001-01-01", "Podaj poprawną datę"),
        ("do=9999-12-31", "Podaj poprawną datę"),
    ],
)
def test_bledne_daty(klient, zapytanie, komunikat):
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    r = klient.get(f"/app/dziennik?{zapytanie}")
    assert r.status_code == 422 and komunikat in r.text


def test_stronicowanie_zachowuje_filtry(klient):
    dodaj(*[(datetime(2026, 11, 1, 12, 0, nr % 60), "ZOL-004", f"wpis-{nr}") for nr in range(NA_STRONIE + 3)])
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    adres = "/app/dziennik?osoba=ZOL-004&od=2026-11-01&do=2026-11-01"
    pierwsza = klient.get(adres).text
    assert len(wiersze(klient, adres)) == NA_STRONIE and "Nowsze" not in pierwsza
    nastepna = re.search(r'href="([^"]+)">Starsze', pierwsza)[1].replace("&amp;", "&")
    assert "osoba=ZOL-004" in nastepna and "od=2026-11-01" in nastepna
    assert len(wiersze(klient, nastepna)) == 3
    assert "Starsze" not in klient.get(nastepna).text


def test_tresc_jest_bezpiecznie_wyswietlana(klient):
    dodaj((datetime(2026, 12, 1), None, "404 GET /app/<script>alert(1)</script>"))
    zaloguj_z_csrf(klient, "DEMO-ADMIN")
    assert "<script>alert(1)" not in klient.get("/app/dziennik").text
