"""API ewidencji jednostek wojskowych – S22IT1S0P2-7."""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import Jednostka, Zolnierz
from ..normalizacja import klucz_tekstu, klucz_zlozony
from .zaleznosci import get_sesja, uzytkownik_sesji, wymagaj_uprawnienia_do_rejestracji

router = APIRouter(
    prefix="/jednostki",
    tags=["Jednostki"],
    dependencies=[Depends(uzytkownik_sesji)],
)


class JednostkaIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id_jednostki: str = Field(
        min_length=1,
        max_length=20,
        pattern=r"^\S+$",
    )
    nazwa: str = Field(
        min_length=1,
        max_length=200,
    )
    miejscowosc: str = Field(
        min_length=1,
        max_length=100,
    )
    budzet_delegacji: Decimal = Field(
        gt=0,
        max_digits=12,
        decimal_places=2,
    )


class JednostkaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id_jednostki: str
    nazwa: str
    miejscowosc: str


@router.get("", response_model=list[JednostkaOut])
def lista_jednostek(s: Session = Depends(get_sesja)):
    return s.scalars(select(Jednostka).order_by(Jednostka.id_jednostki)).all()


def wymagaj_kwatermistrza(operator: Zolnierz = Depends(uzytkownik_sesji)) -> None:
    wymagaj_uprawnienia_do_rejestracji(operator, "kwatermistrz")


@router.post(
    "",
    response_model=JednostkaOut,
    status_code=201,
    dependencies=[Depends(wymagaj_kwatermistrza)],
)
def zarejestruj_jednostke(
    dane: JednostkaIn,
    s: Session = Depends(get_sesja),
):
    klucz_id = klucz_tekstu(dane.id_jednostki)
    klucz_nazwy = klucz_zlozony(dane.nazwa, dane.miejscowosc)
    istniejacy_id = s.scalar(select(Jednostka.id_jednostki).where(Jednostka.klucz_id == klucz_id))
    if istniejacy_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Jednostka o podanym identyfikatorze już istnieje",
        )

    istniejaca_nazwa = s.scalar(select(Jednostka.id_jednostki).where(Jednostka.klucz_nazwy == klucz_nazwy))
    if istniejaca_nazwa is not None:
        raise HTTPException(
            status_code=409,
            detail="Jednostka o podanej nazwie i miejscowości już istnieje",
        )

    jednostka = Jednostka(klucz_id=klucz_id, klucz_nazwy=klucz_nazwy, **dane.model_dump())
    s.add(jednostka)

    try:
        s.flush()
    except IntegrityError as exc:
        s.rollback()
        if s.scalar(select(Jednostka.id_jednostki).where(Jednostka.klucz_id == klucz_id)) is not None:
            detail = "Jednostka o podanym identyfikatorze już istnieje"
        elif s.scalar(select(Jednostka.id_jednostki).where(Jednostka.klucz_nazwy == klucz_nazwy)) is not None:
            detail = "Jednostka o podanej nazwie i miejscowości już istnieje"
        else:
            detail = "Konflikt podczas rejestracji jednostki"
        raise HTTPException(
            status_code=409,
            detail=detail,
        ) from exc

    return jednostka
