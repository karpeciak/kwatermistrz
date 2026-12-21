"""S22IT1S0P2-247: aktualna cena biletu PKP Intercity z serwisu e-IC (ebilet.intercity.pl).

Decyzja PO (21.12): ceny pobieramy z e-IC; gdy się nie uda – komunikat „Nie udało się pobrać aktualnej ceny.
Stawka liczona według km” i koszt jak dotąd (km × stawka, S22IT1S0P2-240).

PKP Intercity nie udostępnia API partnerom (integracje UWH wstrzymane do IV kw. 2027). Serwis e-IC korzysta
z publicznej bramki `api-gateway.intercity.pl/server/public/endpoint` – bez logowania i bez CAPTCHA:
- `Pociagi` (metoda `wyszukajPolaczenia`): połączenia między stacjami (kody stacji IC) w danym dniu,
- `Sprzedaz` (metoda `sprawdzCenyLite`): ceny dla tych połączeń w groszach, klasa 1 i 2.
Interfejs jest nieudokumentowany – każda zmiana formatu kończy się rezerwą (stawką za km), nie błędem.

Zasady:
- tylko połączenia bezpośrednie PKP Intercity (TLK, IC, EIC, EIP), bilet normalny, klasa 2;
- stacje: główna stacja miasta z tabeli `dane/stacje_ic.csv` (miasta z tabeli odległości, migracja 0017);
- dwa zapytania na kierunek i dzień, limit czasu, bufor w pamięci (sukces 1 h, błąd 5 min) – bez powtarzania
  zapytań przy każdym przeliczeniu kosztów;
- pobieranie (`pobierz_do_bufora`) w osobnym wątku przed transakcją Agenta Transportu, więc nie wstrzymuje pętli
  agentów ani nie trzyma blokady delegacji; przeliczenie kosztów czyta tylko bufor (`cena_z_bufora`);
- w zapytaniach nie ma danych osobowych – tylko stacje, data i numery pociągów.
"""

import asyncio
import csv
import logging
import re
import threading
import time as zegar
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from unicodedata import normalize

import httpx

from .config import settings

_log = logging.getLogger(__name__)

BRAMKA = "https://api-gateway.intercity.pl/server/public/endpoint/"
WERSJA_APLIKACJI = "1.6.31"
ADRES_STRONY = "https://ebilet.intercity.pl/wyszukiwanie"
NR_URZADZENIA = 956  # stała strony e-IC dla przeglądarki
BILET_NORMALNY = 1010  # kod zakupowy zniżki: bilet normalny
KLASA = 2
LIMIT_CZASU_S = 5
WAZNOSC_CENY_S = 3600
WAZNOSC_BLEDU_S = 300
KATEGORIE_IC = ("TLK", "IC", "EIC", "EIP")

KOMUNIKAT_BLEDU_POBRANIA = "Nie udało się pobrać aktualnej ceny. Stawka liczona według km"
KOMUNIKAT_BRAKU_CENY = "Brak ceny dla tego połączenia. Stawka liczona według km"  # ceny pobrano, kursu w nich nie ma
KOMUNIKATY_REZERWY = (KOMUNIKAT_BLEDU_POBRANIA, KOMUNIKAT_BRAKU_CENY)
PREFIKS_ZRODLA = "e-IC:"


def nazwa_miejscowosci(wartosc: str) -> str:
    """Jak `podroze.nazwa_miejscowosci` (bez importu – podroze zależy od kosztów przejazdów)."""
    return " ".join(normalize("NFC", wartosc).split()).casefold()


class BladCenEIC(RuntimeError):
    """Nie udało się pobrać cen z e-IC (sieć, format odpowiedzi, brak stacji)."""


@dataclass(frozen=True)
class CenaKursu:
    odjazd: datetime
    kategoria: str
    numer: int
    cena: Decimal  # zł, bilet normalny, klasa 2

    @property
    def opis_kursu(self) -> str:
        return f"{self.kategoria} {self.numer}"


def _wczytaj_stacje() -> dict[str, tuple[int, str]]:
    plik = Path(__file__).parent / "dane" / "stacje_ic.csv"
    with plik.open(encoding="utf-8") as f:
        return {nazwa_miejscowosci(w["miasto"]): (int(w["kod_stacji"]), w["nazwa_stacji"]) for w in csv.DictReader(f)}


STACJE_IC = _wczytaj_stacje()

_bufor: dict[tuple[int, int, date], tuple[float, list[CenaKursu] | None]] = {}
_blokada = threading.Lock()


def wyczysc_bufor() -> None:
    with _blokada:
        _bufor.clear()


def stacja_miasta(miasto: str | None) -> tuple[int, str] | None:
    return STACJE_IC.get(nazwa_miejscowosci(miasto or ""))


def _kategoria(opis: str) -> str | None:
    tekst = (opis or "").upper()
    for kategoria in ("EIP", "EIC", "TLK", "IC"):
        if re.search(rf"\b{kategoria}\b", tekst):
            return kategoria
    return "IC" if "INTERCITY" in tekst.replace(" ", "") else None


def kurs_pkp_ic(przewoznik: str | None, numer_kursu: str | None) -> bool:
    """Połączenie PKP Intercity – takie wyceniamy z e-IC (Polregio i inni przewoźnicy zostają przy stawce za km)."""
    return _kategoria(" ".join(filter(None, (przewoznik, numer_kursu)))) is not None


def _numer(numer_kursu: str | None) -> int | None:
    trafienie = re.search(r"\d{2,6}", numer_kursu or "")
    return int(trafienie.group()) if trafienie else None


def _zapytanie(http: httpx.Client, endpoint: str, cialo: dict) -> dict:
    odp = http.post(endpoint, json={"wersja": f"{WERSJA_APLIKACJI}_desktop", "url": ADRES_STRONY, **cialo})
    dane = odp.raise_for_status().json()
    if not isinstance(dane, dict) or dane.get("bledy"):
        raise BladCenEIC(f"e-IC {endpoint}: odpowiedź z błędem")
    return dane


def pobierz_ceny(
    kod_od: int, kod_do: int, dzien: date, *, transport: httpx.BaseTransport | None = None
) -> list[CenaKursu]:
    """Ceny połączeń bezpośrednich PKP IC w danym dniu (bilet normalny, klasa 2); BladCenEIC przy problemie."""
    try:
        with httpx.Client(
            base_url=BRAMKA,
            headers={"Accept": "application/json", "App-Version": WERSJA_APLIKACJI},
            timeout=LIMIT_CZASU_S,
            transport=transport,
        ) as http:
            pociagi = _zapytanie(
                http,
                "Pociagi",
                {
                    "metoda": "wyszukajPolaczenia",
                    "dataWyjazdu": f"{dzien:%Y-%m-%d} 00:00:00",
                    "dataPrzyjazdu": f"{dzien:%Y-%m-%d} 23:59:59",
                    "stacjaWyjazdu": kod_od,
                    "stacjaPrzyjazdu": kod_do,
                    "czasNaPrzesiadkeMin": 5,
                    "czasNaPrzesiadkeMax": 1440,
                    "stacjePrzez": [],
                    "polaczeniaBezposrednie": 1,
                    "polaczeniaNajszybsze": 0,
                    "liczbaPolaczen": 0,
                    "liczbaPrzesiadekMax": 0,
                    "kategoriePociagow": [],
                    "kodyPrzewoznikow": [],
                    "rodzajeMiejsc": [],
                    "typyMiejsc": [],
                    "atrybutyHandlowe": [],
                    "braille": 0,
                    "urzadzenieNr": NR_URZADZENIA,
                },
            )
            kursy = {}
            for pol in pociagi.get("polaczenia") or []:
                odcinki = pol.get("pociagi") or []
                if len(odcinki) != 1 or odcinki[0].get("kategoriaPociagu") not in KATEGORIE_IC:
                    continue
                kursy[pol["idPolaczenia"]] = odcinki[0]
            if not kursy:
                return []
            ceny = _zapytanie(
                http,
                "Sprzedaz",
                {
                    "metoda": "sprawdzCenyLite",
                    "jezyk": "PL",
                    "biletTyp": 1,
                    "ofertyZaznaczone": [{"ofertaKod": kod, "uwzglednic": 0} for kod in (4, 14, 15)],
                    "polaczenia": [
                        {
                            "idPolaczenia": ident,
                            "odcinki": [
                                {
                                    "wyjazdData": t["dataWyjazdu"],
                                    "stacjaOdKod": t["stacjaWyjazdu"],
                                    "stacjaDoKod": t["stacjaPrzyjazdu"],
                                    "pociagNr": t["nrPociagu"],
                                    "kategoriaPociagu": t["kategoriaPociagu"],
                                }
                            ],
                        }
                        for ident, t in kursy.items()
                    ],
                    "podrozni": [{"kodZakupowyZnizki": BILET_NORMALNY}],
                    "urzadzenieNr": NR_URZADZENIA,
                },
            )
        wynik = []
        for pozycja in ceny.get("cenyPolaczen") or []:
            t = kursy.get(pozycja.get("idPolaczenia"))
            grosze = [
                c["cena"]
                for c in pozycja.get("ceny") or []
                if c.get("klasa") == KLASA and isinstance(c.get("cena"), int) and c["cena"] > 0
            ]
            if t is None or not grosze:
                continue
            wynik.append(
                CenaKursu(
                    odjazd=datetime.strptime(t["dataWyjazdu"], "%Y-%m-%d %H:%M:%S"),
                    kategoria=t["kategoriaPociagu"],
                    numer=int(t["nrPociagu"]),
                    cena=(Decimal(min(grosze)) / 100).quantize(Decimal("0.01")),
                )
            )
        return sorted(wynik, key=lambda c: c.odjazd)
    except BladCenEIC:
        raise
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as e:
        # Bez treści odpowiedzi w logu – tylko rodzaj błędu
        raise BladCenEIC(f"e-IC: {type(e).__name__}") from None


def trasa_do_pobrania(
    skad: str | None, dokad: str | None, dzien: date | None
) -> tuple[tuple[int, str], tuple[int, str], date] | None:
    """Stacje i dzień do pobrania; None – wyłączone, miasto bez stacji IC albo świeży wpis w buforze."""
    if not settings.ceny_eic or dzien is None:
        return None
    od, do = stacja_miasta(skad), stacja_miasta(dokad)
    if od is None or do is None or od[0] == do[0]:
        return None
    with _blokada:
        wpis = _bufor.get((od[0], do[0], dzien))
    if wpis is not None and zegar.monotonic() < wpis[0]:
        return None
    return od, do, dzien


def pobierz_do_bufora(od: tuple[int, str], do: tuple[int, str], dzien: date, **kwargs) -> None:
    """Zapytania sieciowe – wołać w osobnym wątku. Błąd też trafia do bufora: rezerwa to stawka za km."""
    try:
        ceny, waznosc = pobierz_ceny(od[0], do[0], dzien, **kwargs), WAZNOSC_CENY_S
    except BladCenEIC as e:
        _log.warning("Ceny e-IC %s → %s %s niedostępne: %s", od[1], do[1], dzien, e)
        ceny, waznosc = None, WAZNOSC_BLEDU_S
    with _blokada:
        _bufor[(od[0], do[0], dzien)] = (zegar.monotonic() + waznosc, ceny)


async def pobierz_trasy(trasy: list[tuple[tuple[int, str], tuple[int, str], date]]) -> None:
    """Trasy równolegle, każda w osobnym wątku – pętla agentów działa dalej, gdy e-IC nie odpowiada."""
    await asyncio.gather(*(asyncio.to_thread(pobierz_do_bufora, *trasa) for trasa in trasy))


def cena_z_bufora(
    skad: str | None,
    dokad: str | None,
    odjazd: datetime,
    przewoznik: str | None,
    numer_kursu: str | None,
) -> tuple[CenaKursu | None, str | None]:
    """(cena, komunikat o rezerwie) z bufora – bez sieci.

    Kurs szukamy po numerze pociągu, a bez numeru (ewidencja połączeń) – po godzinie odjazdu i kategorii.
    Oba None, gdy dla tej trasy i dnia nie było pobierania (np. miasto spoza tabeli stacji).
    """
    od, do = stacja_miasta(skad), stacja_miasta(dokad)
    if od is None or do is None:
        return None, None
    with _blokada:
        wpis = _bufor.get((od[0], do[0], odjazd.date()))
    if wpis is None:
        return None, None
    if wpis[1] is None:
        return None, KOMUNIKAT_BLEDU_POBRANIA
    numer, kategoria = _numer(numer_kursu), _kategoria(" ".join(filter(None, (przewoznik, numer_kursu))))
    for c in wpis[1]:
        if numer is not None and c.numer == numer:
            return c, None
    if numer is None:
        for c in wpis[1]:
            if c.odjazd.replace(second=0) == odjazd.replace(second=0, microsecond=0) and (
                kategoria in (None, c.kategoria) or (kategoria == "IC" and c.kategoria in KATEGORIE_IC)
            ):
                return c, None
    return None, KOMUNIKAT_BRAKU_CENY


def opis_ceny(c: CenaKursu, pobrano: datetime) -> str:
    return (
        f"{PREFIKS_ZRODLA} {c.opis_kursu}, bilet normalny, klasa 2 – {c.cena:.2f} zł".replace(".", ",")
        + f", pobrano {pobrano:%d.%m.%Y %H:%M}"
    )
