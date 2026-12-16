"""Rozliczenia przekazane do komórki finansowej – podgląd dla księgowego (S22IT1S0P2-181)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..api.zaleznosci import get_sesja
from ..models import Delegacja, Rozliczenie, StatusRozliczenia, Zolnierz
from ..uprawnienia import OdmowaDostepu, Operacja, wymagaj
from .strony import biezacy_uzytkownik, strona, szczegoly_rozliczenia

router = APIRouter(prefix="/app/rozliczenia", include_in_schema=False)

PRZEKAZANE = (StatusRozliczenia.PRZEKAZANE, StatusRozliczenia.PRZEKAZANE_Z_ZASTRZEZENIAMI)


def przekazane_rozliczenia(s: Session, id_jednostki: str) -> list[tuple[Rozliczenie, Delegacja, Zolnierz]]:
    """Jednostka z chwili delegacji; starsze delegacje bez niej – bieżąca jednostka żołnierza."""
    return [
        tuple(w)
        for w in s.execute(
            select(Rozliczenie, Delegacja, Zolnierz)
            .join(Delegacja, Delegacja.id_delegacji == Rozliczenie.id_delegacji)
            .join(Zolnierz, Zolnierz.id_zolnierza == Delegacja.id_zolnierza)
            .where(
                Rozliczenie.status.in_(PRZEKAZANE),
                func.coalesce(Delegacja.id_jednostki, Zolnierz.id_jednostki) == id_jednostki,
            )
            .order_by(Rozliczenie.data_przekazania.desc(), Rozliczenie.id_rozliczenia.desc())
        )
    ]


def ksiegowy(uzytkownik: Zolnierz = Depends(biezacy_uzytkownik)) -> Zolnierz:
    wymagaj(
        uzytkownik,
        Operacja.ROZLICZENIA_PRZEKAZANE,
        uzytkownik.id_jednostki,
        "Przekazane rozliczenia ogląda księgowy",
    )
    return uzytkownik


@router.get("", response_class=HTMLResponse)
def lista(request: Request, s: Session = Depends(get_sesja), uzytkownik: Zolnierz = Depends(ksiegowy)):
    return strona(
        request,
        s,
        "rozliczenia_przekazane.html",
        uzytkownik,
        rozliczenia=przekazane_rozliczenia(s, uzytkownik.id_jednostki),
    )


@router.get("/{id_delegacji}", response_class=HTMLResponse)
def podglad(
    id_delegacji: str, request: Request, s: Session = Depends(get_sesja), uzytkownik: Zolnierz = Depends(ksiegowy)
):
    for _, d, delegowany in przekazane_rozliczenia(s, uzytkownik.id_jednostki):
        if d.id_delegacji == id_delegacji:
            return strona(
                request, s, "rozliczenie.html", uzytkownik, **szczegoly_rozliczenia(s, d), delegowany=delegowany
            )
    if s.get(Delegacja, id_delegacji) is None:
        raise HTTPException(404, "Nie znaleziono rozliczenia")
    raise OdmowaDostepu(404, "Nie znaleziono rozliczenia")
