"""S22IT1S0P2-120: okresowy limit ogranicza dostępny budżet zatwierdzania."""

import asyncio
from datetime import date, datetime
from decimal import Decimal

from kwatermistrz.agents.rozliczenia import TYP_DECYZJI, AgentRozliczen
from kwatermistrz.agents.zatwierdzenia import AgentZatwierdzen
from kwatermistrz.api.limity import LimitIn, zarejestruj_limit
from kwatermistrz.api.zatwierdzenia import budzet_jednostki, decyzja_zbiorcza, zestawienie_do_zatwierdzenia
from kwatermistrz.db import sesja
from kwatermistrz.messaging import Komunikat, Typ
from kwatermistrz.models import Delegacja, Jednostka, LogDecyzji, Rozliczenie, Status, StatusRozliczenia, Zolnierz
from kwatermistrz.stawki import szacuj_koszt


def test_limit_obowiazuje_tylko_w_dniu_wyjazdu_i_nie_zastepuje_budzetu():
    with sesja() as s:
        z = s.get(Zolnierz, "ZOL-001")
        jednostka = s.get(Jednostka, "JW-1001")
        jednostka.budzet_delegacji = Decimal("10000")
        jednostka.budzet_wykorzystany = Decimal("1000")
        zarejestruj_limit(
            s,
            "JW-1001",
            LimitIn(kwota=Decimal("4000"), obowiazuje_od=date(2027, 1, 1), obowiazuje_do=date(2027, 1, 31)),
        )
        s.add(
            Delegacja(
                id_delegacji="DEL-STARY-LIMIT",
                id_zolnierza="ZOL-003",
                data_wyjazdu=date(2027, 1, 10),
                data_powrotu=date(2027, 1, 11),
                szacowany_koszt=Decimal("1000"),
                decyzja="Zgoda",
                status=Status.ZATWIERDZONY,
            )
        )
        assert budzet_jednostki(s, z, data_wyjazdu=date(2027, 1, 1)).pozostaly == Decimal("3000")
        assert budzet_jednostki(s, z, data_wyjazdu=date(2027, 2, 1)).pozostaly == Decimal("9000")


def test_dwa_okresy_nie_przenosza_wykorzystania_i_niezalezne_zatwierdzenie(broker):
    with sesja() as s:
        jednostka = s.get(Jednostka, "JW-1001")
        jednostka.budzet_delegacji = Decimal("30000")
        jednostka.budzet_wykorzystany = Decimal("9000")
        for poczatek, koniec in ((date(2027, 1, 1), date(2027, 3, 31)), (date(2027, 4, 1), date(2027, 6, 30))):
            zarejestruj_limit(
                s, "JW-1001", LimitIn(kwota=Decimal("10000"), obowiazuje_od=poczatek, obowiazuje_do=koniec)
            )
        s.add_all(
            [
                Delegacja(
                    id_delegacji="DEL-PIERWSZY-OKRES",
                    id_zolnierza="ZOL-003",
                    data_wyjazdu=date(2027, 3, 1),
                    data_powrotu=date(2027, 3, 2),
                    szacowany_koszt=Decimal("9000"),
                    decyzja="Zgoda",
                    status=Status.ZATWIERDZONY,
                ),
                Delegacja(
                    id_delegacji="DEL-DRUGI-OKRES",
                    id_zolnierza="ZOL-003",
                    data_wyjazdu=date(2027, 4, 10),
                    data_powrotu=date(2027, 4, 11),
                    szacowany_koszt=Decimal("2000"),
                    id_zatwierdzajacego="ZOL-001",
                    status=Status.W_AKCEPTACJI,
                ),
                Delegacja(
                    id_delegacji="DEL-PIERWSZY-OCZEKUJACY",
                    id_zolnierza="ZOL-003",
                    data_wyjazdu=date(2027, 3, 10),
                    data_powrotu=date(2027, 3, 11),
                    szacowany_koszt=Decimal("2000"),
                    id_zatwierdzajacego="ZOL-001",
                    status=Status.W_AKCEPTACJI,
                ),
            ]
        )
        przelozony = s.get(Zolnierz, "ZOL-001")
        assert budzet_jednostki(s, przelozony, data_wyjazdu=date(2027, 3, 31)).pozostaly == Decimal("1000")
        assert budzet_jednostki(s, przelozony, data_wyjazdu=date(2027, 4, 1)).pozostaly == Decimal("10000")
        ekran = zestawienie_do_zatwierdzenia("ZOL-001", s, przelozony)
        budzety = {w["id_delegacji"]: w["budzet_dnia"].pozostaly for w in ekran["wnioski"]}
        assert budzety == {"DEL-DRUGI-OKRES": Decimal("10000"), "DEL-PIERWSZY-OCZEKUJACY": Decimal("1000")}
        wynik = asyncio.run(
            decyzja_zbiorcza(s, broker, przelozony, ["DEL-PIERWSZY-OCZEKUJACY", "DEL-DRUGI-OKRES"], "Zgoda")
        )
        assert wynik.przekazane == ["DEL-DRUGI-OKRES"]
        assert wynik.wstrzymane == ["DEL-PIERWSZY-OCZEKUJACY"]
    asyncio.run(broker.dostarczaj([AgentZatwierdzen(broker)]))
    with sesja() as s:
        assert s.get(Delegacja, "DEL-DRUGI-OKRES").decyzja == "Zgoda"
        assert s.get(Delegacja, "DEL-PIERWSZY-OCZEKUJACY").decyzja is None
        assert s.get(Jednostka, "JW-1001").budzet_wykorzystany == Decimal("11000")


def test_limit_okresowy_nie_pozwala_przekroczyc_budzetu_calej_jednostki(broker):
    with sesja() as s:
        jednostka = s.get(Jednostka, "JW-1001")
        jednostka.budzet_delegacji = Decimal("50000")
        jednostka.budzet_wydatkowany = Decimal("49000")
        zarejestruj_limit(
            s,
            "JW-1001",
            LimitIn(kwota=Decimal("10000"), obowiazuje_od=date(2027, 4, 1), obowiazuje_do=date(2027, 6, 30)),
        )
        s.add(
            Delegacja(
                id_delegacji="DEL-BUDZET-OGOLNY",
                id_zolnierza="ZOL-003",
                data_wyjazdu=date(2027, 4, 10),
                data_powrotu=date(2027, 4, 11),
                szacowany_koszt=Decimal("8000"),
                id_zatwierdzajacego="ZOL-001",
                status=Status.W_AKCEPTACJI,
            )
        )
        przelozony = s.get(Zolnierz, "ZOL-001")
        assert budzet_jednostki(s, przelozony, data_wyjazdu=date(2027, 4, 10)).pozostaly == Decimal("1000")
        wynik = asyncio.run(decyzja_zbiorcza(s, broker, przelozony, ["DEL-BUDZET-OGOLNY"], "Zgoda"))
        assert wynik.wstrzymane == ["DEL-BUDZET-OGOLNY"]
    asyncio.run(broker.dostarczaj([AgentZatwierdzen(broker)]))
    asyncio.run(
        broker.publikuj(
            Komunikat(
                typ=Typ.DECYZJA_PRZELOZONEGO,
                id_delegacji="DEL-BUDZET-OGOLNY",
                dane={"id_osoby": "ZOL-001", "decyzja": "Zgoda", "koszt": "8000"},
            )
        )
    )
    asyncio.run(broker.dostarczaj([AgentZatwierdzen(broker)]))
    with sesja() as s:
        assert s.get(Delegacja, "DEL-BUDZET-OGOLNY").decyzja is None


def test_wydatki_z_rozliczenia_zastępują_zaangazowanie_w_okresie():
    with sesja() as s:
        j = s.get(Jednostka, "JW-1001")
        j.budzet_delegacji = Decimal("10000")
        zarejestruj_limit(
            s,
            "JW-1001",
            LimitIn(kwota=Decimal("5000"), obowiazuje_od=date(2027, 1, 1), obowiazuje_do=date(2027, 1, 31)),
        )
        s.add(
            Delegacja(
                id_delegacji="DEL-ROZ-OKRES",
                id_zolnierza="ZOL-003",
                data_wyjazdu=date(2027, 1, 4),
                data_powrotu=date(2027, 1, 5),
                szacowany_koszt=Decimal("700"),
                decyzja="Zgoda",
            )
        )
        s.add(
            Rozliczenie(
                id_delegacji="DEL-ROZ-OKRES",
                status=StatusRozliczenia.GOTOWE_DO_WERYFIKACJI,
                kwota_naleznosci=Decimal("450"),
            )
        )
        z = s.get(Zolnierz, "ZOL-001")
        assert budzet_jednostki(s, z, data_wyjazdu=date(2027, 1, 20)).pozostaly == Decimal("4550")


def test_rozliczenie_bez_zapisanego_szacunku_odejmuje_koszt_wyliczony(broker):
    with sesja() as s:
        j = s.get(Jednostka, "JW-1001")
        j.budzet_delegacji = Decimal("1000")
        data_wyjazdu, data_powrotu = date(2027, 1, 4), date(2027, 1, 5)
        zarejestruj_limit(
            s, "JW-1001", LimitIn(kwota=Decimal("350"), obowiazuje_od=date(2027, 1, 1), obowiazuje_do=date(2027, 1, 31))
        )
        s.add(
            Delegacja(
                id_delegacji="DEL-BEZ-SZACUNKU",
                id_zolnierza="ZOL-003",
                data_wyjazdu=data_wyjazdu,
                data_powrotu=data_powrotu,
                potrzeba_zakwaterowania=False,
                decyzja="Zgoda",
                status=Status.DO_ROZLICZENIA,
            )
        )
        j.budzet_wykorzystany = szacuj_koszt(data_wyjazdu, data_powrotu, False)
        s.add(
            Rozliczenie(
                id_delegacji="DEL-BEZ-SZACUNKU",
                faktyczny_wyjazd=datetime(2027, 1, 4, 8),
                faktyczny_powrot=datetime(2027, 1, 5, 16),
            )
        )
    agent = AgentRozliczen(broker)
    asyncio.run(
        agent.wykonaj(
            Komunikat(typ=Typ.ZADANIE_ROZLICZENIA, id_delegacji="DEL-BEZ-SZACUNKU"),
            agent.wylicz,
            "Wyliczenie należności",
        )
    )
    with sesja() as s:
        decyzje = s.query(LogDecyzji).filter_by(typ_decyzji=TYP_DECYZJI).all()
        assert len(decyzje) == 1
        assert "limit jednostki" not in decyzje[0].uzasadnienie
