"""Ekran administratora: role użytkowników (S22IT1S0P2-181)."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..api.zaleznosci import chron_formularze, get_sesja
from ..models import Zolnierz
from ..role import BladRoli, nazwa_roli, zmien_role
from ..uprawnienia import NAZWY_ROL, Operacja, wymagaj
from ..zdarzenia import adres_ip
from .strony import biezacy_uzytkownik, strona


def administrator(uzytkownik: Zolnierz = Depends(biezacy_uzytkownik)) -> Zolnierz:
    wymagaj(uzytkownik, Operacja.ROLE_NADAWANIE, komunikat="Role nadaje administrator")
    return uzytkownik


router = APIRouter(prefix="/app/role", include_in_schema=False, dependencies=[Depends(chron_formularze)])


def widok(request: Request, s: Session, uzytkownik: Zolnierz, **kontekst):
    zolnierze = s.scalars(select(Zolnierz).order_by(Zolnierz.id_jednostki, Zolnierz.id_zolnierza)).all()
    return strona(request, s, "role.html", uzytkownik, zolnierze=zolnierze, nazwy_rol=NAZWY_ROL, **kontekst)


@router.get("", response_class=HTMLResponse)
def lista(
    request: Request,
    zmieniono: str | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(administrator),
):
    z = s.get(Zolnierz, zmieniono) if zmieniono else None
    komunikat = f"Zapisano. {z.stopien} {z.imie_nazwisko} – rola: {nazwa_roli(z.rola)}." if z else None
    return widok(request, s, uzytkownik, komunikat=komunikat)


@router.post("/{id_zolnierza}", response_class=HTMLResponse)
def zmien(
    id_zolnierza: str,
    request: Request,
    rola: str = Form(""),
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(administrator),
):
    z = s.get(Zolnierz, id_zolnierza)
    if z is None:
        raise HTTPException(404, "Nie znaleziono żołnierza")
    try:
        zmien_role(s, z, rola, id_operatora=uzytkownik.id_zolnierza, ip=adres_ip(request))
    except BladRoli as e:
        odpowiedz = widok(request, s, uzytkownik, blad=str(e))
        odpowiedz.status_code = 422
        return odpowiedz
    s.commit()
    return RedirectResponse(f"/app/role?zmieniono={z.id_zolnierza}", status_code=303)
