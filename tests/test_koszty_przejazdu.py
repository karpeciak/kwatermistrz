"""S22IT1S0P2-240: koszt przejazdu z odległości trasy (S22IT1S0P2-239) i stawki za km dla środka transportu."""

from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pomoc_brokera import BrokerTestowy
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select
from test_odleglosci import niedostepna
from test_rozklad_plk import zakoncz, zatwierdzona_delegacja

from kwatermistrz import odleglosci as o
from kwatermistrz.agents.transport import TYP_KOSZTU
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.api.organizacja import przyjmij_wariant
from kwatermistrz.db import sesja
from kwatermistrz.koszty_przejazdu import kategoria_kolei, przelicz_koszty, stawka_za_km, wylicz_koszt
from kwatermistrz.models import Delegacja, LogDecyzji, Polaczenie, Przejazd, StatusRezerwacji, Zolnierz
from kwatermistrz.podroze import WariantPodrozyIn, zestawienie

# Szacunek z usługi mapowej – bez tabeli odległości miast (migracja 0017)
pytestmark = pytest.mark.usefixtures("bez_tabeli_odleglosci")

# ---------------------------------------------------------------- stawki i wyliczenie


@pytest.mark.parametrize(
    ("opis", "kategoria"),
    [
        ("PKP Intercity (IC)", "dalekobieżna"),
        ("PKP Intercity TLK 18100", "dalekobieżna"),
        ("PKP Intercity (EIP)", "ekspresowa"),
        ("PKP Intercity EIC 1600", "ekspresowa"),
        ("Polregio R 38100", "regionalna"),
        ("Polregio przez Kutno", "regionalna"),
        ("Koleje Mazowieckie + autobus", "regionalna"),
    ],
)
def test_kategoria_pociagu_z_numeru_kursu_i_przewoznika(opis, kategoria):
    assert kategoria_kolei(opis) == kategoria


def test_stawki_za_km_z_historyjki():
    assert stawka_za_km("kolej", "R 1")[0] == Decimal("0.30")
    assert stawka_za_km("kolej", "IC 5310")[0] == Decimal("0.40")
    assert stawka_za_km("kolej", "EIP 1")[0] == Decimal("0.60")
    assert stawka_za_km("autobus")[0] == Decimal("0.25")
    assert stawka_za_km("transport wojskowy")[0] == Decimal("3.00")
    assert stawka_za_km("pojazd służbowy")[0] == Decimal("1.20")
    assert stawka_za_km("samochód prywatny")[0] == Decimal("1.15")
    with pytest.raises(ValueError):
        stawka_za_km("rower")


def test_pojazd_jednostki_dzielony_na_osoby_bilet_na_osobe():
    ciezarowka = wylicz_koszt(240, "transport wojskowy", liczba_osob=3)
    assert (ciezarowka.koszt_pojazdu, ciezarowka.koszt_osoby, ciezarowka.platnik) == (
        Decimal("720.00"),
        Decimal("240.00"),
        "koszt jednostki",
    )
    assert ciezarowka.opis == "240 km × 3,00 zł/km za pojazd (transport wojskowy) = 720,00 zł, na osobę 240,00 zł"
    pociag = wylicz_koszt(231, "kolej", "PKP Intercity (IC)")
    assert (pociag.koszt_pojazdu, pociag.koszt_osoby, pociag.platnik) == (None, Decimal("92.40"), "zwrot delegowanemu")
    assert pociag.opis == "231 km × 0,40 zł/km (kolej dalekobieżna) = 92,40 zł"
    assert wylicz_koszt(240, "samochód prywatny").koszt_osoby == Decimal("276.00")  # 1,15 zł/km
    assert wylicz_koszt(1, "pojazd służbowy", liczba_osob=7).koszt_osoby == Decimal("0.17")  # zaokrąglenie do grosza


# ---------------------------------------------------------------- Agent Transportu


def koszty(ident) -> dict[tuple[str, str], tuple]:
    with sesja() as s:
        wynik = {}
        for r in s.scalars(select(Przejazd).where(Przejazd.id_delegacji == ident)):
            p = s.get(Polaczenie, r.id_polaczenia)
            wynik[(r.kierunek, p.przewoznik)] = (r.odleglosc_km, r.koszt, r.koszt_indywidualny)
        return wynik


def test_agent_liczy_koszt_kazdego_wariantu_z_km_a_nie_z_danych_przykladowych():
    ident = zatwierdzona_delegacja(BrokerTestowy())
    k = koszty(ident)
    assert k[("Tam", "PKP Intercity (IC)")] == (231, Decimal("92.40"), Decimal("92.40"))  # w ewidencji 89,00 zł
    assert k[("Tam", "PKP Intercity (TLK)")] == (231, Decimal("92.40"), Decimal("92.40"))  # w ewidencji 55,00 zł
    assert k[("Tam", "Polregio przez Kutno")] == (231, Decimal("69.30"), Decimal("69.30"))
    assert k[("Tam", "JW 1001 – pluton transportowy")] == (240, Decimal("720.00"), Decimal("720.00"))
    assert k[("Tam", "JW 1001")] == (240, Decimal("288.00"), Decimal("288.00"))
    with sesja() as s:
        decyzja = s.scalar(select(LogDecyzji).where(LogDecyzji.typ_decyzji == TYP_KOSZTU))
        assert "231 km × 0,40 zł/km (kolej dalekobieżna) = 92,40 zł" in decyzja.uzasadnienie
        assert "240 km × 3,00 zł/km za pojazd (transport wojskowy)" in decyzja.uzasadnienie
        assert not decyzja.wymaga_zatwierdzenia
        warianty = zestawienie(s, s.get(Delegacja, ident))["warianty"]
    wojskowy = next(w for w in warianty if w["przewoznik"] == "JW 1001 – pluton transportowy")
    assert wojskowy["koszt_pojazdu"] == Decimal("720.00") and "koszt jednostki" in wojskowy["opis_kosztu"]
    pociag = next(w for w in warianty if w["przewoznik"] == "PKP Intercity (IC)")
    assert pociag["koszt_pojazdu"] is None and "zwrot delegowanemu" in pociag["opis_kosztu"]
    assert pociag["opis_kosztu"].startswith("koszt szacunkowy wg stawki za km: 231 km × 0,40 zł/km")


def test_wspolny_przejazd_dzieli_koszt_pojazdu_jednostki():
    ident = zatwierdzona_delegacja(BrokerTestowy())
    with sesja() as s:
        d = s.get(Delegacja, ident)
        sluzbowy = next(
            r
            for r in s.scalars(select(Przejazd).where(Przejazd.id_delegacji == ident))
            if r.srodek_transportu == "pojazd służbowy" and r.kierunek == "Tam"
        )
        sluzbowy.id_grupy_przejazdu = "GRP-240"
        for _ in range(2):  # dwóch innych żołnierzy w tym samym pojeździe
            s.add(
                Przejazd(
                    id_delegacji=ident,
                    kierunek="Tam",
                    srodek_transportu="pojazd służbowy",
                    data_przejazdu=sluzbowy.data_przejazdu,
                    id_polaczenia=sluzbowy.id_polaczenia,
                    id_grupy_przejazdu="GRP-240",
                    odleglosc_km=240,
                    status=StatusRezerwacji.PROPOZYCJA,
                )
            )
        s.flush()
        przelicz_koszty(s, d)
        assert (sluzbowy.koszt, sluzbowy.koszt_indywidualny) == (Decimal("288.00"), Decimal("96.00"))


def oferta(kierunek, godzina, koszt):
    return WariantPodrozyIn(
        klucz=str(uuid4()),
        kierunek=kierunek,
        przewoznik=f"Oferta {kierunek}",
        srodek_transportu="kolej",
        godzina_odjazdu=godzina,
        czas_min=120,
        koszt=koszt,
        liczba_przesiadek=0,
        punktualnosc="90",
        ocena_bezpieczenstwa=5,
        zrodlo="Wycena przewoźnika (dane syntetyczne do testu)",
    )


def test_oferta_reczna_zachowuje_cene_z_wyceny():
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s:
        zakoncz(przyjmij_wariant(s, broker, ident, s.get(Zolnierz, "ZOL-001"), oferta("Tam", "04:00", "120.00")))
    k = koszty(ident)
    assert k[("Tam", "Oferta Tam")] == (231, Decimal("120.00"), Decimal("120.00"))  # km zapisane, cena z oferty
    with sesja() as s:
        w = next(w for w in zestawienie(s, s.get(Delegacja, ident))["warianty"] if w["przewoznik"] == "Oferta Tam")
        assert w["opis_kosztu"] == "cena z oferty wprowadzonej przez osobę akceptującą"


def test_brak_odleglosci_koszt_do_uzupelnienia_i_przegrywa_z_wyliczonym(monkeypatch):
    """1a: bez km wariant zostaje w porównaniu, ale nie wygrywa na koszcie z wariantem z kosztem."""
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s:
        warianty = zestawienie(s, s.get(Delegacja, ident))["warianty"]
        assert all(w["koszt"] is None for w in warianty)
        assert all(w["opis_kosztu"] == "koszt do uzupełnienia – brak odległości trasy" for w in warianty)
        ap = s.get(Zolnierz, "ZOL-001")
        zakoncz(przyjmij_wariant(s, broker, ident, ap, oferta("Tam", "04:00", "500.00")))
        zakoncz(przyjmij_wariant(s, broker, ident, ap, oferta("Powrót", "18:00", "500.00")))
    with sesja() as s:
        dane = zestawienie(s, s.get(Delegacja, ident))
    rekomendowane = {w["przewoznik"] for w in dane["warianty"] if w["rekomendowany"]}
    assert rekomendowane == {"Oferta Tam", "Oferta Powrót"}  # 500 zł z wyceny wygrywa z „do uzupełnienia”


# ---------------------------------------------------------------- ekran i ręczne km


@pytest.fixture
def klient():
    broker = BrokerTestowy()
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        c.broker = broker
        yield c
    app.dependency_overrides.clear()


def test_reczne_km_przeliczaja_koszt_i_ekran_pokazuje_wyliczenie(klient, monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-001")
    strona = klient.get(f"/app/wnioski/{ident}/podroz").text
    assert "koszt do uzupełnienia" in strona and 'data-koszt=""' in strona

    odp = klient.post(f"/delegacje/{ident}/odleglosc", json={"km": 200})
    assert odp.status_code == 200
    k = koszty(ident)
    assert k[("Tam", "PKP Intercity (IC)")] == (200, Decimal("80.00"), Decimal("80.00"))
    assert k[("Tam", "JW 1001")] == (200, Decimal("240.00"), Decimal("240.00"))
    strona = klient.get(f"/app/wnioski/{ident}/podroz").text
    assert "80,00 zł" in strona and "200 km × 0,40 zł/km (kolej dalekobieżna) = 80,00 zł" in strona


def test_wybrany_wariant_nie_zmienia_ceny_ewidencji(klient):
    """Ceny z danych przykładowych (POL-…) zostają w ewidencji – koszt wariantu jest osobno przy przejeździe."""
    ident = zatwierdzona_delegacja(klient.broker)
    with sesja() as s:
        assert s.get(Polaczenie, "POL-01").koszt == Decimal("89.00")
        assert s.scalar(select(Przejazd).where(Przejazd.id_delegacji == ident, Przejazd.id_polaczenia == "POL-01"))


def test_ekran_przejazdu_delegowanego_pokazuje_koszt_na_osobe(klient, monkeypatch):
    monkeypatch.setattr(o, "wspolrzedne_miejscowosci", niedostepna)
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-003")
    strona = klient.get(f"/app/wnioski/{ident}/przejazd")
    assert strona.status_code == 200 and "do uzupełnienia" in strona.text
    zaloguj_z_csrf(klient, "ZOL-001")
    assert klient.post(f"/delegacje/{ident}/odleglosc", json={"km": 200}).status_code == 200
    zaloguj_z_csrf(klient, "ZOL-003")
    assert "80,00 zł" in klient.get(f"/app/wnioski/{ident}/przejazd").text


def test_komunikat_mowi_dlaczego_nie_mozna_zaznaczyc_przejazdu(klient):
    """S22IT1S0P2-245: wybór blokuje rola i status wniosku, nie koszt – ekran to wyjaśnia."""
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-001")
    assert "Oczekiwanie na wybór" not in klient.get(f"/app/wnioski/{ident}/podroz").text  # osoba akceptująca
    zaloguj_z_csrf(klient, "ZOL-003")
    strona = klient.get(f"/app/wnioski/{ident}/podroz").text
    assert "Warianty na tym ekranie zaznacza osoba akceptująca" in strona
    with sesja() as s:
        s.get(Delegacja, ident).status = "złożony"
    zaloguj_z_csrf(klient, "ZOL-001")
    strona = klient.get(f"/app/wnioski/{ident}/podroz").text
    assert "Wniosek ma status „złożony”" in strona and "po zatwierdzeniu wniosku" in strona
