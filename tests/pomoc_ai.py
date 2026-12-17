"""Klient testowy modelu AI – S22IT1S0P2-198 (podzadanie 202).

Testy nigdy nie łączą się z Azure AI Foundry. Klient testowy zwraca przygotowane odpowiedzi i zapamiętuje
zapytania, żeby można było sprawdzić, jakie dane trafiły do modelu:

    from pomoc_ai import KlientTestowy
    from kwatermistrz import ai

    model = KlientTestowy({"uzasadnienie": "…", "pewnosc": 0.9})
    ai.ustaw_klienta(model)            # po teście conftest przywraca klienta z konfiguracji
    ...
    assert model.zapytania[0]["dane"]["trasa"] == "Warszawa – Kraków"

Kolejne odpowiedzi podaje się listą; element będący wyjątkiem (np. `BladModelu("APITimeoutError")`)
symuluje awarię usługi.
"""

from typing import Any

from kwatermistrz.ai import BladModelu, OdpowiedzModelu

WERSJA_TESTOWA = "gpt-4.1-mini-test"


class KlientTestowy:
    def __init__(self, *odpowiedzi: dict[str, Any] | BaseException, wersja: str = WERSJA_TESTOWA) -> None:
        self.odpowiedzi = list(odpowiedzi)
        self.wersja = wersja
        self.zapytania: list[dict[str, Any]] = []

    def zapytaj(self, instrukcja: str, dane: dict[str, Any], max_tokens: int = 300) -> OdpowiedzModelu:
        self.zapytania.append({"instrukcja": instrukcja, "dane": dane, "max_tokens": max_tokens})
        if not self.odpowiedzi:
            raise BladModelu("klient testowy: brak przygotowanej odpowiedzi")
        odp = self.odpowiedzi.pop(0) if len(self.odpowiedzi) > 1 else self.odpowiedzi[0]
        if isinstance(odp, BaseException):
            raise odp
        return OdpowiedzModelu(dict(odp), self.wersja, tokeny=42)
