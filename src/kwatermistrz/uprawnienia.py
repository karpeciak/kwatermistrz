"""Uprawnienia użytkowników – jedyne miejsce z regułami dostępu (S22IT1S0P2-181).

Uprawnienia mają dwa źródła:

1. **Rola z pola `Zolnierz.rola`** (najwyżej jedna) – macierz `UPRAWNIENIA` poniżej. Rolę nadaje administrator.
2. **Powiązanie z konkretną osobą lub delegacją** – delegowany ma dostęp do własnych delegacji, a przełożony do
   przypisanych mu do decyzji i do profili bezpośrednich podwładnych. Każdy zalogowany jest delegowanym.

Ekrany i API nie porównują ról ani identyfikatorów same: pytają `moze` (np. menu, przyciski), a przed wykonaniem
operacji wołają `wymagaj` albo jedną z funkcji `jest_…`. Opis dla użytkowników i PO: docs/uprawnienia.md.
"""

from enum import StrEnum

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import Delegacja, Zolnierz


class Rola(StrEnum):
    KWATERMISTRZ = "kwatermistrz"
    EWIDENCJA_OSOBOWA = "ewidencja_osobowa"
    KSIEGOWY = "ksiegowy"
    ADMINISTRATOR = "administrator"


NAZWY_ROL = {
    Rola.KWATERMISTRZ: "Kwatermistrz",
    Rola.EWIDENCJA_OSOBOWA: "Ewidencja osobowa",
    Rola.KSIEGOWY: "Księgowy",
    Rola.ADMINISTRATOR: "Administrator",
}


class Operacja(StrEnum):
    JEDNOSTKI_REJESTRACJA = "jednostki.rejestracja"
    PRZEDSIEWZIECIA_REJESTRACJA = "przedsiewziecia.rejestracja"
    LIMITY_PODGLAD = "limity.podglad"
    LIMITY_DODANIE = "limity.dodanie"
    ZOLNIERZE_REJESTRACJA = "zolnierze.rejestracja"
    ZOLNIERZE_WSZYSTKIE_JEDNOSTKI = "zolnierze.wszystkie_jednostki"
    PRZYNALEZNOSC_PODGLAD = "przynaleznosc.podglad"
    PRZYNALEZNOSC_ZMIANA = "przynaleznosc.zmiana"  # S22IT1S0P2-167: przeniesienie do innej jednostki
    ROZLICZENIA_PRZEKAZANE = "rozliczenia.przekazane"
    ROLE_NADAWANIE = "role.nadawanie"
    DOKUMENTACJA_API = "api.dokumentacja"
    DZIENNIK_PODGLAD = "dziennik.podglad"
    UZYCIE_AI_PODGLAD = "ai.uzycie.podglad"


class Zakres(StrEnum):
    WSZYSTKO = "wszystko"
    SWOJA_JEDNOSTKA = "swoja jednostka"


# Macierz ról (S22IT1S0P2-184), opis w docs/uprawnienia.md. Czego tu nie ma, tego rola nie daje.
UPRAWNIENIA: dict[str, dict[Operacja, Zakres]] = {
    Rola.KWATERMISTRZ: {
        Operacja.JEDNOSTKI_REJESTRACJA: Zakres.WSZYSTKO,
        Operacja.PRZEDSIEWZIECIA_REJESTRACJA: Zakres.WSZYSTKO,
        Operacja.LIMITY_PODGLAD: Zakres.SWOJA_JEDNOSTKA,
        Operacja.LIMITY_DODANIE: Zakres.SWOJA_JEDNOSTKA,
    },
    Rola.EWIDENCJA_OSOBOWA: {
        Operacja.ZOLNIERZE_REJESTRACJA: Zakres.SWOJA_JEDNOSTKA,
        Operacja.PRZYNALEZNOSC_PODGLAD: Zakres.SWOJA_JEDNOSTKA,
        # S22IT1S0P2-167 (decyzja PO): przeniesienie to czynność kadrowa – ewidencja jednostki, z której żołnierz
        # odchodzi. Bezpośredni przełożony nie zmienia już jednostki (rozwiązanie tymczasowe z S22IT1S0P2-9).
        Operacja.PRZYNALEZNOSC_ZMIANA: Zakres.SWOJA_JEDNOSTKA,
    },
    Rola.KSIEGOWY: {
        Operacja.LIMITY_PODGLAD: Zakres.SWOJA_JEDNOSTKA,
        Operacja.ROZLICZENIA_PRZEKAZANE: Zakres.SWOJA_JEDNOSTKA,
    },
    Rola.ADMINISTRATOR: {
        Operacja.ZOLNIERZE_WSZYSTKIE_JEDNOSTKI: Zakres.WSZYSTKO,
        Operacja.ROLE_NADAWANIE: Zakres.WSZYSTKO,
        Operacja.DOKUMENTACJA_API: Zakres.WSZYSTKO,
        Operacja.DZIENNIK_PODGLAD: Zakres.WSZYSTKO,
        Operacja.UZYCIE_AI_PODGLAD: Zakres.WSZYSTKO,
    },
}


class OdmowaDostepu(HTTPException):
    """Odmowa z braku uprawnień – `api/main.py` zapisuje ją jako zdarzenie bezpieczeństwa.

    Cudza delegacja daje 404 z tym samym komunikatem co nieistniejąca, żeby nie zdradzać, że istnieje.
    """


BRAK_REJESTRACJI = "Brak uprawnień do tej rejestracji."


# ---------------------------------------------------------------- uprawnienia z roli


def moze(u: Zolnierz, operacja: str) -> bool:
    """Czy rola w ogóle daje tę operację – do menu i przycisków. Zakres jednostki sprawdza `wymagaj`."""
    return Operacja(operacja) in UPRAWNIENIA.get(u.rola, {})


def moze_w_jednostce(u: Zolnierz, operacja: Operacja, id_jednostki: str | None) -> bool:
    zakres = UPRAWNIENIA.get(u.rola, {}).get(operacja)
    if zakres == Zakres.SWOJA_JEDNOSTKA:
        return id_jednostki is not None and id_jednostki == u.id_jednostki
    return zakres == Zakres.WSZYSTKO


def wymagaj(
    u: Zolnierz,
    operacja: Operacja,
    id_jednostki: str | None = None,
    komunikat: str = "Brak uprawnień do tej operacji",
) -> None:
    if not moze_w_jednostce(u, operacja, id_jednostki):
        raise OdmowaDostepu(403, komunikat)


# ---------------------------------------------------------------- uprawnienia z powiązania


def jest_delegowanym(u: Zolnierz, d: Delegacja) -> bool:
    return d.id_zolnierza == u.id_zolnierza


def jest_zatwierdzajacym(u: Zolnierz, d: Delegacja) -> bool:
    """Osoba, do której trafił wniosek: przełożony albo zastępca po przekazaniu."""
    return d.id_zatwierdzajacego == u.id_zolnierza


def wymagaj_siebie(u: Zolnierz, id_zolnierza: str, komunikat: str = "Możesz działać tylko we własnym imieniu") -> None:
    """Identyfikator osoby podany w żądaniu API musi należeć do zalogowanego (S22IT1S0P2-182)."""
    if u.id_zolnierza != id_zolnierza:
        raise OdmowaDostepu(403, komunikat)


def jest_przelozonym(u: Zolnierz, z: Zolnierz) -> bool:
    return z.id_przelozonego == u.id_zolnierza


def zatwierdza_wnioski(s: Session, u: Zolnierz) -> bool:
    """Czy osoba jest czyimś przełożonym lub zastępcą albo ma przypisany wniosek – dostęp do „Do zatwierdzenia”."""
    w_strukturze = select(Zolnierz.id_zolnierza).where(
        or_(Zolnierz.id_przelozonego == u.id_zolnierza, Zolnierz.id_zastepcy == u.id_zolnierza)
    )
    przypisane = select(Delegacja.id_delegacji).where(Delegacja.id_zatwierdzajacego == u.id_zolnierza)
    return s.scalar(w_strukturze.limit(1)) is not None or s.scalar(przypisane.limit(1)) is not None


def wymagaj_zatwierdzania(s: Session, u: Zolnierz) -> None:
    if not zatwierdza_wnioski(s, u):
        raise OdmowaDostepu(403, "Wnioski zatwierdza przełożony")
