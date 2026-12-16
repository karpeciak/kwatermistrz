"""S22IT1S0P2-242: czas podróży do należności liczony z godzin wybranych przejazdów.

Decyzja PO (przegląd S22IT1S0P2-229): diety liczymy od odjazdu wybranego przejazdu Tam do przyjazdu wybranego
przejazdu Powrót – także gdy przejazd wypada poza terminem delegacji – bez ponownej akceptacji.
"""

import asyncio
import re
from datetime import date, datetime, time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select

from kwatermistrz.agents import AGENCI
from kwatermistrz.agents.rozliczenia import TYP_DECYZJI, czesc_diety
from kwatermistrz.agents.zgodnosc import TYP_DECYZJI as TYP_WERYFIKACJI
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.db import sesja
from kwatermistrz.models import (
    Delegacja,
    LogDecyzji,
    Polaczenie,
    Przejazd,
    Rozliczenie,
    Status,
    StatusRezerwacji,
)
from kwatermistrz.podroze import czas_podrozy_z_przejazdow, zrodlo_czasu_podrozy
from kwatermistrz.stawki import DIETA_KRAJOWA

ID = "DEL-ROZ-242"
WYJAZD = datetime(2026, 12, 6, 6, 10)  # dzień przed terminem delegacji (07.12)
POWROT = datetime(2026, 12, 12, 19, 5)  # dzień po terminie delegacji (11.12)


def polaczenie(ident, skad, dokad, odjazd, czas_min):
    return Polaczenie(
        id_polaczenia=ident,
        skad=skad,
        dokad=dokad,
        srodek_transportu="kolej",
        przewoznik="PKP Intercity",
        godzina_odjazdu=odjazd,
        godzina_przyjazdu=time(0, 0),
        czas_min=czas_min,
        koszt=Decimal("89.00"),
        liczba_przesiadek=0,
        punktualnosc=0.9,
        ocena_bezpieczenstwa=5,
    )


def przejazd(kierunek, dzien, id_polaczenia, status=StatusRezerwacji.WYBRANA, numer=None):
    return Przejazd(
        id_delegacji=ID,
        kierunek=kierunek,
        srodek_transportu="kolej",
        numer_kursu=numer,
        data_przejazdu=dzien,
        id_polaczenia=id_polaczenia,
        koszt=Decimal("89.00"),
        koszt_indywidualny=Decimal("89.00"),
        status=status,
    )


@pytest.fixture(autouse=True)
def delegacja():
    with sesja() as s:
        s.add(
            Delegacja(
                id_delegacji=ID,
                id_zolnierza="ZOL-003",
                dane_wniosku={},
                status=Status.DO_ROZLICZENIA,
                miejsce_docelowe="Toruń",
                data_wyjazdu=date(2026, 12, 7),
                data_powrotu=date(2026, 12, 11),
                szacowany_koszt=Decimal("500.00"),
            )
        )
        s.add_all(
            [
                polaczenie("T242-TAM", "Warszawa Centralna", "Toruń Główny", time(6, 10), 155),
                polaczenie("T242-POW", "Toruń Główny", "Warszawa Centralna", time(16, 20), 165),
                polaczenie("T242-ODR", "Warszawa Centralna", "Toruń Główny", time(4, 0), 120),
            ]
        )
        s.flush()


def wybierz_przejazdy(z_propozycja=True):
    with sesja() as s:
        s.add(przejazd("Tam", date(2026, 12, 6), "T242-TAM", numer="IC 5310"))
        s.add(przejazd("Powrót", date(2026, 12, 12), "T242-POW"))
        if z_propozycja:  # niewybrany wariant nie wpływa na czas podróży
            s.add(przejazd("Tam", date(2026, 12, 5), "T242-ODR", status=StatusRezerwacji.PROPOZYCJA))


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


def test_czas_z_wybranych_przejazdow_tylko_ze_statusem_wybrana():
    wybierz_przejazdy()
    with sesja() as s:
        czas = czas_podrozy_z_przejazdow(s, s.get(Delegacja, ID))
    assert (czas["wyjazd"], czas["powrot"]) == (WYJAZD, POWROT)
    assert "IC 5310" in czas["przejazd_tam"] and "odjazd 06.12.2026 06:10" in czas["przejazd_tam"]
    assert "przyjazd 12.12.2026 19:05" in czas["przejazd_powrot"]


def test_zrodlo_czasu_rozroznia_przejazd_i_korekte_delegowanego():
    czas = {"wyjazd": WYJAZD, "powrot": POWROT, "przejazd_tam": "IC 5310", "przejazd_powrot": "IC 5311"}
    assert zrodlo_czasu_podrozy(czas, WYJAZD, POWROT) == (
        "wyjazd z wybranego przejazdu (IC 5310); powrót z wybranego przejazdu (IC 5311)"
    )
    korekta = zrodlo_czasu_podrozy(czas, WYJAZD, datetime(2026, 12, 12, 20, 30))
    assert "powrót podał delegowany (przejazd: 12.12.2026 19:05)" in korekta
    brak = {"wyjazd": None, "powrot": None, "przejazd_tam": None, "przejazd_powrot": None}
    assert "brak wybranego przejazdu" in zrodlo_czasu_podrozy(brak, WYJAZD, POWROT)


def test_formularz_podpowiada_czas_z_przejazdow(klient):
    wybierz_przejazdy()
    strona = klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    assert "Czas podróży uzupełniono z wybranych przejazdów" in strona
    assert 'value="2026-12-06T06:10"' in strona and 'value="2026-12-12T19:05"' in strona
    assert "IC 5310" in strona


def test_dieta_liczona_od_odjazdu_tam_do_przyjazdu_powrot_poza_terminem_delegacji(klient, broker):
    wybierz_przejazdy()
    odp = klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data={"faktyczny_wyjazd": "", "faktyczny_powrot": ""})
    assert odp.status_code == 303
    dostarcz(broker)

    r = rozliczenie()
    assert (r.faktyczny_wyjazd, r.faktyczny_powrot) == (WYJAZD, POWROT)
    godziny = (POWROT - WYJAZD).total_seconds() / 3600
    assert r.dieta == DIETA_KRAJOWA * czesc_diety(godziny)
    # z dat delegacji (07.12–11.12) wyszłoby mniej – doba przed i po terminie są uwzględnione
    assert czesc_diety(godziny) > czesc_diety(
        (datetime(2026, 12, 11, 23, 59) - datetime(2026, 12, 7)).total_seconds() / 3600
    )
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_DECYZJI))
        assert "czas podróży 06.12.2026 06:10–12.12.2026 19:05" in decyzja.uzasadnienie
        assert "wyjazd z wybranego przejazdu" in decyzja.uzasadnienie
        assert "powrót z wybranego przejazdu" in decyzja.uzasadnienie


def test_korekta_godziny_przez_delegowanego_jest_widoczna_w_zrodle(klient, broker):
    wybierz_przejazdy()
    dane = {"faktyczny_wyjazd": "2026-12-06T06:10", "faktyczny_powrot": "2026-12-12T20:30"}  # opóźnienie
    assert klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data=dane).status_code == 303
    dostarcz(broker)
    assert rozliczenie().faktyczny_powrot == datetime(2026, 12, 12, 20, 30)
    api = klient.get(f"/delegacje/{ID}/rozliczenie").json()
    assert api["czas_podrozy_z_przejazdow"]["powrot"] == "2026-12-12T19:05:00"
    assert "wyjazd z wybranego przejazdu" in api["zrodlo_czasu_podrozy"]
    assert "powrót podał delegowany (przejazd: 12.12.2026 19:05)" in api["zrodlo_czasu_podrozy"]


def test_api_bez_godzin_uzupelnia_z_przejazdow(klient, broker):
    wybierz_przejazdy(z_propozycja=False)
    odp = klient.post(f"/delegacje/{ID}/rozliczenie", json={"zapewnione_posilki": {"obiad": 1}})
    assert odp.status_code == 202
    assert (rozliczenie().faktyczny_wyjazd, rozliczenie().faktyczny_powrot) == (WYJAZD, POWROT)


def test_bez_wybranego_przejazdu_czas_podaje_delegowany(klient, broker):
    """Scenariusz 2a: indywidualne uzgodnienie, pojazd prywatny – czas wpisuje się ręcznie, jak dotąd."""
    strona = klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    assert "Czas podróży uzupełniono z wybranych przejazdów" not in strona
    odp = klient.post(f"/delegacje/{ID}/rozliczenie", json={})
    assert odp.status_code == 422 and "Brak wybranego przejazdu" in odp.json()["detail"]
    puste = klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data={"faktyczny_wyjazd": "", "faktyczny_powrot": ""})
    assert "Podaj datę i godzinę wyjazdu oraz powrotu." in puste.text
    dane = {"faktyczny_wyjazd": "2026-12-07T07:00:00", "faktyczny_powrot": "2026-12-11T18:00:00"}
    assert klient.post(f"/delegacje/{ID}/rozliczenie", json=dane).status_code == 202
    dostarcz(broker)
    assert rozliczenie().faktyczny_wyjazd == datetime(2026, 12, 7, 7, 0)
    assert "brak wybranego przejazdu" in klient.get(f"/delegacje/{ID}/rozliczenie").json()["zrodlo_czasu_podrozy"]


def test_weryfikacja_pokazuje_zrodlo_czasu_podrozy(klient, broker):
    wybierz_przejazdy()
    klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data={"faktyczny_wyjazd": "", "faktyczny_powrot": ""})
    dostarcz(broker)
    assert klient.post(f"/delegacje/{ID}/rozliczenie/zatwierdzenie").status_code == 200
    assert klient.post(f"/delegacje/{ID}/rozliczenie/przekazanie").status_code == 202
    dostarcz(broker)
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_WERYFIKACJI))
        assert "czas podróży: wyjazd z wybranego przejazdu" in decyzja.uzasadnienie
    strona = klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    assert "Źródło czasu podróży" in strona and "powrót z wybranego przejazdu" in strona


def test_zrodlo_z_dokladnoscia_do_minuty_przyklad_z_przegladu():
    """Godziny z rozkładu mają sekundy (SKM S4 05:15:30), formularz odsyła pełne minuty – to nie jest korekta."""
    cz = {
        "wyjazd": datetime(2026, 12, 18, 5, 15, 30),
        "powrot": datetime(2026, 12, 20, 18, 24, 54),
        "przejazd_tam": "SKM S4",
        "przejazd_powrot": "SKM S4",
    }
    zrodlo = zrodlo_czasu_podrozy(cz, datetime(2026, 12, 18, 5, 15), datetime(2026, 12, 20, 18, 24))
    assert zrodlo == "wyjazd z wybranego przejazdu (SKM S4); powrót z wybranego przejazdu (SKM S4)"
    assert "podał delegowany" in zrodlo_czasu_podrozy(cz, datetime(2026, 12, 18, 5, 16), datetime(2026, 12, 20, 18, 24))


def test_godzina_z_sekundami_przez_formularz_nie_jest_korekta_delegowanego(klient, broker):
    """Dane zapisane z sekundami (przed poprawką w rozkładzie) przechodzą przez datetime-local bez zmiany źródła."""
    with sesja() as s:
        s.add(polaczenie("T242-SEK", "Warszawa Śródmieście", "Toruń Główny", time(5, 15, 30), 129))
        s.flush()
        s.add(przejazd("Tam", date(2026, 12, 6), "T242-SEK", numer="SKM S4"))
        s.add(przejazd("Powrót", date(2026, 12, 12), "T242-POW"))
    strona = klient.get(f"/app/wnioski/{ID}/rozliczenie").text
    wyjazd = re.search(r'name="faktyczny_wyjazd" type="datetime-local"\s*value="([^"]+)"', strona).group(1)
    powrot = re.search(r'name="faktyczny_powrot" type="datetime-local"\s*value="([^"]+)"', strona).group(1)
    assert (wyjazd, powrot) == ("2026-12-06T05:15", "2026-12-12T19:05")
    assert 'name="faktyczny_wyjazd" type="datetime-local" required' not in strona  # puste pole = godzina z przejazdu

    dane = {"faktyczny_wyjazd": wyjazd, "faktyczny_powrot": powrot}  # przeglądarka odsyła to, co pokazała
    assert klient.post(f"/app/wnioski/{ID}/rozliczenie/podroz", data=dane).status_code == 303
    dostarcz(broker)
    zrodlo = klient.get(f"/delegacje/{ID}/rozliczenie").json()["zrodlo_czasu_podrozy"]
    assert "podał delegowany" not in zrodlo
    assert zrodlo.startswith("wyjazd z wybranego przejazdu (PKP Intercity SKM S4")
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_DECYZJI))
        assert "podał delegowany" not in decyzja.uzasadnienie
