"""Odległość trasy w km – S22IT1S0P2-239.

Bezpłatnie i bez klucza API: współrzędne miejscowości z Photon (OpenStreetMap, już używany w `miejscowosci.py`),
odległość w linii prostej (wzór haversine) × współczynnik krętości trasy (`stawki.py`): droga 1,3, kolej 1,25.
To szacunek, nie trasa drogowa ani kolejowa. Odległość liczymy między miejscowością jednostki a miejscem
delegacji – ta sama trasa dla wszystkich wariantów, niezależnie od stacji czy przystanku.

Brak współrzędnych (usługa niedostępna, nieznana miejscowość) nie zatrzymuje procesu: wariant zostaje oznaczony
„do uzupełnienia”, a osoba planująca ponawia wyznaczenie albo wpisuje liczbę km (scenariusz 2a, spójnie z -30).
"""

import math
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .miejscowosci import BladMiejscowosci, ZrodloNiedostepne, wspolrzedne_miejscowosci
from .models import Delegacja, Przejazd
from .stawki import WSPOLCZYNNIK_DROGOWY, WSPOLCZYNNIK_KOLEJOWY

PROMIEN_ZIEMI_KM = 6371.0088
ZRODLO_SZACUNEK = "szacunek: linia prosta × {wspolczynnik} ({rodzaj})"
ZRODLO_RECZNIE = "wpisane ręcznie przez {osoba}"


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


def uzupelnij_odleglosci(s: Session, d: Delegacja, prosta_km: float | None, wszystkie: bool = False) -> int:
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
        elif prosta_km is not None and (r.odleglosc_km is None or wszystkie):
            r.odleglosc_km = km_trasy(prosta_km, r.srodek_transportu)
            r.zrodlo_odleglosci = opis_szacunku(r.srodek_transportu)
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
