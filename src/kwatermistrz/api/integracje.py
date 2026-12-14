"""Uwierzytelnianie symulowanych integracji zewnętrznych."""

from secrets import compare_digest

from fastapi import Depends, HTTPException
from fastapi.security import APIKeyHeader

from ..config import settings

naglowek_klucza = APIKeyHeader(name="X-API-Key", auto_error=False)


def blad_klucza() -> HTTPException:
    return HTTPException(401, "Brak lub nieprawidłowy klucz API", headers={"WWW-Authenticate": "APIKey"})


def uwierzytelnij_integracje(klucz: str | None = Depends(naglowek_klucza)) -> set[str]:
    klucze = {
        "transport": settings.klucz_api_transportu,
        "zakwaterowanie": settings.klucz_api_zakwaterowania,
        "organizator": settings.klucz_api_organizatora,
    }
    uprawnienia = {
        usluga
        for usluga, sekret in klucze.items()
        if klucz and sekret and compare_digest(klucz.encode(), sekret.get_secret_value().encode())
    }
    if not uprawnienia:
        raise blad_klucza()
    return uprawnienia


def wymagaj_integracji(uprawnienia: set[str], usluga: str) -> None:
    if usluga not in uprawnienia:
        raise blad_klucza()
