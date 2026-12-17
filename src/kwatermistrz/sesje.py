"""Podpisane sesje zalogowanych użytkowników (S22IT1S0P2-176).

Ciasteczko zawiera wersję sesji z konta. Podbicie wersji w bazie unieważnia wszystkie wydane wcześniej sesje.
"""

import hashlib
import hmac
import secrets
import time
from typing import NamedTuple

CIASTECZKO = "kwatermistrz_uzytkownik"
CZAS_SESJI = 8 * 60 * 60


class DaneSesji(NamedTuple):
    id_zolnierza: str
    wersja: int


def podpis(tresc: str, klucz: str) -> str:
    return hmac.new(klucz.encode(), tresc.encode(), hashlib.sha256).hexdigest()


def utworz_sesje(id_zolnierza: str, wersja: int, klucz: str) -> str:
    tresc = f"{id_zolnierza}.{wersja}.{int(time.time())}.{secrets.token_hex(16)}"
    return f"{tresc}.{podpis(tresc, klucz)}"


def odczytaj_sesje(token: str | None, klucz: str) -> DaneSesji | None:
    if not token or len(token) > 256:
        return None
    try:
        osoba, wersja, wydano, nonce, sygnatura = token.split(".")
        dane = DaneSesji(osoba, int(wersja))
        wiek = time.time() - int(wydano)
    except (ValueError, TypeError):
        return None
    tresc = f"{osoba}.{wersja}.{wydano}.{nonce}"
    if not osoba or not nonce or not 0 <= wiek < CZAS_SESJI:
        return None
    if not sygnatura.isascii() or not hmac.compare_digest(sygnatura, podpis(tresc, klucz)):
        return None
    return dane


def token_csrf(sesja: str, klucz: str) -> str:
    return podpis(f"csrf:{sesja}", klucz)


def poprawny_csrf(sesja: str | None, token: str | None, klucz: str) -> bool:
    return bool(sesja and token and token.isascii() and hmac.compare_digest(token, token_csrf(sesja, klucz)))
