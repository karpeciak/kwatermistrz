"""Agent Transportu – S22IT1S0P2-27 Wybór wariantu podróży na podstawie porównania tras.

Przebieg:
1. `zadanie.transport` (od Koordynatora po zatwierdzeniu) → `przygotuj_warianty`:
   - wybrać z tabeli `Polaczenie` połączenia z miejscowości jednostki do miejsca docelowego,
   - porównać czas, koszt, liczbę przesiadek, punktualność, bezpieczeństwo i zgodność z godziną
     rozpoczęcia przedsięwzięcia (`Przedsiewziecie.godzina_rozpoczecia`),
   - zapisać warianty jako `Przejazd` ze statusem `StatusRezerwacji.PROPOZYCJA`, jeden z `rekomendowany=True`
     i `uzasadnienie`,
   - zapisać decyzję: `ktx.decyzja(Decyzja(typ="Rekomendacja wariantu podróży", rodzaj="Probabilistyczna"
     albo "Regułowa", liczba_wariantow=..., pewnosc=...))`,
   - S22IT1S0P2-208 (209): po zatwierdzeniu transakcji model AI pisze krótkie uzasadnienie rekomendacji
     (`rekomendacje_ai.uzasadnij`); wariant i koszt pozostają z reguł, przy awarii zostaje uzasadnienie regułowe.
2. Aktor wybiera wariant przez API (`api/organizacja.py`) → `wybor.transport` → `zapisz_wybor`:
   - wybrany wariant: status `WYBRANA`, przyczyna wyboru innego niż rekomendowany w `uzasadnienie`,
   - odrzucenie wszystkich (6a): status `DO_UZGODNIENIA`,
   - `ktx.wyslij(Typ.WYNIK_TRANSPORTU)` – Koordynator sprawdzi, czy wyjazd jest zorganizowany.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import Decyzja
from ..ceny_eic import pobierz_trasy
from ..config import settings
from ..db import sesja
from ..koszty_przejazdu import przelicz_koszty, trasy_cen_eic, zaangazuj_koszt_przejazdu
from ..messaging import Komunikat, Typ
from ..models import (
    Delegacja,
    LogDecyzji,
    LogOperacji,
    Polaczenie,
    Przejazd,
    Status,
    StatusRezerwacji,
)
from ..odleglosci import OdlegloscNiedostepna, OdlegloscTrasy, km_trasy, uzupelnij_odleglosci, wyznacz_odleglosc
from ..podroze import (
    DOMYSLNA_OCENA_BEZPIECZENSTWA,
    DOMYSLNA_PUNKTUALNOSC,
    POJAZD_PRYWATNY,
    PREFIKS_WLASNY,
    BladPodrozy,
    WariantRozkladuIn,
    WyborPodrozy,
    granice_przejazdu,
    nazwa_miejscowosci,
    nazwa_transportu,
    ocena,
    polaczenie_jednej_delegacji,
    powod_blokady_przejazdu,
    przejazdy,
    sprawdz_decyzje,
    sprawdz_dodanie_wariantu,
    termin,
    wariant_z_komunikatu,
    zestawienie,
    zgodny_transport,
)
from ..przynaleznosc import jednostka_delegacji
from ..rekomendacje_ai import INSTRUKCJA_PRZEJAZDU, uzasadnij, z_modelu
from .base import Agent, BladProcesu, Kontekst, pobierz_delegacje
from .opoznienia import zlecenie_wycofane

TYP_ODLEGLOSCI = "Wyznaczenie odległości trasy"
TYP_KOSZTU = "Wyliczenie kosztu przejazdu"
TYP_REKOMENDACJI = "Rekomendacja wariantu podróży"
UZASADNIENIE_REGUL = "Rekomendacja zgodnej czasowo pary przejazdów i wnioskowanego transportu."
UZASADNIENIE_ALTERNATYWY = "Wariant alternatywny do porównania."
MAKS_ALTERNATYW_DLA_AI = 4


def zablokuj_delegacje(s: Session, id_delegacji: str | None) -> Delegacja:
    d = s.scalar(select(Delegacja).where(Delegacja.id_delegacji == id_delegacji).with_for_update())
    if d is None:
        return pobierz_delegacje(s, id_delegacji)
    return d


# ---------------------------------------------------------------- S22IT1S0P2-246: własny dojazd samochodem prywatnym
# Samochodu prywatnego nie ma w ewidencji połączeń – bez wariantu własnego wniosek „samochód prywatny” nie miał
# wariantu zgodnego z wnioskiem (decyzja PO 21.12: wariant B – własny dojazd rekomendowany, reszta do porównania).
PRZEWOZNIK_WLASNY = "Własny dojazd (samochód prywatny)"
SREDNIA_PREDKOSC_KMH = 70
CZAS_BEZ_ODLEGLOSCI_MIN = 180  # bez km trasy – orientacyjnie 3 h
ZAPAS_PRZED_ROZPOCZECIEM = timedelta(minutes=30)
ODJAZD_TAM_DOMYSLNY = time(8, 0)
ODJAZD_POWROT = time(16, 0)


def czas_jazdy_min(odleglosc: OdlegloscTrasy | None) -> int:
    if odleglosc is None:
        return CZAS_BEZ_ODLEGLOSCI_MIN
    km = odleglosc.km(POJAZD_PRYWATNY)
    return max(15, -(-km * 60 // SREDNIA_PREDKOSC_KMH))  # w górę, co najmniej 15 min


def dodaj_wariant_wlasny(
    s: Session,
    d: Delegacja,
    kierunek: str,
    skad: str,
    dokad: str,
    data,
    deadline: datetime | None,
    odleglosc: OdlegloscTrasy | None,
) -> Przejazd:
    """Wariant „Własny dojazd” w kierunku: godziny orientacyjne, koszt km × 1,15 zł liczy `przelicz_koszty`."""
    czas = czas_jazdy_min(odleglosc)
    if kierunek == "Tam":
        if deadline is not None and deadline.date() == data:
            odjazd = deadline - ZAPAS_PRZED_ROZPOCZECIEM - timedelta(minutes=czas)
            odjazd = max(odjazd, datetime.combine(data, time(0, 0)))
        else:
            odjazd = datetime.combine(data, ODJAZD_TAM_DOMYSLNY)
    else:
        odjazd = datetime.combine(data, ODJAZD_POWROT)
    odjazd = odjazd.replace(second=0, microsecond=0)
    id_polaczenia = f"{PREFIKS_WLASNY}{d.id_delegacji}-{'T' if kierunek == 'Tam' else 'P'}"[:20]
    pol = s.get(Polaczenie, id_polaczenia)
    if pol is None:
        pol = Polaczenie(id_polaczenia=id_polaczenia)
        s.add(pol)
    pol.skad, pol.dokad, pol.srodek_transportu, pol.przewoznik = skad, dokad, POJAZD_PRYWATNY, PRZEWOZNIK_WLASNY
    pol.godzina_odjazdu = odjazd.time()
    pol.godzina_przyjazdu = (odjazd + timedelta(minutes=czas)).time()
    pol.czas_min, pol.liczba_przesiadek, pol.koszt = czas, 0, Decimal("0")
    pol.punktualnosc = float(DOMYSLNA_PUNKTUALNOSC) / 100
    pol.ocena_bezpieczenstwa = DOMYSLNA_OCENA_BEZPIECZENSTWA
    r = Przejazd(
        id_delegacji=d.id_delegacji,
        kierunek=kierunek,
        srodek_transportu=POJAZD_PRYWATNY,
        data_przejazdu=data,
        id_polaczenia=id_polaczenia,
        koszt=None,  # S22IT1S0P2-240/241: km trasy × 1,15 zł/km – przelicz_koszty
        koszt_indywidualny=None,
        status=StatusRezerwacji.PROPOZYCJA,
        rekomendowany=False,
        uzasadnienie="Własny dojazd samochodem prywatnym zgodnie z wnioskiem – godziny orientacyjne "
        f"(średnio {SREDNIA_PREDKOSC_KMH} km/h); czas podróży do należności podaje delegowany w rozliczeniu.",
    )
    s.add(r)
    return r


def odleglosc_trasy(s: Session, d: Delegacja | None) -> tuple[OdlegloscTrasy | None, str | None]:
    """S22IT1S0P2-239: odległość jednostka → miejsce delegacji; (None, powód), gdy niedostępna.

    Najpierw tabela odległości miast, potem linia prosta z usługi mapowej (`odleglosci.wyznacz_odleglosc`).

    Wołane przed zablokowaniem delegacji – zapytanie do usługi mapowej nie trzyma blokady wiersza.
    """
    jednostka = jednostka_delegacji(s, d) if d is not None else None
    if jednostka is None or not d.miejsce_docelowe:
        return None, "Brak miejscowości jednostki lub miejsca delegacji"
    try:
        return wyznacz_odleglosc(s, jednostka.miejscowosc, d.miejsce_docelowe), None
    except OdlegloscNiedostepna as e:
        return None, str(e)


def zapisz_odleglosc(
    s: Session, d: Delegacja, ktx: Kontekst, odleglosc: OdlegloscTrasy | None, powod: str | None
) -> None:
    """Uzupełnia odległość przy wariantach i zapisuje decyzję; brak odległości = warianty „do uzupełnienia” (2a)."""
    if odleglosc is None:
        uzupelnij_odleglosci(s, d, None)  # ręcznie wpisane km obejmują też nowy wariant
        if any(r.odleglosc_km is None for r in przejazdy(s, d)):
            ktx.decyzja(
                Decyzja(
                    typ=TYP_ODLEGLOSCI,
                    wybrany_wariant="do uzupełnienia",
                    uzasadnienie=f"{powod} Ponów wyznaczenie albo wpisz liczbę km na ekranie porównania wariantów.",
                )
            )
        return
    if uzupelnij_odleglosci(s, d, odleglosc):
        if odleglosc.z_tabeli is not None:
            uzasadnienie = (
                f"Odległość drogowa {odleglosc.z_tabeli.skad} – {odleglosc.z_tabeli.dokad} z tabeli odległości "
                "miast; ta sama liczba km dla każdego środka transportu"
            )
        else:
            prosta_km = odleglosc.prosta_km
            uzasadnienie = (
                f"Współrzędne z usługi mapowej (Photon/OSM); trasa drogowa ≈ "
                f"{km_trasy(prosta_km, 'autobus')} km, kolejowa ≈ {km_trasy(prosta_km, 'kolej')} km "
                "(szacunek, współczynniki w stawki.py)"
            )
        ktx.decyzja(Decyzja(typ=TYP_ODLEGLOSCI, wybrany_wariant=odleglosc.opis, uzasadnienie=uzasadnienie))


def zapisz_koszty(s: Session, d: Delegacja, ktx: Kontekst) -> None:
    """S22IT1S0P2-240: koszt wariantów z odległości i stawki za km; decyzja z wyliczeniem w logu."""
    zmiany = przelicz_koszty(s, d)
    if zmiany:
        ktx.decyzja(
            Decyzja(
                typ=TYP_KOSZTU,
                wybrany_wariant=f"Przeliczono warianty: {len(zmiany)}",
                uzasadnienie="Koszt = cena biletu z e-IC dla PKP Intercity (S22IT1S0P2-247), w pozostałych "
                "przypadkach odległość trasy × stawka za km (stawki.py, wartości przykładowe): " + "; ".join(zmiany),
                liczba_wariantow=len(zmiany),
            )
        )


def _wariant_dla_ai(w: dict) -> dict:
    """Dane wariantu do uzasadnienia przez model – bez danych osobowych i identyfikatorów delegacji."""
    return {
        "srodek_transportu": w["srodek_transportu"],
        "przewoznik": w["przewoznik"],
        "odjazd": w["godzina_odjazdu"].strftime("%H:%M"),
        "przyjazd": w["przyjazd"].strftime("%d.%m %H:%M"),
        "czas_min": w["czas_min"],
        "liczba_przesiadek": w["liczba_przesiadek"],
        "punktualnosc_proc": round(w["punktualnosc"] * 100),
        "bezpieczenstwo_1_5": w["bezpieczenstwo"],
        "koszt_zl": str(w["koszt"]) if w["koszt"] is not None else None,
        "zgodny_ze_srodkiem_z_wniosku": w["zgodny_z_preferencja"],
        "przyjazd_po_rozpoczeciu_zajec": w["spozniony"],
    }


def dane_dla_ai(grupa: list[dict], najlepszy: dict, rozpoczecie: datetime | None) -> dict:
    alternatywy = [w for w in grupa if w is not najlepszy][:MAKS_ALTERNATYW_DLA_AI]
    return {
        "kierunek": najlepszy["kierunek"],
        "trasa": f"{najlepszy['skad']} – {najlepszy['dokad']}",
        "rozpoczecie_zajec": rozpoczecie.strftime("%d.%m %H:%M")
        if rozpoczecie and najlepszy["kierunek"] == "Tam"
        else None,
        "rekomendowany": _wariant_dla_ai(najlepszy),
        "alternatywy": [_wariant_dla_ai(w) for w in alternatywy],
    }


def zapis_uzasadnienia(id_przejazdu: int):
    """Uzasadnienie modelu trafia do wariantu, jeśli ten nadal jest rekomendowaną propozycją."""

    def zapisz(s: Session, tekst: str) -> None:
        r = s.get(Przejazd, id_przejazdu)
        if r is not None and r.rekomendowany and r.status == StatusRezerwacji.PROPOZYCJA:
            r.uzasadnienie = tekst

    return zapisz


def usun_nieaktualne_uzasadnienia(rows: list[Przejazd]) -> None:
    """Rekomendacja przeszła na inny wariant – uzasadnienie modelu nie może zostać przy poprzednim."""
    for r in rows:
        if not r.rekomendowany and r.status == StatusRezerwacji.PROPOZYCJA and z_modelu(r.uzasadnienie):
            r.uzasadnienie = UZASADNIENIE_ALTERNATYWY
        elif r.rekomendowany and r.status == StatusRezerwacji.PROPOZYCJA and r.uzasadnienie == UZASADNIENIE_ALTERNATYWY:
            r.uzasadnienie = UZASADNIENIE_REGUL


class AgentTransportu(Agent):
    id_agenta = "AG-04"
    nazwa = "transport"
    etap = "Transport"
    wersja_modelu = "trasy-rules-1.0"

    def obslugi(self):
        return {
            Typ.ZADANIE_TRANSPORTU: (self.przygotuj_warianty, "Przygotowanie wariantów podróży"),
            Typ.WYBOR_TRANSPORTU: (self.zapisz_wybor, "Zapis wybranego wariantu podróży"),
            Typ.PROPOZYCJA_TRANSPORTU: (self.dodaj_wariant, "Dodanie sprawdzonej oferty przejazdu"),
        }

    async def przed_transakcja(self, k: Komunikat) -> None:
        """S22IT1S0P2-247: ceny e-IC do bufora – oba kierunki równolegle, w wątkach, poza pętlą agentów i bez sesji."""
        if not settings.ceny_eic or k.typ not in (Typ.ZADANIE_TRANSPORTU, Typ.PROPOZYCJA_TRANSPORTU):
            return
        with sesja() as s:
            d = s.get(Delegacja, k.id_delegacji)
            if k.typ == Typ.ZADANIE_TRANSPORTU:
                trasy = trasy_cen_eic(s, d)
            else:
                trasy = trasy_cen_eic(s, d, k.dane.get("kierunek"), k.dane.get("data_przejazdu"))
        if trasy:
            await pobierz_trasy(trasy)

    def przygotuj_warianty(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        odleglosc, powod_braku = odleglosc_trasy(s, s.get(Delegacja, k.id_delegacji))
        d = zablokuj_delegacje(s, k.id_delegacji)
        if d.status != Status.ZATWIERDZONY:
            raise BladProcesu("S22IT1S0P2-27: delegacja nie jest zatwierdzona")
        if przejazdy(s, d):
            ktx.opis = "Warianty już przygotowano — pominięto ponowienie"
            return
        if zlecenie_wycofane(s, d):  # S22IT1S0P2-42 (4a): delegowany zrezygnował z oczekiwania na to zlecenie
            ktx.opis = "Zlecenie wycofane po przekroczeniu czasu realizacji — sprawę prowadzi osoba odpowiedzialna"
            return
        if not d.data_wyjazdu or not d.data_powrotu or not d.miejsce_docelowe:
            ktx.ostrzezenie("S22IT1S0P2-27: uzupełnij daty i miejsce podróży")
            return
        jednostka = jednostka_delegacji(s, d)
        if jednostka is None:
            raise BladProcesu("Brak jednostki wnioskodawcy")
        deadline = termin(s, d)
        for kierunek, skad, dokad, data in (
            ("Tam", jednostka.miejscowosc, d.miejsce_docelowe, d.data_wyjazdu),
            ("Powrót", d.miejsce_docelowe, jednostka.miejscowosc, d.data_powrotu),
        ):
            oferty = [
                p
                for p in s.scalars(select(Polaczenie))
                if not polaczenie_jednej_delegacji(p)
                and nazwa_miejscowosci(p.skad) == nazwa_miejscowosci(skad)
                and nazwa_miejscowosci(p.dokad) == nazwa_miejscowosci(dokad)
            ]
            oferty = [
                p
                for p in oferty
                if p.czas_min > 0
                and p.koszt >= 0
                and 0 <= p.punktualnosc <= 1
                and 1 <= p.ocena_bezpieczenstwa <= 5
                and p.liczba_przesiadek >= 0
            ]
            limit = deadline if kierunek == "Tam" else None
            oferty.sort(key=lambda p: ocena(p, data, limit))
            for p in oferty:
                powod = UZASADNIENIE_ALTERNATYWY
                if not zgodny_transport(d, p.srodek_transportu):
                    powod = "Inny środek niż we wniosku — wybór wymaga zgody na zmianę i uzasadnienia."
                if ocena(p, data, limit)[0]:
                    powod = "Przyjazd po rozpoczęciu szkolenia — wariant niedostępny do wyboru."
                s.add(
                    Przejazd(
                        id_delegacji=d.id_delegacji,
                        kierunek=kierunek,
                        srodek_transportu=p.srodek_transportu,
                        data_przejazdu=data,
                        id_polaczenia=p.id_polaczenia,
                        koszt=None,  # S22IT1S0P2-240: z km i stawki – przelicz_koszty poniżej
                        koszt_indywidualny=None,
                        status=StatusRezerwacji.PROPOZYCJA,
                        rekomendowany=False,
                        uzasadnienie=powod,
                    )
                )
            if nazwa_transportu(d.srodek_transportu) == nazwa_transportu(POJAZD_PRYWATNY):
                dodaj_wariant_wlasny(s, d, kierunek, skad, dokad, data, deadline, odleglosc)
        s.flush()
        zapisz_odleglosc(s, d, ktx, odleglosc, powod_braku)
        zapisz_koszty(s, d, ktx)
        porownanie = zestawienie(s, d)
        for w in porownanie["warianty"]:
            if w["rekomendowany"]:
                r = s.get(Przejazd, w["id_przejazdu"])
                r.rekomendowany = True
                r.uzasadnienie = UZASADNIENIE_REGUL
        for kierunek in ("Tam", "Powrót"):
            grupa = [w for w in porownanie["warianty"] if w["kierunek"] == kierunek]
            najlepsze = next((w for w in grupa if w["rekomendowany"]), None)
            rekomendacja = Decyzja(
                typ=TYP_REKOMENDACJI,
                wybrany_wariant=f"{kierunek}: {najlepsze['id_polaczenia'] if najlepsze else 'do uzgodnienia'}",
                liczba_wariantow=len(grupa),
                uzasadnienie="Zgodna czasowo para, preferowany transport i terminowość; następnie koszt, "
                "bezpieczeństwo, przesiadki, punktualność i czas.",
                decyzja_finansowa=True,
            )
            ktx.decyzja(rekomendacja)
            if najlepsze is not None:  # S22IT1S0P2-208 (209): uzasadnienie modelu po zatwierdzeniu transakcji
                uzasadnij(
                    ktx,
                    rekomendacja,
                    INSTRUKCJA_PRZEJAZDU,
                    dane_dla_ai(grupa, najlepsze, deadline),
                    zapis_uzasadnienia(najlepsze["id_przejazdu"]),
                )
            if najlepsze is None:
                ktx.ostrzezenie(
                    f"Brak potwierdzonego wariantu zgodnego z preferencją i terminem: {kierunek}; konieczne uzgodnienie"
                )
        ktx.wyslij(
            Typ.POWIADOMIENIE,
            {
                "do": d.id_zatwierdzajacego or d.id_zolnierza,
                "tresc": f"Porównaj warianty podróży delegacji {d.id_delegacji}",
            },
        )

    def zapisz_wybor(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        d = zablokuj_delegacje(s, k.id_delegacji)
        if k.dane.get("id_osoby") not in {d.id_zolnierza, d.id_zatwierdzajacego} - {None}:
            raise BladProcesu("Wyboru może dokonać delegowany lub osoba akceptująca podróż")
        try:
            wybor = WyborPodrozy.model_validate({key: value for key, value in k.dane.items() if key != "id_osoby"})
            rows = przejazdy(s, d)
            wybrane_ids = {r.id_przejazdu for r in rows if r.status == StatusRezerwacji.WYBRANA}
            ponowienie = (not wybor.odrzuc_wszystkie and wybrane_ids == {wybor.id_tam, wybor.id_powrot}) or (
                wybor.odrzuc_wszystkie and rows and all(r.status == StatusRezerwacji.DO_UZGODNIENIA for r in rows)
            )
            if ponowienie:
                ktx.opis = "Ta decyzja została już zapisana — pominięto ponowienie"
                ktx.wyslij(Typ.WYNIK_TRANSPORTU)
                return
            wybrane = sprawdz_decyzje(s, d, wybor)
        except (ValidationError, BladPodrozy) as e:
            raise BladProcesu(str(e)) from e
        rekomendowane = {
            w["id_przejazdu"] for w in zestawienie(s, d, wybor.kryterium)["warianty"] if w["rekomendowany"]
        }
        poprzednie = [r for r in rows if r.status == StatusRezerwacji.WYBRANA]
        for r in rows:
            r.rekomendowany = r.id_przejazdu in rekomendowane
        usun_nieaktualne_uzasadnienia(rows)  # S22IT1S0P2-208: inne kryterium – inny wariant rekomendowany
        for r in rows:
            if wybor.odrzuc_wszystkie or r in wybrane:
                r.status = StatusRezerwacji.DO_UZGODNIENIA if wybor.odrzuc_wszystkie else StatusRezerwacji.WYBRANA
                powod = wybor.uzasadnienie or "Zaakceptowano rekomendację"
                # S22IT1S0P2-208: wybrany wariant zostaje zapisany razem z uzasadnieniem rekomendacji
                if not wybor.odrzuc_wszystkie and r.rekomendowany and r.uzasadnienie not in (None, powod):
                    powod = f"{powod}\n{r.uzasadnienie}"
                r.uzasadnienie = powod
        zaakceptowane = {f"{r.kierunek}: {r.id_polaczenia}" for r in wybrane}
        rekomendacje = s.scalars(
            select(LogDecyzji)
            .join(LogOperacji)
            .where(
                LogOperacji.id_delegacji == d.id_delegacji,
                LogOperacji.id_agenta == self.id_agenta,
                LogDecyzji.typ_decyzji.in_((TYP_REKOMENDACJI, "Dodanie wariantu podróży")),
            )
        )
        for wpis in rekomendacje:
            wpis.decyzja_czlowieka = "Zatwierdzona" if wpis.wybrany_wariant in zaakceptowane else "Odrzucona"
            wpis.id_weryfikujacego = k.dane["id_osoby"]
        if wybor.odrzuc_wszystkie:
            ktx.ostrzezenie("Odrzucono wszystkie warianty; podróż wymaga dodatkowego uzgodnienia")
            ktx.wyslij(
                Typ.POWIADOMIENIE,
                {
                    "do": d.id_zatwierdzajacego,
                    "tresc": "Podróż wymaga dodatkowego uzgodnienia",
                },
            )
        if not wybor.odrzuc_wszystkie:
            # S22IT1S0P2-248: w szacunku i budżecie koszt wybranych przejazdów zamiast stałych 200 zł
            ktx.opis = "Wybór przejazdu: " + zaangazuj_koszt_przejazdu(s, d, poprzednie, wybrane)
            j = jednostka_delegacji(s, d)
            budzet = (
                None
                if j is None
                else (j.budzet_delegacji or 0) - (j.budzet_wykorzystany or 0) - (j.budzet_wydatkowany or 0)
            )
            if budzet is not None and budzet < 0:
                ktx.ostrzezenie(f"Po wyborze przejazdu budżet jednostki przekroczony o {-budzet:.2f} zł")
        ktx.decyzja(
            Decyzja(
                typ="Zapis wyboru podróży",
                liczba_wariantow=len(rows),
                wybrany_wariant="Do uzgodnienia"
                if wybor.odrzuc_wszystkie
                else f"Tam: {wybor.id_tam}; Powrót: {wybor.id_powrot}",
                uzasadnienie=f"Osoba: {k.dane['id_osoby']}; kryterium: {wybor.kryterium}; "
                + f"zgoda na zmianę transportu: {wybor.zgoda_na_zmiane_transportu}; "
                + (wybor.uzasadnienie or "Zaakceptowano rekomendację"),
            )
        )
        ktx.wyslij(Typ.WYNIK_TRANSPORTU)

    def dodaj_wariant(self, s: Session, k: Komunikat, ktx: Kontekst) -> None:
        odleglosc, powod_braku = odleglosc_trasy(s, s.get(Delegacja, k.id_delegacji))
        d = zablokuj_delegacje(s, k.id_delegacji)
        z_rozkladu = "zrodlo_rozkladu" in k.dane
        # S22IT1S0P2-229: połączenie z rozkładu PKP PLK może dodać także delegowany
        uprawnieni = {d.id_zatwierdzajacego} | ({d.id_zolnierza} if z_rozkladu else set())
        if k.dane.get("id_osoby") not in uprawnieni - {None}:
            raise BladProcesu(
                "Połączenie z rozkładu może dodać delegowany lub osoba akceptująca podróż"
                if z_rozkladu
                else "Ofertę może dodać osoba akceptująca podróż"
            )
        try:
            w = wariant_z_komunikatu(k.dane)
            jednostka = jednostka_delegacji(s, d)
            if jednostka is None:
                raise BladProcesu("Brak jednostki wnioskodawcy")
            skad, dokad = jednostka.miejscowosc, d.miejsce_docelowe
            data = d.data_wyjazdu
            if w.kierunek == "Powrót":
                skad, dokad, data = dokad, skad, d.data_powrotu
            numer_kursu = None
            if isinstance(w, WariantRozkladuIn):
                skad, dokad, data, numer_kursu = w.skad, w.dokad, w.data_przejazdu, w.numer_kursu
            powod = f"Źródło: {w.zrodlo}\nDodał: {k.dane['id_osoby']}"
            istniejacy = s.scalar(select(Przejazd).where(Przejazd.id_polaczenia == w.id_polaczenia))
            if istniejacy:
                p = s.get(Polaczenie, w.id_polaczenia)
                if (
                    istniejacy.id_delegacji != d.id_delegacji
                    or istniejacy.kierunek != w.kierunek
                    or istniejacy.data_przejazdu != data
                    or istniejacy.numer_kursu != numer_kursu
                    or p.przewoznik != w.przewoznik
                    or p.srodek_transportu != w.srodek_transportu
                    or p.godzina_odjazdu != w.godzina_odjazdu
                    or p.czas_min != w.czas_min
                    or (not isinstance(w, WariantRozkladuIn) and p.koszt != w.koszt)
                    or p.liczba_przesiadek != w.liczba_przesiadek
                    or p.punktualnosc != float(w.punktualnosc / 100)
                    or p.ocena_bezpieczenstwa != w.ocena_bezpieczenstwa
                    or istniejacy.powod_zmiany != powod
                ):
                    raise BladPodrozy("Klucz oferty został już wykorzystany dla innych danych")
                ktx.opis = "Oferta już zapisana — pominięto ponowienie"
                return
            sprawdz_dodanie_wariantu(s, d)
            if numer_kursu is not None:
                odjazd = datetime.combine(data, w.godzina_odjazdu)
                blokada = powod_blokady_przejazdu(
                    granice_przejazdu(s, d), w.kierunek, odjazd, odjazd + timedelta(minutes=w.czas_min)
                )
                if blokada:
                    raise BladPodrozy(blokada)
        except (ValidationError, BladPodrozy) as e:
            raise BladProcesu(str(e)) from e
        przyjazd = datetime.combine(data, w.godzina_odjazdu) + timedelta(minutes=w.czas_min)
        s.add(
            Polaczenie(
                id_polaczenia=w.id_polaczenia,
                skad=skad,
                dokad=dokad,
                srodek_transportu=w.srodek_transportu,
                przewoznik=w.przewoznik,
                godzina_odjazdu=w.godzina_odjazdu,
                godzina_przyjazdu=przyjazd.time(),
                czas_min=w.czas_min,
                koszt=w.koszt if w.koszt is not None else Decimal("0"),  # PKP PLK: uzupełnia przelicz_koszty
                liczba_przesiadek=w.liczba_przesiadek,
                punktualnosc=float(w.punktualnosc / 100),
                ocena_bezpieczenstwa=w.ocena_bezpieczenstwa,
            )
        )
        s.flush()
        s.add(
            Przejazd(
                id_delegacji=d.id_delegacji,
                kierunek=w.kierunek,
                data_przejazdu=data,
                id_polaczenia=w.id_polaczenia,
                srodek_transportu=w.srodek_transportu,
                numer_kursu=numer_kursu,
                koszt=w.koszt,
                koszt_indywidualny=w.koszt,  # None dla PKP PLK – koszt z km i stawki (S22IT1S0P2-240)
                status=StatusRezerwacji.PROPOZYCJA,
                uzasadnienie="Połączenie z rozkładu PKP PLK dodane do porównania; cenę podał dodający"
                if numer_kursu
                else "Oferta wprowadzona przez osobę akceptującą do porównania",
                powod_zmiany=powod,
            )
        )
        s.flush()
        zapisz_odleglosc(s, d, ktx, odleglosc, powod_braku)
        zapisz_koszty(s, d, ktx)
        rekomendowane = {w["id_przejazdu"] for w in zestawienie(s, d)["warianty"] if w["rekomendowany"]}
        rows = przejazdy(s, d)
        for r in rows:
            r.rekomendowany = r.id_przejazdu in rekomendowane
        usun_nieaktualne_uzasadnienia(rows)
        ktx.decyzja(
            Decyzja(
                typ="Dodanie wariantu podróży",
                wybrany_wariant=f"{w.kierunek}: {w.id_polaczenia}",
                uzasadnienie=f"Źródło: {w.zrodlo}; wprowadził: {k.dane['id_osoby']}",
                decyzja_finansowa=True,
            )
        )
