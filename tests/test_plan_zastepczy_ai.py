"""S22IT1S0P2-203 – Agent Monitorujący proponuje plan zastępczy z użyciem AI (podzadanie 207).

Scenariusz: zmiana w podróży → reguły przygotowują warianty zastępcze w limicie → model wybiera najlepszy
i uzasadnia go prostym językiem → delegowany dostaje propozycję z uzasadnieniem → akceptuje → plan zaktualizowany.
Alternatywy: 2a – pewność poniżej 0,75: propozycja najpierw u przełożonego; 4a–5a – odrzucenie: pozostałe warianty.

Testy nie łączą się z modelem – `KlientTestowy` (tests/pomoc_ai.py) zwraca przygotowane odpowiedzi.
"""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pomoc_ai import WERSJA_TESTOWA, KlientTestowy
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select
from test_zmiana_w_podrozy import (
    DEL,
    DELEGOWANY,
    DYZURNY,
    PRZELOZONY,
    BrokerZHistoria,
    cykl,
    dostarcz,
    przejazd,
    utworz,
    zglos,
    zmiany,
)

from kwatermistrz import ai
from kwatermistrz.agents.zmiana_w_podrozy import (
    CZAS_NA_ZATWIERDZENIE,
    MAKS_WARIANTOW,
    TYP_ROZWIAZANIA,
    TYP_ZATWIERDZENIA,
    warianty_zastepcze,
)
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.db import sesja, teraz
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import LogDecyzji, LogOperacji, StatusRezerwacji, StatusZmianyUslugi, ZmianaUslugi
from kwatermistrz.rekomendacje_ai import ZNACZNIK_AI


@pytest.fixture
def broker() -> BrokerZHistoria:
    return BrokerZHistoria()


@pytest.fixture
def klient(broker):
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        yield c
    app.dependency_overrides.clear()


TEKST = "Ten pociąg odjeżdża najwcześniej i dowiezie Cię bez przesiadek, a kosztuje tyle samo."


def ids_wariantow() -> list[int]:
    return list(zmiany()[0].warianty_zastepcze or [])


def decyzje(typ: str) -> list[LogDecyzji]:
    with sesja() as s:
        wynik = list(s.scalars(select(LogDecyzji).where(LogDecyzji.typ_decyzji == typ).order_by(LogDecyzji.id_decyzji)))
        s.expunge_all()
        return wynik


def odpowiedzi_delegowanego() -> list[LogOperacji]:
    with sesja() as s:
        wynik = list(
            s.scalars(
                select(LogOperacji)
                .where(LogOperacji.operacja == "Odpowiedź na rozwiązanie zastępcze")
                .order_by(LogOperacji.id_operacji)
            )
        )
        s.expunge_all()
        return wynik


def odpowiedz(broker, akceptacja: bool = True, **dane) -> None:
    dane = {"id_zmiany": zmiany()[0].id_zmiany, "akceptacja": akceptacja, "id_osoby": DELEGOWANY, **dane}
    dostarcz(broker, Komunikat(typ=Typ.DECYZJA_ZMIANY_USLUGI, id_delegacji=DEL, dane=dane))


def zatwierdz(broker, zgoda: bool = True, osoba: str = PRZELOZONY) -> None:
    dane = {"id_zmiany": zmiany()[0].id_zmiany, "zgoda": zgoda, "id_osoby": osoba, "uzasadnienie": ""}
    dostarcz(broker, Komunikat(typ=Typ.DECYZJA_PLANU_ZASTEPCZEGO, id_delegacji=DEL, dane=dane))


def odwolanie_powrotu(broker, model: KlientTestowy | None = None) -> dict[str, int]:
    if model is not None:
        ai.ustaw_klienta(model)
    ids = utworz()
    zglos(broker, "transport", ids["powrot"])
    return ids


# ---------------------------------------------------------------- 1–3: warianty, wybór modelu, powiadomienie


def test_bez_ai_propozycja_wedlug_regul_z_powodem_wyboru(broker):
    odwolanie_powrotu(broker)

    z = zmiany()[0]
    warianty = ids_wariantow()
    assert 1 < len(warianty) <= MAKS_WARIANTOW
    assert z.id_przejazdu_zastepczego == warianty[0] and z.pewnosc_ai is None  # najlepszy według reguł
    assert all(przejazd(i).status == StatusRezerwacji.ZASTEPCZA for i in warianty)
    (wpis,) = decyzje(TYP_ROZWIAZANIA)
    assert wpis.rodzaj_decyzji == "Regułowa" and wpis.liczba_wariantow == len(warianty)
    (tresc,) = broker.powiadomienia(DELEGOWANY)
    assert "Dlaczego ten wariant: Rozwiązanie zastępcze: przyjazd" in tresc and "Odpowiedz do" in tresc


def test_model_wybiera_wariant_z_listy_i_uzasadnia_go(broker):
    model = KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9})
    odwolanie_powrotu(broker, model)

    z = zmiany()[0]
    warianty = ids_wariantow()
    assert z.id_przejazdu_zastepczego == warianty[1] and z.pewnosc_ai == pytest.approx(0.9)
    assert z.status == StatusZmianyUslugi.OCZEKUJE and z.termin_odpowiedzi is not None
    wybrany, pierwszy = przejazd(warianty[1]), przejazd(warianty[0])
    assert wybrany.rekomendowany and wybrany.uzasadnienie == ZNACZNIK_AI + TEKST
    assert not pierwszy.rekomendowany and pierwszy.status == StatusRezerwacji.ZASTEPCZA
    (wpis,) = decyzje(TYP_ROZWIAZANIA)
    assert wpis.rodzaj_decyzji == "Probabilistyczna" and wpis.wersja_modelu == WERSJA_TESTOWA
    assert wpis.pewnosc == pytest.approx(0.9) and wpis.uzasadnienie.startswith(TEKST)
    assert wpis.wymaga_zatwierdzenia  # zmiana kosztu – decyzja finansowa
    (tresc,) = broker.powiadomienia(DELEGOWANY)
    assert f"Dlaczego ten wariant: {TEKST}" in tresc and ZNACZNIK_AI not in tresc


def test_do_modelu_trafiaja_ponumerowane_warianty_bez_danych_osobowych(broker):
    model = KlientTestowy({"wariant": 1, "uzasadnienie": TEKST, "pewnosc": 0.9})
    odwolanie_powrotu(broker, model)

    (zapytanie,) = model.zapytania
    dane = zapytanie["dane"]
    assert [w["numer"] for w in dane["warianty"]] == list(range(1, len(ids_wariantow()) + 1))
    assert {"przyjazd", "koszt_zl", "zmiana_kosztu_zl", "liczba_przesiadek"} <= dane["warianty"][0].keys()
    assert dane["zdarzenie"]["rodzaj"] == "odwołanie"
    tekst = json.dumps(model.zapytania, ensure_ascii=False)
    assert "ZOL-" not in tekst and DEL not in tekst
    assert '"wariant": numer' in zapytanie["instrukcja"]


@pytest.mark.parametrize(
    "odpowiedz_modelu",
    [
        {"wariant": 99, "uzasadnienie": TEKST, "pewnosc": 0.9},
        {"wariant": True, "uzasadnienie": TEKST, "pewnosc": 0.9},
        {"wariant": 1, "uzasadnienie": "", "pewnosc": 0.9},
        {"uzasadnienie": TEKST, "pewnosc": 0.9},
    ],
)
def test_zla_odpowiedz_modelu_zostawia_wybor_regul(broker, odpowiedz_modelu):
    odwolanie_powrotu(broker, KlientTestowy(odpowiedz_modelu))

    z = zmiany()[0]
    assert z.id_przejazdu_zastepczego == ids_wariantow()[0] and z.pewnosc_ai is None
    (wpis,) = decyzje(TYP_ROZWIAZANIA)
    assert wpis.rodzaj_decyzji == "Regułowa" and "decyzja według reguł" in wpis.uzasadnienie
    assert len(broker.powiadomienia(DELEGOWANY)) == 1  # delegowany i tak dostaje propozycję


def test_model_nie_moze_wskazac_wariantu_spoza_regul_przez_opis(broker):
    """Odpowiedź z wariantem z listy i „dopisanym” innym kursem nie zmienia listy reguł (S22IT1S0P2-213)."""
    model = KlientTestowy({"wariant": 1, "wybrany_wariant": "POL-99", "uzasadnienie": TEKST, "pewnosc": 1})
    odwolanie_powrotu(broker, model)

    assert all(przejazd(i).id_polaczenia != "POL-99" for i in ids_wariantow())
    (wpis,) = decyzje(TYP_ROZWIAZANIA)
    assert "POL-99" not in wpis.wybrany_wariant


def test_akceptacja_propozycji_modelu_aktualizuje_plan_i_anuluje_pozostale(broker):
    ids = odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    warianty = ids_wariantow()

    odpowiedz(broker)

    assert zmiany()[0].status == StatusZmianyUslugi.ZAAKCEPTOWANA
    assert przejazd(warianty[1]).status == StatusRezerwacji.WYBRANA
    assert przejazd(ids["powrot"]).status == StatusRezerwacji.ANULOWANA
    assert all(przejazd(i).status == StatusRezerwacji.ANULOWANA for i in warianty if i != warianty[1])


# ---------------------------------------------------------------- 2a: niska pewność – najpierw przełożony


def test_niska_pewnosc_przekazuje_propozycje_przelozonemu_przed_wyslaniem(broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.6}))

    z = zmiany()[0]
    assert z.status == StatusZmianyUslugi.DO_ZATWIERDZENIA
    assert teraz() < z.termin_odpowiedzi <= teraz() + CZAS_NA_ZATWIERDZENIE  # termin przełożonego
    (tresc,) = broker.powiadomienia(PRZELOZONY)
    assert "pewność wyboru (60%)" in tresc and "poniżej progu 75%" in tresc
    assert f"/app/wnioski/{DEL}/zmiana-w-podrozy" in tresc and "sprawę przejmie osoba dyżurna" in tresc
    (informacja,) = broker.powiadomienia(DELEGOWANY)  # delegowany wie, że propozycja jest sprawdzana
    assert "sprawdza teraz przełożony" in informacja and "Odpowiedz do" not in informacja


def test_brak_decyzji_przelozonego_w_terminie_przekazuje_sprawe_dyzurnemu(broker):
    """Uwaga z przeglądu #78: sprawa nie może utknąć u przełożonego."""
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.6}))
    cykl(broker)
    assert zmiany()[0].status == StatusZmianyUslugi.DO_ZATWIERDZENIA  # termin jeszcze nie minął

    with sesja() as s:
        s.get(ZmianaUslugi, zmiany()[0].id_zmiany).termin_odpowiedzi = teraz() - timedelta(minutes=1)
    cykl(broker)

    (z,) = zmiany()
    assert z.status == StatusZmianyUslugi.U_DYZURNEGO and z.id_dyzurnego == DYZURNY
    assert all(przejazd(i).status == StatusRezerwacji.ANULOWANA for i in ids_wariantow())
    assert any("Brak zatwierdzenia planu zastępczego" in t for t in broker.powiadomienia(DYZURNY))
    assert any("przekazano osobie dyżurnej" in t for t in broker.powiadomienia(DELEGOWANY))
    assert [d.wybrany_wariant for d in decyzje(TYP_ZATWIERDZENIA)] == ["Brak decyzji przełożonego"]


def test_zgoda_przelozonego_wysyla_propozycje_delegowanemu(broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.6}))

    zatwierdz(broker)

    z = zmiany()[0]
    assert z.status == StatusZmianyUslugi.OCZEKUJE and z.termin_odpowiedzi is not None
    assert z.id_przejazdu_zastepczego == ids_wariantow()[1]
    tresc = broker.powiadomienia(DELEGOWANY)[-1]
    assert tresc.startswith("Propozycja zatwierdzona przez przełożonego.") and TEKST in tresc
    (wpis,) = decyzje(TYP_ZATWIERDZENIA)
    assert wpis.wybrany_wariant == "Zgoda" and PRZELOZONY in wpis.uzasadnienie


def test_odmowa_przelozonego_przekazuje_sprawe_dyzurnemu(broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.6}))

    zatwierdz(broker, zgoda=False)

    assert zmiany()[0].status == StatusZmianyUslugi.U_DYZURNEGO
    assert all(przejazd(i).status == StatusRezerwacji.ANULOWANA for i in ids_wariantow())
    assert broker.powiadomienia(DYZURNY)


def test_zatwierdza_tylko_przelozony(broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.6}))

    zatwierdz(broker, osoba=DELEGOWANY)

    assert zmiany()[0].status == StatusZmianyUslugi.DO_ZATWIERDZENIA


def test_api_zatwierdzenia_odrzuca_delegowanego_i_przyjmuje_przelozonego(klient, broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.6}))
    url = f"/delegacje/{DEL}/zatwierdzenie-planu-zastepczego"
    cialo = {"id_zmiany": zmiany()[0].id_zmiany, "zgoda": True}

    zaloguj_z_csrf(klient, DELEGOWANY)
    assert klient.post(url, json=cialo).status_code == 403

    zaloguj_z_csrf(klient, PRZELOZONY)
    assert klient.post(url, json=cialo).status_code == 202


def test_ekran_przelozonego_pokazuje_propozycje_do_zatwierdzenia(klient, broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.6}))

    zaloguj_z_csrf(klient, PRZELOZONY)
    strona = klient.get(f"/app/wnioski/{DEL}/zmiana-w-podrozy").text
    assert "Plan zastępczy czeka na zatwierdzenie przełożonego" in strona
    assert "Zatwierdzam – wyślij delegowanemu" in strona and "60%" in strona and TEKST in strona

    zaloguj_z_csrf(klient, DELEGOWANY)
    strona = klient.get(f"/app/wnioski/{DEL}/zmiana-w-podrozy").text
    assert "Zatwierdzam" not in strona and "Akceptuję rozwiązanie zastępcze" not in strona


# ---------------------------------------------------------------- 4a–5a: odrzucenie i pozostałe warianty


def test_odrzucenie_propozycji_przedstawia_pozostale_warianty(broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    warianty = ids_wariantow()

    odpowiedz(broker, akceptacja=False, uzasadnienie="Za późny przyjazd")

    z = zmiany()[0]
    assert z.status == StatusZmianyUslugi.OCZEKUJE and z.id_przejazdu_zastepczego is None
    assert przejazd(warianty[1]).status == StatusRezerwacji.ANULOWANA
    with sesja() as s:
        pozostale = [w.id_przejazdu for w in warianty_zastepcze(s, s.get(ZmianaUslugi, z.id_zmiany), True)]
    assert pozostale == [i for i in warianty if i != warianty[1]]
    assert "Wybierz jeden z pozostałych wariantów" in broker.powiadomienia(DELEGOWANY)[-1]


def test_wybor_z_pozostalych_wariantow_aktualizuje_plan(broker):
    ids = odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    warianty = ids_wariantow()
    odpowiedz(broker, akceptacja=False)

    odpowiedz(broker, id_wariantu=warianty[0])

    assert zmiany()[0].status == StatusZmianyUslugi.ZAAKCEPTOWANA
    assert zmiany()[0].id_przejazdu_zastepczego == warianty[0]
    assert przejazd(warianty[0]).status == StatusRezerwacji.WYBRANA
    assert przejazd(ids["powrot"]).status == StatusRezerwacji.ANULOWANA
    assert all(przejazd(i).status == StatusRezerwacji.ANULOWANA for i in warianty[1:])


def test_odrzucenie_wszystkich_wariantow_przekazuje_sprawe_dyzurnemu(broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 1, "uzasadnienie": TEKST, "pewnosc": 0.9}))

    odpowiedz(broker, akceptacja=False)
    odpowiedz(broker, akceptacja=False, odrzuc_wszystkie=True)

    assert zmiany()[0].status == StatusZmianyUslugi.U_DYZURNEGO
    assert all(przejazd(i).status == StatusRezerwacji.ANULOWANA for i in ids_wariantow())


def test_ponowione_odrzucenie_propozycji_nie_pomija_listy_wariantow(broker):
    """Uwaga z przeglądu #78: podwójne kliknięcie „Odrzucam” nie może odrzucić wszystkich wariantów."""
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    warianty = ids_wariantow()

    odpowiedz(broker, akceptacja=False, id_odrzucanego=warianty[1])
    odpowiedz(broker, akceptacja=False, id_odrzucanego=warianty[1])  # ten sam komunikat drugi raz
    odpowiedz(broker, akceptacja=False)  # komunikat bez wskazania – brak bieżącej propozycji

    z = zmiany()[0]
    assert z.status == StatusZmianyUslugi.OCZEKUJE and z.id_przejazdu_zastepczego is None
    assert [przejazd(i).status for i in warianty].count(StatusRezerwacji.ZASTEPCZA) == len(warianty) - 1
    operacje = odpowiedzi_delegowanego()
    assert [o.wynik for o in operacje] == ["Sukces"] * 3  # ponowienia pominięte bez błędu agenta
    assert all("nieaktualnej propozycji" in o.komunikat for o in operacje[1:])


def test_odrzucenie_nieaktualnej_propozycji_jest_pomijane(broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    warianty = ids_wariantow()

    odpowiedz(broker, akceptacja=False, id_odrzucanego=warianty[0])  # propozycją jest wariant 2, nie 1

    z = zmiany()[0]
    assert z.id_przejazdu_zastepczego == warianty[1] and z.data_odpowiedzi is None
    assert all(przejazd(i).status == StatusRezerwacji.ZASTEPCZA for i in warianty)
    (operacja,) = odpowiedzi_delegowanego()
    assert operacja.wynik == "Sukces" and "nieaktualnej propozycji" in operacja.komunikat


def test_api_odrzucenia_wskazuje_propozycje_albo_wszystkie(klient, broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    warianty = ids_wariantow()
    zaloguj_z_csrf(klient, DELEGOWANY)
    url = f"/delegacje/{DEL}/odpowiedz-na-zmiane"
    cialo = {"id_zmiany": zmiany()[0].id_zmiany, "akceptacja": False}

    assert klient.post(url, json={**cialo, "id_odrzucanego": warianty[0]}).status_code == 409  # nieaktualna
    assert klient.post(url, json=cialo).status_code == 202
    assert broker.wyslane[-1].dane["id_odrzucanego"] == warianty[1]  # API dopisuje bieżącą propozycję
    dostarcz(broker)
    assert klient.post(url, json=cialo).status_code == 409  # teraz trzeba wybrać wariant albo odrzucić wszystkie
    assert klient.post(url, json={**cialo, "odrzuc_wszystkie": True}).status_code == 202


def test_api_po_odrzuceniu_wymaga_wskazania_dostepnego_wariantu(klient, broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 1, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    warianty = ids_wariantow()
    odpowiedz(broker, akceptacja=False)
    zaloguj_z_csrf(klient, DELEGOWANY)
    url = f"/delegacje/{DEL}/odpowiedz-na-zmiane"
    cialo = {"id_zmiany": zmiany()[0].id_zmiany, "akceptacja": True}

    assert klient.post(url, json=cialo).status_code == 409
    assert klient.post(url, json={**cialo, "id_wariantu": warianty[0]}).status_code == 409  # odrzucony wcześniej
    assert klient.post(url, json={**cialo, "id_wariantu": warianty[1]}).status_code == 202


def test_ekran_pokazuje_uzasadnienie_ai_a_po_odrzuceniu_liste_wariantow(klient, broker):
    odwolanie_powrotu(broker, KlientTestowy({"wariant": 2, "uzasadnienie": TEKST, "pewnosc": 0.9}))
    zaloguj_z_csrf(klient, DELEGOWANY)

    strona = klient.get(f"/app/wnioski/{DEL}/zmiana-w-podrozy").text
    assert "Dlaczego ten wariant" in strona and 'class="znacznik-ai"' in strona and TEKST in strona
    assert "Odrzucam – pokaż inne warianty" in strona and ZNACZNIK_AI not in strona
    assert f'name="id_odrzucanego" value="{ids_wariantow()[1]}"' in strona

    odpowiedz(broker, akceptacja=False)
    strona = klient.get(f"/app/wnioski/{DEL}/zmiana-w-podrozy").text
    assert "Pozostałe warianty zastępcze – wybierz jeden" in strona
    assert strona.count('name="id_wariantu"') == len(ids_wariantow()) - 1
    assert 'value="odrzucam_wszystkie"' in strona and "Odrzucam wszystkie – przekaż osobie dyżurnej" in strona
