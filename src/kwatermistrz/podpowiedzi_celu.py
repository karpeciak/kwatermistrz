"""Nieblokujące podpowiedzi AI do opisu celu wyjazdu (S22IT1S0P2-222)."""

from . import ai
from .models import Przedsiewziecie

MAKSYMALNA_DLUGOSC_PODPOWIEDZI = 500
MAKSYMALNA_LICZBA_PODPOWIEDZI = 2

INSTRUKCJA = """Oceń spójność opisu celu wyjazdu z wybranym przedsięwzięciem.
Zwróć pole \"podpowiedzi\" jako listę od zera do dwóch zwięzłych, formalnych propozycji po polsku.
Każda propozycja ma zachować sens tekstu użytkownika i odnosić się wyłącznie do przekazanego przedsięwzięcia.
Nie dodawaj faktów, nazw osób ani danych, których nie ma w wejściu."""


class NiepoprawnePodpowiedzi(ValueError):
    """Model zwrócił dane, których nie można bezpiecznie pokazać w formularzu."""


class PodpowiedziNiedostepne(Exception):
    """Warstwa AI jest wyłączona, niekompletna albo chwilowo niedostępna."""


def _zwaliduj(dane: dict) -> list[str]:
    ai.odczytaj_pewnosc(dane)
    podpowiedzi = dane.get("podpowiedzi")
    if not isinstance(podpowiedzi, list) or len(podpowiedzi) > MAKSYMALNA_LICZBA_PODPOWIEDZI:
        raise NiepoprawnePodpowiedzi("pole podpowiedzi nie jest listą zawierającą najwyżej dwa elementy")
    if any(not isinstance(tekst, str) for tekst in podpowiedzi):
        raise NiepoprawnePodpowiedzi("podpowiedź nie jest tekstem")
    wynik = [tekst.strip() for tekst in podpowiedzi]
    if any(not tekst or len(tekst) > MAKSYMALNA_DLUGOSC_PODPOWIEDZI for tekst in wynik):
        raise NiepoprawnePodpowiedzi("podpowiedź jest pusta albo zbyt długa")
    return wynik


def przygotuj(cel_wyjazdu: str, przedsiewziecie: Przedsiewziecie) -> list[str]:
    dane = {
        "cel_wyjazdu": cel_wyjazdu,
        "przedsiewziecie": {
            "nazwa": przedsiewziecie.nazwa,
            "miejscowosc": przedsiewziecie.miejscowosc,
            "data_rozpoczecia": przedsiewziecie.data_rozpoczecia.isoformat(),
            "data_zakonczenia": przedsiewziecie.data_zakonczenia.isoformat(),
        },
    }
    try:
        odpowiedz = ai.zapytaj_model(INSTRUKCJA, dane, max_tokens=350)
    except ai.BladModelu as exc:
        raise PodpowiedziNiedostepne from exc
    if odpowiedz is None:
        raise PodpowiedziNiedostepne
    try:
        return _zwaliduj(odpowiedz.dane)
    except (ValueError, KeyError, TypeError) as exc:
        raise NiepoprawnePodpowiedzi from exc
