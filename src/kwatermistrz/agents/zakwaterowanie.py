"""Agent Zakwaterowania – S22IT1S0P2-39 Dobór zakwaterowania zapewniającego terminowy dojazd na miejsce zadania.

Przebieg:
1. `zadanie.zakwaterowanie` (od Koordynatora, gdy `Delegacja.potrzeba_zakwaterowania`) → `przygotuj_propozycje`:
   - obiekty z `ObiektZakwaterowania` w miejscowości przedsięwzięcia z wolnymi miejscami, cena ≤
     `stawki.LIMIT_NOCLEGOWY` i czas dojazdu pozwalający zdążyć na `Przedsiewziecie.godzina_rozpoczecia`
     (`terminowy_dojazd`); obiekty wojskowe mają pierwszeństwo, potem tańsze,
   - propozycje zapisane jako `Zakwaterowanie` ze statusem `StatusRezerwacji.PROPOZYCJA` (koszt, czas dojazdu),
   - brak obiektu w limicie z terminowym dojazdem (2a): warianty z terminowym dojazdem ponad limitem,
     z `wymaga_odstepstwa=True` – wybór takiego wariantu trafia do przełożonego,
   - decyzja w logu (`TYP_DECYZJI`),
   - S22IT1S0P2-208 (210): obiekt wskazany przez reguły ma `rekomendowany=True` i uzasadnienie; warianty ponad
     limitem – uzasadnienie odstępstwa wyliczone przez reguły (przekroczenie, koszt, dojazd). Po zatwierdzeniu
     transakcji model AI pisze krótkie uzasadnienie rekomendacji (`rekomendacje_ai.uzasadnij`); obiekt, koszt
     i zgodność z limitem pozostają z reguł, odstępstwo zawsze rozstrzyga przełożony.
2. Delegowany wybiera obiekt (`/app/wnioski/{id}/zakwaterowanie` albo `api/organizacja.py`) → `wybor.zakwaterowanie`
   → `zapisz_wybor` (S22IT1S0P2-99, `agents/rezerwacja.py`).
3. S22IT1S0P2-40: wybór obiektu z katalogu z kontrolą limitu i decyzja przełożonego o odstępstwie
   (`agents/limit_noclegu.py`).
4. S22IT1S0P2-15: brak miejsc w obiektach wojskowych – informacja i obiekty cywilne w limicie, uzasadnienie
   i dokumentacja noclegu, odrzucenie wszystkich obiektów (`agents/zakwaterowanie_alternatywne.py`).
"""

from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import Decyzja
from ..messaging import Komunikat, Typ
from ..models import Delegacja, ObiektZakwaterowania, Przedsiewziecie, StatusRezerwacji, Zakwaterowanie
from ..rekomendacje_ai import INSTRUKCJA_NOCLEGU, uzasadnij
from ..stawki import LIMIT_NOCLEGOWY
from .base import Agent, Kontekst, pobierz_delegacje

TYP_DECYZJI = "Dobór zakwaterowania"
# Terminowy dojazd: wyjście z obiektu nie wcześniej niż o 7:00 i przyjazd z 15-minutowym zapasem przed zajęciami
NAJWCZESNIEJSZE_WYJSCIE = time(7, 0)
ZAPAS_MIN = 15
DOMYSLNA_GODZINA_ROZPOCZECIA = time(8, 0)  # przedsięwzięcie bez podanej godziny


def maks_czas_dojazdu(godzina_rozpoczecia: time | None) -> int:
    """Najdłuższy czas dojazdu (min), przy którym delegowany zdąży na rozpoczęcie zajęć."""
    start = godzina_rozpoczecia or DOMYSLNA_GODZINA_ROZPOCZECIA
    dzien = datetime(2000, 1, 1)
    dostepne = datetime.combine(dzien, start) - datetime.combine(dzien, NAJWCZESNIEJSZE_WYJSCIE)
    return max(0, int(dostepne / timedelta(minutes=1)) - ZAPAS_MIN)


def terminowy_dojazd(obiekt: ObiektZakwaterowania, maks_min: int) -> bool:
    return obiekt.czas_dojazdu_min is not None and obiekt.czas_dojazdu_min <= maks_min


def kolejnosc(obiekt: ObiektZakwaterowania) -> tuple:
    """Obiekty wojskowe pierwsze, potem tańsze, potem bliższe."""
    return (obiekt.rodzaj != "Wojskowy", obiekt.cena_za_dobe, obiekt.czas_dojazdu_min or 0)


MAKS_ALTERNATYW_DLA_AI = 4


def _zl(kwota) -> str:
    """Kwota w zapisie polskim, jak na ekranie (filtr `kwota`): 340,00 zł."""
    return f"{kwota:.2f}".replace(".", ",") + " zł"


def uzasadnienie_rekomendacji(obiekt: ObiektZakwaterowania, maks_min: int) -> str:
    """Uzasadnienie regułowe obiektu rekomendowanego w limicie (S22IT1S0P2-208)."""
    pierwszenstwo = "obiekt wojskowy ma pierwszeństwo" if obiekt.rodzaj == "Wojskowy" else "najtańszy obiekt w limicie"
    return (
        f"Rekomendacja: {pierwszenstwo}; {_zl(obiekt.cena_za_dobe)} za dobę w limicie {_zl(LIMIT_NOCLEGOWY)}, "
        f"dojazd {obiekt.czas_dojazdu_min} min (wymagane ≤ {maks_min} min)."
    )


def uzasadnienie_odstepstwa(obiekt: ObiektZakwaterowania, noce: int) -> str:
    """Uzasadnienie odstępstwa wyliczone przez reguły – kwoty nigdy nie pochodzą od modelu (2a)."""
    roznica = obiekt.cena_za_dobe - LIMIT_NOCLEGOWY
    return (
        f"Odstępstwo: {_zl(obiekt.cena_za_dobe)} za dobę przekracza limit {_zl(LIMIT_NOCLEGOWY)} "
        f"o {_zl(roznica)} (łącznie {_zl(roznica * noce)} za pobyt); w limicie brak obiektu z terminowym "
        f"dojazdem, ten zapewnia dojazd w {obiekt.czas_dojazdu_min} min. Wybór wymaga decyzji przełożonego."
    )


def _obiekt_dla_ai(o: ObiektZakwaterowania, noce: int) -> dict:
    return {
        "nazwa": o.nazwa,
        "rodzaj": o.rodzaj,
        "cena_za_dobe_zl": f"{o.cena_za_dobe:.2f}",
        "koszt_pobytu_zl": f"{o.cena_za_dobe * noce:.2f}",
        "czas_dojazdu_min": o.czas_dojazdu_min,
        "ponad_limit": o.cena_za_dobe > LIMIT_NOCLEGOWY,
    }


def dane_dla_ai(obiekty: list[ObiektZakwaterowania], noce: int, maks_min: int, wymaga_odstepstwa: bool) -> dict:
    """Dane do uzasadnienia przez model – obiekty i liczby z reguł, bez danych osobowych."""
    return {
        "limit_noclegowy_zl": f"{LIMIT_NOCLEGOWY:.2f}",
        "maks_czas_dojazdu_min": maks_min,
        "liczba_nocy": noce,
        "wymaga_odstepstwa": wymaga_odstepstwa,
        "rekomendowany": _obiekt_dla_ai(obiekty[0], noce),
        "alternatywy": [_obiekt_dla_ai(o, noce) for o in obiekty[1 : MAKS_ALTERNATYW_DLA_AI + 1]],
    }


def zapis_uzasadnienia(id_zakwaterowania: int):
    """Uzasadnienie modelu trafia do obiektu, jeśli ten nadal jest rekomendowaną propozycją."""

    def zapisz(s: Session, tekst: str) -> None:
        z = s.get(Zakwaterowanie, id_zakwaterowania)
        if z is None or not z.rekomendowany or z.status != StatusRezerwacji.PROPOZYCJA:
            return
        # przy odstępstwie wyliczenie przekroczenia z reguł zostaje pod tekstem modelu
        z.uzasadnienie = f"{tekst}\n{z.uzasadnienie}" if z.wymaga_odstepstwa and z.uzasadnienie else tekst

    return zapisz


class AgentZakwaterowania(Agent):
    id_agenta = "AG-05"
    nazwa = "zakwaterowanie"
    etap = "Zakwaterowanie"
    wersja_modelu = "nocleg-0.1"

    def obslugi(self):
        return {
            Typ.ZADANIE_ZAKWATEROWANIA: (self.przygotuj_propozycje, "Dobór obiektów zakwaterowania"),
            Typ.WYBOR_ZAKWATEROWANIA: (self.zapisz_wybor, "Zapis wybranego zakwaterowania"),
            # S22IT1S0P2-40
            Typ.WYBOR_OBIEKTU: (self.wybierz_obiekt, "Wybór obiektu z kontrolą limitu noclegowego"),
            Typ.DECYZJA_ODSTEPSTWA: (self.decyduj_o_odstepstwie, "Decyzja o odstępstwie od limitu noclegowego"),
            # S22IT1S0P2-15
            Typ.ODRZUCENIE_ZAKWATEROWANIA: (self.odrzuc_propozycje, "Odrzucenie propozycji zakwaterowania"),
        }

    def przygotuj_propozycje(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        d = pobierz_delegacje(s, k.id_delegacji)

        # Ponowione zlecenie nie dubluje propozycji
        if s.scalar(select(Zakwaterowanie.id_zakwaterowania).where(Zakwaterowanie.id_delegacji == d.id_delegacji)):
            ktx.opis = "Propozycje zakwaterowania zostały już przygotowane"
            return
        if d.data_wyjazdu is None or d.data_powrotu is None:
            ktx.ostrzezenie("Brak dat wyjazdu i powrotu – nie można dobrać zakwaterowania")
            return

        przedsiewziecie = s.get(Przedsiewziecie, d.id_przedsiewziecia) if d.id_przedsiewziecia else None
        miejscowosc = przedsiewziecie.miejscowosc if przedsiewziecie else d.miejsce_docelowe
        maks_min = maks_czas_dojazdu(przedsiewziecie.godzina_rozpoczecia if przedsiewziecie else None)
        dostepne = s.scalars(
            select(ObiektZakwaterowania).where(
                ObiektZakwaterowania.miejscowosc == miejscowosc, ObiektZakwaterowania.liczba_wolnych_miejsc > 0
            )
        ).all()
        terminowe = sorted((o for o in dostepne if terminowy_dojazd(o, maks_min)), key=kolejnosc)
        w_limicie = [o for o in terminowe if o.cena_za_dobe <= LIMIT_NOCLEGOWY]
        warunki = f"{miejscowosc}, wolne miejsca, dojazd ≤ {maks_min} min"

        noce = max(1, (d.data_powrotu - d.data_wyjazdu).days)
        if w_limicie:
            zapisane = self._zapisz(s, d, w_limicie, wymaga_odstepstwa=False)
            zapisane[0].rekomendowany = True
            zapisane[0].uzasadnienie = uzasadnienie_rekomendacji(w_limicie[0], maks_min)
            ktx.opis = f"Przygotowano {len(w_limicie)} propozycji zakwaterowania w limicie ({warunki})"
            if all(o.rodzaj != "Wojskowy" for o in w_limicie):  # S22IT1S0P2-15 (130): same obiekty cywilne
                from .zakwaterowanie_alternatywne import komunikat_brak_wojskowych

                ktx.opis += "; " + komunikat_brak_wojskowych(miejscowosc).lower()
                tresc = f"Delegacja {d.id_delegacji}: {komunikat_brak_wojskowych(miejscowosc)}"
                ktx.wyslij(Typ.POWIADOMIENIE, {"do": d.id_zolnierza, "tresc": tresc})
            rekomendacja = Decyzja(
                typ=TYP_DECYZJI,
                wybrany_wariant=w_limicie[0].nazwa,
                uzasadnienie=f"Obiekty w limicie {LIMIT_NOCLEGOWY} zł za dobę ({warunki}); "
                "pierwszeństwo obiektów wojskowych, potem niższa cena",
                liczba_wariantow=len(w_limicie),
            )
            ktx.decyzja(rekomendacja)
            uzasadnij(
                ktx,
                rekomendacja,
                INSTRUKCJA_NOCLEGU,
                dane_dla_ai(w_limicie, noce, maks_min, wymaga_odstepstwa=False),
                zapis_uzasadnienia(zapisane[0].id_zakwaterowania),
            )
            return

        # Scenariusz 2a: nic w limicie – warianty ponad limitem, ale z terminowym dojazdem
        if terminowe:
            zapisane = self._zapisz(s, d, terminowe, wymaga_odstepstwa=True)
            for z, o in zip(zapisane, terminowe, strict=True):
                z.uzasadnienie = uzasadnienie_odstepstwa(o, noce)
            zapisane[0].rekomendowany = True
            opis = (
                f"Brak obiektu w limicie {LIMIT_NOCLEGOWY} zł z terminowym dojazdem – "
                f"{len(terminowe)} wariantów wymaga odstępstwa ({warunki})"
            )
            ktx.ostrzezenie(opis)
            rekomendacja = Decyzja(
                typ=TYP_DECYZJI,
                wybrany_wariant=terminowe[0].nazwa,
                uzasadnienie=opis,
                liczba_wariantow=len(terminowe),
                decyzja_finansowa=True,  # odstępstwo od limitu zawsze wymaga decyzji człowieka
            )
            ktx.decyzja(rekomendacja)
            uzasadnij(
                ktx,
                rekomendacja,
                INSTRUKCJA_NOCLEGU,
                dane_dla_ai(terminowe, noce, maks_min, wymaga_odstepstwa=True),
                zapis_uzasadnienia(zapisane[0].id_zakwaterowania),
            )
            ktx.wyslij(
                Typ.POWIADOMIENIE,
                {"do": d.id_zolnierza, "tresc": f"Delegacja {d.id_delegacji}: zakwaterowanie wymaga odstępstwa"},
            )
            return

        opis = f"Brak obiektu zakwaterowania z terminowym dojazdem ({warunki})"
        ktx.ostrzezenie(opis)
        ktx.decyzja(Decyzja(typ=TYP_DECYZJI, wybrany_wariant="Brak propozycji", uzasadnienie=opis, liczba_wariantow=0))
        ktx.wyslij(Typ.POWIADOMIENIE, {"do": d.id_zatwierdzajacego or d.id_zolnierza, "tresc": opis})

    @staticmethod
    def _zapisz(
        s: Session, d: Delegacja, obiekty: list[ObiektZakwaterowania], wymaga_odstepstwa: bool
    ) -> list[Zakwaterowanie]:
        noce = max(1, (d.data_powrotu - d.data_wyjazdu).days)
        zapisane = []
        for o in obiekty:
            zapisane.append(
                Zakwaterowanie(
                    id_delegacji=d.id_delegacji,
                    id_obiektu=o.id_obiektu,
                    data_od=d.data_wyjazdu,
                    data_do=d.data_powrotu,
                    cena_za_dobe=o.cena_za_dobe,
                    koszt_calkowity=o.cena_za_dobe * noce,
                    status=StatusRezerwacji.PROPOZYCJA,
                    czas_dojazdu_min=o.czas_dojazdu_min,
                    wymaga_odstepstwa=wymaga_odstepstwa,
                )
            )
        s.add_all(zapisane)
        s.flush()  # identyfikatory dla zapisu uzasadnienia modelu po transakcji
        return zapisane

    def zapisz_wybor(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        # S22IT1S0P2-99: rezerwacja wybranego obiektu – logika w agents/rezerwacja.py
        from .rezerwacja import zapisz_wybor_zakwaterowania

        zapisz_wybor_zakwaterowania(s, k, ktx)

    def wybierz_obiekt(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        from .limit_noclegu import wybierz_obiekt  # S22IT1S0P2-40 (import lokalny – moduł korzysta z reguł tego)

        wybierz_obiekt(s, k, ktx)

    def decyduj_o_odstepstwie(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        from .limit_noclegu import decyduj_o_odstepstwie

        decyduj_o_odstepstwie(s, k, ktx)

    def odrzuc_propozycje(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        from .zakwaterowanie_alternatywne import odrzuc_propozycje  # S22IT1S0P2-15 (3a–4a)

        odrzuc_propozycje(s, k, ktx)
