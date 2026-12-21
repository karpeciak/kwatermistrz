"""S22IT1S0P2-248: po wyborze przejazdu szacunek delegacji i budżet jednostki z kosztu wybranych przejazdów.

Przy zatwierdzeniu szacunek ma stałe 200 zł za przejazd (S22IT1S0P2-35). Po wyborze – różnica do kosztu
wybranych przejazdów na osobę zmienia `szacowany_koszt` i zaangażowanie budżetu jednostki (jak przy noclegu).
"""

import asyncio
from decimal import Decimal

from pomoc_brokera import BrokerTestowy
from test_rozklad_plk import zakoncz

from kwatermistrz.agents import transport
from kwatermistrz.api.schemas import WniosekIn
from kwatermistrz.api.wnioski import zarejestruj_wniosek
from kwatermistrz.db import sesja
from kwatermistrz.koszty_przejazdu import koszt_wybranych_przejazdow
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import Delegacja, Przejazd
from kwatermistrz.podroze import zestawienie
from kwatermistrz.przynaleznosc import jednostka_delegacji

SZACUNEK_PRZY_ZATWIERDZENIU = Decimal("470.00")  # 5 dób × 54 zł + 200 zł przejazdu, bez noclegu


def zatwierdzona_delegacja(broker) -> str:
    """Warszawa → Toruń 07–11.12, kolej, bez przedsięwzięcia – bez godziny rozpoczęcia każdy przejazd Tam zdąży."""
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
    zakoncz(
        broker.publikuj(
            Komunikat(
                typ=Typ.DECYZJA_PRZELOZONEGO, id_delegacji=ident, dane={"id_osoby": "ZOL-001", "decyzja": "Zgoda"}
            )
        )
    )
    return ident


def stan(ident):
    with sesja() as s:
        d = s.get(Delegacja, ident)
        return d.szacowany_koszt, jednostka_delegacji(s, d).budzet_wykorzystany


def wybierz(broker, ident, **dane):
    with sesja() as s:
        rekomendowane = {
            w["kierunek"]: w["id_przejazdu"]
            for w in zestawienie(s, s.get(Delegacja, ident))["warianty"]
            if w["rekomendowany"]
        }
    dane = dane or {"id_tam": rekomendowane["Tam"], "id_powrot": rekomendowane["Powrót"]}
    asyncio.run(
        broker.publikuj(Komunikat(typ=Typ.WYBOR_TRANSPORTU, id_delegacji=ident, dane={**dane, "id_osoby": "ZOL-001"}))
    )
    return dane


def test_wybor_zastepuje_200_zl_kosztem_wybranych_przejazdow():
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    szacunek, budzet = stan(ident)
    assert szacunek == SZACUNEK_PRZY_ZATWIERDZENIU
    dane = wybierz(broker, ident)
    with sesja() as s:
        wybrane = [s.get(Przejazd, dane["id_tam"]), s.get(Przejazd, dane["id_powrot"])]
        koszt = koszt_wybranych_przejazdow(wybrane)
    assert koszt is not None and koszt != Decimal("200.00")
    roznica = koszt - Decimal("200.00")
    assert stan(ident) == (SZACUNEK_PRZY_ZATWIERDZENIU + roznica, budzet + roznica)


def test_przyklad_z_przegladu_308_zl_na_329_60_zl():
    """DEL-2026-C0B3F4: 2 doby (108 zł) + 2 × 110,80 zł przejazdów = 329,60 zł zamiast 308,00 zł."""
    with sesja() as s:
        d = Delegacja(id_delegacji="X", szacowany_koszt=Decimal("308.00"), id_zolnierza="ZOL-003")
        wybrane = [Przejazd(koszt=Decimal("110.80")), Przejazd(koszt=Decimal("110.80"))]
        from kwatermistrz.koszty_przejazdu import zaangazuj_koszt_przejazdu

        opis = zaangazuj_koszt_przejazdu(s, d, [], wybrane)
        s.expunge_all()
        s.rollback()
    assert d.szacowany_koszt == Decimal("329.60")
    assert opis == (
        "koszt przejazdów 221.60 zł zamiast 200.00 zł; szacowany koszt delegacji 329.60 zł, "
        "zobowiązanie budżetu +21.60 zł"
    )


def test_koszt_nieznany_zostawia_szacunek(monkeypatch):
    """Bez km trasy koszt kolei nieznany – w szacunku zostaje 200 zł."""
    monkeypatch.setattr(transport, "odleglosc_trasy", lambda s, d: (None, "brak odległości (atrapa)"))
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    przed = stan(ident)
    wybierz(broker, ident)
    assert stan(ident) == przed


def test_odrzucenie_wszystkich_wariantow_nie_zmienia_szacunku():
    broker = BrokerTestowy()
    ident = zatwierdzona_delegacja(broker)
    przed = stan(ident)
    wybierz(broker, ident, odrzuc_wszystkie=True, uzasadnienie="Żaden wariant nie pasuje")
    assert stan(ident) == przed


def test_pojazd_jednostki_liczy_koszt_na_osobe():
    r = Przejazd(koszt=Decimal("699.00"), koszt_indywidualny=Decimal("233.00"))
    assert koszt_wybranych_przejazdow([r, Przejazd(koszt=Decimal("93.20"))]) == Decimal("326.20")
    assert koszt_wybranych_przejazdow([r, Przejazd(koszt=None)]) is None
    assert koszt_wybranych_przejazdow([]) is None
