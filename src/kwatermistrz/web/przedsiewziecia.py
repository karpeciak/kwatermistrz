"""Ekran rejestracji, podsumowania i listy przedsięwzięć (S22IT1S0P2-124)."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..api.przedsiewziecia import PrzedsiewziecieIn, lista_przedsiewziec, wymagaj_operatora, zarejestruj_przedsiewziecie
from ..api.zaleznosci import chron_formularze, get_sesja, sprawdz_csrf
from ..models import Zolnierz
from .strony import biezacy_uzytkownik, strona

router = APIRouter(prefix="/app", include_in_schema=False, dependencies=[Depends(chron_formularze)])


def pola(nazwa: str, miejscowosc: str, data_rozpoczecia: str, data_zakonczenia: str, godzina_rozpoczecia: str):
    return dict(
        nazwa=nazwa,
        miejscowosc=miejscowosc,
        data_rozpoczecia=data_rozpoczecia,
        data_zakonczenia=data_zakonczenia,
        godzina_rozpoczecia=godzina_rozpoczecia or None,
    )


def widok(request: Request, s: Session, operator: Zolnierz, status: int = 200, **kontekst):
    odp = strona(
        request,
        s,
        "przedsiewziecia.html",
        operator,
        przedsiewziecia=lista_przedsiewziec(s),
        **kontekst,
    )
    odp.status_code = status
    return odp


@router.get("/przedsiewziecia", response_class=HTMLResponse)
def lista(
    request: Request,
    dodano: bool = False,
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(biezacy_uzytkownik),
):
    return widok(request, s, operator, dodano=dodano)


@router.post("/przedsiewziecia/podsumowanie", response_class=HTMLResponse)
def podsumowanie(
    request: Request,
    nazwa: str = Form(""),
    miejscowosc: str = Form(""),
    data_rozpoczecia: str = Form(""),
    data_zakonczenia: str = Form(""),
    godzina_rozpoczecia: str = Form(""),
    csrf: str = Form(""),
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(biezacy_uzytkownik),
):
    sprawdz_csrf(request, csrf)
    wymagaj_operatora(operator)
    wpisane = pola(nazwa, miejscowosc, data_rozpoczecia, data_zakonczenia, godzina_rozpoczecia)
    try:
        podglad = PrzedsiewziecieIn.model_validate(wpisane)
    except ValidationError:
        return widok(request, s, operator, status=422, wpisane=wpisane, blad="Uzupełnij wymagane pola i popraw okres.")
    return widok(request, s, operator, podglad=podglad, wpisane=wpisane)


@router.post("/przedsiewziecia", response_class=HTMLResponse)
def zapisz(
    request: Request,
    nazwa: str = Form(""),
    miejscowosc: str = Form(""),
    data_rozpoczecia: str = Form(""),
    data_zakonczenia: str = Form(""),
    godzina_rozpoczecia: str = Form(""),
    csrf: str = Form(""),
    s: Session = Depends(get_sesja),
    operator: Zolnierz = Depends(biezacy_uzytkownik),
):
    sprawdz_csrf(request, csrf)
    wymagaj_operatora(operator)
    wpisane = pola(nazwa, miejscowosc, data_rozpoczecia, data_zakonczenia, godzina_rozpoczecia)
    try:
        dane = PrzedsiewziecieIn.model_validate(wpisane)
        zarejestruj_przedsiewziecie(s, dane)
    except ValidationError:
        return widok(request, s, operator, status=422, wpisane=wpisane, blad="Uzupełnij wymagane pola i popraw okres.")
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return widok(request, s, operator, status=409, wpisane=wpisane, blad=str(exc.detail))
    return RedirectResponse("/app/przedsiewziecia?dodano=true", status_code=303)
