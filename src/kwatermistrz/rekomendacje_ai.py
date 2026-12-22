"""Uzasadnienie rekomendacji przejazdu i noclegu przez model AI – S22IT1S0P2-208.

Podział ról (warunki końcowe historyjki):
- wariant rekomendowany, koszt i zgodność z limitem wyznaczają reguły agentów (`podroze.zestawienie`,
  `agents/zakwaterowanie.py`, `stawki.py`),
- model pisze wyłącznie krótkie uzasadnienie dla delegowanego; nie może zmienić wariantu
  (pilnuje tego `ai.decyzja_z_ai` – S22IT1S0P2-213),
- odstępstwo od limitu zawsze trafia do człowieka (`Decyzja.decyzja_finansowa`).

Model jest wołany po zatwierdzeniu transakcji agenta (`Kontekst.po_zatwierdzeniu`), więc nie trzyma blokady
delegacji. Przy wyłączonej warstwie AI, awarii albo złej odpowiedzi zostaje uzasadnienie regułowe.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from .ai import RODZAJ_MODELU, decyzja_z_ai
from .audit import Decyzja
from .db import sesja

if TYPE_CHECKING:
    from .agents.base import Kontekst

# Początek tekstu uzasadnienia napisanego przez model – ekran pokazuje przy nim oznaczenie „AI”
ZNACZNIK_AI = "Uzasadnienie AI: "
MAKS_DLUGOSC = 400

INSTRUKCJA_PRZEJAZDU = (
    "Jesteś asystentem Agenta Transportu w wojskowym systemie delegacji. Reguły systemu już wybrały wariant "
    'rekomendowany (pole "rekomendowany") – nie zmieniaj go i nie oceniaj zgodności z limitem kosztów. '
    "Napisz po polsku krótkie uzasadnienie dla delegowanego (1–2 zdania, najwyżej 300 znaków): dlaczego ten "
    'wariant jest lepszy od wariantów z pola "alternatywy". Odwołuj się tylko do podanych danych: przyjazdu '
    "względem rozpoczęcia zajęć, zgodności ze środkiem transportu z wniosku, czasu, przesiadek, punktualności, "
    "bezpieczeństwa i kosztu. Nie podawaj kwot ani godzin innych niż w danych. "
    'Zwróć JSON {"uzasadnienie": "…", "pewnosc": liczba}.'
)

INSTRUKCJA_NOCLEGU = (
    "Jesteś asystentem Agenta Zakwaterowania w wojskowym systemie delegacji. Reguły systemu już wybrały obiekt "
    'rekomendowany (pole "rekomendowany") – nie zmieniaj go i nie oceniaj zgodności z limitem. Napisz po polsku '
    "krótkie uzasadnienie dla delegowanego (1–2 zdania, najwyżej 300 znaków): dlaczego ten obiekt jest lepszy od "
    'obiektów z pola "alternatywy". Odwołuj się tylko do podanych danych: rodzaju obiektu (wojskowe mają '
    "pierwszeństwo), ceny, kosztu pobytu i czasu dojazdu na rozpoczęcie zajęć. Jeśli "
    '"wymaga_odstepstwa" jest true, wyjaśnij, dlaczego ten obiekt jest najlepszym odstępstwem od limitu, i '
    "zaznacz, że o odstępstwie zdecyduje przełożony. Nie podawaj kwot innych niż w danych. "
    'Zwróć JSON {"uzasadnienie": "…", "pewnosc": liczba}.'
)

INSTRUKCJA_PLANU_ZASTEPCZEGO = (
    "Jesteś asystentem Agenta Monitorującego w wojskowym systemie delegacji. Delegowany jest w podróży, a dostawca "
    'zgłosił zmianę (pole "zdarzenie"). Reguły systemu przygotowały ponumerowane warianty zastępcze (pole '
    '"warianty") – każdy mieści się w limicie i budżecie, koszt policzyły reguły. Wybierz najlepszy wariant dla '
    "delegowanego (przede wszystkim terminowy dojazd lub dojazd na zajęcia, potem mniej przesiadek, wyższa "
    "punktualność i bezpieczeństwo, niższy koszt) i napisz prostym językiem po polsku, dlaczego (1–2 zdania, najwyżej "
    "300 znaków, bez żargonu). Nie podawaj kwot ani godzin innych niż w danych. Pewność obniż, gdy warianty są "
    'podobne albo dane niepełne. Zwróć JSON {"wariant": numer, "uzasadnienie": "…", "pewnosc": liczba}.'
)

_BIALE_ZNAKI = re.compile(r"\s+")


def uzasadnienie_z_odpowiedzi(odpowiedz: dict[str, Any]) -> str:
    """Tekst uzasadnienia z odpowiedzi modelu; ValueError, gdy nie nadaje się do pokazania."""
    tekst = odpowiedz.get("uzasadnienie")
    if not isinstance(tekst, str):
        raise ValueError("brak uzasadnienia w odpowiedzi modelu")
    tekst = _BIALE_ZNAKI.sub(" ", tekst).strip()
    if not tekst:
        raise ValueError("puste uzasadnienie w odpowiedzi modelu")
    if len(tekst) > MAKS_DLUGOSC:
        raise ValueError(f"uzasadnienie dłuższe niż {MAKS_DLUGOSC} znaków")
    return tekst


def z_modelu(tekst: str | None) -> bool:
    return bool(tekst) and tekst.startswith(ZNACZNIK_AI)


def uzasadnij(
    ktx: Kontekst,
    decyzja: Decyzja,
    instrukcja: str,
    dane: dict[str, Any],
    zapisz: Callable[[Session, str], None],
) -> None:
    """Po zatwierdzeniu transakcji prosi model o uzasadnienie decyzji regułowej `decyzja` (już w `ktx.decyzje`).

    Udana odpowiedź podmienia decyzję w logu (Probabilistyczna, pewność, wersja modelu; uzasadnienie reguł zostaje
    w nawiasie) i przez `zapisz(sesja, tekst)` trafia do wariantu na ekranie. Dane nie mogą zawierać danych osobowych
    – `ai.anonimizuj_dane` jest dodatkową ochroną, nie zamiennikiem.
    """

    def krok() -> None:
        tekst: dict[str, str] = {}

        def zastosuj(odpowiedz: dict[str, Any], regulowa: Decyzja) -> Decyzja:
            tekst["ai"] = uzasadnienie_z_odpowiedzi(odpowiedz)
            return replace(regulowa, uzasadnienie=f"{tekst['ai']} [Reguły: {regulowa.uzasadnienie}]")

        wynik = decyzja_z_ai(decyzja, instrukcja, dane, zastosuj)
        for i, d in enumerate(ktx.decyzje):
            if d is decyzja:
                ktx.decyzje[i] = wynik
        if wynik.rodzaj == RODZAJ_MODELU and "ai" in tekst:
            with sesja() as s:
                zapisz(s, ZNACZNIK_AI + tekst["ai"])

    ktx.po_zatwierdzeniu(krok)
