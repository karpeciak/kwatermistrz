"""Dziennik zdarzeń bezpieczeństwa (S22IT1S0P2-181 i -194): zapis i wyszukiwanie. Ekran: `web/dziennik.py`.

- `id_uzytkownika` to osoba, która wykonała operację. Gdy dotyczy ona kogoś innego (zmiana roli, reset hasła),
  `szczegoly` zaczynają się od „IDENTYFIKATOR: ” tej osoby – patrz `dotyczy`.
- W `szczegoly` nie zapisujemy haseł, tokenów ani parametrów adresu. Nieznanego loginu też nie: ktoś mógł przez
  pomyłkę wpisać w to pole hasło.
"""

from datetime import UTC, date, datetime, time, timedelta

from fastapi import Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .db import STREFA
from .models import ZdarzenieBezpieczenstwa

LOGOWANIE = "logowanie"
NIEUDANE_LOGOWANIE = "nieudane logowanie"
BLOKADA_KONTA = "blokada konta"
ZMIANA_HASLA = "zmiana hasła"
ODMOWA_DOSTEPU = "odmowa dostępu"
ZMIANA_ROLI = "zmiana roli"


def adres_ip(request: Request) -> str | None:
    """Adres klienta. W Azure dopisuje go ingress – na końcu nagłówka, wcześniejsze wpisy może podać sam klient."""
    przekazane = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return (przekazane or (request.client.host if request.client else ""))[:45] or None


def zapisz_zdarzenie(
    s: Session, rodzaj: str, *, id_uzytkownika: str | None, szczegoly: str, ip: str | None = None
) -> ZdarzenieBezpieczenstwa:
    zdarzenie = ZdarzenieBezpieczenstwa(rodzaj=rodzaj, id_uzytkownika=id_uzytkownika, szczegoly=szczegoly, adres_ip=ip)
    s.add(zdarzenie)
    s.flush()
    return zdarzenie


def dotyczy(id_zolnierza: str, opis: str) -> str:
    """Szczegóły operacji wykonanej na innej osobie – po tym początku znajdzie je filtr użytkownika."""
    return f"{id_zolnierza}: {opis}"


def poczatek_dnia(dzien: date) -> datetime:
    """Północ czasu polskiego jako znacznik czasu z bazy (UTC bez strefy)."""
    return datetime.combine(dzien, time.min, STREFA).astimezone(UTC).replace(tzinfo=None)


def znajdz_zdarzenia(
    s: Session,
    *,
    id_uzytkownika: str | None = None,
    od: date | None = None,
    do: date | None = None,
    limit: int,
    pomin: int = 0,
) -> list[ZdarzenieBezpieczenstwa]:
    """Zdarzenia od najnowszych. Dni `od` i `do` wchodzą w zakres i liczą się według czasu polskiego."""
    z = ZdarzenieBezpieczenstwa
    zapytanie = select(z).order_by(z.znacznik_czasu.desc(), z.id_zdarzenia.desc())
    if id_uzytkownika:
        poczatek = dotyczy(id_uzytkownika, "")
        zapytanie = zapytanie.where(
            or_(z.id_uzytkownika == id_uzytkownika, z.szczegoly.startswith(poczatek, autoescape=True))
        )
    if od:
        zapytanie = zapytanie.where(z.znacznik_czasu >= poczatek_dnia(od))
    if do:
        zapytanie = zapytanie.where(z.znacznik_czasu < poczatek_dnia(do + timedelta(days=1)))
    return list(s.scalars(zapytanie.limit(limit).offset(pomin)))
