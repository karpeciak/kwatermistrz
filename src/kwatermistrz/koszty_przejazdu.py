"""Koszt przejazdu z odległości i stawki za km – S22IT1S0P2-240.

- Koszt wariantu = odległość trasy w km (S22IT1S0P2-239) × stawka dla środka transportu (`stawki.py`).
- Kolej: stawka według kategorii pociągu rozpoznanej z numeru kursu i przewoźnika (np. „IC 5310”, „R 38100”).
- Pojazdy jednostki (transport wojskowy, pojazd służbowy): stawka za pojazd, koszt na osobę = koszt pojazdu
  podzielony przez liczbę przewożonych (przejazdy z tym samym `id_grupy_przejazdu`); koszt ponosi jednostka.
- Pozostałe środki (kolej, autobus, samochód prywatny): koszt na osobę, zwracany delegowanemu.
- Oferta ręczna osoby akceptującej (`M-…` bez numeru kursu) zachowuje cenę z oferty – to rzeczywista wycena.
- Brak odległości (1a) = koszt do uzupełnienia; taki wariant nie wygrywa porównania na koszcie.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .ceny_eic import KOMUNIKATY_REZERWY, PREFIKS_ZRODLA, cena_z_bufora, kurs_pkp_ic, opis_ceny, trasa_do_pobrania
from .config import settings
from .db import teraz
from .models import Delegacja, Polaczenie, Przejazd, StatusRezerwacji
from .przynaleznosc import jednostka_delegacji
from .stawki import POJAZDY_JEDNOSTKI, STAWKA_KOLEJ_ZA_KM, STAWKA_ZA_KM, SZACUNEK_PRZEJAZDU

# Warianty, których koszt przeliczamy – porównanie i wybór; zastępcze przejazdy agentów zmian mają własną wycenę
PRZELICZANE = (
    StatusRezerwacji.PROPOZYCJA,
    StatusRezerwacji.WYBRANA,
    StatusRezerwacji.DO_DECYZJI_PRZELOZONEGO,
    StatusRezerwacji.DO_UZGODNIENIA,
)
_EKSPRES = re.compile(r"\b(EIP|EIC|EC|EN)\b")
_DALEKOBIEZNA = re.compile(r"\b(IC|TLK)\b|INTERCITY")


@dataclass(frozen=True)
class WyliczenieKosztu:
    km: int
    stawka: Decimal
    rodzaj_stawki: str
    koszt_pojazdu: Decimal | None  # tylko pojazdy jednostki
    koszt_osoby: Decimal
    platnik: str

    @property
    def opis(self) -> str:
        stawka = f"{self.stawka:.2f}".replace(".", ",")
        if self.koszt_pojazdu is None:
            return f"{self.km} km × {stawka} zł/km ({self.rodzaj_stawki}) = {zl(self.koszt_osoby)}"
        return (
            f"{self.km} km × {stawka} zł/km za pojazd ({self.rodzaj_stawki}) = {zl(self.koszt_pojazdu)}, "
            f"na osobę {zl(self.koszt_osoby)}"
        )


def zl(kwota: Decimal) -> str:
    return f"{kwota:.2f}".replace(".", ",") + " zł"


def kategoria_kolei(opis_kursu: str) -> str:
    tekst = (opis_kursu or "").upper()
    if _EKSPRES.search(tekst):
        return "ekspresowa"
    if _DALEKOBIEZNA.search(tekst):
        return "dalekobieżna"
    return "regionalna"


def stawka_za_km(srodek_transportu: str, opis_kursu: str = "") -> tuple[Decimal, str]:
    if srodek_transportu == "kolej":
        kategoria = kategoria_kolei(opis_kursu)
        return STAWKA_KOLEJ_ZA_KM[kategoria], f"kolej {kategoria}"
    if srodek_transportu not in STAWKA_ZA_KM:
        raise ValueError(f"Brak stawki za km dla środka transportu „{srodek_transportu}”")
    return STAWKA_ZA_KM[srodek_transportu], srodek_transportu


def wylicz_koszt(km: int, srodek_transportu: str, opis_kursu: str = "", liczba_osob: int = 1) -> WyliczenieKosztu:
    stawka, rodzaj = stawka_za_km(srodek_transportu, opis_kursu)
    kwota = (Decimal(km) * stawka).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if srodek_transportu in POJAZDY_JEDNOSTKI:
        osoby = max(1, liczba_osob)
        na_osobe = (kwota / osoby).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return WyliczenieKosztu(km, stawka, rodzaj, kwota, na_osobe, "koszt jednostki")
    return WyliczenieKosztu(km, stawka, rodzaj, None, kwota, "zwrot delegowanemu")


def oferta_z_cena(r: Przejazd, p: Polaczenie | None) -> bool:
    """Oferta ręczna osoby akceptującej – cena z wyceny przewoźnika, bez przeliczania z km."""
    return p is not None and p.id_polaczenia.startswith("M-") and r.numer_kursu is None


def liczba_przewozonych(s: Session, r: Przejazd) -> int:
    if not r.id_grupy_przejazdu:
        return 1
    return len(
        list(
            s.scalars(
                select(Przejazd.id_przejazdu).where(
                    Przejazd.id_grupy_przejazdu == r.id_grupy_przejazdu,
                    Przejazd.kierunek == r.kierunek,
                    Przejazd.status.in_(PRZELICZANE),
                )
            )
        )
    )


def wyliczenie_przejazdu(s: Session, r: Przejazd, p: Polaczenie | None) -> WyliczenieKosztu | None:
    """Wyliczenie dla wariantu z odległością; None – oferta z ceną albo brak odległości."""
    if oferta_z_cena(r, p) or r.odleglosc_km is None:
        return None
    opis_kursu = " ".join(filter(None, (p.przewoznik if p else "", r.numer_kursu)))
    return wylicz_koszt(r.odleglosc_km, r.srodek_transportu, opis_kursu, liczba_przewozonych(s, r))


def cena_z_eic(r: Przejazd) -> bool:
    """S22IT1S0P2-247: koszt wariantu to cena biletu pobrana z e-IC."""
    return (r.zrodlo_ceny or "").startswith(PREFIKS_ZRODLA)


def opis_kosztu(s: Session, r: Przejazd, p: Polaczenie | None) -> str:
    if oferta_z_cena(r, p):
        return "cena z oferty wprowadzonej przez osobę akceptującą"
    if cena_z_eic(r):
        return f"cena biletu z serwisu PKP Intercity ({r.zrodlo_ceny})"
    w = wyliczenie_przejazdu(s, r, p)
    if w is None:
        return "koszt do uzupełnienia – brak odległości trasy"
    uwaga = f"{r.zrodlo_ceny}. " if r.zrodlo_ceny in KOMUNIKATY_REZERWY else ""
    return f"{uwaga}koszt szacunkowy wg stawki za km: {w.opis}; {w.platnik}"


def trasa_kierunku(s: Session, d: Delegacja, kierunek: str) -> tuple[str | None, str | None]:
    """Miasto jednostki ↔ miejsce delegacji – stacje e-IC wybieramy po miastach trasy delegacji."""
    jednostka = jednostka_delegacji(s, d)
    miasto = jednostka.miejscowosc if jednostka is not None else None
    return (miasto, d.miejsce_docelowe) if kierunek == "Tam" else (d.miejsce_docelowe, miasto)


def trasy_cen_eic(
    s: Session, d: Delegacja | None, kierunek: str | None = None, dzien=None
) -> list[tuple[tuple[int, str], tuple[int, str], date]]:
    """S22IT1S0P2-247: trasy, dla których trzeba pobrać ceny e-IC (bez świeżego wpisu w buforze). Bez sieci.

    Bez kierunku – oba kierunki w dniach wyjazdu i powrotu; z kierunkiem – dzień dodawanego połączenia.
    """
    if d is None:
        return []
    if kierunek is None:
        dni = (("Tam", d.data_wyjazdu), ("Powrót", d.data_powrotu))
    else:
        try:
            dni = ((kierunek, date.fromisoformat(str(dzien)) if dzien else None),)
        except ValueError:
            return []
    trasy = (trasa_do_pobrania(*trasa_kierunku(s, d, kier), data) for kier, data in dni)
    return [t for t in trasy if t is not None]


def wycen_z_eic(s: Session, d: Delegacja, r: Przejazd, p: Polaczenie | None) -> str | None:
    """Cena z bufora e-IC dla połączenia PKP IC; zwraca opis zmiany. Bez sieci – bufor wypełnia Agent Transportu."""
    if not settings.ceny_eic or p is None or r.srodek_transportu != "kolej" or cena_z_eic(r):
        return None
    if not kurs_pkp_ic(p.przewoznik, r.numer_kursu):
        return None
    skad, dokad = trasa_kierunku(s, d, r.kierunek)
    cena, komunikat = cena_z_bufora(
        skad, dokad, datetime.combine(r.data_przejazdu, p.godzina_odjazdu), p.przewoznik, r.numer_kursu
    )
    if cena is None:
        if komunikat and r.zrodlo_ceny != komunikat:
            r.zrodlo_ceny = komunikat
            return f"{r.kierunek} {r.id_polaczenia}: {komunikat}"
        return None
    r.koszt = r.koszt_indywidualny = cena.cena
    r.zrodlo_ceny = opis_ceny(cena, teraz())
    if p.id_polaczenia.startswith("M-"):
        p.koszt = cena.cena  # połączenie z rozkładu PKP PLK – spójnie z wariantem
    return f"{r.kierunek} {r.id_polaczenia}: cena biletu {r.zrodlo_ceny}"


def przelicz_koszty(s: Session, d: Delegacja) -> list[str]:
    """Koszt wariantów porównania z km i stawki; zwraca opisy zmian do logu decyzji."""
    zmiany = []
    for r in s.scalars(
        select(Przejazd).where(Przejazd.id_delegacji == d.id_delegacji, Przejazd.status.in_(PRZELICZANE))
    ):
        p = s.get(Polaczenie, r.id_polaczenia) if r.id_polaczenia else None
        if oferta_z_cena(r, p):
            continue
        zmiana_ceny = wycen_z_eic(s, d, r, p)
        if cena_z_eic(r):
            if zmiana_ceny:
                zmiany.append(zmiana_ceny)
            continue  # cena z e-IC zostaje – nie przeliczamy jej stawką za km
        if zmiana_ceny:
            zmiany.append(zmiana_ceny)
        w = wyliczenie_przejazdu(s, r, p)
        koszt, na_osobe = (None, None) if w is None else (w.koszt_pojazdu or w.koszt_osoby, w.koszt_osoby)
        if (r.koszt, r.koszt_indywidualny) == (koszt, na_osobe):
            continue
        r.koszt, r.koszt_indywidualny = koszt, na_osobe
        if p is not None and p.id_polaczenia.startswith("M-") and na_osobe is not None:
            p.koszt = na_osobe  # połączenie z rozkładu PKP PLK – spójnie z wariantem
        zmiany.append(
            f"{r.kierunek} {r.id_polaczenia}: " + (w.opis if w else "do uzupełnienia (brak odległości trasy)")
        )
    s.flush()
    return zmiany


# ---------------------------------------------------------------- S22IT1S0P2-248: koszt wybranych przejazdów w budżecie
def koszt_wybranych_przejazdow(wybrane: list[Przejazd]) -> Decimal | None:
    """Koszt wybranych przejazdów na osobę (pojazdy jednostki – część kosztu pojazdu); None – brak albo nieznany."""
    koszty = [r.koszt_indywidualny if r.koszt_indywidualny is not None else r.koszt for r in wybrane]
    if not koszty or any(k is None for k in koszty):
        return None
    return sum(koszty, Decimal("0")).quantize(Decimal("0.01"))


def zaangazuj_koszt_przejazdu(s: Session, d: Delegacja, poprzednie: list[Przejazd], wybrane: list[Przejazd]) -> str:
    """Zastępuje w szacunku delegacji i budżecie jednostki szacunek przejazdu kosztem wybranych przejazdów.

    Przy zatwierdzeniu wniosek angażuje szacunek ze stałym przejazdem 200 zł (`stawki.szacuj_koszt`, S22IT1S0P2-35).
    Po wyborze – o różnicę (wybrane − dotąd liczone: koszt poprzednio wybranych albo 200 zł), jak przy noclegu.
    Zwraca opis do logu operacji.
    """
    nowy = koszt_wybranych_przejazdow(wybrane)
    if nowy is None:
        return f"koszt wybranych przejazdów nieznany – w szacunku zostaje {SZACUNEK_PRZEJAZDU:.2f} zł"
    if d.szacowany_koszt is None:
        return f"koszt wybranych przejazdów {nowy:.2f} zł (delegacja bez szacunku kosztu)"
    dotad = koszt_wybranych_przejazdow(poprzednie) if poprzednie else None
    if dotad is None:
        dotad = SZACUNEK_PRZEJAZDU
    roznica = nowy - dotad
    if not roznica:
        return f"koszt przejazdów {nowy:.2f} zł – szacunek bez zmian"
    d.szacowany_koszt = max(Decimal("0"), d.szacowany_koszt + roznica)
    jednostka = jednostka_delegacji(s, d)
    if jednostka is not None:
        jednostka.budzet_wykorzystany = max(Decimal("0"), (jednostka.budzet_wykorzystany or Decimal("0")) + roznica)
    return (
        f"koszt przejazdów {nowy:.2f} zł zamiast {dotad:.2f} zł; szacowany koszt delegacji "
        f"{d.szacowany_koszt:.2f} zł, zobowiązanie budżetu {roznica:+.2f} zł"
    )
