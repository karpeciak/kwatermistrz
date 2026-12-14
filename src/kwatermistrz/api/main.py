"""API Kwatermistrza – aplikacja FastAPI składana z modułów według obszarów procesu.

| Moduł            | Historyjki sprintu 1      |
|------------------|---------------------------|
| wnioski.py       | S22IT1S0P2-33, -37, -32   |
| zatwierdzenia.py | S22IT1S0P2-14, -35        |
| organizacja.py   | S22IT1S0P2-38, -27, -39   |
| rozliczenia.py   | S22IT1S0P2-36, -20, -43   |
"""

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__
from ..config import settings
from ..db import migruj, sesja
from ..messaging import Broker
from ..models import Zolnierz
from ..seed import zaladuj_dane_poczatkowe
from ..web import jednostki as web_jednostki
from ..web import limity as web_limity
from ..web import przedsiewziecia as web_przedsiewziecia
from ..web import strony, wyjazd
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
from .zaleznosci import get_broker, get_sesja, uzytkownik_sesji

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


app = FastAPI(title="Kwatermistrz API", version=__version__, lifespan=lifespan)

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
    if request.url.path.startswith("/app/") and exc.status_code in {403, 404}:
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
app.mount("/statyczne", StaticFiles(directory=strony.KATALOG / "statyczne"), name="statyczne")


@app.get("/", include_in_schema=False)
def strona_glowna():
    return RedirectResponse("/app", status_code=303)


@app.get("/health", tags=["System"])
def health() -> dict:
    return {"status": "ok", "wersja": __version__}


@app.get("/zolnierze", response_model=list[ZolnierzOut], tags=["System"])
def lista_zolnierzy(
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    zapytanie = select(Zolnierz).where(Zolnierz.id_jednostki == uzytkownik.id_jednostki).order_by(Zolnierz.id_zolnierza)
    return s.scalars(zapytanie).all()
