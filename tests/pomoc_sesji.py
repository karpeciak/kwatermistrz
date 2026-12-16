"""Logowanie klienta testowego hasłem, z tokenem do poprawnych żądań formularzy."""

from functools import lru_cache

from kwatermistrz.config import settings
from kwatermistrz.db import sesja
from kwatermistrz.konta import haszuj_haslo
from kwatermistrz.models import Konto
from kwatermistrz.sesje import CIASTECZKO, token_csrf

HASLO_TESTOWE = "haslo-tylko-do-testow"


@lru_cache(maxsize=1)
def _skrot() -> str:
    return haszuj_haslo(HASLO_TESTOWE)  # jeden skrót na cały przebieg – argon2 jest celowo wolny


def zaloz_konto(id_zolnierza: str, **pola) -> None:
    """Konto z hasłem testowym, już po zmianie hasła startowego. Istniejącego konta nie zmienia."""
    with sesja() as s:
        if s.get(Konto, id_zolnierza) is None:
            dane = {"login": id_zolnierza, "skrot_hasla": _skrot(), "wymaga_zmiany_hasla": False} | pola
            s.add(Konto(id_zolnierza=id_zolnierza, **dane))


def zaloguj(klient, id_zolnierza="ZOL-003"):
    zaloz_konto(id_zolnierza)
    odpowiedz = klient.post("/app/logowanie", data={"login": id_zolnierza, "haslo": HASLO_TESTOWE})
    assert odpowiedz.status_code == 303
    return odpowiedz


def zaloguj_z_csrf(klient, id_zolnierza="ZOL-003"):
    odpowiedz = zaloguj(klient, id_zolnierza)
    klient.headers["X-CSRF-Token"] = token_csrf(klient.cookies[CIASTECZKO], settings.session_secret.get_secret_value())
    return odpowiedz
