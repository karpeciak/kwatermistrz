"""Zwrot za przejazd pojazdem prywatnym – S22IT1S0P2-241.

- Jedna stawka 1,15 zł/km (`stawki.STAWKA_ZA_KM["samochód prywatny"]`), bez podziału na pojemność silnika
  i bez danych pojazdu (numer rejestracyjny, pojemność) we wniosku.
- Zwrot = przejechane km tam i z powrotem × stawka; doliczany do zwrotu przejazdu w rozliczeniu.
- Podpowiedź km: odległość trasy z wariantów (S22IT1S0P2-239) – wybrany przejazd pojazdem prywatnym (oba kierunki)
  albo odległość drogowa trasy × 2. Bez wariantów z odległością (np. trasa spoza ewidencji połączeń) – odległość
  miasto jednostki → miejsce delegacji z usługi mapowej, jak w 239 (linia prosta × 1,3) × 2.
  Delegowany podaje km sam tylko wtedy, gdy usługa mapowa jest niedostępna albo nie zna miejscowości,
  albo gdy przejechał inną liczbę km (scenariusz 2a).
"""

from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Delegacja, Przejazd, StatusRezerwacji
from .odleglosci import OdlegloscNiedostepna, wyznacz_odleglosc
from .przynaleznosc import jednostka_delegacji
from .stawki import STAWKA_ZA_KM

POJAZD_PRYWATNY = "samochód prywatny"
STAWKA_POJAZDU_PRYWATNEGO = STAWKA_ZA_KM[POJAZD_PRYWATNY]
ZRODLO_TRASA = "z odległości trasy (szacunek)"
ZRODLO_DELEGOWANY = "podał delegowany"


def przejazdy(s: Session, d: Delegacja) -> list[Przejazd]:
    return list(s.scalars(select(Przejazd).where(Przejazd.id_delegacji == d.id_delegacji)))


def podroz_pojazdem_prywatnym(s: Session, d: Delegacja) -> bool:
    """Wybrany przejazd pojazdem prywatnym, a bez wybranych przejazdów – preferencja z wniosku."""
    wybrane = [r for r in przejazdy(s, d) if r.status == StatusRezerwacji.WYBRANA]
    if wybrane:
        return any(r.srodek_transportu == POJAZD_PRYWATNY for r in wybrane)
    return d.srodek_transportu == POJAZD_PRYWATNY


def propozycja_km(s: Session, d: Delegacja) -> int | None:
    """Km tam i z powrotem z odległości wariantów; None – brak odległości (delegowany podaje km)."""
    wszystkie = przejazdy(s, d)
    prywatne = [
        r
        for r in wszystkie
        if r.status == StatusRezerwacji.WYBRANA and r.srodek_transportu == POJAZD_PRYWATNY and r.odleglosc_km
    ]
    if prywatne:
        kierunki = {r.kierunek for r in prywatne}
        km = sum(r.odleglosc_km for r in prywatne)
        return km if kierunki == {"Tam", "Powrót"} else km * 2
    drogowe = [r.odleglosc_km for r in wszystkie if r.odleglosc_km and r.srodek_transportu != "kolej"]
    if drogowe:
        return max(drogowe) * 2
    return km_trasy_z_mapy(s, d)


def km_trasy_z_mapy(s: Session, d: Delegacja) -> int | None:
    """Km tam i z powrotem: miasto jednostki → miejsce delegacji, × 2.

    Z tabeli odległości miast, a bez pary w tabeli – z usługi mapowej (S22IT1S0P2-239).
    """
    jednostka = jednostka_delegacji(s, d)
    if jednostka is None or not d.miejsce_docelowe:
        return None
    try:
        odleglosc = wyznacz_odleglosc(s, jednostka.miejscowosc, d.miejsce_docelowe)
    except OdlegloscNiedostepna:
        return None
    return odleglosc.km(POJAZD_PRYWATNY) * 2


def zwrot_kilometrowki(km: int | None) -> Decimal:
    if not km:
        return Decimal("0.00")
    return (Decimal(km) * STAWKA_POJAZDU_PRYWATNEGO).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def opis_kilometrowki(km: int, zrodlo: str | None) -> str:
    stawka = f"{STAWKA_POJAZDU_PRYWATNEGO:.2f}".replace(".", ",")
    kwota = f"{zwrot_kilometrowki(km):.2f}".replace(".", ",")
    return f"pojazd prywatny {km} km × {stawka} zł/km = {kwota} zł ({zrodlo or ZRODLO_DELEGOWANY})"
