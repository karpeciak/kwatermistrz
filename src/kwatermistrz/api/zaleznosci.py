"""Wspólne zależności endpointów: sesja bazy, broker, pobieranie delegacji."""

from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..config import settings
from ..db import sesja
from ..messaging import Broker
from ..models import Delegacja, Konto, Zolnierz
from ..sesje import CIASTECZKO, odczytaj_sesje, poprawny_csrf
from ..uprawnienia import OdmowaDostepu, jest_delegowanym, jest_zatwierdzajacym


def get_sesja() -> Iterator[Session]:
    with sesja() as s:
        yield s


def get_broker(request: Request) -> Broker:
    return request.app.state.broker


def pobierz_delegacje(s: Session, id_delegacji: str) -> Delegacja:
    d = s.get(Delegacja, id_delegacji)
    if d is None:
        raise HTTPException(404, f"Nie znaleziono delegacji {id_delegacji}")
    return d


def konto_sesji(request: Request, s: Session) -> Konto | None:
    """Konto z ważnej sesji. Nieaktywne konto albo starsza wersja sesji = brak dostępu (S22IT1S0P2-176)."""
    dane = odczytaj_sesje(request.cookies.get(CIASTECZKO), settings.session_secret.get_secret_value())
    konto = s.get(Konto, dane.id_zolnierza) if dane else None
    if konto is None or not konto.aktywne or konto.wersja_sesji != dane.wersja:
        return None
    return konto


def uzytkownik_sesji(request: Request, s: Session = Depends(get_sesja)) -> Zolnierz:
    konto = konto_sesji(request, s)
    if konto is None:
        raise HTTPException(401, "Zaloguj się w /app/logowanie")
    if konto.wymaga_zmiany_hasla:
        raise HTTPException(403, "Zmień hasło startowe w /app/haslo")
    return s.get_one(Zolnierz, konto.id_zolnierza)


def sprawdz_csrf(request: Request, token: str | None) -> None:
    if not isinstance(token, str):
        token = None
    if not poprawny_csrf(request.cookies.get(CIASTECZKO), token, settings.session_secret.get_secret_value()):
        raise HTTPException(403, "Nieprawidłowy token formularza; odśwież stronę")


async def chron_formularze(request: Request) -> None:
    """Wspólna ochrona zapisów przez zalogowane formularze /app, także HTMX.

    Brak sesji obsługuje zależność uwierzytelnienia konkretnego endpointu.
    Logowanie nie wymaga wcześniejszej sesji.
    """
    if request.method in {"GET", "HEAD", "OPTIONS"} or request.url.path == "/app/logowanie":
        return
    if odczytaj_sesje(request.cookies.get(CIASTECZKO), settings.session_secret.get_secret_value()) is None:
        return
    token = request.headers.get("X-CSRF-Token")
    rodzaj = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if not token and rodzaj in {"application/x-www-form-urlencoded", "multipart/form-data"}:
        token = (await request.form()).get("csrf")
    sprawdz_csrf(request, token)


def dostep_do_podrozy(s: Session, id_delegacji: str, u: Zolnierz, zapis: bool = False) -> Delegacja:
    d = pobierz_delegacje(s, id_delegacji)
    if not (jest_delegowanym(u, d) or jest_zatwierdzajacym(u, d)):
        raise OdmowaDostepu(404, f"Nie znaleziono delegacji {id_delegacji}")
    if zapis and not jest_zatwierdzajacym(u, d):
        raise OdmowaDostepu(403, "Wariant podróży wybiera osoba akceptująca podróż")
    return d


def dostep_delegowanego(
    s: Session, id_delegacji: str, u: Zolnierz, komunikat: str = "Tę operację wykonuje delegowany"
) -> Delegacja:
    """Operacja zastrzeżona dla delegowanego: osoba zatwierdzająca dostaje 403, pozostali 404 (S22IT1S0P2-182)."""
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, komunikat)
    return d
