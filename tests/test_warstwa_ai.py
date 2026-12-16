"""S22IT1S0P2-198: warstwa AI dla agentów z powrotem do reguł przy awarii."""

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pomoc_ai import WERSJA_TESTOWA, KlientTestowy
from pydantic import SecretStr
from sqlalchemy import select

from kwatermistrz import ai
from kwatermistrz.agents import AGENCI
from kwatermistrz.api.main import app
from kwatermistrz.audit import Decyzja
from kwatermistrz.config import settings
from kwatermistrz.db import sesja
from kwatermistrz.messaging import Komunikat
from kwatermistrz.models import LogDecyzji, LogOperacji

KLUCZ = "tajny-klucz-123"
INSTRUKCJA = "Uzasadnij wybór przejazdu."
DANE = {"trasa": "Warszawa – Kraków", "warianty": 3}


def regulowa() -> Decyzja:
    return Decyzja(typ="Wybór przejazdu", wybrany_wariant="IC 1234", uzasadnienie="Najtańszy terminowy kurs.")


def z_uzasadnieniem(odp: dict, d: Decyzja) -> Decyzja:
    tekst = odp["uzasadnienie"]
    if not isinstance(tekst, str) or not tekst.strip():
        raise ValueError("puste uzasadnienie")
    return Decyzja(**{**d.__dict__, "uzasadnienie": tekst.strip()})


@pytest.fixture
def konfiguracja(monkeypatch):
    def ustaw(wlacz=True, adres="https://kwatermistrz.example/", klucz=KLUCZ):
        monkeypatch.setattr(settings, "wlacz_ai", wlacz)
        monkeypatch.setattr(settings, "adres_api_modelu", adres)
        monkeypatch.setattr(settings, "klucz_api_modelu", SecretStr(klucz) if klucz is not None else None)
        ai.przywroc_klienta()

    return ustaw


# ---------------------------------------------------------------- włączanie i wyłączanie warstwy


def test_w_testach_warstwa_jest_wylaczona():
    assert settings.wlacz_ai is False
    assert ai.stan_warstwy() == "wyłączona"
    assert ai.klient_modelu() is None


@pytest.mark.parametrize(
    ("wlacz", "adres", "klucz", "stan"),
    [
        (False, "https://kwatermistrz.example/", KLUCZ, "wyłączona"),
        (True, None, KLUCZ, "brak konfiguracji"),
        (True, "https://kwatermistrz.example/", None, "brak konfiguracji"),
        (True, "https://kwatermistrz.example/", "  ", "brak konfiguracji"),
    ],
)
def test_bez_wlaczenia_lub_konfiguracji_agent_decyduje_wedlug_regul(konfiguracja, wlacz, adres, klucz, stan):
    konfiguracja(wlacz=wlacz, adres=adres, klucz=klucz)
    assert ai.stan_warstwy() == stan
    assert ai.klient_modelu() is None
    assert ai.decyzja_z_ai(regulowa(), INSTRUKCJA, DANE, z_uzasadnieniem) == regulowa()
    assert ai.sprawdz_polaczenie() == (False, stan)


def test_wlaczona_warstwa_tworzy_klienta_azure_z_nazwa_wdrozenia(konfiguracja):
    konfiguracja()
    klient = ai.klient_modelu()
    assert isinstance(klient, ai.KlientAzure)
    assert klient.wdrozenie == settings.model_ai == "gpt-41-mini"
    assert ai.klient_modelu() is klient  # jeden klient na proces
    assert ai.stan_warstwy() == "włączona"


def test_health_pokazuje_stan_warstwy_bez_klucza(konfiguracja):
    with TestClient(app) as klient:
        assert klient.get("/health").json()["ai"] == "wyłączona"
        konfiguracja()
        odp = klient.get("/health")
    assert odp.json()["ai"] == "włączona"
    assert KLUCZ not in odp.text


# ---------------------------------------------------------------- decyzja modelu


def test_poprawna_odpowiedz_daje_decyzje_modelu_z_wersja_i_pewnoscia():
    model = KlientTestowy({"uzasadnienie": "Kurs zdąży przed zbiórką i jest najtańszy.", "pewnosc": 0.9})
    ai.ustaw_klienta(model)
    d = ai.decyzja_z_ai(regulowa(), INSTRUKCJA, DANE, z_uzasadnieniem)
    assert d.rodzaj == "Probabilistyczna"
    assert d.pewnosc == 0.9
    assert d.wersja_modelu == WERSJA_TESTOWA
    assert d.wybrany_wariant == "IC 1234"  # wariant wskazały reguły, model go uzasadnia
    assert d.uzasadnienie == "Kurs zdąży przed zbiórką i jest najtańszy."
    assert d.wymaga_zatwierdzenia is False
    assert model.zapytania == [{"instrukcja": INSTRUKCJA, "dane": DANE, "max_tokens": 300}]


def test_niska_pewnosc_modelu_wymaga_zatwierdzenia_czlowieka():
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": "Nie jestem pewny.", "pewnosc": 0.5}))
    d = ai.decyzja_z_ai(regulowa(), INSTRUKCJA, DANE, z_uzasadnieniem)
    assert d.rodzaj == "Probabilistyczna"
    assert d.wymaga_zatwierdzenia is True


@pytest.mark.parametrize(
    ("odpowiedz", "powod"),
    [
        (ai.BladModelu("APITimeoutError"), "model niedostępny – APITimeoutError"),
        (ai.BladModelu("RateLimitError (HTTP 429)"), "model niedostępny – RateLimitError (HTTP 429)"),
        ({"uzasadnienie": "Bez pewności."}, "brak pewności"),
        ({"uzasadnienie": "Za pewny.", "pewnosc": 1.5}, "pewność spoza zakresu"),
        ({"uzasadnienie": "Tekst.", "pewnosc": "0.9"}, "brak pewności"),
        ({"pewnosc": 0.9}, "niekompletna odpowiedź (KeyError)"),
        ({"uzasadnienie": "  ", "pewnosc": 0.9}, "puste uzasadnienie"),
    ],
)
def test_awaria_lub_zla_odpowiedz_modelu_wraca_do_regul(odpowiedz, powod):
    ai.ustaw_klienta(KlientTestowy(odpowiedz))
    d = ai.decyzja_z_ai(regulowa(), INSTRUKCJA, DANE, z_uzasadnieniem)
    assert d.rodzaj == "Regułowa"
    assert d.wersja_modelu is None
    assert d.wybrany_wariant == "IC 1234"
    assert d.uzasadnienie.startswith("Najtańszy terminowy kurs.")
    assert powod in d.uzasadnienie
    assert "decyzja według reguł" in d.uzasadnienie


def test_sprawdzenie_polaczenia_potwierdza_gotowosc_albo_blad():
    ai.ustaw_klienta(KlientTestowy({"gotowy": True, "pewnosc": 1}))
    assert ai.sprawdz_polaczenie() == (True, f"gotowa (model {WERSJA_TESTOWA})")
    ai.ustaw_klienta(KlientTestowy(ai.BladModelu("AuthenticationError (HTTP 401)")))
    assert ai.sprawdz_polaczenie() == (False, "błąd połączenia: AuthenticationError (HTTP 401)")


# ---------------------------------------------------------------- klient Azure (SDK podstawione atrapą)


class SdkTestowe:
    """Atrapa `AzureOpenAI`: zwraca przygotowaną treść albo zgłasza wyjątek."""

    def __init__(self, tresc: str | None = None, wyjatek: Exception | None = None) -> None:
        self.wywolania: list[dict] = []

        def create(**kwargs):
            self.wywolania.append(kwargs)
            if wyjatek:
                raise wyjatek
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=tresc))],
                model="gpt-4.1-mini-2025-04-14",
                usage=SimpleNamespace(total_tokens=57),
            )

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


def klient_azure(sdk) -> ai.KlientAzure:
    return ai.KlientAzure(adres="https://x", klucz=KLUCZ, wdrozenie="gpt-41-mini", sdk=sdk)


def test_klient_azure_wysyla_wdrozenie_json_i_dane_i_czyta_odpowiedz():
    sdk = SdkTestowe('{"uzasadnienie": "OK", "pewnosc": 0.8}')
    odp = klient_azure(sdk).zapytaj(INSTRUKCJA, DANE, max_tokens=150)
    assert odp == ai.OdpowiedzModelu({"uzasadnienie": "OK", "pewnosc": 0.8}, "gpt-4.1-mini-2025-04-14", 57)
    (wywolanie,) = sdk.wywolania
    assert wywolanie["model"] == "gpt-41-mini"  # nazwa wdrożenia, nie modelu
    assert wywolanie["max_tokens"] == 150
    assert wywolanie["response_format"] == {"type": "json_object"}
    system, uzytkownik = wywolanie["messages"]
    assert system["content"].startswith(INSTRUKCJA) and "JSON" in system["content"]
    assert json.loads(uzytkownik["content"]) == DANE


@pytest.mark.parametrize("tresc", ["to nie jest JSON", "[1, 2]", None])
def test_klient_azure_odrzuca_odpowiedz_inna_niz_obiekt_json(tresc):
    with pytest.raises(ai.BladModelu):
        klient_azure(SdkTestowe(tresc)).zapytaj(INSTRUKCJA, DANE)


class BladUslugi(Exception):
    status_code = 429


def test_klucz_i_tresc_bledu_uslugi_nie_trafiaja_do_logu_ani_decyzji(caplog):
    sdk = SdkTestowe(wyjatek=BladUslugi(f"Too many requests for key {KLUCZ}: {DANE}"))
    ai.ustaw_klienta(klient_azure(sdk))
    with caplog.at_level(logging.DEBUG):
        d = ai.decyzja_z_ai(regulowa(), INSTRUKCJA, DANE, z_uzasadnieniem)
    assert d.rodzaj == "Regułowa"
    assert "BladUslugi (HTTP 429)" in d.uzasadnienie
    for tekst in (caplog.text, d.uzasadnienie):
        assert KLUCZ not in tekst
        assert "Warszawa" not in tekst


# ---------------------------------------------------------------- zapis w logu decyzji


def test_log_decyzji_rozroznia_model_i_reguly_oraz_zapisuje_wersje_modelu(broker):
    agent = AGENCI["transport"](broker)
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": "Uzasadnienie modelu.", "pewnosc": 0.6}, ai.BladModelu("Timeout")))

    def obsluga(s, k, ktx):
        ktx.decyzja(ai.decyzja_z_ai(regulowa(), INSTRUKCJA, DANE, z_uzasadnieniem))  # odpowiedź modelu
        ktx.decyzja(ai.decyzja_z_ai(regulowa(), INSTRUKCJA, DANE, z_uzasadnieniem))  # awaria → reguły

    asyncio.run(agent.wykonaj(Komunikat(typ="test.ai"), obsluga, "Test warstwy AI"))

    with sesja() as s:
        op = s.scalars(select(LogOperacji).where(LogOperacji.operacja == "Test warstwy AI")).one()
        assert op.wynik == "Sukces"  # awaria modelu nie przerywa obsługi
        model, reguly = s.scalars(
            select(LogDecyzji).where(LogDecyzji.id_operacji == op.id_operacji).order_by(LogDecyzji.id_decyzji)
        ).all()
    assert (model.rodzaj_decyzji, model.wersja_modelu, model.pewnosc) == ("Probabilistyczna", WERSJA_TESTOWA, 0.6)
    assert model.wymaga_zatwierdzenia is True
    assert (reguly.rodzaj_decyzji, reguly.wersja_modelu) == ("Regułowa", agent.wersja_modelu)
    assert "decyzja według reguł" in reguly.uzasadnienie
