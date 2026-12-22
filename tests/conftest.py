import os
import tempfile
from pathlib import Path

# Testy używają SQLite i atrapy brokera – nie potrzebują PostgreSQL ani RabbitMQ
_baza = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_baza.as_posix()}"
os.environ["POLACZ_BROKER"] = "false"
# S22IT1S0P2-198: testy nigdy nie wołają prawdziwego modelu, nawet gdy lokalny .env ma WLACZ_AI=true i klucz
os.environ["WLACZ_AI"] = "false"
os.environ["PODPOWIEDZI_AI_WLACZONE"] = "false"

import pytest  # noqa: E402

from kwatermistrz import models  # noqa: E402, F401
from kwatermistrz.db import Base, engine, migruj, sesja  # noqa: E402
from kwatermistrz.messaging import Komunikat  # noqa: E402
from kwatermistrz.seed import zaladuj_dane_poczatkowe  # noqa: E402


class AtrapaBrokera:
    def __init__(self) -> None:
        self.wyslane: list[Komunikat] = []
        self.ponowienia: list[tuple[str, Komunikat]] = []

    async def publikuj(self, k: Komunikat) -> None:
        self.wyslane.append(k)

    async def do_kolejki(self, kolejka: str, k: Komunikat) -> None:
        self.ponowienia.append((kolejka, k))

    def typy(self) -> list[str]:
        return [k.typ for k in self.wyslane]

    async def dostarczaj(self, agenci) -> None:
        """Rozsyła wysłane komunikaty do agentów, jak zrobiłby to RabbitMQ, aż kolejka się opróżni."""
        mapa: dict[str, list] = {}
        for agent in agenci:
            for typ, (funkcja, operacja) in agent.obslugi().items():
                mapa.setdefault(typ, []).append((agent, funkcja, operacja))
        while self.wyslane:
            k = self.wyslane.pop(0)
            for agent, funkcja, operacja in mapa.get(k.typ, []):
                await agent.wykonaj(k, funkcja, operacja)


@pytest.fixture(autouse=True)
def baza():
    Base.metadata.drop_all(engine)
    with engine.begin() as polaczenie:
        polaczenie.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
    migruj()  # baza testowa powstaje tymi samymi migracjami co w Azure
    with sesja() as s:
        zaladuj_dane_poczatkowe(s)


@pytest.fixture
def bez_tabeli_odleglosci():
    """Pusta tabela odległości miast – test sprawdza szacunek z usługi mapowej (linia prosta × współczynnik)."""
    from kwatermistrz.models import OdlegloscMiast

    with sesja() as s:
        s.query(OdlegloscMiast).delete()


@pytest.fixture(autouse=True)
def bez_modelu_ai():
    """Po każdym teście warstwa AI wraca do konfiguracji (w testach: wyłączona)."""
    from kwatermistrz import ai

    yield
    ai.przywroc_klienta()


@pytest.fixture
def broker() -> AtrapaBrokera:
    return AtrapaBrokera()


@pytest.fixture
def naglowki_integracji(monkeypatch):
    from pydantic import SecretStr

    from kwatermistrz.config import settings

    naglowki = {}
    for usluga in ("transport", "zakwaterowanie", "organizator"):
        klucz = f"klucz-testowy-{usluga}"
        pole = {"transport": "transportu", "zakwaterowanie": "zakwaterowania", "organizator": "organizatora"}[usluga]
        monkeypatch.setattr(settings, f"klucz_api_{pole}", SecretStr(klucz))
        naglowki[usluga] = {"X-API-Key": klucz}
    return naglowki


@pytest.fixture(autouse=True)
def bez_zewnetrznego_api(monkeypatch):
    """Testy nie mogą przez przypadek wysłać zapytania do Photon/OpenStreetMap ani rozkładu PKP PLK."""

    def zabronione(*args, **kwargs):
        raise AssertionError("Zewnętrzne API w teście: podmień wyszukiwanie miejscowości lub transport HTTP")

    monkeypatch.setattr("kwatermistrz.miejscowosci.urlopen", zabronione)
    # S22IT1S0P2-229: testy i CI wyłącznie na atrapie API PKP PLK – bez sieci i bez klucza
    monkeypatch.setattr("kwatermistrz.rozklad_plk.urlopen", zabronione)
    # S22IT1S0P2-239: współrzędne miejscowości z danych przykładowych zamiast Photon
    monkeypatch.setattr("kwatermistrz.odleglosci.wspolrzedne_miejscowosci", atrapa_wspolrzednych)
    # S22IT1S0P2-247: ceny e-IC – domyślnie wyłączone; testy cen włączają je z atrapą transportu HTTP
    from kwatermistrz import ceny_eic
    from kwatermistrz.config import settings

    monkeypatch.setattr(settings, "ceny_eic", False)
    ceny_eic.wyczysc_bufor()


# Przybliżone współrzędne (szerokość, długość) miejscowości z danych przykładowych – atrapa Photon (S22IT1S0P2-239)
WSPOLRZEDNE = {
    "warszawa": (52.2297, 21.0122),
    "toruń": (53.0138, 18.5984),
    "zegrze": (52.4645, 21.0303),
    "kraków": (50.0647, 19.945),
    "bydgoszcz": (53.1235, 18.0084),
    "gdańsk": (54.352, 18.6466),
}


def atrapa_wspolrzednych(nazwa: str) -> tuple[float, float]:
    from kwatermistrz.miejscowosci import BladMiejscowosci

    try:
        return WSPOLRZEDNE[" ".join(nazwa.split()).casefold()]
    except KeyError:
        raise BladMiejscowosci(f"Usługa mapowa nie zna miejscowości „{nazwa}”.") from None
