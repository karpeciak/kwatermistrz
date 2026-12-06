"""Rejestracja przedsięwzięć służbowych (S22IT1S0P2-122, -123)."""

from datetime import date, time
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import Przedsiewziecie, Zolnierz
from ..normalizacja import klucz_zlozony
from .zaleznosci import chron_formularze, get_sesja, uzytkownik_sesji, wymagaj_uprawnienia_do_rejestracji

router = APIRouter(
    prefix="/przedsiewziecia",
    tags=["Przedsięwzięcia"],
    dependencies=[Depends(uzytkownik_sesji), Depends(chron_formularze)],
)


class PrzedsiewziecieIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    nazwa: str = Field(min_length=1, max_length=200)
    miejscowosc: str = Field(min_length=1, max_length=100)
    data_rozpoczecia: date
    data_zakonczenia: date
    godzina_rozpoczecia: time | None = None

    @model_validator(mode="after")
    def okres(self):
        if self.data_zakonczenia < self.data_rozpoczecia:
            raise ValueError("Data zakończenia nie może poprzedzać daty rozpoczęcia")
        return self


class PrzedsiewziecieOut(PrzedsiewziecieIn):
    model_config = ConfigDict(from_attributes=True)

    id_przedsiewziecia: str


def wymagaj_operatora(operator: Zolnierz) -> None:
    wymagaj_uprawnienia_do_rejestracji(operator, "kwatermistrz")


def lista_przedsiewziec(s: Session) -> list[Przedsiewziecie]:
    return list(s.scalars(select(Przedsiewziecie).order_by(Przedsiewziecie.data_rozpoczecia, Przedsiewziecie.nazwa)))


def zarejestruj_przedsiewziecie(s: Session, dane: PrzedsiewziecieIn) -> Przedsiewziecie:
    # Ta sama nazwa, miejscowość i początek szkolenia oznaczają to samo
    # przedsięwzięcie, nawet gdy omyłkowo podano inny koniec.
    klucz_nazwy = klucz_zlozony(dane.nazwa, dane.miejscowosc)
    duplikat = s.scalar(
        select(Przedsiewziecie.id_przedsiewziecia).where(
            Przedsiewziecie.klucz_nazwy == klucz_nazwy,
            Przedsiewziecie.data_rozpoczecia == dane.data_rozpoczecia,
        )
    )
    if duplikat is not None:
        raise HTTPException(409, f"Podobne przedsięwzięcie już istnieje: {duplikat}")

    przedsiewziecie = Przedsiewziecie(
        id_przedsiewziecia=f"PRZ-{uuid4().hex[:12].upper()}",
        klucz_nazwy=klucz_nazwy,
        **dane.model_dump(),
    )
    s.add(przedsiewziecie)
    try:
        s.flush()
    except IntegrityError as exc:
        s.rollback()
        duplikat = s.scalar(
            select(Przedsiewziecie.id_przedsiewziecia).where(
                Przedsiewziecie.klucz_nazwy == klucz_nazwy,
                Przedsiewziecie.data_rozpoczecia == dane.data_rozpoczecia,
            )
        )
        if duplikat is not None:
            raise HTTPException(409, f"Podobne przedsięwzięcie już istnieje: {duplikat}") from exc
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
