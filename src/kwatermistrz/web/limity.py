"""Formularz i lista limitów finansowych jednostki (S22IT1S0P2-119)."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..api.limity import LimitIn, limity_jednostki, zarejestruj_limit
from ..api.zaleznosci import chron_formularze, get_sesja, sprawdz_csrf, wymagaj_uprawnienia_do_rejestracji
from ..models import Jednostka, Zolnierz
from .strony import biezacy_uzytkownik, strona

router = APIRouter(prefix="/app", include_in_schema=False, dependencies=[Depends(chron_formularze)])


def widok(request: Request, s: Session, operator: Zolnierz, id_jednostki: str, **kontekst):
    wymagaj_uprawnienia_do_rejestracji(operator, "kwatermistrz")
    jednostka = s.get(Jednostka, id_jednostki)
    if jednostka is None:
        raise HTTPException(404, "Nie znaleziono jednostki")
    return strona(
        request,
        s,
        "limity.html",
        operator,
        jednostka=jednostka,
        limity=limity_jednostki(s, id_jednostki),
        **kontekst,
    )


@router.get("/jednostki/{id_jednostki}/limity", response_class=HTMLResponse)
def pokaz_limity(
    request: Request,
    id_jednostki: str,
    dodano: bool = False,
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(biezacy_uzytkownik),
):
    return widok(request, s, operator, id_jednostki, dodano=dodano)


@router.post("/jednostki/{id_jednostki}/limity", response_class=HTMLResponse)
def formularz_limitu(
    request: Request,
    id_jednostki: str,
    csrf: str = Form(""),
    kwota: str = Form(""),
    obowiazuje_od: str = Form(""),
    obowiazuje_do: str = Form(""),
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(biezacy_uzytkownik),
):
    sprawdz_csrf(request, csrf)
    wymagaj_uprawnienia_do_rejestracji(operator, "kwatermistrz")
    wpisane = {"kwota": kwota, "obowiazuje_od": obowiazuje_od, "obowiazuje_do": obowiazuje_do}
    try:
        dane = LimitIn.model_validate(wpisane)
        zarejestruj_limit(s, id_jednostki, dane)
    except ValidationError as exc:
        blad = exc.errors()[0]
        pole = blad["loc"][0] if blad["loc"] else "okres"
        przyczyna = {
            "kwota": "Podaj kwotę większą od zera, najwyżej 2 miejsca po przecinku.",
            "obowiazuje_od": "Podaj poprawną datę początku.",
            "obowiazuje_do": "Podaj poprawną datę końca.",
            "okres": "Data końca nie może poprzedzać daty początku.",
        }
        odpowiedz = widok(request, s, operator, id_jednostki, blad=przyczyna[pole], wpisane=wpisane)
        odpowiedz.status_code = 422
        return odpowiedz
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        odpowiedz = widok(request, s, operator, id_jednostki, blad=str(exc.detail), wpisane=wpisane)
        odpowiedz.status_code = 409
        return odpowiedz
    return RedirectResponse(f"/app/jednostki/{id_jednostki}/limity?dodano=true", status_code=303)
