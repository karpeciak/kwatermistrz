"""Ekran administratora: dziennik zdarzeń bezpieczeństwa (S22IT1S0P2-194)."""

from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..api.zaleznosci import get_sesja
from ..models import Zolnierz
from ..uprawnienia import Operacja, wymagaj
from ..zdarzenia import znajdz_zdarzenia
from .strony import biezacy_uzytkownik, strona

NA_STRONIE = 50

router = APIRouter(prefix="/app/dziennik", include_in_schema=False)


def czytelnik(uzytkownik: Zolnierz = Depends(biezacy_uzytkownik)) -> Zolnierz:
    wymagaj(uzytkownik, Operacja.DZIENNIK_PODGLAD, komunikat="Dziennik zdarzeń ogląda administrator")
    return uzytkownik


@router.get("", response_class=HTMLResponse)
def lista(
    request: Request,
    osoba: str = "",
    od: str = "",
    do: str = "",
    nr: int = Query(1, ge=1, le=100_000),
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(czytelnik),
):
    blad, zdarzenia = None, []
    try:
        dzien_od = date.fromisoformat(od) if od else None
        dzien_do = date.fromisoformat(do) if do else None
        if dzien_od and dzien_do and dzien_od > dzien_do:
            blad = "Data „od” nie może być późniejsza niż data „do”."
        else:
            # Jeden wiersz więcej mówi, czy jest następna strona
            zdarzenia = znajdz_zdarzenia(
                s, id_uzytkownika=osoba, od=dzien_od, do=dzien_do, limit=NA_STRONIE + 1, pomin=(nr - 1) * NA_STRONIE
            )
    except (ValueError, OverflowError):
        blad = "Podaj poprawną datę."
    zolnierze = s.scalars(select(Zolnierz).order_by(Zolnierz.id_zolnierza)).all()
    odpowiedz = strona(
        request,
        s,
        "dziennik.html",
        uzytkownik,
        blad=blad,
        zdarzenia=zdarzenia[:NA_STRONIE],
        zolnierze=zolnierze,
        nazwiska={z.id_zolnierza: f"{z.stopien} {z.imie_nazwisko}" for z in zolnierze},
        filtry={"osoba": osoba, "od": od, "do": do},
        zapytanie=urlencode({"osoba": osoba, "od": od, "do": do}),
        nr=nr,
        nastepna=len(zdarzenia) > NA_STRONIE,
    )
    if blad:
        odpowiedz.status_code = 422
    return odpowiedz
