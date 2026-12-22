"""S22IT1S0P2-247: cena biletu PKP Intercity z e-IC, a gdy się nie uda – komunikat i stawka za km.

Wyłącznie atrapy: transport HTTP (`httpx.MockTransport`) albo podmieniona funkcja pobierania – bez sieci.
"""

import asyncio
import json
import threading
from datetime import date, datetime
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from pomoc_brokera import BrokerTestowy
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select
from test_rozklad_plk import zakoncz

from kwatermistrz import ceny_eic as c
from kwatermistrz.agents.transport import AgentTransportu
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.api.schemas import WniosekIn
from kwatermistrz.api.wnioski import zarejestruj_wniosek
from kwatermistrz.config import Settings, settings
from kwatermistrz.db import sesja
from kwatermistrz.koszty_przejazdu import przelicz_koszty
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import Delegacja, Polaczenie, Przejazd

# ---------------------------------------------------------------- atrapa bramki e-IC


def odpowiedz_pociagi(dzien="2026-12-07"):
    def kurs(ident, kat, nr, odj, prz, st_do=226):
        return {
            "idPolaczenia": ident,
            "dataWyjazdu": f"{dzien} {odj}:00",
            "dataPrzyjazdu": f"{dzien} {prz}:00",
            "pociagi": [
                {
                    "stacjaWyjazdu": 242,
                    "stacjaPrzyjazdu": st_do,
                    "nrPociagu": nr,
                    "kategoriaPociagu": kat,
                    "dataWyjazdu": f"{dzien} {odj}:00",
                    "dataPrzyjazdu": f"{dzien} {prz}:00",
                }
            ],
        }

    przesiadka = kurs(9, "IC", 1, "10:00", "14:00")
    przesiadka["pociagi"].append(dict(przesiadka["pociagi"][0], nrPociagu=2))
    return {
        "polaczenia": [
            kurs(1, "IC", 18130, "06:10", "08:45"),
            kurs(2, "TLK", 28108, "16:20", "19:05"),
            kurs(3, "R", 90001, "15:05", "18:40"),  # Polregio – pomijamy
            przesiadka,  # z przesiadką – pomijamy
        ],
        "bledy": [],
    }


CENY = {
    "cenyPolaczen": [
        {"idPolaczenia": 1, "ceny": [{"klasa": 1, "cena": 8700}, {"klasa": 2, "cena": 6700}]},
        {"idPolaczenia": 2, "ceny": [{"klasa": 1, "cena": 8000}, {"klasa": 2, "cena": 6100}]},
    ],
    "bledy": [],
}


class AtrapaBramki:
    def __init__(self, pociagi=None, ceny=None, status=200):
        self.pociagi, self.ceny, self.status, self.zapytania = pociagi or odpowiedz_pociagi(), ceny or CENY, status, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        cialo = json.loads(request.content)
        self.zapytania.append((request.url.path.rsplit("/", 1)[-1], cialo, dict(request.headers)))
        if self.status != 200:
            return httpx.Response(self.status, text="błąd")
        return httpx.Response(200, json=self.pociagi if request.url.path.endswith("Pociagi") else self.ceny)

    @property
    def transport(self):
        return httpx.MockTransport(self)


@pytest.fixture
def wlaczone(monkeypatch):
    monkeypatch.setattr(settings, "ceny_eic", True)
    c.wyczysc_bufor()
    yield
    c.wyczysc_bufor()


# ---------------------------------------------------------------- pobieranie


def test_pobiera_ceny_bezposrednich_kursow_pkp_ic_w_klasie_2():
    atrapa = AtrapaBramki()
    ceny = c.pobierz_ceny(242, 226, date(2026, 12, 7), transport=atrapa.transport)
    assert [(k.opis_kursu, k.odjazd, k.cena) for k in ceny] == [
        ("IC 18130", datetime(2026, 12, 7, 6, 10), Decimal("67.00")),
        ("TLK 28108", datetime(2026, 12, 7, 16, 20), Decimal("61.00")),
    ]
    (p, cialo_p, naglowki), (s, cialo_s, _) = atrapa.zapytania
    assert (p, s) == ("Pociagi", "Sprzedaz")
    assert cialo_p["metoda"] == "wyszukajPolaczenia" and cialo_p["polaczeniaBezposrednie"] == 1
    assert (cialo_p["stacjaWyjazdu"], cialo_p["stacjaPrzyjazdu"]) == (242, 226)
    assert cialo_p["dataWyjazdu"] == "2026-12-07 00:00:00"
    assert naglowki["app-version"] == c.WERSJA_APLIKACJI
    assert cialo_s["metoda"] == "sprawdzCenyLite" and cialo_s["podrozni"] == [{"kodZakupowyZnizki": 1010}]
    assert [p["idPolaczenia"] for p in cialo_s["polaczenia"]] == [1, 2]  # bez Polregio i przesiadek
    assert cialo_s["polaczenia"][0]["odcinki"] == [
        {
            "wyjazdData": "2026-12-07 06:10:00",
            "stacjaOdKod": 242,
            "stacjaDoKod": 226,
            "pociagNr": 18130,
            "kategoriaPociagu": "IC",
        }
    ]
    # Bez danych osobowych: tylko stacje, data, pociągi i kod biletu normalnego
    assert "ZOL" not in json.dumps([cialo_p, cialo_s])


@pytest.mark.parametrize(
    "atrapa",
    [
        AtrapaBramki(status=500),
        AtrapaBramki(pociagi={"polaczenia": [], "bledy": [{"kod": 1}]}),
        AtrapaBramki(ceny={"cenyPolaczen": "zmieniony format"}),
    ],
)
def test_blad_bramki_konczy_sie_bladem_cen(atrapa):
    with pytest.raises(c.BladCenEIC):
        c.pobierz_ceny(242, 226, date(2026, 12, 7), transport=atrapa.transport)


def test_brak_kursow_pkp_ic_to_pusta_lista_bez_zapytania_o_ceny():
    atrapa = AtrapaBramki(pociagi={"polaczenia": [], "bledy": []})
    assert c.pobierz_ceny(242, 226, date(2026, 12, 7), transport=atrapa.transport) == []
    assert [z[0] for z in atrapa.zapytania] == ["Pociagi"]


def test_bufor_nie_powtarza_zapytan_i_dopasowuje_kurs(wlaczone):
    atrapa = AtrapaBramki()
    for _ in range(3):
        trasa = c.trasa_do_pobrania("Warszawa", "Toruń", date(2026, 12, 7))
        if trasa:
            c.pobierz_do_bufora(*trasa, transport=atrapa.transport)
    assert len(atrapa.zapytania) == 2  # raz Pociagi, raz Sprzedaz
    po_numerze, komunikat = c.cena_z_bufora(
        "Warszawa", "toruń ", datetime(2026, 12, 7, 6, 12), "PKP Intercity", "IC 18130"
    )
    assert komunikat is None and po_numerze.cena == Decimal("67.00")
    po_godzinie, _ = c.cena_z_bufora("Warszawa", "Toruń", datetime(2026, 12, 7, 16, 20), "PKP Intercity (TLK)", None)
    assert po_godzinie.opis_kursu == "TLK 28108"
    brak, komunikat = c.cena_z_bufora("Warszawa", "Toruń", datetime(2026, 12, 7, 9, 0), "PKP Intercity", "IC 5310")
    assert brak is None and komunikat == c.KOMUNIKAT_BRAKU_CENY
    assert c.cena_z_bufora("Warszawa", "Toruń", datetime(2026, 12, 8, 6, 10), "PKP Intercity", None) == (None, None)


def test_wylaczone_albo_miasto_spoza_tabeli_nic_do_pobrania(monkeypatch):
    assert c.trasa_do_pobrania("Warszawa", "Toruń", date(2026, 12, 7)) is None  # ceny_eic=False
    monkeypatch.setattr(settings, "ceny_eic", True)
    assert c.trasa_do_pobrania("Warszawa", "Zegrze", date(2026, 12, 7)) is None


@pytest.mark.parametrize(
    "przewoznik, numer, wynik",
    [
        ("PKP Intercity", "IC 5310", True),
        ("PKP Intercity (TLK)", None, True),
        ("PKP Intercity", "EIP 3510", True),
        ("Polregio", "R 38100", False),
        ("Polregio przez Kutno", None, False),
        ("Koleje Mazowieckie", "KM 1234", False),
    ],
)
def test_wyceniamy_tylko_kursy_pkp_intercity(przewoznik, numer, wynik):
    assert c.kurs_pkp_ic(przewoznik, numer) is wynik


# ---------------------------------------------------------------- koszt wariantów


def zatwierdzona_delegacja(broker) -> str:
    """Warszawa → Toruń 07–11.12, kolej, bez przedsięwzięcia."""
    with sesja() as s:
        d = zakoncz(
            zarejestruj_wniosek(
                s,
                broker,
                WniosekIn(
                    id_zolnierza="ZOL-003",
                    cel_wyjazdu="Szkolenie z logistyki",
                    miejsce_docelowe="Toruń",
                    data_wyjazdu="2026-12-07",
                    data_powrotu="2026-12-11",
                    srodek_transportu="kolej",
                    podstawa_numer_rozkazu="Rozkaz dzienny nr 1/2026",
                    podstawa_data_rozkazu="2026-11-30",
                    potrzeba_zakwaterowania=False,
                ),
            )
        )
        ident = d.id_delegacji
    asyncio.run(  # pobieranie cen idzie do wątku
        broker.publikuj(
            Komunikat(
                typ=Typ.DECYZJA_PRZELOZONEGO, id_delegacji=ident, dane={"id_osoby": "ZOL-001", "decyzja": "Zgoda"}
            )
        )
    )
    return ident


def zatwierdzona_delegacja_bez_cen(monkeypatch) -> str:
    monkeypatch.setattr(settings, "ceny_eic", False)
    ident = zatwierdzona_delegacja(BrokerTestowy())
    monkeypatch.setattr(settings, "ceny_eic", True)
    return ident


def warianty_tam(ident) -> dict[str, Przejazd]:
    with sesja() as s:
        rows = s.scalars(select(Przejazd).where(Przejazd.id_delegacji == ident, Przejazd.kierunek == "Tam")).all()
        return {s.get(Polaczenie, r.id_polaczenia).przewoznik: r for r in rows}


def atrapa_pobierania(monkeypatch, wynik):
    """Agent woła `pobierz_do_bufora` bez transportu – podmieniamy samo pobieranie."""
    wywolania = []

    def pobierz(kod_od, kod_do, dzien, **kwargs):
        wywolania.append((kod_od, kod_do, dzien))
        if isinstance(wynik, Exception):
            raise wynik
        return [k for k in wynik if k.odjazd.date() == dzien]

    monkeypatch.setattr(c, "pobierz_ceny", pobierz)
    return wywolania


KURSY = [
    c.CenaKursu(datetime(2026, 12, 7, 6, 10), "IC", 18130, Decimal("67.00")),
    c.CenaKursu(datetime(2026, 12, 7, 16, 20), "TLK", 28108, Decimal("61.00")),
]


def test_agent_wycenia_kursy_pkp_ic_z_e_ic_a_polregio_stawka_za_km(wlaczone, monkeypatch):
    wywolania = atrapa_pobierania(monkeypatch, KURSY)
    ident = zatwierdzona_delegacja(BrokerTestowy())
    assert sorted(wywolania, key=lambda w: w[2]) == [(242, 226, date(2026, 12, 7)), (226, 242, date(2026, 12, 11))]
    w = warianty_tam(ident)
    ic, tlk, polregio = w["PKP Intercity (IC)"], w["PKP Intercity (TLK)"], w["Polregio przez Kutno"]
    assert (ic.koszt, ic.koszt_indywidualny) == (Decimal("67.00"), Decimal("67.00"))
    assert ic.zrodlo_ceny.startswith("e-IC: IC 18130, bilet normalny, klasa 2 – 67,00 zł, pobrano ")
    assert tlk.koszt == Decimal("61.00") and tlk.zrodlo_ceny.startswith("e-IC: TLK 28108")
    assert polregio.zrodlo_ceny is None and polregio.koszt == Decimal("69.90")  # 233 km × 0,30 zł/km
    # Ponowne przeliczenie (np. po dodaniu wariantu) nie nadpisuje ceny z e-IC stawką za km
    with sesja() as s:
        przelicz_koszty(s, s.get(Delegacja, ident))
    assert warianty_tam(ident)["PKP Intercity (IC)"].koszt == Decimal("67.00")


def test_brak_ceny_e_ic_komunikat_i_stawka_za_km(wlaczone, monkeypatch):
    atrapa_pobierania(monkeypatch, c.BladCenEIC("e-IC: ConnectError"))
    ident = zatwierdzona_delegacja(BrokerTestowy())
    ic = warianty_tam(ident)["PKP Intercity (IC)"]
    assert ic.zrodlo_ceny == c.KOMUNIKAT_BLEDU_POBRANIA
    assert ic.koszt == Decimal("93.20")  # 233 km × 0,40 zł/km (kolej dalekobieżna)
    with sesja() as s:
        from kwatermistrz.podroze import zestawienie

        (w,) = [w for w in zestawienie(s, s.get(Delegacja, ident))["warianty"] if w["id_przejazdu"] == ic.id_przejazdu]
    assert w["opis_kosztu"].startswith("Nie udało się pobrać aktualnej ceny. Stawka liczona według km. ")


def test_kurs_ic_bez_ceny_w_e_ic_dostaje_komunikat(wlaczone, monkeypatch):
    atrapa_pobierania(monkeypatch, KURSY[1:])  # e-IC nie ma kursu 06:10
    ident = zatwierdzona_delegacja(BrokerTestowy())
    w = warianty_tam(ident)
    assert w["PKP Intercity (IC)"].zrodlo_ceny == c.KOMUNIKAT_BRAKU_CENY
    assert w["PKP Intercity (TLK)"].koszt == Decimal("61.00")


@pytest.fixture
def klient():
    broker = BrokerTestowy()
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as k:
        k.broker = broker
        yield k
    app.dependency_overrides.clear()


def test_domyslnie_wylaczone_bez_zapytan_i_bez_komunikatu(monkeypatch):
    """Przegląd PO #75: po wdrożeniu nic nie pyta e-IC, dopóki PO nie ustawi CENY_EIC=true."""
    monkeypatch.delenv("CENY_EIC", raising=False)
    assert Settings(_env_file=None).ceny_eic is False
    monkeypatch.setenv("CENY_EIC", "true")
    assert Settings(_env_file=None).ceny_eic is True
    wywolania = atrapa_pobierania(monkeypatch, KURSY)
    ic = warianty_tam(zatwierdzona_delegacja(BrokerTestowy()))["PKP Intercity (IC)"]  # conftest: ceny_eic=False
    assert wywolania == []
    assert (ic.koszt, ic.zrodlo_ceny) == (Decimal("93.20"), None)


@pytest.mark.parametrize(
    "wynik, komunikat",
    [
        (KURSY[1:], "Brak ceny dla tego połączenia. Stawka liczona według km"),
        (c.BladCenEIC("e-IC: ConnectError"), "Nie udało się pobrać aktualnej ceny. Stawka liczona według km"),
    ],
)
def test_ekrany_rozrozniaja_brak_kursu_i_blad_pobierania(wlaczone, monkeypatch, klient, wynik, komunikat):
    atrapa_pobierania(monkeypatch, wynik)
    ident = zatwierdzona_delegacja(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-003")
    for adres in (f"/app/wnioski/{ident}/podroz", f"/app/wnioski/{ident}/przejazd"):
        strona = klient.get(adres).text
        assert komunikat in strona, adres
        if isinstance(wynik, list) and adres.endswith("/podroz"):
            assert "Cena biletu z e-IC" in strona


def test_pobieranie_nie_wstrzymuje_petli_agentow(wlaczone, monkeypatch):
    """Przegląd PO #75: oba kierunki czekają na e-IC, a pętla agentów w tym czasie działa dalej."""
    ident = zatwierdzona_delegacja_bez_cen(monkeypatch)
    oba_czekaja, puszczone = threading.Barrier(3), threading.Event()

    def wolne_pobieranie(kod_od, kod_do, dzien, **kwargs):
        oba_czekaja.wait(timeout=5)
        assert puszczone.wait(timeout=5)  # w pętli agentów nikt by tego nie ustawił – test by nie przeszedł
        return []

    monkeypatch.setattr(c, "pobierz_ceny", wolne_pobieranie)

    async def scenariusz():
        agent = AgentTransportu(BrokerTestowy())
        zadanie = asyncio.create_task(agent.przed_transakcja(Komunikat(typ=Typ.ZADANIE_TRANSPORTU, id_delegacji=ident)))
        await asyncio.to_thread(oba_czekaja.wait, 5)
        assert not zadanie.done()
        puszczone.set()
        await asyncio.wait_for(zadanie, 5)

    asyncio.run(scenariusz())
    assert c.trasa_do_pobrania("Warszawa", "Toruń", date(2026, 12, 7)) is None  # oba kierunki w buforze
    assert c.trasa_do_pobrania("Toruń", "Warszawa", date(2026, 12, 11)) is None


def test_blad_przygotowania_nie_zatrzymuje_obslugi(wlaczone, monkeypatch):
    atrapa_pobierania(monkeypatch, RuntimeError("nieprzewidziany błąd"))
    ident = zatwierdzona_delegacja(BrokerTestowy())
    assert warianty_tam(ident)["PKP Intercity (IC)"].koszt == Decimal("93.20")
