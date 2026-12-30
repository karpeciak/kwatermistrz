"""Konfiguracja z zmiennych środowiskowych (lokalnie: plik .env, w Azure: ustawienia Container Apps)."""

from decimal import Decimal
from secrets import token_hex

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://kwatermistrz:kwatermistrz@localhost:5432/kwatermistrz"
    amqp_url: str = "amqp://guest:guest@localhost:5672/"
    exchange: str = "kwatermistrz"
    polacz_broker: bool = True
    # Publiczne API dla niewielkiego ruchu. Przy większym ruchu ustaw własną instancję Photon.
    photon_url: str = "https://photon.komoot.io/api/"
    # W Azure ustaw SESSION_SECRET, aby sesje przetrwały restart i działały między replikami.
    session_secret: SecretStr = Field(default_factory=lambda: SecretStr(token_hex(32)))

    # S22IT1S0P2-13: termin na decyzję przełożonego i dodatkowy termin po przypomnieniu
    termin_decyzji_godz: float = 48
    termin_po_przypomnieniu_godz: float = 24
    interwal_kontroli_terminow_s: float = 60

    # Liczba prób obsługi komunikatu, zanim operacja zostanie uznana za nieudaną
    max_prob: int = 3

    klucz_api_transportu: SecretStr | None = None
    klucz_api_zakwaterowania: SecretStr | None = None
    klucz_api_organizatora: SecretStr | None = None

    # S22IT1S0P2-198: warstwa AI agentów (Azure AI Foundry). Bez WLACZ_AI=true albo bez klucza agenci
    # decydują wyłącznie według reguł – brak konfiguracji nie zatrzymuje obsługi delegacji.
    wlacz_ai: bool = False
    podpowiedzi_ai_wlaczone: bool = False  # S22IT1S0P2-222: osobny przełącznik podpowiedzi w formularzu
    adres_api_modelu: str | None = None
    klucz_api_modelu: SecretStr | None = None
    model_ai: str = "gpt-41-mini"  # nazwa wdrożenia w Foundry, nie nazwa modelu
    wersja_api_modelu: str = "2024-10-21"
    limit_czasu_modelu_s: float = 10
    dzienny_limit_wywolan_modelu: int = Field(default=100, ge=0)
    koszt_modelu_za_milion_tokenow: Decimal = Field(default=Decimal("0"), ge=0)

    # S22IT1S0P2-229: Otwarte Dane Kolejowe PKP PLK (klucz w nagłówku X-API-Key, w Azure sekret klucz-api-plk)
    plk_api_url: str = "https://pdp-api.plk-sa.pl"
    klucz_api_plk: SecretStr | None = None
    klucz_api_liteapi: SecretStr | None = None
    # S22IT1S0P2-247: ceny biletów PKP Intercity z e-IC (bez klucza). Domyślnie wyłączone – koszt ze stawki za km;
    # na produkcji włącza PO po sprawdzeniu regulaminu serwisu (CENY_EIC=true)
    ceny_eic: bool = False


settings = Settings()
