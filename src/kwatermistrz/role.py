"""Nadawanie i odbieranie ról (S22IT1S0P2-181): ekran administratora i polecenie `kwatermistrz-konta rola`."""

from sqlalchemy.orm import Session

from .models import Zolnierz
from .uprawnienia import NAZWY_ROL, Rola
from .zdarzenia import ZMIANA_ROLI, dotyczy, zapisz_zdarzenie


class BladRoli(ValueError):
    """Zmiana roli odrzucona – komunikat można pokazać użytkownikowi."""


def nazwa_roli(rola: str | None) -> str:
    return NAZWY_ROL.get(rola, rola) if rola else "brak"


def zmien_role(s: Session, z: Zolnierz, rola: str | None, *, id_operatora: str | None, ip: str | None = None) -> bool:
    """Zapisuje rolę i zdarzenie. Działa od następnego żądania tej osoby. `False` = rola się nie zmieniła."""
    nowa = rola or None
    if nowa is not None and nowa not in set(Rola):
        raise BladRoli("Wybierz rolę z listy.")
    if z.id_zolnierza == id_operatora:
        # Dzięki temu administrator nie odbierze sobie dostępu, a w systemie zawsze zostaje choć jeden
        raise BladRoli("Nie możesz zmienić własnej roli. Poproś innego administratora.")
    if z.rola == nowa:
        return False
    poprzednia, z.rola = z.rola, nowa
    zapisz_zdarzenie(
        s,
        ZMIANA_ROLI,
        id_uzytkownika=id_operatora,
        szczegoly=dotyczy(z.id_zolnierza, f"{nazwa_roli(poprzednia)} → {nazwa_roli(nowa)}"),
        ip=ip,
    )
    return True
