"""S22IT1S0P2-246: wniosek z samochodem prywatnym – wariant „Własny dojazd” rekomendowany na ekranie wyboru.

Decyzja PO (21.12): wariant B – własny dojazd w obu kierunkach z kosztem km × 1,15 zł, pozostałe środki zostają
do porównania. Wcześniej wniosek kończył się „Brak kompletu odpowiednich przejazdów. Podróż wymaga uzgodnienia”.
"""

import asyncio
from datetime import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pomoc_brokera import BrokerTestowy
from pomoc_sesji import zaloguj_z_csrf
from sqlalchemy import select
from test_rozklad_plk import zakoncz

from kwatermistrz.agents.transport import PRZEWOZNIK_WLASNY
from kwatermistrz.api.main import app, get_broker
from kwatermistrz.api.schemas import WniosekIn
from kwatermistrz.api.wnioski import zarejestruj_wniosek
from kwatermistrz.db import sesja
from kwatermistrz.kilometrowka import propozycja_km
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import Delegacja, LogDecyzji, Polaczenie, Przejazd, StatusRezerwacji
from kwatermistrz.podroze import czas_podrozy_z_przejazdow, zestawienie


@pytest.fixture
def klient():
    broker = BrokerTestowy()
    app.dependency_overrides[get_broker] = lambda: broker
    with TestClient(app, follow_redirects=False) as c:
        c.broker = broker
        yield c
    app.dependency_overrides.clear()


def zatwierdzony_wniosek(broker, srodek="samochód prywatny") -> str:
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
                    srodek_transportu=srodek,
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


def wlasne(ident) -> list[Przejazd]:
    with sesja() as s:
        return list(
            s.scalars(
                select(Przejazd).where(
                    Przejazd.id_delegacji == ident, Przejazd.srodek_transportu == "samochód prywatny"
                )
            )
        )


def test_wniosek_z_samochodem_prywatnym_ma_rekomendowany_wlasny_dojazd_w_obu_kierunkach():
    ident = zatwierdzony_wniosek(BrokerTestowy())
    rows = sorted(wlasne(ident), key=lambda r: r.kierunek != "Tam")
    assert [r.kierunek for r in rows] == ["Tam", "Powrót"]
    assert all(r.rekomendowany for r in rows)
    # 233 km Warszawa – Toruń z tabeli odległości miast × 1,15 zł/km
    assert all((r.odleglosc_km, r.koszt) == (233, Decimal("267.95")) for r in rows)
    with sesja() as s:
        tam = s.get(Polaczenie, rows[0].id_polaczenia)
        powrot = s.get(Polaczenie, rows[1].id_polaczenia)
        assert tam.przewoznik == PRZEWOZNIK_WLASNY and tam.czas_min == 200  # 233 km / 70 km/h, w górę
        assert tam.godzina_przyjazdu == time(7, 30)  # 30 min przed rozpoczęciem PRZ-01 (8:00)
        assert powrot.godzina_odjazdu == time(16, 0)
        d = s.get(Delegacja, ident)
        warianty = zestawienie(s, d)["warianty"]
        assert {w["kierunek"] for w in warianty if w["rekomendowany"]} == {"Tam", "Powrót"}
        assert all(w["srodek_transportu"] == "samochód prywatny" for w in warianty if w["rekomendowany"])
        assert any(w["srodek_transportu"] == "kolej" for w in warianty)  # reszta do porównania
        rekomendacje = s.scalars(
            select(LogDecyzji.wybrany_wariant).where(LogDecyzji.typ_decyzji == "Rekomendacja wariantu podróży")
        ).all()
        assert rekomendacje and not any("do uzgodnienia" in w for w in rekomendacje)


def test_wlasny_dojazd_nie_trafia_do_innych_delegacji_na_tej_samej_trasie():
    broker = BrokerTestowy()
    zatwierdzony_wniosek(broker)
    ident_kolej = zatwierdzony_wniosek(broker, srodek="kolej")
    assert not wlasne(ident_kolej)


def test_ekran_wyboru_pokazuje_wlasny_dojazd_bez_komunikatu_o_uzgodnieniu(klient):
    ident = zatwierdzony_wniosek(klient.broker)
    zaloguj_z_csrf(klient, "ZOL-003")
    strona = klient.get(f"/app/wnioski/{ident}/przejazd").text
    assert PRZEWOZNIK_WLASNY in strona and "267,95" in strona and "04:10 – 07:30" in strona
    wniosek = klient.get(f"/app/wnioski/{ident}").text
    assert "Brak kompletu odpowiednich przejazdów" not in wniosek


def test_wybor_wlasnego_dojazdu_kilometrowka_z_wariantu_a_czas_podaje_delegowany():
    broker = BrokerTestowy()
    ident = zatwierdzony_wniosek(broker)
    rows = {r.kierunek: r.id_przejazdu for r in wlasne(ident)}
    asyncio.run(
        broker.publikuj(
            Komunikat(
                typ=Typ.WYBOR_TRANSPORTU,
                id_delegacji=ident,
                dane={"id_tam": rows["Tam"], "id_powrot": rows["Powrót"], "id_osoby": "ZOL-001"},
            )
        )
    )
    with sesja() as s:
        d = s.get(Delegacja, ident)
        wybrane = [r for r in wlasne(ident) if r.status == StatusRezerwacji.WYBRANA]
        assert len(wybrane) == 2
        assert propozycja_km(s, d) == 466  # 233 km tam + 233 km z powrotem
        czas = czas_podrozy_z_przejazdow(s, d)
        assert czas["wyjazd"] is None and czas["powrot"] is None  # godziny orientacyjne – nie do należności
