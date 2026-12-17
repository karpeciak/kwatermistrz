"""Konta logowania – S22IT1S0P2-176 (SEC-1).

- Login to identyfikator żołnierza (`ZOL-001`, `DEMO-KWATERMISTRZ`…): unikalny i bez danych osobowych.
- Hasło zapisujemy wyłącznie jako skrót argon2id (sól i parametry są w skrócie). Jawne hasło istnieje tylko
  w pamięci polecenia i jest pokazywane jeden raz w terminalu administratora – nie trafia do logów, Jiry ani repo.
- Hasło startowe wymaga zmiany przy pierwszym logowaniu (`wymaga_zmiany_hasla`).

Polecenie administracyjne (lokalnie albo w kontenerze `kw-api` przez `az containerapp exec`):

    kwatermistrz-konta startowe        # konta dla żołnierzy, którzy ich nie mają
    kwatermistrz-konta reset ZOL-003   # nowe hasło startowe dla wskazanych kont
    kwatermistrz-konta rola ZOL-001 administrator   # pierwszy administrator (S22IT1S0P2-181); `brak` odbiera rolę
"""

import argparse
import secrets
import sys
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import teraz
from .models import Konto, Zolnierz
from .role import nazwa_roli, zmien_role
from .uprawnienia import Rola
from .zdarzenia import ZMIANA_HASLA, dotyczy, zapisz_zdarzenie

DLUGOSC_HASLA_STARTOWEGO = 16
MIN_DLUGOSC_HASLA = 12
# Bez znaków łatwych do pomylenia przy przepisywaniu (0/O, 1/l/I)
_ZNAKI = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#%*+-?"
_hasher = PasswordHasher()  # argon2id z parametrami domyślnymi biblioteki (RFC 9106, profil niskopamięciowy)


@dataclass(frozen=True)
class HasloStartowe:
    login: str
    stopien_nazwisko: str
    rola: str
    haslo: str

    def __repr__(self) -> str:  # hasło nie może trafić do logów przez repr
        return f"HasloStartowe(login={self.login!r}, rola={self.rola!r}, haslo='***')"


def generuj_haslo(dlugosc: int = DLUGOSC_HASLA_STARTOWEGO) -> str:
    """Losowe hasło z małą i wielką literą, cyfrą i znakiem specjalnym."""
    while True:
        haslo = "".join(secrets.choice(_ZNAKI) for _ in range(dlugosc))
        if (
            any(z.islower() for z in haslo)
            and any(z.isupper() for z in haslo)
            and any(z.isdigit() for z in haslo)
            and any(not z.isalnum() for z in haslo)
        ):
            return haslo


def haszuj_haslo(haslo: str) -> str:
    if len(haslo) < MIN_DLUGOSC_HASLA:
        raise ValueError(f"Hasło musi mieć co najmniej {MIN_DLUGOSC_HASLA} znaków")
    return _hasher.hash(haslo)


def sprawdz_haslo(skrot: str, haslo: str) -> bool:
    try:
        return _hasher.verify(skrot, haslo)
    except (VerificationError, InvalidHashError):
        return False


def wymaga_przehaszowania(skrot: str) -> bool:
    """Po zmianie parametrów argon2 skrót przelicza się przy najbliższym udanym logowaniu."""
    return _hasher.check_needs_rehash(skrot)


def opis_roli(s: Session, z: Zolnierz) -> str:
    """Rola do testów logowania: rola systemowa albo funkcja wynikająca ze struktury podległości."""
    role = [z.rola] if z.rola else []
    if s.scalar(select(Zolnierz.id_zolnierza).where(Zolnierz.id_przelozonego == z.id_zolnierza).limit(1)):
        role.append("przełożony")
    if s.scalar(select(Zolnierz.id_zolnierza).where(Zolnierz.id_zastepcy == z.id_zolnierza).limit(1)):
        role.append("zastępca przełożonego")
    return ", ".join(role) or "wnioskodawca"


def _nadaj(s: Session, z: Zolnierz, konto: Konto | None, id_tworzacego: str | None) -> HasloStartowe:
    haslo = generuj_haslo()
    opis = "nowe hasło startowe"
    if konto is None:
        opis = "konto założone, hasło startowe"
        konto = Konto(id_zolnierza=z.id_zolnierza, login=z.id_zolnierza, id_tworzacego=id_tworzacego)
        s.add(konto)
    konto.skrot_hasla = haszuj_haslo(haslo)
    konto.wymaga_zmiany_hasla = True
    konto.nieudane_proby = 0
    konto.zablokowane_do = None
    konto.data_zmiany_hasla = teraz()
    konto.wersja_sesji = (konto.wersja_sesji or 0) + 1  # stare sesje przestają działać
    zapisz_zdarzenie(s, ZMIANA_HASLA, id_uzytkownika=id_tworzacego, szczegoly=dotyczy(z.id_zolnierza, opis))
    return HasloStartowe(konto.login, f"{z.stopien} {z.imie_nazwisko}", opis_roli(s, z), haslo)


def zaloz_konta_startowe(s: Session, id_tworzacego: str | None = None) -> list[HasloStartowe]:
    """Zakłada konto każdemu żołnierzowi bez konta. Istniejących kont nie zmienia."""
    maja_konto = set(s.scalars(select(Konto.id_zolnierza)))
    zolnierze = s.scalars(select(Zolnierz).order_by(Zolnierz.id_zolnierza))
    wynik = [_nadaj(s, z, None, id_tworzacego) for z in zolnierze if z.id_zolnierza not in maja_konto]
    s.flush()
    return wynik


def resetuj_hasla(s: Session, loginy: list[str], id_tworzacego: str | None = None) -> list[HasloStartowe]:
    """Nowe hasło startowe dla wskazanych kont (zakłada konto, jeśli żołnierz go nie ma)."""
    wynik = []
    for login in loginy:
        konto = s.scalar(select(Konto).where(Konto.login == login))
        z = s.get(Zolnierz, konto.id_zolnierza if konto else login)
        if z is None:
            raise ValueError(f"Nie ma żołnierza ani konta {login}")
        wynik.append(_nadaj(s, z, konto, id_tworzacego))
    s.flush()
    return wynik


def ustaw_role(s: Session, login: str, rola: str, id_operatora: str | None = None) -> str:
    konto = s.scalar(select(Konto).where(Konto.login == login))
    z = s.get(Zolnierz, konto.id_zolnierza if konto else login)
    if z is None:
        raise ValueError(f"Nie ma żołnierza ani konta {login}")
    zmien_role(s, z, None if rola == "brak" else rola, id_operatora=id_operatora)
    return f"{z.id_zolnierza} {z.stopien} {z.imie_nazwisko} – rola: {nazwa_roli(z.rola)}"


def _wypisz(hasla: list[HasloStartowe]) -> None:
    if not hasla:
        print("Brak nowych kont – wszyscy żołnierze mają już konto. Użyj `reset LOGIN`, aby nadać nowe hasło.")
        return
    szer = max(len(h.login) for h in hasla)
    print("\nHasła startowe – pokazywane JEDEN raz. Przekaż je prywatnie, nie zapisuj w Jirze ani w repo.")
    print("Przy pierwszym logowaniu system wymusi zmianę hasła.\n")
    for h in hasla:
        print(f"  {h.login:<{szer}}  {h.haslo}  {h.stopien_nazwisko} ({h.rola})")
    print()


def main(argv: list[str] | None = None) -> int:
    from .db import migruj, sesja

    parser = argparse.ArgumentParser(prog="kwatermistrz-konta", description="Konta logowania (S22IT1S0P2-176)")
    pod = parser.add_subparsers(dest="polecenie", required=True)
    pod.add_parser("startowe", help="załóż konta żołnierzom, którzy ich nie mają")
    reset = pod.add_parser("reset", help="nadaj nowe hasło startowe wskazanym kontom")
    reset.add_argument("loginy", nargs="+")
    nadanie = pod.add_parser("rola", help="nadaj rolę, np. pierwszemu administratorowi (S22IT1S0P2-181)")
    nadanie.add_argument("login")
    nadanie.add_argument("rola", choices=[*Rola, "brak"])
    parser.add_argument("--operator", help="identyfikator osoby zakładającej konta (do audytu)")
    arg = parser.parse_args(argv)

    migruj()  # tabela kont istnieje także wtedy, gdy API jeszcze nie wystartowało po wdrożeniu
    try:
        with sesja() as s:
            if arg.polecenie == "rola":
                print(ustaw_role(s, arg.login, arg.rola, arg.operator))
                return 0
            if arg.polecenie == "startowe":
                hasla = zaloz_konta_startowe(s, arg.operator)
            else:
                hasla = resetuj_hasla(s, arg.loginy, arg.operator)
    except ValueError as e:
        print(f"Błąd: {e}", file=sys.stderr)
        return 1
    _wypisz(hasla)  # dopiero po zapisie w bazie – hasło pokazane, a niezapisane byłoby bezużyteczne
    return 0


if __name__ == "__main__":
    sys.exit(main())
