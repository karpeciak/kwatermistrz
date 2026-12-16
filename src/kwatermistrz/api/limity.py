"""Definiowanie i odczyt okresowych limitów jednostki (S22IT1S0P2-117, -118)."""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import Jednostka, LimitFinansowy, Zolnierz
from ..uprawnienia import Operacja, wymagaj
from .zaleznosci import chron_formularze, get_sesja, uzytkownik_sesji

router = APIRouter(
    prefix="/jednostki/{id_jednostki}/limity",
    tags=["Limity finansowe"],
    dependencies=[Depends(uzytkownik_sesji), Depends(chron_formularze)],
)


def wymagaj_dostepu_do_limitow(operator: Zolnierz, id_jednostki: str, *, zapis: bool = False) -> None:
    """Limity swojej jednostki ogląda kwatermistrz i księgowy, a dodaje tylko kwatermistrz."""
    operacja = Operacja.LIMITY_DODANIE if zapis else Operacja.LIMITY_PODGLAD
    wymagaj(operator, operacja, id_jednostki, "Brak uprawnień do limitów tej jednostki")


class LimitIn(BaseModel):
    kwota: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    obowiazuje_od: date
    obowiazuje_do: date

    @model_validator(mode="after")
    def sprawdz_okres(self):
        if self.obowiazuje_od > self.obowiazuje_do:
            raise ValueError("Koniec okresu limitu nie może poprzedzać początku")
        return self


class LimitOut(LimitIn):
    model_config = ConfigDict(from_attributes=True)

    id_limitu: int
    id_jednostki: str


def limity_jednostki(s: Session, id_jednostki: str) -> list[LimitFinansowy]:
    if s.get(Jednostka, id_jednostki) is None:
        raise HTTPException(404, "Nie znaleziono jednostki")
    return list(
        s.scalars(
            select(LimitFinansowy)
            .where(LimitFinansowy.id_jednostki == id_jednostki)
            .order_by(LimitFinansowy.obowiazuje_od, LimitFinansowy.id_limitu)
        )
    )


def zarejestruj_limit(s: Session, id_jednostki: str, dane: LimitIn) -> LimitFinansowy:
    if s.get(Jednostka, id_jednostki) is None:
        raise HTTPException(404, "Nie znaleziono jednostki")
    # Odczyt tej samej jednostki przed sprawdzeniem okresu umożliwia serializację
    # zapisów w PostgreSQL; ograniczenie sprawdzamy także w formularzu.
    s.get(Jednostka, id_jednostki, with_for_update=True)
    kolizja = s.scalar(
        select(LimitFinansowy.id_limitu).where(
            LimitFinansowy.id_jednostki == id_jednostki,
            LimitFinansowy.obowiazuje_od <= dane.obowiazuje_do,
            LimitFinansowy.obowiazuje_do >= dane.obowiazuje_od,
        )
    )
    if kolizja is not None:
        raise HTTPException(409, "Limit tej jednostki obowiązuje już w części wskazanego okresu")
    limit = LimitFinansowy(id_jednostki=id_jednostki, **dane.model_dump())
    s.add(limit)
    try:
        s.flush()
    except IntegrityError as exc:
        s.rollback()
        raise HTTPException(409, "Nie udało się zapisać limitu") from exc
    return limit


@router.get("", response_model=list[LimitOut])
def lista_limitow(
    id_jednostki: str,
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(uzytkownik_sesji),
):
    wymagaj_dostepu_do_limitow(operator, id_jednostki)
    return limity_jednostki(s, id_jednostki)


@router.post("", response_model=LimitOut, status_code=201)
def dodaj_limit(
    id_jednostki: str,
    dane: LimitIn,
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(uzytkownik_sesji),
):
    wymagaj_dostepu_do_limitow(operator, id_jednostki, zapis=True)
    return zarejestruj_limit(s, id_jednostki, dane)
