import pytest
from fastapi.testclient import TestClient

from kwatermistrz.api.main import app
from kwatermistrz.api.zaleznosci import get_broker
from kwatermistrz.config import settings


@pytest.mark.parametrize(
    ("url", "dane", "usluga"),
    [
        ("/delegacje/NIE-MA/przejazdy/1/odwolanie", {"przyczyna": "Awaria"}, "transport"),
        (
            "/przedsiewziecia/NIE-MA/termin",
            {"data_rozpoczecia": "2030-03-01", "data_zakonczenia": "2030-03-03"},
            "organizator",
        ),
        (
            "/zmiany-uslug",
            {"usluga": "transport", "rodzaj": "odwołanie", "id_polaczenia": "NIE-MA", "data": "2030-03-01"},
            "transport",
        ),
        (
            "/zmiany-uslug",
            {"usluga": "zakwaterowanie", "rodzaj": "brak dostępności", "id_obiektu": "NIE-MA", "data": "2030-03-01"},
            "zakwaterowanie",
        ),
    ],
)
def test_integracja_wymaga_wlasciwego_klucza(url, dane, usluga, naglowki_integracji, broker, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_broker, lambda: broker)
    with TestClient(app) as klient:
        for naglowki in (
            {},
            {"X-API-Key": "nieprawidlowy"},
            *(naglowek for nazwa, naglowek in naglowki_integracji.items() if nazwa != usluga),
        ):
            assert klient.post(url, json=dane, headers=naglowki).status_code == 401
            assert not broker.wyslane
        assert klient.post(url, json=dane, headers=naglowki_integracji[usluga]).status_code == 404


def test_brak_konfiguracji_blokuje_integracje(naglowki_integracji, broker, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_broker, lambda: broker)
    monkeypatch.setattr(settings, "klucz_api_transportu", None)
    with TestClient(app) as klient:
        odp = klient.post(
            "/delegacje/NIE-MA/przejazdy/1/odwolanie",
            json={"przyczyna": "Awaria"},
            headers=naglowki_integracji["transport"],
        )
    assert odp.status_code == 401
    assert not broker.wyslane
