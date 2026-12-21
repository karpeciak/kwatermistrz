"""S22IT1S0P2-208 – rekomendacja przejazdu i noclegu z uzasadnieniem AI (podzadanie 212).

Testy nie łączą się z modelem: `KlientTestowy` (tests/pomoc_ai.py) zwraca przygotowane odpowiedzi.
Sprawdzają podział ról z warunków końcowych historyjki: wariant, koszt i limit liczą reguły, model pisze tylko
uzasadnienie, a odstępstwo od limitu zawsze trafia do człowieka.
"""

import asyncio
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pomoc_ai import WERSJA_TESTOWA, KlientTestowy
from pomoc_sesji import zaloguj, zaloguj_z_csrf
from sqlalchemy import func, select
from test_transport import decyzja, przygotuj, rekomendowane
from test_zakwaterowanie import dobierz, propozycje, ustaw_obiekt, zatwierdzona

from kwatermistrz import ai
from kwatermistrz.agents import AGENCI
from kwatermistrz.agents.transport import TYP_REKOMENDACJI, UZASADNIENIE_ALTERNATYWY, UZASADNIENIE_REGUL
from kwatermistrz.agents.zakwaterowanie import TYP_DECYZJI as TYP_NOCLEGU
from kwatermistrz.ai import BladModelu
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.audit import PROG_PEWNOSCI
from kwatermistrz.db import sesja
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import Delegacja, LogDecyzji, Przejazd, StatusRezerwacji, Zakwaterowanie
from kwatermistrz.podroze import zestawienie
from kwatermistrz.rekomendacje_ai import MAKS_DLUGOSC, ZNACZNIK_AI, uzasadnienie_z_odpowiedzi

TEKST = "Jedyny przyjazd przed rozpoczęciem zajęć, bez przesiadek i z wysoką punktualnością."
TEKST_NOCLEGU = "Obiekt wojskowy w limicie, z dojazdem na czas – ma pierwszeństwo przed hotelem cywilnym."


def decyzje(typ: str) -> list[LogDecyzji]:
    with sesja() as s:
        wynik = list(s.scalars(select(LogDecyzji).where(LogDecyzji.typ_decyzji == typ).order_by(LogDecyzji.id_decyzji)))
        s.expunge_all()
        return wynik


def przejazdy_rekomendowane() -> list[Przejazd]:
    with sesja() as s:
        wynik = list(s.scalars(select(Przejazd).where(Przejazd.rekomendowany).order_by(Przejazd.kierunek)))
        s.expunge_all()
        return wynik


# ---------------------------------------------------------------- Agent Transportu (209)


def test_bez_warstwy_ai_rekomendacja_przejazdu_ma_uzasadnienie_regulowe(broker):
    assert przygotuj(broker).wynik == "Sukces"

    assert all(r.uzasadnienie == UZASADNIENIE_REGUL for r in przejazdy_rekomendowane())
    assert {d.rodzaj_decyzji for d in decyzje(TYP_REKOMENDACJI)} == {"Regułowa"}


def test_model_uzasadnia_rekomendacje_przejazdu_bez_zmiany_wariantu(broker):
    model = KlientTestowy({"uzasadnienie": TEKST, "pewnosc": 0.9})
    ai.ustaw_klienta(model)

    assert przygotuj(broker).wynik == "Sukces"

    rekomendowane_przejazdy = przejazdy_rekomendowane()
    assert len(rekomendowane_przejazdy) == 2
    assert all(r.uzasadnienie == ZNACZNIK_AI + TEKST for r in rekomendowane_przejazdy)
    with sesja() as s:  # rekomendacja wynika z reguł – ta sama para co w zestawieniu
        assert {r.id_przejazdu for r in rekomendowane_przejazdy} == set(rekomendowane(s).values())
    wpisy = decyzje(TYP_REKOMENDACJI)
    assert len(wpisy) == 2 and len(model.zapytania) == 2
    for wpis in wpisy:
        assert wpis.rodzaj_decyzji == "Probabilistyczna"
        assert wpis.wersja_modelu == WERSJA_TESTOWA
        assert wpis.pewnosc == pytest.approx(0.9)
        assert wpis.uzasadnienie.startswith(TEKST) and "[Reguły:" in wpis.uzasadnienie
        assert wpis.wymaga_zatwierdzenia  # koszt przejazdu – decyzja finansowa zawsze do weryfikacji
    assert {wpis.wybrany_wariant.split(":")[0] for wpis in wpisy} == {"Tam", "Powrót"}


def test_do_modelu_trafiaja_dane_wariantow_bez_danych_osobowych(broker):
    model = KlientTestowy({"uzasadnienie": TEKST, "pewnosc": 0.9})
    ai.ustaw_klienta(model)

    przygotuj(broker)

    tam = next(z["dane"] for z in model.zapytania if z["dane"]["kierunek"] == "Tam")
    assert tam["rozpoczecie_zajec"] == "07.12 09:00"
    assert {"przyjazd", "koszt_zl", "liczba_przesiadek"} <= tam["rekomendowany"].keys()
    assert all(not w["przyjazd_po_rozpoczeciu_zajec"] for w in [tam["rekomendowany"]])
    tekst = json.dumps(model.zapytania, ensure_ascii=False)
    assert "ZOL-" not in tekst and "DEL-T" not in tekst
    assert "nie zmieniaj go" in model.zapytania[0]["instrukcja"]


def test_model_jest_wolany_po_zatwierdzeniu_transakcji(broker):
    """Wywołanie modelu nie trzyma blokady delegacji – warianty są już zapisane, gdy model odpowiada."""
    zapisane_przy_wywolaniu = []

    class KlientSprawdzajacy(KlientTestowy):
        def zapytaj(self, instrukcja, dane, max_tokens=300):
            with sesja() as s:
                zapisane_przy_wywolaniu.append(s.scalar(select(func.count(Przejazd.id_przejazdu))))
            return super().zapytaj(instrukcja, dane, max_tokens)

    ai.ustaw_klienta(KlientSprawdzajacy({"uzasadnienie": TEKST, "pewnosc": 0.9}))

    przygotuj(broker)

    assert zapisane_przy_wywolaniu and all(liczba > 0 for liczba in zapisane_przy_wywolaniu)


@pytest.mark.parametrize(
    ("odpowiedz", "powod"),
    [
        (BladModelu("APITimeoutError"), "model niedostępny"),
        ({"uzasadnienie": "", "pewnosc": 0.9}, "puste uzasadnienie"),
        ({"uzasadnienie": "x" * (MAKS_DLUGOSC + 1), "pewnosc": 0.9}, "dłuższe niż"),
        ({"wynik": "brak pola", "pewnosc": 0.9}, "brak uzasadnienia"),
    ],
)
def test_awaria_lub_zla_odpowiedz_modelu_zostawia_uzasadnienie_regulowe(broker, odpowiedz, powod):
    ai.ustaw_klienta(KlientTestowy(odpowiedz))

    assert przygotuj(broker).wynik == "Sukces"

    assert all(r.uzasadnienie == UZASADNIENIE_REGUL for r in przejazdy_rekomendowane())
    for wpis in decyzje(TYP_REKOMENDACJI):
        assert wpis.rodzaj_decyzji == "Regułowa"
        assert powod in wpis.uzasadnienie and "decyzja według reguł" in wpis.uzasadnienie


def test_polecenie_modelu_nie_zmienia_wybranego_wariantu(broker):
    ai.ustaw_klienta(
        KlientTestowy({"uzasadnienie": TEKST, "wybrany_wariant": "Tam: POL-99", "rekomendowany": "inny", "pewnosc": 1})
    )

    przygotuj(broker)

    with sesja() as s:
        oczekiwane = set(rekomendowane(s).values())
    assert {r.id_przejazdu for r in przejazdy_rekomendowane()} == oczekiwane
    assert all("POL-99" not in d.wybrany_wariant for d in decyzje(TYP_REKOMENDACJI))


def test_wybrany_przejazd_jest_zapisany_razem_z_uzasadnieniem(broker):
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": TEKST, "pewnosc": 0.9}))
    przygotuj(broker)

    assert decyzja(broker).wynik == "Sukces"

    with sesja() as s:
        wybrane = list(s.scalars(select(Przejazd).where(Przejazd.status == StatusRezerwacji.WYBRANA)))
        assert len(wybrane) == 2
        assert all(r.uzasadnienie.startswith("Zaakceptowano rekomendację") for r in wybrane)
        assert all(ZNACZNIK_AI + TEKST in r.uzasadnienie for r in wybrane)


def test_zmiana_kryterium_usuwa_uzasadnienie_modelu_z_poprzedniej_rekomendacji(broker):
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": TEKST, "pewnosc": 0.9}))
    przygotuj(broker)
    with sesja() as s:
        szybkie = zestawienie(s, s.get(Delegacja, "DEL-T"), "czas")
        wybor = {
            "id_tam" if w["kierunek"] == "Tam" else "id_powrot": w["id_przejazdu"]
            for w in szybkie["warianty"]
            if w["rekomendowany"]
        }

    decyzja(broker, kryterium="czas", **wybor)

    with sesja() as s:
        for r in s.scalars(select(Przejazd).where(Przejazd.status == StatusRezerwacji.PROPOZYCJA)):
            assert not r.uzasadnienie.startswith(ZNACZNIK_AI)
            assert r.uzasadnienie != UZASADNIENIE_ALTERNATYWY or not r.rekomendowany


def test_ekran_podrozy_pokazuje_rekomendacje_z_uzasadnieniem_ai(broker):
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": TEKST, "pewnosc": 0.9}))
    przygotuj(broker)
    app.dependency_overrides[get_broker] = lambda: broker
    try:
        with TestClient(app, follow_redirects=False) as klient:
            zaloguj(klient, "ZOL-001")
            html = klient.get("/app/wnioski/DEL-T/podroz").text
    finally:
        app.dependency_overrides.clear()

    assert 'class="uzasadnienie-rekomendacji"' in html
    assert 'class="znacznik-ai"' in html and TEKST in html
    assert ZNACZNIK_AI not in html  # znacznik techniczny zamieniony na oznaczenie „AI”


# ---------------------------------------------------------------- Agent Zakwaterowania i odstępstwo (210)


def test_nocleg_w_limicie_rekomendowany_z_uzasadnieniem_modelu(broker):
    model = KlientTestowy({"uzasadnienie": TEKST_NOCLEGU, "pewnosc": 0.9})
    ai.ustaw_klienta(model)
    id_d = zatwierdzona()

    assert dobierz(broker, id_d).wynik == "Sukces"

    lista = propozycje(id_d)
    rekomendowany = [z for z in lista if z.rekomendowany]
    assert [z.id_obiektu for z in rekomendowany] == ["OBJ-02"]  # wojskowy pierwszy – reguła S22IT1S0P2-39
    assert rekomendowany[0].uzasadnienie == ZNACZNIK_AI + TEKST_NOCLEGU
    (wpis,) = decyzje(TYP_NOCLEGU)
    assert wpis.rodzaj_decyzji == "Probabilistyczna" and wpis.wybrany_wariant == "Hotel garnizonowy Chełmno"
    assert not wpis.wymaga_zatwierdzenia
    dane = model.zapytania[0]["dane"]
    assert dane["wymaga_odstepstwa"] is False and dane["rekomendowany"]["rodzaj"] == "Wojskowy"
    assert "ZOL-" not in json.dumps(model.zapytania, ensure_ascii=False)


def test_niska_pewnosc_modelu_wymaga_zatwierdzenia_czlowieka(broker):
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": TEKST_NOCLEGU, "pewnosc": PROG_PEWNOSCI - 0.25}))
    id_d = zatwierdzona()

    dobierz(broker, id_d)

    (wpis,) = decyzje(TYP_NOCLEGU)
    assert wpis.rodzaj_decyzji == "Probabilistyczna" and wpis.wymaga_zatwierdzenia


def test_bez_warstwy_ai_nocleg_ma_uzasadnienie_regulowe(broker):
    id_d = zatwierdzona()

    dobierz(broker, id_d)

    (rekomendowany,) = [z for z in propozycje(id_d) if z.rekomendowany]
    assert rekomendowany.uzasadnienie.startswith("Rekomendacja: obiekt wojskowy ma pierwszeństwo")
    assert "60,00 zł za dobę w limicie 300,00 zł" in rekomendowany.uzasadnienie


def test_warianty_ponad_limitem_maja_uzasadnienie_odstepstwa_z_regul(broker):
    """Scenariusz 2a: kwoty przekroczenia liczą reguły, model dopisuje tylko opis; decyzja zawsze dla człowieka."""
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": "Najbliższy obiekt z dojazdem na czas.", "pewnosc": 0.95}))
    ustaw_obiekt("OBJ-02", liczba_wolnych_miejsc=0)
    ustaw_obiekt("OBJ-03", liczba_wolnych_miejsc=0)
    id_d = zatwierdzona()

    dobierz(broker, id_d)

    (z,) = propozycje(id_d)
    assert z.wymaga_odstepstwa and z.rekomendowany
    pierwsza, druga = z.uzasadnienie.split("\n")
    assert pierwsza == ZNACZNIK_AI + "Najbliższy obiekt z dojazdem na czas."
    assert "340,00 zł za dobę przekracza limit 300,00 zł o 40,00 zł (łącznie 160,00 zł za pobyt)" in druga
    (wpis,) = decyzje(TYP_NOCLEGU)
    assert wpis.rodzaj_decyzji == "Probabilistyczna" and wpis.wymaga_zatwierdzenia  # odstępstwo mimo pewności 0,95


def test_wybor_wariantu_ponad_limitem_trafia_do_przelozonego_z_uzasadnieniem(broker):
    """Scenariusz 3a–4a: uzasadnienie delegowanego i systemu trafia do przełożonego, delegowany dostaje informację."""
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": "Najbliższy obiekt z dojazdem na czas.", "pewnosc": 0.95}))
    ustaw_obiekt("OBJ-02", liczba_wolnych_miejsc=0)
    ustaw_obiekt("OBJ-03", liczba_wolnych_miejsc=0)
    id_d = zatwierdzona()
    dobierz(broker, id_d)
    (z,) = propozycje(id_d)
    broker.wyslane.clear()

    agent = AGENCI["zakwaterowanie"](broker)
    k = Komunikat(
        typ=Typ.WYBOR_ZAKWATEROWANIA,
        id_delegacji=id_d,
        dane={"id_zakwaterowania": z.id_zakwaterowania, "uzasadnienie": "Brak innych miejsc w terminie."},
    )
    asyncio.run(agent.wykonaj(k, *agent.obslugi()[Typ.WYBOR_ZAKWATEROWANIA]))

    (z,) = propozycje(id_d)
    assert z.status == StatusRezerwacji.DO_DECYZJI_PRZELOZONEGO
    assert z.uzasadnienie.startswith("Brak innych miejsc w terminie.\nUzasadnienie systemu: ")
    assert "przekracza limit" in z.uzasadnienie
    adresaci = {k.dane["do"] for k in broker.wyslane if k.typ == Typ.POWIADOMIENIE}
    assert adresaci == {"ZOL-001", "ZOL-003"}  # przełożony do decyzji i informacja dla delegowanego


def test_akceptacja_rekomendowanego_noclegu_zapisuje_uzasadnienie(broker):
    id_d = zatwierdzona()
    dobierz(broker, id_d)
    (z,) = [z for z in propozycje(id_d) if z.rekomendowany]

    agent = AGENCI["zakwaterowanie"](broker)
    k = Komunikat(typ=Typ.WYBOR_ZAKWATEROWANIA, id_delegacji=id_d, dane={"id_zakwaterowania": z.id_zakwaterowania})
    asyncio.run(agent.wykonaj(k, *agent.obslugi()[Typ.WYBOR_ZAKWATEROWANIA]))

    with sesja() as s:
        wybrany = s.get(Zakwaterowanie, z.id_zakwaterowania)
        assert wybrany.status == StatusRezerwacji.WYBRANA
        assert wybrany.uzasadnienie.startswith("Rekomendacja: obiekt wojskowy")


def test_ekran_zakwaterowania_pokazuje_rekomendacje_i_uzasadnienie(broker):
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": TEKST_NOCLEGU, "pewnosc": 0.9}))
    id_d = zatwierdzona()
    dobierz(broker, id_d)
    app.dependency_overrides[get_broker] = lambda: broker
    try:
        with TestClient(app, follow_redirects=False) as klient:
            zaloguj_z_csrf(klient, "ZOL-003")
            html = klient.get(f"/app/wnioski/{id_d}/zakwaterowanie").text
    finally:
        app.dependency_overrides.clear()

    assert html.count('class="etykieta">Rekomendowany') == 1
    assert 'class="znacznik-ai"' in html and TEKST_NOCLEGU in html


# ---------------------------------------------------------------- walidacja odpowiedzi


def test_uzasadnienie_z_odpowiedzi_porzadkuje_biale_znaki():
    assert uzasadnienie_z_odpowiedzi({"uzasadnienie": "  Krótko\n i  jasno. "}) == "Krótko i jasno."
    with pytest.raises(ValueError):
        uzasadnienie_z_odpowiedzi({"uzasadnienie": 42})


def test_koszt_wariantu_nie_pochodzi_od_modelu(broker):
    ai.ustaw_klienta(KlientTestowy({"uzasadnienie": TEKST, "koszt": "1.00", "pewnosc": 0.9}))

    przygotuj(broker)

    with sesja() as s:
        koszty = [r.koszt for r in s.scalars(select(Przejazd))]
    assert all(k is None or k != Decimal("1.00") for k in koszty)
