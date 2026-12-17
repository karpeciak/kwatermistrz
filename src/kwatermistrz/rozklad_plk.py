"""Wyszukiwanie połączeń w rozkładzie jazdy PKP PLK – S22IT1S0P2-229.

Źródło: Otwarte Dane Kolejowe PKP PLK (`GET /api/v1/schedules`), klucz w nagłówku `X-API-Key`.
Klucz to sekret (`KLUCZ_API_PLK`, w Azure `klucz-api-plk`) – nie trafia do kodu, odpowiedzi ani logów.

- Wysyłamy wyłącznie nazwy miejscowości/stacji i datę. Bez danych wniosku i żołnierza.
- Rozkład zawiera pociągi bezpośrednie na trasie od–do (trasa przycięta przez API), dlatego liczba
  przesiadek wynosi 0. Połączeń z przesiadkami rozkład planowy nie wyznacza.
- Rozkład nie podaje cen – cenę biletu uzupełnia delegowany.
- Limity konta (Standard: 500 zapytań/h, 5000/dobę) są wspólne dla produkcji i testów lokalnych, dlatego
  wyniki buforujemy na krótki czas, a odpowiedź 429 zamieniamy na czytelny komunikat (scenariusz 4a).
  Bufor i ograniczenie częstotliwości dotyczą pojedynczego procesu.
- Testy i CI działają wyłącznie na atrapie (podmiana `urlopen`), bez sieci i bez klucza.
"""

import json
import logging
import re
import socket
from collections import OrderedDict
from datetime import date, datetime, time, timedelta
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import settings

ZRODLO = "rozkład PKP PLK"
CZAS_BUFORA_S = 600
MIN_ODSTEP_S = 1.0
MAKS_WYNIKOW = 40
MAKS_ODPOWIEDZI = 8 * 1024 * 1024

_blokada = Lock()
_bufor: OrderedDict = OrderedDict()
_ostatnie = float("-inf")
_log = logging.getLogger(__name__)
_ZNAKI_NAZWY = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .,'’()/-])*$")
_CZAS_NET = re.compile(r"^(?:(\d+)\.)?(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?$")
_CZAS_ISO = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.\d+)?S)?)?$")


class BladRozkladu(ValueError):
    """Niepoprawne kryteria wyszukiwania (do poprawy przez użytkownika)."""


class RozkladNiedostepny(RuntimeError):
    """Rozkład nie odpowiedział, odrzucił klucz albo wyczerpano limit zapytań (scenariusz 4a)."""


_FORMA_PRAWNA = re.compile(
    r"[\s,]+(spółka akcyjna|spółka z ograniczoną odpowiedzialnością|s\.\s?a\.|sp\.\s?z\s?o\.\s?o\.)\s*$",
    re.IGNORECASE,
)


def krotka_nazwa_przewoznika(nazwa: str) -> str:
    """Słownik PLK podaje pełną nazwę prawną („„PKP Intercity” Spółka Akcyjna”) – na ekran bez formy prawnej."""
    krotka = _FORMA_PRAWNA.sub("", " ".join(nazwa.split()))
    krotka = krotka.translate(str.maketrans("", "", '„”"«»')).strip(" ,")
    return krotka or nazwa


def nazwa_stacji(tekst: str) -> str:
    tekst = " ".join((tekst or "").split())
    if not 2 <= len(tekst) <= 80 or not _ZNAKI_NAZWY.match(tekst):
        raise BladRozkladu("Podaj nazwę miejscowości lub stacji (2–80 znaków, bez numerów i adresu).")
    return tekst


def _czas(wartosc) -> timedelta | None:
    """Czas z rozkładu: `HH:MM:SS` (TimeSpan .NET, także `d.HH:MM:SS`) albo ISO 8601 `PT6H10M`."""
    if not isinstance(wartosc, str):
        return None
    if m := _CZAS_NET.match(wartosc):
        dni, godz, minuty, sek = (int(x or 0) for x in m.groups())
    elif (m := _CZAS_ISO.match(wartosc)) and wartosc not in ("P", "PT"):
        dni, godz, minuty, sek = (int(x or 0) for x in m.groups())
    else:
        return None
    return timedelta(days=dni, hours=godz, minutes=minuty, seconds=sek)


def _moment(dzien_kursu: date, przesuniecie, czas) -> datetime | None:
    delta = _czas(czas)
    if delta is None:
        return None
    moment = datetime.combine(dzien_kursu, time()) + timedelta(days=int(przesuniecie or 0)) + delta
    # Rozkład podaje też sekundy (np. 05:15:30) – formularze i rozliczenie działają z dokładnością do minuty
    return moment.replace(second=0, microsecond=0)


def _data(wartosc) -> date | None:
    try:
        return date.fromisoformat(str(wartosc)[:10])
    except ValueError:
        return None


def _polaczenia(dane: dict, dzien: date) -> list[dict]:
    """Pociągi odjeżdżające w `dzien` ze stacji początkowej przyciętej trasy do stacji końcowej."""
    slowniki = dane.get("dictionaries") or {}
    stacje = slowniki.get("stations") or {}
    przewoznicy = slowniki.get("carriers") or {}
    wynik, widziane = [], set()
    for trasa in dane.get("routes") or []:
        if not isinstance(trasa, dict):
            continue
        postoje = [p for p in trasa.get("stations") or [] if isinstance(p, dict)]
        if len(postoje) < 2:
            continue
        postoje.sort(key=lambda p: p.get("orderNumber") or 0)
        start, koniec = postoje[0], postoje[-1]
        for dzien_kursu in filter(None, map(_data, trasa.get("operatingDates") or [])):
            odjazd = _moment(dzien_kursu, start.get("departureDay"), start.get("departureTime"))
            przyjazd = _moment(dzien_kursu, koniec.get("arrivalDay"), koniec.get("arrivalTime"))
            if odjazd is None or przyjazd is None or odjazd.date() != dzien or przyjazd <= odjazd:
                continue
            ident = f"{trasa.get('scheduleId')}-{trasa.get('orderId')}"
            if (ident, odjazd) in widziane:
                continue
            widziane.add((ident, odjazd))
            numer = start.get("departureTrainNumber") or trasa.get("nationalNumber") or ""
            kategoria = start.get("departureCommercialCategory") or trasa.get("commercialCategorySymbol") or ""
            kod = trasa.get("carrierCode") or ""

            def stacja(postoj):
                s = stacje.get(str(postoj.get("stationId"))) or {}
                return s.get("name") or f"stacja {postoj.get('stationId')}"

            wynik.append(
                {
                    "id_kursu": ident,
                    "numer_pociagu": " ".join(filter(None, (kategoria, str(numer)))) or "pociąg",
                    "nazwa": trasa.get("name") or "",
                    "przewoznik": krotka_nazwa_przewoznika(przewoznicy.get(kod) or kod or "przewoźnik nieznany"),
                    "stacja_odjazdu": stacja(start),
                    "stacja_przyjazdu": stacja(koniec),
                    "peron": start.get("departurePlatform") or "",
                    "odjazd": odjazd,
                    "przyjazd": przyjazd,
                    "czas_min": int((przyjazd - odjazd).total_seconds() // 60),
                    "liczba_przesiadek": 0,
                }
            )
    wynik.sort(key=lambda p: (p["odjazd"], p["przyjazd"], p["id_kursu"]))
    return wynik[:MAKS_WYNIKOW]


def _pobierz(skad: str, dokad: str, dzien: date) -> dict:
    klucz = settings.klucz_api_plk.get_secret_value() if settings.klucz_api_plk else ""
    if not klucz:
        raise RozkladNiedostepny(
            "Wyszukiwanie w rozkładzie PKP PLK nie jest skonfigurowane (brak klucza dostępu). "
            "Dodaj wariant ręcznie albo zgłoś to administratorowi."
        )
    # Od dnia wcześniej: pociąg z poprzedniej doby może odjeżdżać ze stacji początkowej po północy
    parametry = urlencode(
        {
            "dateFrom": (dzien - timedelta(days=1)).isoformat(),
            "dateTo": dzien.isoformat(),
            "from": skad,
            "to": dokad,
            "dictionaries": "true",
        }
    )
    req = Request(
        settings.plk_api_url.rstrip("/") + "/api/v1/schedules?" + parametry,
        headers={
            "X-API-Key": klucz,
            "Accept": "application/json",
            "User-Agent": "Kwatermistrz-S22IT1S0P2/0.1 (+https://github.com/karpeciak/kwatermistrz)",
        },
    )
    try:
        with urlopen(req, timeout=10) as odpowiedz:
            surowe = odpowiedz.read(MAKS_ODPOWIEDZI + 1)
        if len(surowe) > MAKS_ODPOWIEDZI:
            raise ValueError("Zbyt duża odpowiedź rozkładu")
        dane = json.loads(surowe)
        if not isinstance(dane, dict):
            raise ValueError("Nieprawidłowa odpowiedź rozkładu")
        return dane
    except HTTPError as e:
        # Bez nagłówków żądania (klucz) – tylko kod odpowiedzi
        _log.warning("Rozkład PKP PLK odpowiedział kodem %s", e.code)
        if e.code == 429:
            raise RozkladNiedostepny(
                "Wyczerpano limit zapytań do rozkładu PKP PLK. Ponów wyszukiwanie później albo dodaj wariant ręcznie."
            ) from None
        if e.code in (401, 403):
            raise RozkladNiedostepny(
                "Rozkład PKP PLK odrzucił klucz dostępu. Zgłoś to administratorowi albo dodaj wariant ręcznie."
            ) from None
        raise RozkladNiedostepny(
            "Rozkład PKP PLK jest chwilowo niedostępny. Ponów wyszukiwanie albo dodaj wariant ręcznie."
        ) from None
    except (URLError, OSError, ValueError, TypeError) as e:
        _log.warning("Błąd rozkładu PKP PLK (%s)", type(e).__name__)
        if isinstance(e, URLError) and isinstance(e.reason, socket.gaierror):
            opis = "Nie można ustalić adresu serwera rozkładu PKP PLK (błąd DNS)."
        else:
            opis = "Nie udało się pobrać połączeń z rozkładu PKP PLK."
        raise RozkladNiedostepny(opis + " Ponów wyszukiwanie albo dodaj wariant ręcznie.") from None


def szukaj_polaczen(skad: str, dokad: str, dzien: date, od_godziny: time | None = None) -> list[dict]:
    """Bezpośrednie połączenia kolejowe w dniu `dzien`, odjeżdżające nie wcześniej niż `od_godziny`."""
    global _ostatnie
    skad, dokad = nazwa_stacji(skad), nazwa_stacji(dokad)
    if skad.casefold() == dokad.casefold():
        raise BladRozkladu("Stacja początkowa i docelowa muszą się różnić.")
    klucz = (settings.plk_api_url, skad.casefold(), dokad.casefold(), dzien)
    with _blokada:
        teraz = monotonic()
        wpis = _bufor.get(klucz)
        if wpis and teraz - wpis[0] < CZAS_BUFORA_S:
            _bufor.move_to_end(klucz)
            wynik = wpis[1]
        else:
            if teraz - _ostatnie < MIN_ODSTEP_S:
                raise RozkladNiedostepny("Odczekaj chwilę przed kolejnym wyszukiwaniem.")
            _ostatnie = teraz
            wynik = _polaczenia(_pobierz(skad, dokad, dzien), dzien)
            _bufor[klucz] = (monotonic(), wynik)
            while len(_bufor) > 128:
                _bufor.popitem(last=False)
    if od_godziny is not None:
        wynik = [p for p in wynik if p["odjazd"].time() >= od_godziny]
    return [dict(p) for p in wynik]


def znajdz_polaczenie(skad: str, dokad: str, dzien: date, id_kursu: str) -> dict | None:
    """Połączenie wskazane w formularzu – dane bierzemy z rozkładu, nie z przeglądarki."""
    return next((p for p in szukaj_polaczen(skad, dokad, dzien) if p["id_kursu"] == id_kursu), None)
