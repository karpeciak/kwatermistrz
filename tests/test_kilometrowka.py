"""S22IT1S0P2-241: rozliczenie przejazdu pojazdem prywatnym stawką 1,15 zł/km bez danych pojazdu."""

import asyncio
from datetime import date, time
from decimal import Decimal

import pytest
from conftest import WSPOLRZEDNE
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select
from test_odleglosci import niedostepna

from kwatermistrz import odleglosci as o
from kwatermistrz.agents import AGENCI
from kwatermistrz.agents.rozliczenia import TYP_DECYZJI
from kwatermistrz.agents.zgodnosc import TYP_DECYZJI as TYP_WERYFIKACJI
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.db import sesja
from kwatermistrz.kilometrowka import (
    ZRODLO_DELEGOWANY,
    ZRODLO_TRASA,
    opis_kilometrowki,
    podroz_pojazdem_prywatnym,
    propozycja_km,
    zwrot_kilometrowki,
)
from kwatermistrz.models import (
    Delegacja,
    LogDecyzji,
    Polaczenie,
    Przejazd,
    Rozliczenie,
    Status,
    StatusRezerwacji,
)

# Szacunek z usługi mapowej – bez tabeli odległości miast (migracja 0017)
pytestmark = pytest.mark.usefixtures("bez_tabeli_odleglosci")

ID = "DEL-ROZ-241"
CZAS = {"faktyczny_wyjazd": "2026-12-07T06:00", "faktyczny_powrot": "2026-12-11T19:00"}


def test_zwrot_i_opis_kilometrowki():
    assert zwrot_kilometrowki(480) == Decimal("552.00")
    assert zwrot_kilometrowki(1) == Decimal("1.15")
    assert zwrot_kilometrowki(None) == zwrot_kilometrowki(0) == Decimal("0.00")
    assert opis_kilometrowki(480, ZRODLO_TRASA) == (
        "pojazd prywatny 480 km × 1,15 zł/km = 552,00 zł (z odległości trasy (szacunek))"
    )


def przejazd(kierunek, srodek, km, status=StatusRezerwacji.PROPOZYCJA, id_polaczenia="T241"):
    return Przejazd(
        id_delegacji=ID,
        kierunek=kierunek,
        srodek_transportu=srodek,
        data_przejazdu=date(2026, 12, 7) if kierunek == "Tam" else date(2026, 12, 11),
        id_polaczenia=id_polaczenia,
        odleglosc_km=km,
        status=status,
    )


def delegacja(srodek="samochód prywatny", warianty=(), miejsce="Toruń"):
    with sesja() as s:
        s.add(
            Delegacja(
                id_delegacji=ID,
                id_zolnierza="ZOL-003",
                dane_wniosku={"dane_transportu": {}},
                status=Status.DO_ROZLICZENIA,
                miejsce_docelowe=miejsce,
                data_wyjazdu=date(2026, 12, 7),
                data_powrotu=date(2026, 12, 11),
                srodek_transportu=srodek,
                szacowany_koszt=Decimal("500.00"),
            )
        )
        s.add(
            Polaczenie(
                id_polaczenia="T241",
                skad="Warszawa",
                dokad="Toruń",
                srodek_transportu="pojazd służbowy",
                przewoznik="JW 1001",
                godzina_odjazdu=time(6, 0),
                godzina_przyjazdu=time(9, 0),
                czas_min=180,
                koszt=Decimal("0"),
                liczba_przesiadek=0,
                punktualnosc=0.95,
                ocena_bezpieczenstwa=4,
            )
        )
        s.flush()
        s.add_all(list(warianty))


def test_propozycja_km_z_wybranych_przejazdow_albo_trasy_drogowej():
    delegacja(warianty=[przejazd("Tam", "kolej", 231), przejazd("Tam", "pojazd służbowy", 240)])
    with sesja() as s:
        d = s.get(Delegacja, ID)
        assert podroz_pojazdem_prywatnym(s, d)  # preferencja z wniosku, bez wybranego przejazdu
        assert propozycja_km(s, d) == 480  # trasa drogowa 240 km × 2 (tam i z powrotem), nie kolejowa
        s.add(przejazd("Tam", "samochód prywatny", 250, StatusRezerwacji.WYBRANA))
        s.flush()
        assert propozycja_km(s, d) == 500  # tylko Tam wybrany – × 2
        s.add(przejazd("Powrót", "samochód prywatny", 260, StatusRezerwacji.WYBRANA))
        s.flush()
        assert propozycja_km(s, d) == 510  # oba kierunki – suma


def test_wybrany_inny_srodek_niz_we_wniosku_nie_daje_kilometrowki():
    delegacja(warianty=[przejazd("Tam", "kolej", 231, StatusRezerwacji.WYBRANA)])
    with sesja() as s:
        assert not podroz_pojazdem_prywatnym(s, s.get(Delegacja, ID))


@pytest.fixture
def klient(broker):
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        zaloguj_z_csrf(c, "ZOL-003")
        yield c
    app.dependency_overrides.clear()


def dostarcz(broker) -> None:
    asyncio.run(broker.dostarczaj([klasa(broker) for klasa in AGENCI.values()]))


def rozliczenie() -> Rozliczenie:
    with sesja() as s:
        return s.scalar(select(Rozliczenie).where(Rozliczenie.id_delegacji == ID))


def test_zwrot_z_odleglosci_trasy_w_rozliczeniu_i_weryfikacji(klient, broker):
    delegacja(warianty=[przejazd("Tam", "pojazd służbowy", 240)])
    strona = klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    assert "Przejechane km pojazdem prywatnym" in strona and "Podpowiedź z odległości trasy: 480 km" in strona
    assert klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data=CZAS).status_code == 303  # puste km = trasa
    dostarcz(broker)

    r = rozliczenie()
    assert (r.km_pojazdu_prywatnego, r.zrodlo_km_pojazdu) == (480, ZRODLO_TRASA)
    assert r.zwrot_przejazdu == Decimal("552.00")
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_DECYZJI))
        assert "pojazd prywatny 480 km × 1,15 zł/km = 552,00 zł" in decyzja.uzasadnienie
    api = klient.get(f"/delegacje/{ID}/rozliczenie").json()["pojazd_prywatny"]
    assert (api["km"], api["zrodlo"], api["propozycja_km"]) == (480, ZRODLO_TRASA, 480)
    assert Decimal(str(api["zwrot"])) == Decimal("552.00")

    # weryfikacja przelicza te same składniki – bez fałszywej korekty
    assert klient.post(f"/delegacje/{ID}/rozliczenie/zatwierdzenie").status_code == 200
    assert klient.post(f"/delegacje/{ID}/rozliczenie/przekazanie").status_code == 202
    dostarcz(broker)
    with sesja() as s:
        weryfikacja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_WERYFIKACJI))
        assert weryfikacja.uzasadnienie.startswith("Wszystkie pozycje zgodne")
    strona = klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    assert "w tym pojazd prywatny 480 km × 1,15 zł/km = 552,00 zł" in strona


def test_delegowany_podaje_faktycznie_przejechane_km(klient, broker):
    """2a: inna liczba km niż podpowiedź – zwrot z podanych km, oznaczony jako podany przez delegowanego."""
    delegacja(warianty=[przejazd("Tam", "pojazd służbowy", 240)])
    odp = klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data={**CZAS, "km_pojazdu_prywatnego": "510"})
    assert odp.status_code == 303
    dostarcz(broker)
    r = rozliczenie()
    assert (r.km_pojazdu_prywatnego, r.zrodlo_km_pojazdu, r.zwrot_przejazdu) == (
        510,
        ZRODLO_DELEGOWANY,
        Decimal("586.50"),
    )


def test_trasa_spoza_ewidencji_liczona_z_mapy_bez_wariantow():
    """Bez wariantów z odległością (np. Gdańsk – brak połączeń w ewidencji) km liczy usługa mapowa, jak w 239."""
    delegacja(miejsce="Gdańsk")
    with sesja() as s:
        assert (
            propozycja_km(s, s.get(Delegacja, ID))
            == o.km_trasy(o.odleglosc_prosta_km(WSPOLRZEDNE["warszawa"], WSPOLRZEDNE["gdańsk"]), "samochód prywatny")
            * 2
        )
        assert propozycja_km(s, s.get(Delegacja, ID)) == 738  # ≈ 284 km w linii prostej × 1,3 = 369 km, × 2


def test_bez_odleglosci_trasy_delegowany_musi_podac_km(klient, broker, monkeypatch):
    """Usługa mapowa niedostępna i brak wariantów z odległością – km podaje delegowany."""
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    delegacja()
    strona = klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    assert "Odległość trasy nie jest znana – podaj liczbę przejechanych km" in strona
    odp = klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data=CZAS)
    assert "Podaj liczbę km przejechanych pojazdem prywatnym" in odp.text
    api = klient.post(
        f"/delegacje/{ID}/rozliczenie",
        json={"faktyczny_wyjazd": "2026-12-07T06:00:00", "faktyczny_powrot": "2026-12-11T19:00:00"},
    )
    assert api.status_code == 422
    zle = klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data={**CZAS, "km_pojazdu_prywatnego": "abc"})
    assert "Liczba km musi być liczbą całkowitą" in zle.text
    poza = klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data={**CZAS, "km_pojazdu_prywatnego": "0"})
    assert "1–10000" in poza.text
    ok = klient.post(
        f"/delegacje/{ID}/rozliczenie",
        json={
            "faktyczny_wyjazd": "2026-12-07T06:00:00",
            "faktyczny_powrot": "2026-12-11T19:00:00",
            "km_pojazdu_prywatnego": 300,
        },
    )
    assert ok.status_code == 202
    dostarcz(broker)
    assert rozliczenie().zwrot_przejazdu == Decimal("345.00")


def test_inny_srodek_transportu_bez_kilometrowki(klient, broker):
    delegacja(srodek="kolej", warianty=[przejazd("Tam", "pojazd służbowy", 240)])
    assert "Przejechane km pojazdem prywatnym" not in klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    odp = klient.post(
        f"/delegacje/{ID}/rozliczenie",
        json={
            "faktyczny_wyjazd": "2026-12-07T06:00:00",
            "faktyczny_powrot": "2026-12-11T19:00:00",
            "km_pojazdu_prywatnego": 300,
        },
    )
    assert odp.status_code == 202
    dostarcz(broker)
    r = rozliczenie()
    assert r.km_pojazdu_prywatnego is None and r.zwrot_przejazdu == Decimal("0.00")
