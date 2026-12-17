"""S22IT1S0P2-176: logowanie hasłem, blokada konta, zmiana hasła i unieważnianie sesji."""

import re
from datetime import timedelta

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from pomoc_sesji import HASLO_TESTOWE, zaloguj, zaloz_konto

from kwatermistrz.api.main import app, get_broker
from kwatermistrz.db import sesja, teraz
from kwatermistrz.konta import resetuj_hasla, sprawdz_haslo, wymaga_przehaszowania
from kwatermistrz.logowanie import KOMUNIKAT_BLEDNE_DANE, MAX_PROB
from kwatermistrz.models import Konto
from kwatermistrz.sesje import CIASTECZKO, CZAS_SESJI

NOWE = "calkiem-nowe-haslo"


@pytest.fixture
def klient(broker):
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        yield c
    app.dependency_overrides.clear()


def probuj(klient, login="ZOL-003", haslo="bledne-haslo-123"):
    return klient.post("/app/logowanie", data={"login": login, "haslo": haslo})


def konto(login="ZOL-003") -> Konto:
    with sesja() as s:
        return s.get(Konto, login)


def zmien(klient, obecne=HASLO_TESTOWE, nowe=NOWE, powtorzone=None):
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', klient.get("/app/haslo").text)[1]
    dane = {"csrf": csrf, "obecne": obecne, "nowe": nowe, "powtorzone": nowe if powtorzone is None else powtorzone}
    return klient.post("/app/haslo", data=dane)


# ---------------------------------------------------------------- logowanie


def test_poprawne_haslo_tworzy_sesje_na_8_godzin(klient):
    r = zaloguj(klient)
    assert r.headers["location"] == "/app/pulpit"
    ciasteczko = r.headers["set-cookie"]
    assert f"Max-Age={CZAS_SESJI}" in ciasteczko and CZAS_SESJI == 8 * 3600
    assert "HttpOnly" in ciasteczko and "Secure" not in ciasteczko
    assert klient.get("/app/pulpit").status_code == 200
    assert konto().ostatnie_logowanie is not None


def test_ciasteczko_jest_secure_za_ingressem_https(klient):
    zaloz_konto("ZOL-003")
    r = klient.post(
        "/app/logowanie",
        data={"login": "ZOL-003", "haslo": HASLO_TESTOWE},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert r.status_code == 303 and "Secure" in r.headers["set-cookie"]


def test_strona_logowania_nie_pokazuje_zolnierzy(klient):
    strona = klient.get("/app/logowanie").text
    assert 'type="password"' in strona and "<select" not in strona
    assert "ZOL-" not in strona and "Szewczyk" not in strona


def test_jeden_komunikat_dla_kazdego_blednego_logowania(klient):
    zaloz_konto("ZOL-003")
    zaloz_konto("ZOL-004", aktywne=False)
    proby = [
        probuj(klient),
        probuj(klient, login="NIE-MA"),
        probuj(klient, login="ZOL-004", haslo=HASLO_TESTOWE),
        probuj(klient, login="ZOL-001", haslo=HASLO_TESTOWE),  # żołnierz bez konta
        probuj(klient, login="", haslo=""),
        probuj(klient, login="ZOL\x00003"),
        probuj(klient, haslo="x" * 5000),
    ]
    for r in proby:
        assert r.status_code == 401 and KOMUNIKAT_BLEDNE_DANE in r.text
        assert "set-cookie" not in r.headers
    assert "bledne-haslo-123" not in proby[0].text


def test_identyfikator_bez_hasla_nie_loguje(klient):
    """Dawne logowanie demonstracyjne przyjmowało sam identyfikator."""
    zaloz_konto("ZOL-003")
    assert klient.post("/app/logowanie", data={"id_zolnierza": "ZOL-003"}).status_code == 401


def test_przestarzaly_skrot_jest_przeliczany(klient):
    slaby = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(HASLO_TESTOWE)
    zaloz_konto("ZOL-003", skrot_hasla=slaby)
    zaloguj(klient)
    assert konto().skrot_hasla != slaby and not wymaga_przehaszowania(konto().skrot_hasla)
    assert sprawdz_haslo(konto().skrot_hasla, HASLO_TESTOWE)


# ---------------------------------------------------------------- blokada


def test_piec_nieudanych_prob_blokuje_konto(klient):
    zaloz_konto("ZOL-003")
    for _ in range(MAX_PROB - 1):
        assert KOMUNIKAT_BLEDNE_DANE in probuj(klient).text
    assert "Konto jest zablokowane" in probuj(klient).text
    do = konto().zablokowane_do
    r = probuj(klient, haslo=HASLO_TESTOWE)  # poprawne hasło też nie działa
    assert r.status_code == 401 and "Konto jest zablokowane" in r.text
    assert konto().zablokowane_do == do  # kolejne próby nie przedłużają blokady


def test_po_blokadzie_licznik_zaczyna_od_zera(klient):
    zaloz_konto("ZOL-003", nieudane_proby=MAX_PROB, zablokowane_do=teraz() - timedelta(seconds=1))
    assert KOMUNIKAT_BLEDNE_DANE in probuj(klient).text
    assert konto().nieudane_proby == 1 and konto().zablokowane_do is None
    zaloguj(klient)
    assert konto().nieudane_proby == 0


def test_blokada_nie_przerywa_trwajacej_sesji(klient):
    zaloguj(klient)
    with TestClient(app, follow_redirects=False) as obcy:
        for _ in range(MAX_PROB):
            probuj(obcy)
    assert konto().zablokowane_do is not None
    assert klient.get("/app/pulpit").status_code == 200


# ---------------------------------------------------------------- zmiana hasła i sesje


def test_haslo_startowe_wymusza_zmiane(klient):
    zaloz_konto("ZOL-003", wymaga_zmiany_hasla=True)
    assert zaloguj(klient).headers["location"] == "/app/haslo"
    r = klient.get("/app/pulpit")
    assert r.status_code == 303 and r.headers["location"] == "/app/haslo"
    r = klient.get("/app/pulpit", headers={"HX-Request": "true"})
    assert r.status_code == 401 and r.headers["HX-Redirect"] == "/app/haslo"
    assert klient.get("/zolnierze").status_code == 403
    strona = klient.get("/app/haslo").text
    assert "hasłem startowym" in strona and "Nowy wniosek" not in strona

    assert zmien(klient).headers["location"] == "/app/haslo?zmieniono=1"
    assert "Hasło zostało zmienione" in klient.get("/app/haslo?zmieniono=1").text
    assert klient.get("/app/pulpit").status_code == 200
    assert klient.get("/zolnierze").status_code == 200
    k = konto()
    assert not k.wymaga_zmiany_hasla and sprawdz_haslo(k.skrot_hasla, NOWE)


def test_zmiana_hasla_wylogowuje_inne_sesje(klient):
    zaloguj(klient)
    with TestClient(app, follow_redirects=False) as inna:
        zaloguj(inna)
        assert zmien(klient).status_code == 303
        assert inna.get("/app/pulpit").headers["location"] == "/app/logowanie"
        assert inna.get("/zolnierze").status_code == 401
    assert klient.get("/app/pulpit").status_code == 200
    klient.cookies.clear()
    assert probuj(klient, haslo=HASLO_TESTOWE).status_code == 401
    assert probuj(klient, haslo=NOWE).status_code == 303


@pytest.mark.parametrize(
    "pola,komunikat",
    [
        ({"obecne": "to-nie-jest-to"}, "Dotychczasowe hasło jest nieprawidłowe"),
        ({"nowe": "a" * 11}, "co najmniej 12 znaków"),
        ({"nowe": "a" * 129}, "najwyżej 128 znaków"),
        ({"powtorzone": "literowka-w-hasle"}, "różni się od nowego"),
        ({"nowe": HASLO_TESTOWE}, "inne niż dotychczasowe"),
    ],
)
def test_bledna_zmiana_hasla_nic_nie_zapisuje(klient, pola, komunikat):
    zaloguj(klient)
    przed = konto()
    r = zmien(klient, **pola)
    assert r.status_code == 422 and komunikat in r.text
    po = konto()
    assert (po.skrot_hasla, po.wersja_sesji) == (przed.skrot_hasla, przed.wersja_sesji)


def test_zgadywanie_hasla_w_formularzu_zmiany_blokuje_konto(klient):
    zaloguj(klient)
    for _ in range(MAX_PROB):
        r = zmien(klient, obecne="to-nie-jest-to")
    assert "Konto jest zablokowane" in r.text
    assert zmien(klient).status_code == 422


def test_zmiana_hasla_wymaga_csrf_i_sesji(klient):
    dane = {"obecne": HASLO_TESTOWE, "nowe": NOWE, "powtorzone": NOWE}
    assert klient.post("/app/haslo", data=dane).headers["location"] == "/app/logowanie"
    zaloguj(klient)
    assert klient.post("/app/haslo", data=dane).status_code == 403
    assert sprawdz_haslo(konto().skrot_hasla, HASLO_TESTOWE)


def test_reset_i_wylaczenie_konta_koncza_sesje(klient):
    zaloguj(klient)
    with sesja() as s:
        resetuj_hasla(s, ["ZOL-003"])
    assert klient.get("/app/pulpit").headers["location"] == "/app/logowanie"
    zaloguj(klient, "ZOL-004")
    with sesja() as s:
        s.get(Konto, "ZOL-004").aktywne = False
    assert klient.cookies.get(CIASTECZKO)
    assert klient.get("/app/pulpit").headers["location"] == "/app/logowanie"
