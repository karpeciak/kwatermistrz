"""Formularz wniosku o wyjazd (S22IT1S0P2-33, podzadanie S22IT1S0P2-52)."""

import re

import pytest
from fastapi.testclient import TestClient
from pomoc_ai import KlientTestowy
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from kwatermistrz import ai
from kwatermistrz.ai import BladModelu
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.config import settings
from kwatermistrz.db import sesja
from kwatermistrz.models import Delegacja

WNIOSEK = {
    "cel_wyjazdu": "szkolenie",
    "miejsce_docelowe": "Toruń",
    "data_wyjazdu": "2026-12-07",
    "data_powrotu": "2026-12-11",
    "podstawa_numer_rozkazu": "Rozkaz dzienny nr 215/2026",
    "podstawa_data_rozkazu": "2026-11-10",
    "srodek_transportu": "kolej",
    "potrzeba_zakwaterowania": "true",
}


@pytest.fixture
def klient(broker):
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        zaloguj_z_csrf(c, "ZOL-003")
        yield c
    app.dependency_overrides.clear()


def liczba_delegacji() -> int:
    with sesja() as s:
        # wersja robocza (S22IT1S0P2-37) nie jest złożonym wnioskiem
        return s.scalar(select(func.count()).select_from(Delegacja).where(Delegacja.status != "roboczy"))


def test_formularz_pokazuje_dane_wnioskodawcy_z_ewidencji(klient):
    strona = klient.get("/app/wnioski/nowy").text
    assert "por. Magdalena Szewczyk" in strona and "1 kompania zaopatrzenia" in strona
    assert "JW 1001 – Batalion Logistyczny" in strona
    assert 'list="cele-wyjazdu"' in strona and "oddelegowanie" in strona
    assert 'action="/app/wnioski/nowy/podsumowanie"' in strona


def test_podsumowanie_przed_zlozeniem_nie_rejestruje_wniosku(klient, broker):
    strona = klient.post("/app/wnioski/nowy/podsumowanie", data=WNIOSEK).text
    assert "Podsumowanie wniosku" in strona and "Złóż wniosek" in strona
    assert "07.12.2026 – 11.12.2026" in strona and "5 dni" in strona and "Rozkaz dzienny nr 215/2026" in strona
    assert liczba_delegacji() == 0 and broker.wyslane == []


def test_podsumowanie_przenosi_stabilny_klucz_do_finalnego_zlozenia(klient, broker):
    pierwsze = klient.post("/app/wnioski/nowy/podsumowanie", data=WNIOSEK).text
    drugie = klient.post("/app/wnioski/nowy/podsumowanie", data=WNIOSEK).text
    klucz_1 = re.search(r'name="klucz_idempotencji" value="([a-f0-9]+)"', pierwsze)[1]
    klucz_2 = re.search(r'name="klucz_idempotencji" value="([a-f0-9]+)"', drugie)[1]
    assert klucz_1 == klucz_2
    assert f'name="klucz_idempotencji" value="{klucz_1}"' in klient.get("/app/wnioski/nowy").text

    dane = {**WNIOSEK, "klucz_idempotencji": klucz_1}
    pierwsza = klient.post("/app/wnioski/nowy", data=dane)
    ponowiona = klient.post("/app/wnioski/nowy", data=dane)

    assert pierwsza.status_code == ponowiona.status_code == 303
    assert pierwsza.headers["location"] == ponowiona.headers["location"]
    assert liczba_delegacji() == 1
    assert len(broker.wyslane) == 1


def test_blad_finalnego_zapisu_pokazuje_ponowienie_i_zachowuje_dane(klient, broker, monkeypatch):
    podsumowanie = klient.post("/app/wnioski/nowy/podsumowanie", data=WNIOSEK).text
    klucz = re.search(r'name="klucz_idempotencji" value="([a-f0-9]+)"', podsumowanie)[1]
    from kwatermistrz.web import strony

    prawdziwy_zapis = strony.zarejestruj_wniosek

    async def przerwany_zapis(*args, **kwargs):
        raise OperationalError("INSERT", {}, Exception("przerwane polaczenie"))

    monkeypatch.setattr(strony, "zarejestruj_wniosek", przerwany_zapis)
    r = klient.post("/app/wnioski/nowy", data={**WNIOSEK, "klucz_idempotencji": klucz})

    assert r.status_code == 503
    assert 'role="alert"' in r.text and "Nie udało się bezpiecznie zapisać wniosku" in r.text
    assert 'value="Toruń"' in r.text and f'value="{klucz}"' in r.text
    assert f'name="csrf" value="{klient.headers["X-CSRF-Token"]}"' in r.text
    assert "Spróbuj ponownie" in r.text and "wersji roboczej" in r.text
    assert liczba_delegacji() == 0 and broker.wyslane == []

    monkeypatch.setattr(strony, "zarejestruj_wniosek", prawdziwy_zapis)
    ponowienie = klient.post("/app/wnioski/nowy", data={**WNIOSEK, "klucz_idempotencji": klucz})
    assert ponowienie.status_code == 303
    assert liczba_delegacji() == 1 and len(broker.wyslane) == 1


def test_konflikt_klucza_w_html_pokazuje_ekran_aplikacji_i_zachowuje_dane(klient, broker):
    podsumowanie = klient.post("/app/wnioski/nowy/podsumowanie", data=WNIOSEK).text
    stary_klucz = re.search(r'name="klucz_idempotencji" value="([a-f0-9]+)"', podsumowanie)[1]
    assert klient.post("/app/wnioski/nowy", data={**WNIOSEK, "klucz_idempotencji": stary_klucz}).status_code == 303

    zmienione = {**WNIOSEK, "miejsce_docelowe": "Gdynia", "klucz_idempotencji": stary_klucz}
    konflikt = klient.post("/app/wnioski/nowy", data=zmienione)

    assert konflikt.status_code == 409
    assert konflikt.headers["content-type"].startswith("text/html")
    assert 'role="alert"' in konflikt.text and "Nie można ponowić złożenia z tym samym kluczem" in konflikt.text
    assert "nową wersję roboczą" in konflikt.text
    assert 'value="Gdynia"' in konflikt.text
    assert f'name="csrf" value="{klient.headers["X-CSRF-Token"]}"' in konflikt.text
    nowy_klucz = re.search(r'name="klucz_idempotencji" value="([a-f0-9]+)"', konflikt.text)[1]
    assert nowy_klucz != stary_klucz

    wznowienie = klient.get("/app/wnioski/nowy").text
    assert 'value="Gdynia"' in wznowienie and f'value="{nowy_klucz}"' in wznowienie
    assert liczba_delegacji() == 1 and len(broker.wyslane) == 1


def test_html_odrzuca_klucz_dluzszy_niz_kolumna_bazy(klient, broker):
    r = klient.post("/app/wnioski/nowy", data={**WNIOSEK, "klucz_idempotencji": "x" * 65})
    assert r.status_code == 422
    assert liczba_delegacji() == 0 and broker.wyslane == []


def test_niekompletne_dane_wracaja_do_formularza_z_bledami(klient):
    dane = {**WNIOSEK, "cel_wyjazdu": "", "data_powrotu": "2026-12-01"}
    strona = klient.post("/app/wnioski/nowy/podsumowanie", data=dane).text
    assert "Wniosku nie można jeszcze złożyć" in strona
    assert "Uzupełnij cel wyjazdu" in strona and "Data powrotu nie może być wcześniejsza" in strona
    assert 'value="Toruń"' in strona and 'aria-invalid="true"' in strona
    assert liczba_delegacji() == 0


def test_popraw_dane_wraca_do_formularza_z_wpisanymi_wartosciami(klient):
    strona = klient.post("/app/wnioski/nowy/podsumowanie?popraw=1", data=WNIOSEK).text
    assert 'id="formularz-wniosku"' in strona and 'value="Rozkaz dzienny nr 215/2026"' in strona
    assert "Wniosku nie można jeszcze złożyć" not in strona


def test_przedsiewziecie_uzupelnia_puste_pola_w_podsumowaniu(klient):
    dane = {"id_przedsiewziecia": "PRZ-01", "podstawa_numer_rozkazu": "R 1/2026", "podstawa_data_rozkazu": "2026-11-10"}
    strona = klient.post("/app/wnioski/nowy/podsumowanie", data=dane).text
    assert "Podsumowanie wniosku" in strona and "Toruń" in strona and "Szkolenie z logistyki wojskowej" in strona


def test_pojazd_prywatny_bez_danych_pojazdu_s241(klient):
    """S22IT1S0P2-241: pojazd prywatny bez numeru rejestracyjnego i pojemności silnika – zwrot 1,15 zł/km."""
    dane = {**WNIOSEK, "srodek_transportu": "samochód prywatny"}
    strona = klient.post("/app/wnioski/nowy/podsumowanie", data=dane).text
    assert "Podsumowanie wniosku" in strona and "Uzupełnij numer rejestracyjny" not in strona
    formularz = klient.get("/app/wnioski/nowy").text
    assert 'name="nr_rejestracyjny"' not in formularz and "1,15 zł za każdy przejechany km" in formularz

    r = klient.post("/app/wnioski/nowy", data=dane)
    assert r.status_code == 303
    with sesja() as s:
        d = s.scalar(select(Delegacja))
        assert d.dane_wniosku["dane_transportu"] == {}


def test_potwierdzenie_zlozenia_wniosku(klient):
    r = klient.post("/app/wnioski/nowy", data=WNIOSEK)
    strona = klient.get(r.headers["location"]).text
    assert "Wniosek przyjęty" in strona and "status „złożony”" in strona


# ---------------------------------------------------------------- S22IT1S0P2-222: podpowiedzi AI do celu wyjazdu


def wlacz_podpowiedzi(monkeypatch, *odpowiedzi):
    monkeypatch.setattr(settings, "podpowiedzi_ai_wlaczone", True)
    model = KlientTestowy(*odpowiedzi)
    ai.ustaw_klienta(model)
    return model


def test_podpowiedzi_sa_domyslnie_wylaczone_i_endpoint_nie_wola_modelu(klient, monkeypatch):
    monkeypatch.setattr(settings, "podpowiedzi_ai_wlaczone", False)
    model = KlientTestowy({"podpowiedzi": ["Nie powinna się pojawić"], "pewnosc": 1})
    ai.ustaw_klienta(model)

    assert "Poproś AI o podpowiedzi" not in klient.get("/app/wnioski/nowy").text
    odpowiedz = klient.post(
        "/app/wnioski/nowy/podpowiedzi-celu",
        data={"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": "szkolenie"},
    )

    assert odpowiedz.status_code == 404
    assert model.zapytania == []


def test_model_dostaje_tylko_cel_i_kontekst_przedsiewziecia_a_formularz_pokazuje_dwie_podpowiedzi(
    klient, broker, monkeypatch
):
    model = wlacz_podpowiedzi(
        monkeypatch,
        {
            "podpowiedzi": [
                "Udział w szkoleniu z logistyki wojskowej w celu podniesienia kwalifikacji.",
                "Realizacja programu szkolenia z logistyki wojskowej w Toruniu.",
            ],
            "pewnosc": 0.9,
        },
    )

    formularz = klient.get("/app/wnioski/nowy").text
    assert "Poproś AI o podpowiedzi" in formularz
    assert "Numery dokumentów, telefony i e-maile ukryjemy, nie wpisuj nazwisk" in formularz
    assert "zanonimizowany opis celu" not in formularz
    assert 'hx-target="#podpowiedzi-celu"' in formularz
    assert 'id="podpowiedzi-celu"' in formularz and 'aria-live="polite"' in formularz

    odpowiedz = klient.post(
        "/app/wnioski/nowy/podpowiedzi-celu",
        data={"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": "szkolenie logistyczne"},
    )

    assert odpowiedz.status_code == 200
    assert odpowiedz.text.count('class="podpowiedz-celu') == 2
    assert odpowiedz.text.count('type="button"') == 2
    assert "Udział w szkoleniu" in odpowiedz.text and "Realizacja programu" in odpowiedz.text
    assert model.zapytania[0]["dane"] == {
        "cel_wyjazdu": "szkolenie logistyczne",
        "przedsiewziecie": {
            "nazwa": "Szkolenie z logistyki wojskowej",
            "miejscowosc": "Toruń",
            "data_rozpoczecia": "2026-12-07",
            "data_zakonczenia": "2026-12-11",
        },
    }
    assert liczba_delegacji() == 0 and broker.wyslane == []


def test_podpowiedzi_anonimizuja_dane_osobowe_z_wolnego_tekstu(klient, monkeypatch):
    model = wlacz_podpowiedzi(monkeypatch, {"podpowiedzi": [], "pewnosc": 0.8})
    cel = "Kontakt jan@example.com, tel. +48 500 600 700, PESEL 44051401458, dokument ABC123456."

    klient.post(
        "/app/wnioski/nowy/podpowiedzi-celu",
        data={"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": cel},
    )

    wyslany = model.zapytania[0]["dane"]["cel_wyjazdu"]
    for wartosc in ("jan@example.com", "500 600 700", "44051401458", "ABC123456"):
        assert wartosc not in wyslany


@pytest.mark.parametrize(
    "odpowiedz_modelu",
    [
        {"podpowiedzi": "to nie jest lista", "pewnosc": 0.8},
        {"podpowiedzi": ["jeden", "dwa", "trzy"], "pewnosc": 0.8},
        {"podpowiedzi": ["x" * 501], "pewnosc": 0.8},
        {"podpowiedzi": ["poprawna", 7], "pewnosc": 0.8},
    ],
)
def test_bledna_odpowiedz_modelu_jest_odrzucana_bez_zmiany_formularza(klient, monkeypatch, odpowiedz_modelu):
    wlacz_podpowiedzi(monkeypatch, odpowiedz_modelu)

    odpowiedz = klient.post(
        "/app/wnioski/nowy/podpowiedzi-celu",
        data={"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": "Mój własny opis celu"},
    )

    assert odpowiedz.status_code == 200
    assert "Nie udało się przygotować podpowiedzi" in odpowiedz.text
    assert 'name="cel_wyjazdu"' not in odpowiedz.text


@pytest.mark.parametrize(
    ("odpowiedz_modelu", "komunikat"),
    [
        ({"podpowiedzi": [], "pewnosc": 0.8}, "Model nie znalazł trafnej podpowiedzi"),
        (BladModelu("APITimeoutError"), "Podpowiedzi są teraz niedostępne"),
    ],
)
def test_brak_podpowiedzi_lub_awaria_nie_blokuje_formularza(klient, monkeypatch, odpowiedz_modelu, komunikat):
    wlacz_podpowiedzi(monkeypatch, odpowiedz_modelu)

    odpowiedz = klient.post(
        "/app/wnioski/nowy/podpowiedzi-celu",
        data={"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": "Mój własny opis celu"},
    )

    assert odpowiedz.status_code == 200
    assert komunikat in odpowiedz.text and "Możesz kontynuować z własnym opisem" in odpowiedz.text


@pytest.mark.parametrize(
    "dane",
    [
        {"id_przedsiewziecia": "", "cel_wyjazdu": "szkolenie"},
        {"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": ""},
        {"id_przedsiewziecia": "NIE-ISTNIEJE", "cel_wyjazdu": "szkolenie"},
    ],
)
def test_brak_wymaganego_kontekstu_nie_wola_modelu(klient, monkeypatch, dane):
    model = wlacz_podpowiedzi(monkeypatch, {"podpowiedzi": ["tekst"], "pewnosc": 0.8})

    odpowiedz = klient.post("/app/wnioski/nowy/podpowiedzi-celu", data=dane)

    assert odpowiedz.status_code == 422
    assert "Wybierz przedsięwzięcie i wpisz cel wyjazdu" in odpowiedz.text
    assert model.zapytania == []


def test_podpowiedz_jest_escapowana_i_wybor_nie_wysyla_formularza(klient, monkeypatch):
    wlacz_podpowiedzi(monkeypatch, {"podpowiedzi": ["<script>alert('x')</script>"], "pewnosc": 0.8})

    odpowiedz = klient.post(
        "/app/wnioski/nowy/podpowiedzi-celu",
        data={"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": "szkolenie"},
    )

    assert "<script>alert" not in odpowiedz.text
    assert "&lt;script&gt;alert" in odpowiedz.text
    assert 'type="button"' in odpowiedz.text
    formularz = klient.get("/app/wnioski/nowy").text
    assert "cel.value = przycisk.dataset.podpowiedz" in formularz


def test_podpowiedzi_wymagaja_logowania_i_poprawnego_csrf(klient, monkeypatch):
    wlacz_podpowiedzi(monkeypatch, {"podpowiedzi": [], "pewnosc": 0.8})
    dane = {"id_przedsiewziecia": "PRZ-01", "cel_wyjazdu": "szkolenie"}

    with TestClient(app, follow_redirects=False) as niezalogowany:
        odpowiedz = niezalogowany.post("/app/wnioski/nowy/podpowiedzi-celu", data=dane)
    assert odpowiedz.status_code == 303 and odpowiedz.headers["location"] == "/app/logowanie"

    klient.headers["X-CSRF-Token"] = "niepoprawny-token"
    odpowiedz = klient.post("/app/wnioski/nowy/podpowiedzi-celu", data=dane)
    assert odpowiedz.status_code == 403
