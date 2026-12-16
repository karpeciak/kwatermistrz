"""Rejestracja przedsięwzięć służbowych (S22IT1S0P2-122, -123)."""

from datetime import date, time
from unicodedata import normalize
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import teraz_lokalnie
from ..models import Przedsiewziecie, Zolnierz
from ..uprawnienia import BRAK_REJESTRACJI, Operacja, wymagaj
from .zaleznosci import chron_formularze, get_sesja, uzytkownik_sesji

router = APIRouter(
    prefix="/przedsiewziecia",
    tags=["Przedsięwzięcia"],
    dependencies=[Depends(uzytkownik_sesji), Depends(chron_formularze)],
)


class PrzedsiewziecieDane(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    nazwa: str = Field(min_length=1, max_length=200)
    miejscowosc: str = Field(min_length=1, max_length=100)
    data_rozpoczecia: date
    data_zakonczenia: date
    godzina_rozpoczecia: time | None = None


class PrzedsiewziecieIn(PrzedsiewziecieDane):
    @model_validator(mode="after")
    def okres(self):
        if self.data_rozpoczecia < teraz_lokalnie().date():
            raise ValueError("Data rozpoczęcia nie może być w przeszłości")
        if self.data_zakonczenia < self.data_rozpoczecia:
            raise ValueError("Data zakończenia nie może poprzedzać daty rozpoczęcia")
        return self


class PrzedsiewziecieOut(PrzedsiewziecieDane):
    model_config = ConfigDict(from_attributes=True)

    id_przedsiewziecia: str


def wymagaj_operatora(operator: Zolnierz) -> None:
    wymagaj(operator, Operacja.PRZEDSIEWZIECIA_REJESTRACJA, komunikat=BRAK_REJESTRACJI)


def lista_przedsiewziec(s: Session) -> list[Przedsiewziecie]:
    return list(s.scalars(select(Przedsiewziecie).order_by(Przedsiewziecie.data_rozpoczecia, Przedsiewziecie.nazwa)))


def zarejestruj_przedsiewziecie(s: Session, dane: PrzedsiewziecieIn) -> Przedsiewziecie:
    # Ta sama nazwa, miejscowość i początek szkolenia oznaczają to samo
    # przedsięwzięcie, nawet gdy omyłkowo podano inny koniec.
    def klucz(wartosc: str) -> str:
        return normalize("NFC", wartosc).casefold()

    kandydaci = s.scalars(select(Przedsiewziecie).where(Przedsiewziecie.data_rozpoczecia == dane.data_rozpoczecia))
    duplikat = next(
        (
            p.id_przedsiewziecia
            for p in kandydaci
            if klucz(p.nazwa) == klucz(dane.nazwa) and klucz(p.miejscowosc) == klucz(dane.miejscowosc)
        ),
        None,
    )
    if duplikat is not None:
        raise HTTPException(409, f"Podobne przedsięwzięcie już istnieje: {duplikat}")

    przedsiewziecie = Przedsiewziecie(id_przedsiewziecia=f"PRZ-{uuid4().hex[:12].upper()}", **dane.model_dump())
    s.add(przedsiewziecie)
    try:
        s.flush()
    except IntegrityError as exc:
        s.rollback()
        raise HTTPException(409, "Nie udało się zarejestrować przedsięwzięcia") from exc
    return przedsiewziecie


@router.get("", response_model=list[PrzedsiewziecieOut])
def pobierz_liste(s: Session = Depends(get_sesja)):
    return lista_przedsiewziec(s)


@router.post("", response_model=PrzedsiewziecieOut, status_code=201)
def dodaj(
    dane: PrzedsiewziecieIn,
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(uzytkownik_sesji),
):
    wymagaj_operatora(operator)
    return zarejestruj_przedsiewziecie(s, dane)
