"""API rejestracji żołnierzy – S22IT1S0P2-8."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import teraz
from ..models import Jednostka, PrzynaleznoscJednostki, Zolnierz
from ..normalizacja import klucz_tekstu
from .schemas import ZolnierzOut
from .zaleznosci import chron_formularze, get_sesja, uzytkownik_sesji, wymagaj_uprawnienia_do_rejestracji

router = APIRouter(
    prefix="/zolnierze",
    tags=["Żołnierze"],
    dependencies=[
        Depends(uzytkownik_sesji),
        Depends(chron_formularze),
    ],
)


class ZolnierzIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id_zolnierza: str = Field(min_length=1, max_length=20, pattern=r"^\S+$")
    stopien: str = Field(min_length=1, max_length=30)
    imie_nazwisko: str = Field(min_length=1, max_length=120)
    id_jednostki: str = Field(min_length=1, max_length=20, pattern=r"^\S+$")

    pododdzial: str | None = Field(default=None, max_length=100)
    funkcja: str | None = Field(default=None, max_length=100)
    id_przelozonego: str | None = Field(default=None, max_length=20)
    id_zastepcy: str | None = Field(default=None, max_length=20)

    @field_validator(
        "pododdzial",
        "funkcja",
        "id_przelozonego",
        "id_zastepcy",
        mode="before",
    )
    @classmethod
    def normalizuj_pola_opcjonalne(cls, wartosc: str | None) -> str | None:
        if isinstance(wartosc, str) and not wartosc.strip():
            return None
        return wartosc


@router.post("", response_model=ZolnierzOut, status_code=201)
def zarejestruj_zolnierza(
    dane: ZolnierzIn,
    s: Session = Depends(get_sesja),
    *,
    operator: Annotated[Zolnierz, Depends(uzytkownik_sesji)],
):
    wymagaj_uprawnienia_do_rejestracji(
        operator,
        "ewidencja_osobowa",
        id_jednostki=dane.id_jednostki,
    )
    klucz_id = klucz_tekstu(dane.id_zolnierza)
    istniejacy_id = s.scalar(select(Zolnierz.id_zolnierza).where(Zolnierz.klucz_id == klucz_id))
    if istniejacy_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Żołnierz o podanym identyfikatorze już istnieje",
        )

    if s.get(Jednostka, dane.id_jednostki) is None:
        raise HTTPException(
            status_code=422,
            detail="Wskazana jednostka wojskowa nie istnieje",
        )

    if dane.id_przelozonego is not None and dane.id_przelozonego == dane.id_zastepcy:
        raise HTTPException(
            status_code=422,
            detail="Przełożony i zastępca muszą być różnymi osobami",
        )

    for nazwa, forma, identyfikator in (
        ("przełożony", "przełożonym", dane.id_przelozonego),
        ("zastępca", "zastępcą", dane.id_zastepcy),
    ):
        if identyfikator is None:
            continue

        if identyfikator == dane.id_zolnierza:
            raise HTTPException(
                status_code=422,
                detail=f"Żołnierz nie może być własnym {forma}",
            )

        if s.get(Zolnierz, identyfikator) is None:
            raise HTTPException(
                status_code=422,
                detail=f"Nie istnieje wskazany {nazwa}",
            )

    zolnierz = Zolnierz(klucz_id=klucz_id, **dane.model_dump())
    s.add(zolnierz)

    try:
        s.flush()
        s.add(
            PrzynaleznoscJednostki(
                id_zolnierza=zolnierz.id_zolnierza,
                id_jednostki=zolnierz.id_jednostki,
                data_od=teraz().date(),
                id_operatora=operator.id_zolnierza,
                zrodlo="ewidencja",
            )
        )
        s.flush()
    except IntegrityError as exc:
        s.rollback()
        if s.scalar(select(Zolnierz.id_zolnierza).where(Zolnierz.klucz_id == klucz_id)) is not None:
            detail = "Żołnierz o podanym identyfikatorze już istnieje"
        else:
            detail = "Nie udało się zapisać żołnierza z powodu konfliktu danych"
        raise HTTPException(
            status_code=409,
            detail=detail,
        ) from exc

    return zolnierz
