"""Odległość trasy w km – S22IT1S0P2-239.

Bezpłatnie i bez klucza API: współrzędne miejscowości z Photon (OpenStreetMap, już używany w `miejscowosci.py`),
odległość w linii prostej (wzór haversine) × współczynnik krętości trasy (`stawki.py`): droga 1,3, kolej 1,25.
To szacunek, nie trasa drogowa ani kolejowa. Odległość liczymy między miejscowością jednostki a miejscem
delegacji – ta sama trasa dla wszystkich wariantów, niezależnie od stacji czy przystanku.

Pierwszeństwo ma tabela odległości drogowych między miastami (`odleglosc_miast`, zestawienie PO, migracja 0017):
gdy obie miejscowości są w tabeli, wariant dostaje odległość z tabeli – ta sama liczba km dla każdego środka
transportu, także kolei (decyzja PO). Usługa mapowa jest wtedy niepotrzebna.

Brak współrzędnych (usługa niedostępna, nieznana miejscowość) nie zatrzymuje procesu: wariant zostaje oznaczony
„do uzupełnienia”, a osoba planująca ponawia wyznaczenie albo wpisuje liczbę km (scenariusz 2a, spójnie z -30).
"""

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from unicodedata import normalize

from sqlalchemy import select
from sqlalchemy.orm import Session

from .miejscowosci import BladMiejscowosci, ZrodloNiedostepne, wspolrzedne_miejscowosci
from .models import Delegacja, OdlegloscMiast, Przejazd
from .stawki import WSPOLCZYNNIK_DROGOWY, WSPOLCZYNNIK_KOLEJOWY

PROMIEN_ZIEMI_KM = 6371.0088
ZRODLO_SZACUNEK = "szacunek: linia prosta × {wspolczynnik} ({rodzaj})"
ZRODLO_RECZNIE = "wpisane ręcznie przez {osoba}"
ZRODLO_TABELA = "tabela odległości miast: {skad} – {dokad}"


class OdlegloscNiedostepna(RuntimeError):
    """Nie udało się wyznaczyć odległości – wariant pozostaje do uzupełnienia."""


def odleglosc_prosta_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Odległość ortodromiczna między punktami (szerokość, długość) w km – wzór haversine."""
    szer1, dl1, szer2, dl2 = map(math.radians, (*a, *b))
    h = math.sin((szer2 - szer1) / 2) ** 2 + math.cos(szer1) * math.cos(szer2) * math.sin((dl2 - dl1) / 2) ** 2
    return 2 * PROMIEN_ZIEMI_KM * math.asin(math.sqrt(h))


def odleglosc_miejscowosci(skad: str, dokad: str) -> float:
    """Odległość w linii prostej między miejscowościami; współrzędne buforowane w `miejscowosci.py`."""
    try:
        return odleglosc_prosta_km(wspolrzedne_miejscowosci(skad), wspolrzedne_miejscowosci(dokad))
    except (BladMiejscowosci, ZrodloNiedostepne) as e:
        raise OdlegloscNiedostepna(str(e)) from e


def klucz_pary(skad: str, dokad: str) -> str:
    """Para miejscowości niezależnie od kierunku, wielkości liter i odstępów (jak `podroze.nazwa_miejscowosci`)."""
    return "|".join(sorted(" ".join(normalize("NFC", m).split()).casefold() for m in (skad, dokad)))


def odleglosc_z_tabeli(s: Session, skad: str, dokad: str) -> OdlegloscMiast | None:
    return s.get(OdlegloscMiast, klucz_pary(skad, dokad))


@dataclass(frozen=True)
class OdlegloscTrasy:
    """Wynik wyznaczenia odległości: km drogowe z tabeli miast albo odległość w linii prostej z mapy."""

    prosta_km: float | None = None
    z_tabeli: OdlegloscMiast | None = None

    def km(self, srodek_transportu: str) -> int:
        if self.z_tabeli is not None:
            return max(1, int(self.z_tabeli.km.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
        return km_trasy(self.prosta_km, srodek_transportu)

    def zrodlo(self, srodek_transportu: str) -> str:
        if self.z_tabeli is not None:
            return ZRODLO_TABELA.format(skad=self.z_tabeli.skad, dokad=self.z_tabeli.dokad)
        return opis_szacunku(srodek_transportu)

    @property
    def opis(self) -> str:
        if self.z_tabeli is not None:
            return f"{self.km('autobus')} km z tabeli odległości miast"
        return f"{self.prosta_km:.0f} km w linii prostej"


def wyznacz_odleglosc(s: Session, skad: str, dokad: str) -> OdlegloscTrasy:
    """Tabela odległości miast, a bez pary w tabeli – linia prosta z usługi mapowej (`OdlegloscNiedostepna`)."""
    z_tabeli = odleglosc_z_tabeli(s, skad, dokad)
    if z_tabeli is not None:
        return OdlegloscTrasy(z_tabeli=z_tabeli)
    return OdlegloscTrasy(prosta_km=odleglosc_miejscowosci(skad, dokad))


def wspolczynnik(srodek_transportu: str) -> Decimal:
    return WSPOLCZYNNIK_KOLEJOWY if srodek_transportu == "kolej" else WSPOLCZYNNIK_DROGOWY


def km_trasy(prosta_km: float, srodek_transportu: str) -> int:
    """Szacowana długość trasy dla środka transportu, zaokrąglona do pełnych km (co najmniej 1 km)."""
    km = (Decimal(str(prosta_km)) * wspolczynnik(srodek_transportu)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return max(1, int(km))


def opis_szacunku(srodek_transportu: str) -> str:
    rodzaj = "trasa kolejowa" if srodek_transportu == "kolej" else "trasa drogowa"
    return ZRODLO_SZACUNEK.format(wspolczynnik=f"{wspolczynnik(srodek_transportu)}".replace(".", ","), rodzaj=rodzaj)


def przejazdy_delegacji(s: Session, d: Delegacja) -> list[Przejazd]:
    return list(s.scalars(select(Przejazd).where(Przejazd.id_delegacji == d.id_delegacji)))


def uzupelnij_odleglosci(s: Session, d: Delegacja, odleglosc: OdlegloscTrasy | None, wszystkie: bool = False) -> int:
    """Zapisuje odległość przy wariantach bez odległości (albo przy wszystkich); zwraca liczbę zmian.

    Gdy osoba planująca wpisała już km ręcznie, nowy wariant dostaje tę samą wartość zamiast szacunku.
    """
    warianty = przejazdy_delegacji(s, d)
    reczny = next((r for r in warianty if (r.zrodlo_odleglosci or "").startswith("wpisane ręcznie")), None)
    zmienione = 0
    for r in warianty:
        if reczny is not None and r.odleglosc_km is None and not wszystkie:
            r.odleglosc_km, r.zrodlo_odleglosci = reczny.odleglosc_km, reczny.zrodlo_odleglosci
            zmienione += 1
        elif odleglosc is not None and (r.odleglosc_km is None or wszystkie):
            r.odleglosc_km = odleglosc.km(r.srodek_transportu)
            r.zrodlo_odleglosci = odleglosc.zrodlo(r.srodek_transportu)
            zmienione += 1
    return zmienione


def ustaw_odleglosc_recznie(s: Session, d: Delegacja, km: int, osoba: str) -> int:
    """Scenariusz 2a: liczba km podana przez osobę planującą – dla wszystkich wariantów delegacji."""
    if not 1 <= km <= 5000:
        raise ValueError("Podaj odległość od 1 do 5000 km")
    warianty = przejazdy_delegacji(s, d)
    for r in warianty:
        r.odleglosc_km = km
        r.zrodlo_odleglosci = ZRODLO_RECZNIE.format(osoba=osoba)
    return len(warianty)
