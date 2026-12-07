"""S22IT1S0P2-125: API i formularz rejestracji przedsięwzięcia."""

from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf
from pydantic import ValidationError

from kwatermistrz.api.main import app
from kwatermistrz.api.przedsiewziecia import PrzedsiewziecieIn
from kwatermistrz.db import sesja, teraz_lokalnie
from kwatermistrz.models import Przedsiewziecie

DZIEN = teraz_lokalnie().date() + timedelta(days=90)
DANE = {
    "nazwa": "Szkolenie logistyczne 2027",
    "miejscowosc": "Kraków",
    "data_rozpoczecia": DZIEN.isoformat(),
    "data_zakonczenia": (DZIEN + timedelta(days=3)).isoformat(),
    "godzina_rozpoczecia": "08:30",
}


def test_api_rejestruje_i_pokazuje_przedsiewziecie_we_wniosku():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        odp = klient.post("/przedsiewziecia", json=DANE)
        assert odp.status_code == 201
        identyfikator = odp.json()["id_przedsiewziecia"]
        assert identyfikator.startswith("PRZ-")
        assert any(p["id_przedsiewziecia"] == identyfikator for p in klient.get("/przedsiewziecia").json())
        assert identyfikator in klient.get("/app/wnioski/nowy").text
    with sesja() as s:
        assert s.get(Przedsiewziecie, identyfikator).godzina_rozpoczecia.strftime("%H:%M") == "08:30"


def test_api_walidacja_i_duplikaty():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        assert klient.post("/przedsiewziecia", json={**DANE, "nazwa": " "}).status_code == 422
        assert (
            klient.post(
                "/przedsiewziecia", json={**DANE, "data_zakonczenia": (DZIEN - timedelta(days=1)).isoformat()}
            ).status_code
            == 422
        )
        assert klient.post("/przedsiewziecia", json=DANE).status_code == 201
        assert klient.post("/przedsiewziecia", json={**DANE, "nazwa": "SZKOLENIE LOGISTYCZNE 2027"}).status_code == 409


def test_uprawnienia_i_csrf():
    with TestClient(app, follow_redirects=False) as klient:
        assert klient.get("/przedsiewziecia").status_code == 401
        zaloguj_z_csrf(klient, "ZOL-003")
        assert klient.get("/przedsiewziecia").status_code == 200
        assert klient.post("/przedsiewziecia", json=DANE).status_code == 403
        assert "Zarejestruj przedsięwzięcie" not in klient.get("/app/przedsiewziecia").text
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        assert klient.post("/przedsiewziecia", json=DANE, headers={"X-CSRF-Token": "zly"}).status_code == 403


def test_formularz_podsumowanie_potwierdzenie_i_ponowienie():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        formularz = {**DANE, "csrf": klient.headers["X-CSRF-Token"]}
        podglad = klient.post("/app/przedsiewziecia/podsumowanie", data=formularz)
        assert podglad.status_code == 200
        assert "Potwierdź rejestrację" in podglad.text
        assert "Szkolenie logistyczne 2027" in podglad.text
        zapis = klient.post("/app/przedsiewziecia", data=formularz)
        assert zapis.status_code == 303
        assert "Szkolenie logistyczne 2027" in klient.get("/app/przedsiewziecia").text
        duplikat = klient.post("/app/przedsiewziecia", data=formularz)
        assert duplikat.status_code == 409
        assert "już istnieje" in duplikat.text


def test_bug_07_odrzuca_przeszle_przedsiewziecie_w_api_i_formularzu():
    stare = {
        **DANE,
        "data_rozpoczecia": (DZIEN - timedelta(days=91)).isoformat(),
        "data_zakonczenia": (DZIEN - timedelta(days=88)).isoformat(),
    }
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        assert klient.post("/przedsiewziecia", json=stare).status_code == 422
        formularz = {**stare, "csrf": klient.headers["X-CSRF-Token"]}
        assert klient.post("/app/przedsiewziecia/podsumowanie", data=formularz).status_code == 422
        assert klient.post("/app/przedsiewziecia", data=formularz).status_code == 422


def test_bug_07_walidacja_stosuje_date_lokalna_polska(monkeypatch):
    dzis_lokalnie = DZIEN + timedelta(days=1)
    monkeypatch.setattr(
        "kwatermistrz.api.przedsiewziecia.teraz_lokalnie",
        lambda: datetime.combine(dzis_lokalnie, time(0, 30)),
    )
    wczoraj = {
        **DANE,
        "data_rozpoczecia": (dzis_lokalnie - timedelta(days=1)).isoformat(),
        "data_zakonczenia": dzis_lokalnie.isoformat(),
    }
    with pytest.raises(ValidationError):
        PrzedsiewziecieIn.model_validate(wczoraj)
    PrzedsiewziecieIn.model_validate({**wczoraj, "data_rozpoczecia": dzis_lokalnie.isoformat()})


def test_bug_08_wykrywa_duplikat_z_polskimi_wielkimi_literami():
    dane = {**DANE, "nazwa": "Ćwiczenie Łączności", "miejscowosc": "Łódź"}
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        assert klient.post("/przedsiewziecia", json=dane).status_code == 201
        wariant = {**dane, "nazwa": "ĆWICZENIE ŁĄCZNOŚCI", "miejscowosc": "ŁÓDŹ"}
        assert klient.post("/przedsiewziecia", json=wariant).status_code == 409
        assert (
            klient.post("/app/przedsiewziecia", data={**wariant, "csrf": klient.headers["X-CSRF-Token"]}).status_code
            == 409
        )


def test_bug_09_godzina_w_podsumowaniu_i_na_liscie_bez_sekund():
    with TestClient(app, follow_redirects=False) as klient:
        zaloguj_z_csrf(klient, "DEMO-KWATERMISTRZ")
        formularz = {**DANE, "godzina_rozpoczecia": "09:00", "csrf": klient.headers["X-CSRF-Token"]}
        podglad = klient.post("/app/przedsiewziecia/podsumowanie", data=formularz)
        assert podglad.status_code == 200
        assert "<dd>09:00</dd>" in podglad.text
        assert 'name="godzina_rozpoczecia" value="09:00"' in podglad.text
        assert "09:00:00" not in podglad.text
        assert klient.post("/app/przedsiewziecia", data=formularz).status_code == 303
        assert "09:00:00" not in klient.get("/app/przedsiewziecia").text
