"""API Kwatermistrza – aplikacja FastAPI składana z modułów według obszarów procesu.

| Moduł            | Historyjki sprintu 1      |
|------------------|---------------------------|
| wnioski.py       | S22IT1S0P2-33, -37, -32   |
| zatwierdzenia.py | S22IT1S0P2-14, -35        |
| organizacja.py   | S22IT1S0P2-38, -27, -39   |
| rozliczenia.py   | S22IT1S0P2-36, -20, -43   |
"""

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__
from ..ai import stan_warstwy
from ..config import settings
from ..db import migruj, sesja
from ..messaging import Broker
from ..models import Zolnierz
from ..seed import zaladuj_dane_poczatkowe
from ..uprawnienia import OdmowaDostepu, Operacja, wymagaj
from ..web import dziennik as web_dziennik
from ..web import jednostki as web_jednostki
from ..web import limity as web_limity
from ..web import przedsiewziecia as web_przedsiewziecia
from ..web import role as web_role
from ..web import rozliczenia as web_rozliczenia
from ..web import strony, wyjazd
from ..zdarzenia import ODMOWA_DOSTEPU, adres_ip, zapisz_zdarzenie
from . import (
    jednostki,
    limity,
    organizacja,
    przedsiewziecia,
    przynaleznosc,
    rozliczenia,
    slowniki,
    wnioski,
    zatwierdzenia,
    zolnierze,
)
from .schemas import ZolnierzOut
from .zaleznosci import get_broker, get_sesja, konto_sesji, uzytkownik_sesji

log = logging.getLogger(__name__)

__all__ = ["app", "get_broker", "get_sesja"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    migruj()
    with sesja() as s:
        zaladuj_dane_poczatkowe(s)
    broker = None
    if settings.polacz_broker:
        broker = Broker(settings.amqp_url, settings.exchange)
        await broker.polacz()
    app.state.broker = broker
    yield
    if broker:
        await broker.zamknij()


# S22IT1S0P2-182: publicznych stron /docs, /redoc i /openapi.json nie ma – patrz „dokumentacja API” niżej
app = FastAPI(
    title="Kwatermistrz API", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)


def zapisz_odmowe(request: Request, exc: OdmowaDostepu) -> None:
    """Zdarzenie bezpieczeństwa (S22IT1S0P2-181) we własnej transakcji – odpowiedź nie zależy od zapisu."""
    try:
        with sesja() as s:
            konto = konto_sesji(request, s)
            zapisz_zdarzenie(
                s,
                ODMOWA_DOSTEPU,
                id_uzytkownika=konto.id_zolnierza if konto else None,
                szczegoly=f"{exc.status_code} {request.method} {request.url.path}: {exc.detail}",
                ip=adres_ip(request),
            )
    except SQLAlchemyError:
        log.exception("Nie zapisano zdarzenia odmowy dostępu")


# Interfejs aplikacji nie wykonuje skryptów osadzonych w HTML. Dokumentacja OpenAPI
# generowana przez FastAPI wymaga natomiast skryptu inicjalizującego Swagger UI.
POLITYKA_CSP = (
    "default-src 'self'; "
    "script-src 'self' https://unpkg.com; "
    "style-src 'self' https://cdn.jsdelivr.net; "
    "img-src 'self' data:; "
    "font-src 'self' https://cdn.jsdelivr.net; "
    "connect-src 'self'; object-src 'none'; base-uri 'self'; "
    "frame-ancestors 'none'; form-action 'self'"
)
POLITYKA_CSP_DOKUMENTACJI = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' https://fastapi.tiangolo.com data:; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)


@app.middleware("http")
async def naglowki_bezpieczenstwa(request: Request, call_next):
    """Dodaj nagłówki ochronne bez ufania nagłówkom proxy od klienta."""
    odpowiedz = await call_next(request)
    polityka = POLITYKA_CSP_DOKUMENTACJI if request.url.path in {"/docs", "/redoc"} else POLITYKA_CSP
    odpowiedz.headers["Content-Security-Policy"] = polityka
    odpowiedz.headers["X-Content-Type-Options"] = "nosniff"
    odpowiedz.headers["Referrer-Policy"] = "no-referrer"
    if request.url.scheme == "https":
        odpowiedz.headers["Strict-Transport-Security"] = "max-age=31536000"
    return odpowiedz


@app.exception_handler(StarletteHTTPException)
async def blad_http(request: Request, exc: StarletteHTTPException):
    if isinstance(exc, OdmowaDostepu):
        await run_in_threadpool(zapisz_odmowe, request, exc)
    if request.url.path.startswith(("/app/", "/docs")) and exc.status_code in {403, 404}:
        tytul = "Brak dostępu" if exc.status_code == 403 else "Nie znaleziono strony"
        return strony.szablony.TemplateResponse(
            request=request,
            name="error.html",
            context={"uzytkownik": None, "tytul": tytul, "komunikat": str(exc.detail)},
            status_code=exc.status_code,
            headers=exc.headers,
        )
    return await http_exception_handler(request, exc)


for modul in (
    wnioski,
    zatwierdzenia,
    organizacja,
    przedsiewziecia,
    rozliczenia,
    slowniki,
    jednostki,
    limity,
    przynaleznosc,
    zolnierze,
):
    app.include_router(modul.router)


# Interfejs użytkownika (strony pod /app) – src/kwatermistrz/web/
app.include_router(strony.router)
app.include_router(wyjazd.router)  # S22IT1S0P2-45, -99
app.include_router(web_jednostki.router)
app.include_router(web_limity.router)
app.include_router(web_przedsiewziecia.router)
app.include_router(web_role.router)  # S22IT1S0P2-181
app.include_router(web_dziennik.router)  # S22IT1S0P2-194
app.include_router(web_rozliczenia.router)  # S22IT1S0P2-181
app.mount("/statyczne", StaticFiles(directory=strony.KATALOG / "statyczne"), name="statyczne")


@app.get("/", include_in_schema=False)
def strona_glowna():
    return RedirectResponse("/app", status_code=303)


# ---------------------------------------------------------------- dokumentacja API tylko dla administratora (-182)


def czytelnik_dokumentacji(uzytkownik: Zolnierz = Depends(strony.biezacy_uzytkownik)) -> None:
    wymagaj(uzytkownik, Operacja.DOKUMENTACJA_API, komunikat="Dokumentację API ogląda administrator")


@app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(czytelnik_dokumentacji)])
def schemat_api() -> dict:
    return app.openapi()


@app.get("/docs", include_in_schema=False, dependencies=[Depends(czytelnik_dokumentacji)])
def dokumentacja_api():
    return get_swagger_ui_html(openapi_url="/openapi.json", title=app.title)


@app.get("/health", tags=["System"])
def health() -> dict:
    # S22IT1S0P2-198: stan warstwy AI z konfiguracji (bez wywołania modelu i bez kluczy)
    return {"status": "ok", "wersja": __version__, "ai": stan_warstwy()}


@app.get("/zolnierze", response_model=list[ZolnierzOut], tags=["System"])
def lista_zolnierzy(
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    zapytanie = select(Zolnierz).where(Zolnierz.id_jednostki == uzytkownik.id_jednostki).order_by(Zolnierz.id_zolnierza)
    return s.scalars(zapytanie).all()
