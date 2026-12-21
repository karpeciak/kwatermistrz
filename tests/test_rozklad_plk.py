"""S22IT1S0P2-229: wyszukiwanie połączeń w rozkładzie PKP PLK i dodanie do delegacji.

Wszystkie testy działają na atrapie API PKP PLK (podmiana `urlopen`) – bez sieci i bez prawdziwego klucza.
Struktura odpowiedzi atrapy odpowiada specyfikacji OpenAPI (`ScheduleResponseDto`, `RouteDto`, `StationOnRouteDto`).
"""

import json
import logging
import socket
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from conftest import AtrapaBrokera
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pomoc_brokera import BrokerTestowy
from pomoc_sesji import zaloguj_z_csrf
from pydantic import SecretStr
from sqlalchemy import select

from kwatermistrz import rozklad_plk as r
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.api.organizacja import PolaczenieKolejoweIn, polaczenia_kolejowe, przyjmij_polaczenie_kolejowe
from kwatermistrz.api.schemas import WniosekIn
from kwatermistrz.api.wnioski import zarejestruj_wniosek
from kwatermistrz.config import settings
from kwatermistrz.db import sesja
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import Delegacja, LogDecyzji, Polaczenie, Przejazd, StatusRezerwacji, Zolnierz
from kwatermistrz.podroze import granice_przejazdu, powod_blokady_przejazdu, zestawienie

KLUCZ = "klucz-testowy-plk-nie-do-logow"
DZIEN = date(2026, 12, 7)


def postoj(stacja, kolejnosc, *, odjazd=None, przyjazd=None, dzien_odjazdu=0, dzien_przyjazdu=0, numer=None, kat="IC"):
    return {
        "stationId": stacja,
        "orderNumber": kolejnosc,
        "departureTime": odjazd,
        "departureDay": dzien_odjazdu if odjazd else None,
        "arrivalTime": przyjazd,
        "arrivalDay": dzien_przyjazdu if przyjazd else None,
        "departureTrainNumber": numer,
        "departureCommercialCategory": kat if numer else None,
        "departurePlatform": "4" if numer else None,
    }


def trasa(order_id, daty, start, koniec, *, przewoznik="IC", numer="5310", nazwa=None):
    return {
        "scheduleId": 2026,
        "orderId": order_id,
        "name": nazwa,
        "carrierCode": przewoznik,
        "nationalNumber": numer,
        "commercialCategorySymbol": "IC",
        "operatingDates": daty,
        "stations": [start, koniec],
    }


def odpowiedz_rozkladu(trasy=None):
    if trasy is None:
        trasy = [
            # dzienny IC: kursuje 06.12 i 07.12 – w wyniku tylko kurs z 07.12
            trasa(
                101,
                ["2026-12-06", "2026-12-07"],
                postoj(33605, 1, odjazd="06:10:00", numer="5310"),
                postoj(12345, 2, przyjazd="08:45:00"),
                nazwa="Flisak",
            ),
            # pociąg nocny wyruszający 06.12 – ze stacji początkowej odjeżdża 07.12 o 05:30 (przesunięcie dnia)
            trasa(
                102,
                ["2026-12-06"],
                postoj(33605, 7, odjazd="05:30:00", dzien_odjazdu=1, numer="38100", kat="R"),
                postoj(12345, 8, przyjazd="07:40:00", dzien_przyjazdu=1),
                przewoznik="PR",
                numer="38100",
            ),
            # przyjazd po rozpoczęciu przedsięwzięcia (08:00); czas w formacie ISO 8601
            trasa(
                103,
                ["2026-12-07"],
                postoj(33605, 1, odjazd="PT9H", numer="5312"),
                postoj(12345, 2, przyjazd="PT11H30M"),
            ),
            # kursuje innego dnia
            trasa(104, ["2026-12-08"], postoj(33605, 1, odjazd="07:00:00"), postoj(12345, 2, przyjazd="09:30:00")),
        ]
    return {
        "generatedAt": "2026-12-16T10:00:00Z",
        "period": {"from": "2026-12-06T00:00:00", "to": "2026-12-07T00:00:00"},
        "routes": trasy,
        "dictionaries": {
            "stations": {
                "33605": {"id": 33605, "name": "Warszawa Centralna"},
                "12345": {"id": 12345, "name": "Toruń Główny"},
            },
            "carriers": {"IC": "PKP Intercity", "PR": "Polregio"},
        },
    }


class AtrapaPlk:
    def __init__(self, odpowiedz=None, blad=None):
        self.odpowiedz = odpowiedz_rozkladu() if odpowiedz is None else odpowiedz
        self.blad = blad
        self.zapytania = []

    def __call__(self, request, timeout):
        self.zapytania.append(request)
        if self.blad:
            raise self.blad
        return BytesIO(json.dumps(self.odpowiedz).encode())


@pytest.fixture(autouse=True)
def czysty_bufor(monkeypatch):
    r._bufor.clear()
    monkeypatch.setattr(r, "_ostatnie", float("-inf"))
    monkeypatch.setattr(r, "MIN_ODSTEP_S", 0)
    monkeypatch.setattr(settings, "klucz_api_plk", SecretStr(KLUCZ))


@pytest.fixture
def atrapa(monkeypatch):
    a = AtrapaPlk()
    monkeypatch.setattr(r, "urlopen", a)
    return a


# ---------------------------------------------------------------- klient rozkładu


def test_klucz_w_naglowku_a_w_zapytaniu_tylko_trasa_i_data(atrapa):
    r.szukaj_polaczen("Warszawa", "Toruń", DZIEN)
    zapytanie = atrapa.zapytania[0]
    assert zapytanie.get_header("X-api-key") == KLUCZ
    adres = urlsplit(zapytanie.full_url)
    assert adres.path == "/api/v1/schedules" and KLUCZ not in zapytanie.full_url
    assert parse_qs(adres.query) == {
        "dateFrom": ["2026-12-06"],
        "dateTo": ["2026-12-07"],
        "from": ["Warszawa"],
        "to": ["Toruń"],
        "dictionaries": ["true"],
    }


def test_polaczenia_dnia_z_przesunieciem_doby_przewoznikiem_i_stacjami(atrapa):
    wynik = r.szukaj_polaczen("Warszawa", "Toruń", DZIEN)
    assert [(p["numer_pociagu"], p["odjazd"], p["przyjazd"]) for p in wynik] == [
        ("R 38100", datetime(2026, 12, 7, 5, 30), datetime(2026, 12, 7, 7, 40)),
        ("IC 5310", datetime(2026, 12, 7, 6, 10), datetime(2026, 12, 7, 8, 45)),
        ("IC 5312", datetime(2026, 12, 7, 9, 0), datetime(2026, 12, 7, 11, 30)),
    ]
    ic = wynik[1]
    assert ic["przewoznik"] == "PKP Intercity" and wynik[0]["przewoznik"] == "Polregio"
    assert (ic["stacja_odjazdu"], ic["stacja_przyjazdu"], ic["peron"]) == ("Warszawa Centralna", "Toruń Główny", "4")
    assert ic["czas_min"] == 155 and ic["liczba_przesiadek"] == 0 and ic["nazwa"] == "Flisak"
    assert ic["id_kursu"] == "2026-101"


def test_godziny_z_sekundami_obciete_do_minuty(monkeypatch):
    """Rozkład podaje sekundy (np. SKM 05:15:30) – zapis i rozliczenie działają z dokładnością do minuty (#55)."""
    trasy = [
        trasa(
            301, ["2026-12-07"], postoj(33605, 1, odjazd="05:15:30", numer="4"), postoj(12345, 2, przyjazd="07:24:54")
        )
    ]
    monkeypatch.setattr(r, "urlopen", AtrapaPlk(odpowiedz=odpowiedz_rozkladu(trasy)))
    (p,) = r.szukaj_polaczen("Warszawa", "Toruń", DZIEN)
    assert (p["odjazd"], p["przyjazd"], p["czas_min"]) == (
        datetime(2026, 12, 7, 5, 15),
        datetime(2026, 12, 7, 7, 24),
        129,
    )


def test_wyniki_buforowane_i_filtr_godziny_bez_nowego_zapytania(atrapa):
    r.szukaj_polaczen("Warszawa", "Toruń", DZIEN)
    pozniejsze = r.szukaj_polaczen("warszawa", " Toruń ", DZIEN, time(8, 0))
    assert [p["numer_pociagu"] for p in pozniejsze] == ["IC 5312"]
    assert len(atrapa.zapytania) == 1


def test_bez_klucza_czytelny_komunikat_i_brak_zapytania(atrapa, monkeypatch):
    monkeypatch.setattr(settings, "klucz_api_plk", None)
    with pytest.raises(r.RozkladNiedostepny, match="brak klucza"):
        r.szukaj_polaczen("Warszawa", "Toruń", DZIEN)
    assert atrapa.zapytania == []


@pytest.mark.parametrize(
    ("blad", "tekst"),
    [
        (HTTPError("https://pdp-api.plk-sa.pl", 429, "Too Many Requests", {}, None), "limit zapytań"),
        (HTTPError("https://pdp-api.plk-sa.pl", 401, "Unauthorized", {}, None), "odrzucił klucz"),
        (HTTPError("https://pdp-api.plk-sa.pl", 500, "Server Error", {}, None), "chwilowo niedostępny"),
        (URLError(socket.gaierror()), "błąd DNS"),
        (TimeoutError(), "Nie udało się pobrać"),
    ],
)
def test_niedostepnosc_i_limit_zamieniane_na_komunikat_bez_klucza_w_logach(monkeypatch, caplog, blad, tekst):
    monkeypatch.setattr(r, "urlopen", AtrapaPlk(blad=blad))
    with caplog.at_level(logging.WARNING), pytest.raises(r.RozkladNiedostepny) as e:
        r.szukaj_polaczen("Warszawa", "Toruń", DZIEN)
    assert tekst in str(e.value) and "ręcznie" in str(e.value)
    assert KLUCZ not in str(e.value) and KLUCZ not in caplog.text


def test_nieprawidlowa_odpowiedz_to_niedostepnosc(monkeypatch):
    monkeypatch.setattr(r, "urlopen", AtrapaPlk(odpowiedz=["nie", "obiekt"]))
    with pytest.raises(r.RozkladNiedostepny):
        r.szukaj_polaczen("Warszawa", "Toruń", DZIEN)


@pytest.mark.parametrize(
    ("pelna", "krotka"),
    [
        ("„PKP Intercity” Spółka Akcyjna", "PKP Intercity"),
        ('"POLREGIO" S.A.', "POLREGIO"),
        ("Koleje Mazowieckie - KM sp. z o.o.", "Koleje Mazowieckie - KM"),
        ("Łódzka Kolej Aglomeracyjna", "Łódzka Kolej Aglomeracyjna"),
    ],
)
def test_nazwa_przewoznika_bez_formy_prawnej(pelna, krotka):
    assert r.krotka_nazwa_przewoznika(pelna) == krotka


@pytest.mark.parametrize("nazwa", ["", "W", "Warszawa 12", "https://example.org", "a" * 81])
def test_nazwa_stacji_bez_adresow_i_numerow(atrapa, nazwa):
    with pytest.raises(r.BladRozkladu):
        r.szukaj_polaczen(nazwa, "Toruń", DZIEN)
    assert atrapa.zapytania == []


def test_ta_sama_stacja_poczatkowa_i_docelowa(atrapa):
    with pytest.raises(r.BladRozkladu):
        r.szukaj_polaczen("Toruń", "toruń", DZIEN)


# ---------------------------------------------------------------- delegacja


def zakoncz(korutyna):
    try:
        korutyna.send(None)
    except StopIteration as wynik:
        return wynik.value
    finally:
        korutyna.close()
    raise AssertionError("Adapter lokalny oczekuje zewnętrznego I/O")


def zatwierdzona_delegacja(broker) -> str:
    with sesja() as s:
        d = zakoncz(
            zarejestruj_wniosek(
                s,
                broker,
                WniosekIn(
                    id_zolnierza="ZOL-003",
                    id_przedsiewziecia="PRZ-01",
                    cel_wyjazdu="Szkolenie z logistyki",
                    miejsce_docelowe="Toruń",
                    data_wyjazdu="2026-12-07",
                    data_powrotu="2026-12-11",
                    srodek_transportu="kolej",
                    potrzeba_zakwaterowania=False,
                ),
            )
        )
        ident = d.id_delegacji
    zakoncz(
        broker.publikuj(
            Komunikat(
                typ=Typ.DECYZJA_PRZELOZONEGO, id_delegacji=ident, dane={"id_osoby": "ZOL-001", "decyzja": "Zgoda"}
            )
        )
    )
    return ident


def wybor(**pola):
    return PolaczenieKolejoweIn(
        **(
            {
                "klucz": uuid4(),
                "kierunek": "Tam",
                "skad": "Warszawa",
                "dokad": "Toruń",
                "data": "2026-12-07",
                "id_kursu": "2026-102",
            }
            | pola
        )
    )


def test_propozycja_stacji_i_daty_oraz_zgodnosc_z_rozpoczeciem(atrapa):
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s:
        wynik = polaczenia_kolejowe(ident, "Tam", None, None, None, None, s, s.get(Zolnierz, "ZOL-003"))
        assert wynik["kryteria"] == {
            "kierunek": "Tam",
            "skad": "Warszawa",
            "dokad": "Toruń",
            "data": DZIEN,
            "od_godziny": None,
        }
        assert wynik["termin_rozpoczecia"] == datetime(2026, 12, 7, 8, 0)
        assert [p["zgodny_z_terminem"] for p in wynik["polaczenia"]] == [True, False, False]
        powrot = polaczenia_kolejowe(ident, "Powrót", None, None, None, None, s, s.get(Zolnierz, "ZOL-001"))
        assert (powrot["kryteria"]["skad"], powrot["kryteria"]["data"]) == ("Toruń", date(2026, 12, 11))
        assert all(p["zgodny_z_terminem"] is None for p in powrot["polaczenia"])


def test_delegowany_dodaje_polaczenie_jako_wariant_ze_zrodlem_plk(atrapa):
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s:
        wariant = zakoncz(przyjmij_polaczenie_kolejowe(s, broker, ident, s.get(Zolnierz, "ZOL-003"), wybor()))
    with sesja() as s:
        p = s.scalar(select(Przejazd).where(Przejazd.id_polaczenia == wariant.id_polaczenia))
        assert p.id_delegacji == ident and p.status == StatusRezerwacji.PROPOZYCJA
        assert (p.numer_kursu, p.data_przejazdu, p.koszt, p.srodek_transportu) == (
            "R 38100",
            DZIEN,
            Decimal("69.90"),  # 233 km z tabeli odległości miast × 0,30 zł/km (kolej regionalna)
            "kolej",
        )
        assert "Rozkład PKP PLK" in p.powod_zmiany and "Dodał: ZOL-003" in p.powod_zmiany
        assert "nie jest kupowany" in p.powod_zmiany and "poza terminem" not in p.powod_zmiany
        pol = s.get(Polaczenie, wariant.id_polaczenia)
        assert (pol.skad, pol.dokad, pol.godzina_odjazdu, pol.czas_min, pol.liczba_przesiadek, pol.przewoznik) == (
            "Warszawa Centralna",
            "Toruń Główny",
            time(5, 30),
            130,
            0,
            "Polregio",
        )
        assert pol.punktualnosc == 0.85 and pol.ocena_bezpieczenstwa == 5
        warianty = zestawienie(s, s.get(Delegacja, ident))["warianty"]
        dodany = next(w for w in warianty if w["id_przejazdu"] == p.id_przejazdu)
        assert "Rozkład PKP PLK" in dodany["zrodlo"] and not dodany["spozniony"]
        log = s.scalar(
            select(LogDecyzji).where(
                LogDecyzji.typ_decyzji == "Dodanie wariantu podróży",
                LogDecyzji.wybrany_wariant == f"Tam: {wariant.id_polaczenia}",
            )
        )
        assert log is not None and "ZOL-003" in log.uzasadnienie


def test_ponowienie_tym_samym_kluczem_nie_dubluje(atrapa):
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    w = wybor()
    with sesja() as s:
        zakoncz(przyjmij_polaczenie_kolejowe(s, broker, ident, s.get(Zolnierz, "ZOL-003"), w))
    with sesja() as s:
        zakoncz(przyjmij_polaczenie_kolejowe(s, broker, ident, s.get(Zolnierz, "ZOL-003"), w))
    with sesja() as s:
        assert len(list(s.scalars(select(Przejazd).where(Przejazd.numer_kursu == "R 38100")))) == 1
    assert len(atrapa.zapytania) == 1  # drugie dodanie korzysta z bufora


def test_polaczenia_spoza_rozkladu_nie_mozna_dodac(atrapa):
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s, pytest.raises(HTTPException) as e:
        zakoncz(przyjmij_polaczenie_kolejowe(s, broker, ident, s.get(Zolnierz, "ZOL-003"), wybor(id_kursu="2026-999")))
    assert e.value.status_code == 409 and "Wyszukaj ponownie" in e.value.detail


def test_tam_z_przyjazdem_po_rozpoczeciu_nie_mozna_dodac(atrapa):
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s, pytest.raises(HTTPException) as e:
        zakoncz(przyjmij_polaczenie_kolejowe(s, broker, ident, s.get(Zolnierz, "ZOL-003"), wybor(id_kursu="2026-101")))
    assert e.value.status_code == 422 and "po rozpoczęciu przedsięwzięcia (07.12.2026 08:00)" in e.value.detail
    with sesja() as s:
        assert s.scalar(select(Przejazd).where(Przejazd.numer_kursu == "IC 5310")) is None


def test_dojazd_dzien_wczesniej_dozwolony_z_ostrzezeniem_o_rozliczeniu(atrapa):
    """Przejazd może wykraczać poza termin delegacji; ta doba nie jest objęta rozliczeniem bez zmiany terminu."""
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s:
        wynik = polaczenia_kolejowe(ident, "Tam", None, None, date(2026, 12, 6), None, s, s.get(Zolnierz, "ZOL-003"))
        ic = next(p for p in wynik["polaczenia"] if p["id_kursu"] == "2026-101")
        assert ic["powod_blokady"] is None and ic["zgodny_z_terminem"] and ic["poza_terminem_delegacji"]
        wariant = zakoncz(
            przyjmij_polaczenie_kolejowe(
                s, broker, ident, s.get(Zolnierz, "ZOL-003"), wybor(data="2026-12-06", id_kursu="2026-101")
            )
        )
    with sesja() as s:
        p = s.scalar(select(Przejazd).where(Przejazd.id_polaczenia == wariant.id_polaczenia))
        assert p.data_przejazdu == date(2026, 12, 6) and "poza terminem delegacji" in p.powod_zmiany


def test_powrot_przed_dniem_zakonczenia_zablokowany_a_w_dniu_zakonczenia_dozwolony(monkeypatch):
    monkeypatch.setattr(
        r,
        "urlopen",
        AtrapaPlk(
            odpowiedz=odpowiedz_rozkladu(
                [
                    trasa(
                        201,
                        ["2026-12-10", "2026-12-11"],
                        postoj(12345, 1, odjazd="16:00:00", numer="5311"),
                        postoj(33605, 2, przyjazd="18:35:00"),
                    )
                ]
            )
        ),
    )
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    akceptujacy = "ZOL-001"
    with sesja() as s:
        u = s.get(Zolnierz, akceptujacy)
        wczesniej = polaczenia_kolejowe(ident, "Powrót", None, None, date(2026, 12, 10), None, s, u)
        assert "przed dniem zakończenia przedsięwzięcia (11.12.2026)" in wczesniej["polaczenia"][0]["powod_blokady"]
        with pytest.raises(HTTPException) as e:
            zakoncz(
                przyjmij_polaczenie_kolejowe(
                    s,
                    broker,
                    ident,
                    u,
                    wybor(kierunek="Powrót", skad="Toruń", dokad="Warszawa", data="2026-12-10").model_copy(
                        update={"id_kursu": "2026-201"}
                    ),
                )
            )
        assert e.value.status_code == 422
        w_dniu = polaczenia_kolejowe(ident, "Powrót", None, None, date(2026, 12, 11), None, s, u)
        assert w_dniu["polaczenia"][0]["powod_blokady"] is None
        assert not w_dniu["polaczenia"][0]["poza_terminem_delegacji"]
        zakoncz(
            przyjmij_polaczenie_kolejowe(
                s,
                broker,
                ident,
                u,
                wybor(kierunek="Powrót", skad="Toruń", dokad="Warszawa", data="2026-12-11").model_copy(
                    update={"id_kursu": "2026-201"}
                ),
            )
        )
    with sesja() as s:
        p = s.scalar(select(Przejazd).where(Przejazd.numer_kursu == "IC 5311"))
        assert (p.kierunek, p.data_przejazdu) == ("Powrót", date(2026, 12, 11))


def test_agent_odrzuca_przyjazd_po_rozpoczeciu_nawet_z_pominieciem_api(atrapa):
    """Druga linia obrony: reguła sprawdzana także przez Agenta Transportu."""
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s:
        wariant = zakoncz(przyjmij_polaczenie_kolejowe(s, AtrapaBrokera(), ident, s.get(Zolnierz, "ZOL-003"), wybor()))
    dane = {**wariant.model_dump(mode="json"), "godzina_odjazdu": "06:10:00", "czas_min": 155, "id_osoby": "ZOL-003"}
    zakoncz(broker.publikuj(Komunikat(typ=Typ.PROPOZYCJA_TRANSPORTU, id_delegacji=ident, dane=dane)))
    with sesja() as s:
        assert s.scalar(select(Przejazd).where(Przejazd.numer_kursu == "R 38100")) is None


def test_granice_bez_przedsiewziecia_to_dni_delegacji():
    d = Delegacja(miejsce_docelowe="Gdańsk", data_wyjazdu=date(2026, 12, 7), data_powrotu=date(2026, 12, 9))
    with sesja() as s:
        granice = granice_przejazdu(s, d)
    assert granice["Tam"][0] == datetime(2026, 12, 8, 0, 0) and "dniu wyjazdu delegacji" in granice["Tam"][1]
    assert granice["Powrót"][0] == datetime(2026, 12, 9, 0, 0) and "dniem powrotu delegacji" in granice["Powrót"][1]
    assert powod_blokady_przejazdu(granice, "Tam", datetime(2026, 12, 7, 20), datetime(2026, 12, 7, 23, 59)) is None
    assert powod_blokady_przejazdu(granice, "Tam", datetime(2026, 12, 7, 23), datetime(2026, 12, 8, 1)) is not None


def test_osoba_spoza_delegacji_nie_widzi_rozkladu(atrapa):
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s, pytest.raises(HTTPException) as e:
        polaczenia_kolejowe(ident, "Tam", None, None, None, None, s, s.get(Zolnierz, "ZOL-004"))
    assert e.value.status_code == 404 and atrapa.zapytania == []


def test_niedostepny_rozklad_daje_503(monkeypatch):
    monkeypatch.setattr(r, "urlopen", AtrapaPlk(blad=HTTPError("u", 429, "Too Many", {}, None)))
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s, pytest.raises(HTTPException) as e:
        polaczenia_kolejowe(ident, "Tam", None, None, None, None, s, s.get(Zolnierz, "ZOL-003"))
    assert e.value.status_code == 503 and "limit" in e.value.detail


def test_agent_odrzuca_wariant_z_rozkladu_od_osoby_spoza_delegacji(atrapa):
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    with sesja() as s:
        wariant = zakoncz(przyjmij_polaczenie_kolejowe(s, AtrapaBrokera(), ident, s.get(Zolnierz, "ZOL-003"), wybor()))
    dane = {**wariant.model_dump(mode="json"), "id_osoby": "ZOL-004"}
    zakoncz(broker.publikuj(Komunikat(typ=Typ.PROPOZYCJA_TRANSPORTU, id_delegacji=ident, dane=dane)))
    with sesja() as s:
        assert s.scalar(select(Przejazd).where(Przejazd.numer_kursu == "R 38100")) is None


def test_reczna_oferta_nadal_tylko_dla_osoby_akceptujacej(atrapa):
    """Delegowany może dodać połączenie z rozkładu, ale nie dowolną ofertę ręczną."""
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    dane = {
        "klucz": str(uuid4()),
        "kierunek": "Tam",
        "przewoznik": "Ręczny",
        "srodek_transportu": "kolej",
        "godzina_odjazdu": "06:00",
        "czas_min": 120,
        "koszt": "10.00",
        "liczba_przesiadek": 0,
        "punktualnosc": "90",
        "ocena_bezpieczenstwa": 4,
        "zrodlo": "Oferta ręczna",
        "id_osoby": "ZOL-003",
    }
    zakoncz(broker.publikuj(Komunikat(typ=Typ.PROPOZYCJA_TRANSPORTU, id_delegacji=ident, dane=dane)))
    with sesja() as s:
        assert s.scalar(select(Przejazd).where(Przejazd.uzasadnienie.like("Oferta wprowadzona%"))) is None


# ---------------------------------------------------------------- ekran


@pytest.fixture
def klient():
    broker = BrokerTestowy()
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        c.broker = broker
        yield c
    app.dependency_overrides.clear()


def test_ekran_wyszukania_i_dodania_polaczenia(klient, atrapa):
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-003")
    assert "Szukaj dojazdu" in klient.get(f"/app/wnioski/{ident}/podroz").text
    strona = klient.get(f"/app/wnioski/{ident}/podroz/kolej", params={"kierunek": "Tam", "szukaj": "1"})
    assert strona.status_code == 200
    assert "IC 5310" in strona.text and "Warszawa Centralna" in strona.text and "PKP Intercity" in strona.text
    assert "Zdąży na rozpoczęcie" in strona.text and "Nie można dodać: Przyjazd 07.12.2026 08:45" in strona.text
    assert strona.text.count("disabled") == 2 and "Warunek dodania: przyjazd nie po rozpoczęciu" in strona.text
    csrf = klient.headers["X-CSRF-Token"]
    odp = klient.post(
        f"/app/wnioski/{ident}/podroz/kolej",
        data={
            "csrf": csrf,
            "klucz": str(uuid4()),
            "kierunek": "Tam",
            "skad": "Warszawa",
            "dokad": "Toruń",
            "data": "2026-12-07",
            "id_kursu": "2026-102",
        },
    )
    assert odp.status_code == 303 and "/podroz?oferta=M-" in odp.headers["location"]
    with sesja() as s:
        assert s.scalar(select(Przejazd).where(Przejazd.numer_kursu == "R 38100")).koszt == Decimal("69.90")


def test_ekran_bez_pola_ceny_i_ocen_wartosci_systemu_tylko_do_odczytu(klient, atrapa):
    """S22IT1S0P2-240: bez ceny biletu. S22IT1S0P2-245: punktualność i ocena bezpieczeństwa tylko do odczytu."""
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-003")
    strona = klient.get(f"/app/wnioski/{ident}/podroz/kolej", params={"kierunek": "Tam", "szukaj": "1"}).text
    assert 'name="koszt"' not in strona and "Koszt wyliczy system z odległości trasy" in strona
    assert 'name="punktualnosc"' not in strona and 'name="ocena_bezpieczenstwa"' not in strona
    assert "Punktualność 85% · ocena bezpieczeństwa 5/5 – szacunek systemu" in strona
    odp = klient.post(
        f"/app/wnioski/{ident}/podroz/kolej",
        data={
            "csrf": klient.headers["X-CSRF-Token"],
            "klucz": str(uuid4()),
            "kierunek": "Tam",
            "skad": "Warszawa",
            "dokad": "Toruń",
            "data": "2026-12-07",
            "id_kursu": "2026-102",
            "punktualnosc": "150",  # podrobione pole formularza – ignorowane
            "ocena_bezpieczenstwa": "1",
        },
    )
    assert odp.status_code == 303
    with sesja() as s:
        pol = s.get(Polaczenie, odp.headers["location"].split("oferta=")[1])
        assert (pol.punktualnosc, pol.ocena_bezpieczenstwa) == (0.85, 5)
    api = klient.post(
        f"/delegacje/{ident}/polaczenia-kolejowe",
        json={
            "klucz": str(uuid4()),
            "kierunek": "Tam",
            "skad": "Warszawa",
            "dokad": "Toruń",
            "data": "2026-12-07",
            "id_kursu": "2026-102",
            "punktualnosc": 99,
        },
    )
    assert api.status_code == 422  # API też nie przyjmuje ocen od dodającego


def test_ekran_niedostepnego_rozkladu_pozwala_ponowic(klient, monkeypatch):
    monkeypatch.setattr(r, "urlopen", AtrapaPlk(blad=HTTPError("u", 429, "Too Many", {}, None)))
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-001")
    strona = klient.get(f"/app/wnioski/{ident}/podroz/kolej", params={"kierunek": "Tam", "szukaj": "1"}).text
    assert "Rozkład niedostępny" in strona and "Ponów wyszukiwanie" in strona and "Dodaj wariant ręcznie" in strona


def test_ekran_brak_polaczen_proponuje_inna_date(klient, monkeypatch):
    monkeypatch.setattr(r, "urlopen", AtrapaPlk(odpowiedz=odpowiedz_rozkladu([])))
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-003")
    strona = klient.get(f"/app/wnioski/{ident}/podroz/kolej", params={"kierunek": "Tam", "szukaj": "1"}).text
    assert "Brak połączeń dla podanych kryteriów" in strona and "Szukaj 08.12.2026" in strona
    assert "Szukaj 06.12.2026" in strona  # dzień przed terminem delegacji też można sprawdzić
