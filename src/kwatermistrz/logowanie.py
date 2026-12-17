"""Logowanie hasłem, blokada konta i zmiana hasła – S22IT1S0P2-176 (podzadanie 178).

- Błędny login, błędne hasło i konto nieaktywne dają ten sam wynik i zajmują tyle samo czasu.
- Po `MAX_PROB` nieudanych próbach z rzędu konto jest zablokowane na `CZAS_BLOKADY`. Trwające sesje działają dalej,
  żeby obca osoba nie mogła wylogować użytkownika błędnymi próbami.
- Zmiana hasła podbija `wersja_sesji`, więc wcześniej wydane sesje przestają działać.

- Każda próba, blokada i zmiana hasła trafia do dziennika zdarzeń bezpieczeństwa (S22IT1S0P2-194).

Funkcje tylko zmieniają obiekty w sesji bazy. Zatwierdza wywołujący, także po nieudanej próbie (licznik, dziennik).
"""

from datetime import datetime, timedelta
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import godzina_lokalna, teraz
from .konta import MIN_DLUGOSC_HASLA, generuj_haslo, haszuj_haslo, sprawdz_haslo, wymaga_przehaszowania
from .models import Konto, Zolnierz
from .zdarzenia import BLOKADA_KONTA, LOGOWANIE, NIEUDANE_LOGOWANIE, ZMIANA_HASLA, zapisz_zdarzenie

MAX_PROB = 5
CZAS_BLOKADY = timedelta(minutes=15)
MAX_DLUGOSC_HASLA = 128
KOMUNIKAT_BLEDNE_DANE = "Nieprawidłowy identyfikator lub hasło."


class BladLogowania(Exception):
    """Nieudane logowanie – treść jest komunikatem dla użytkownika."""


class KontoZablokowane(BladLogowania):
    def __init__(self, do: datetime) -> None:
        super().__init__(f"Konto jest zablokowane po {MAX_PROB} nieudanych próbach. Spróbuj po {godzina_lokalna(do)}.")


class BladZmianyHasla(Exception):
    """Nowe hasło nie spełnia wymagań – treść jest komunikatem dla użytkownika."""


@lru_cache(maxsize=1)
def _skrot_zastepczy() -> str:
    return haszuj_haslo(generuj_haslo())


def _znajdz_konto(s: Session, login: str) -> Konto | None:
    """Konto z blokadą wiersza – równoległe próby nie mogą ominąć licznika."""
    login = login.strip()
    if not login or len(login) > 50 or not login.isprintable():
        return None
    return s.scalar(
        select(Konto).where(Konto.login == login).with_for_update().execution_options(populate_existing=True)
    )


def _znany_identyfikator(s: Session, login: str) -> str | None:
    """Login do dziennika tylko wtedy, gdy to identyfikator żołnierza – w innym mogło się znaleźć hasło."""
    login = login.strip()
    if not login or len(login) > 50 or not login.isprintable():
        return None
    return s.scalar(select(Zolnierz.id_zolnierza).where(Zolnierz.id_zolnierza == login))


def _sprawdz_probe(s: Session, konto: Konto, haslo: str, ip: str | None, bledne: str) -> None:
    """Sprawdza hasło, prowadzi licznik nieudanych prób i zapisuje je w dzienniku z opisem `bledne`."""

    def zapisz(rodzaj: str, szczegoly: str) -> None:
        zapisz_zdarzenie(s, rodzaj, id_uzytkownika=konto.id_zolnierza, szczegoly=szczegoly, ip=ip)

    if konto.zablokowane_do is not None:
        if konto.zablokowane_do > teraz():
            zapisz(NIEUDANE_LOGOWANIE, "próba na zablokowanym koncie")
            raise KontoZablokowane(konto.zablokowane_do)
        konto.zablokowane_do, konto.nieudane_proby = None, 0
    if len(haslo) <= MAX_DLUGOSC_HASLA and sprawdz_haslo(konto.skrot_hasla, haslo):
        konto.nieudane_proby = 0
        return
    konto.nieudane_proby += 1
    zapisz(NIEUDANE_LOGOWANIE, f"{bledne}, próba {konto.nieudane_proby} z {MAX_PROB}")
    if konto.nieudane_proby >= MAX_PROB:
        konto.zablokowane_do = teraz() + CZAS_BLOKADY
        zapisz(BLOKADA_KONTA, f"do {godzina_lokalna(konto.zablokowane_do)} po {MAX_PROB} nieudanych próbach")
        raise KontoZablokowane(konto.zablokowane_do)
    raise BladLogowania(KOMUNIKAT_BLEDNE_DANE)


def zaloguj_haslem(s: Session, login: str, haslo: str, ip: str | None = None) -> Konto:
    konto = _znajdz_konto(s, login)
    if konto is None or not konto.aktywne:
        sprawdz_haslo(_skrot_zastepczy(), haslo[:MAX_DLUGOSC_HASLA])  # czas odpowiedzi nie zdradza, czy konto istnieje
        znany = _znany_identyfikator(s, login)
        powod = "konto nieaktywne" if konto else "brak konta" if znany else "nieznany identyfikator"
        zapisz_zdarzenie(s, NIEUDANE_LOGOWANIE, id_uzytkownika=znany, szczegoly=powod, ip=ip)
        raise BladLogowania(KOMUNIKAT_BLEDNE_DANE)
    _sprawdz_probe(s, konto, haslo, ip, "błędne hasło")
    if wymaga_przehaszowania(konto.skrot_hasla):
        konto.skrot_hasla = haszuj_haslo(haslo)
    konto.ostatnie_logowanie = teraz()
    opis = "hasłem startowym" if konto.wymaga_zmiany_hasla else "hasłem"
    zapisz_zdarzenie(s, LOGOWANIE, id_uzytkownika=konto.id_zolnierza, szczegoly=opis, ip=ip)
    return konto


def zmien_haslo(s: Session, login: str, obecne: str, nowe: str, powtorzone: str, ip: str | None = None) -> Konto:
    """Zapisuje nowe hasło. Błędne obecne hasło liczy się do blokady tak samo jak przy logowaniu."""
    konto = _znajdz_konto(s, login)
    if konto is None:
        raise BladLogowania(KOMUNIKAT_BLEDNE_DANE)
    if len(nowe) < MIN_DLUGOSC_HASLA:
        raise BladZmianyHasla(f"Nowe hasło musi mieć co najmniej {MIN_DLUGOSC_HASLA} znaków.")
    if len(nowe) > MAX_DLUGOSC_HASLA:
        raise BladZmianyHasla(f"Nowe hasło może mieć najwyżej {MAX_DLUGOSC_HASLA} znaków.")
    if nowe != powtorzone:
        raise BladZmianyHasla("Powtórzone hasło różni się od nowego.")
    try:
        _sprawdz_probe(s, konto, obecne, ip, "błędne hasło w formularzu zmiany hasła")
    except KontoZablokowane:
        raise
    except BladLogowania:
        raise BladLogowania("Dotychczasowe hasło jest nieprawidłowe.") from None
    if nowe == obecne:
        raise BladZmianyHasla("Nowe hasło musi być inne niż dotychczasowe.")
    konto.skrot_hasla = haszuj_haslo(nowe)
    konto.wymaga_zmiany_hasla = False
    konto.data_zmiany_hasla = teraz()
    konto.wersja_sesji += 1
    zapisz_zdarzenie(s, ZMIANA_HASLA, id_uzytkownika=konto.id_zolnierza, szczegoly="własne hasło", ip=ip)
    return konto
