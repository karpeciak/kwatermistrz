"""Klucze porównawcze niezależne od dialektu bazy danych."""


def klucz_tekstu(wartosc: str) -> str:
    return wartosc.strip().casefold()


def klucz_zlozony(*wartosci: str) -> str:
    znormalizowane = [klucz_tekstu(wartosc) for wartosc in wartosci]
    return "|".join(f"{len(wartosc)}:{wartosc}" for wartosc in znormalizowane)
