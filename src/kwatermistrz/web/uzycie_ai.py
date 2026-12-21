"""Ekran administratora z dziennym użyciem i kosztem modelu AI (S22IT1S0P2-213)."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from ..api.zaleznosci import get_sesja
from ..config import settings
from ..models import Zolnierz
from ..uprawnienia import Operacja, wymagaj
from ..uzycie_ai import statystyki_dzienne
from .strony import biezacy_uzytkownik, strona

router = APIRouter(prefix="/app/uzycie-ai", include_in_schema=False)


def czytelnik(uzytkownik: Zolnierz = Depends(biezacy_uzytkownik)) -> Zolnierz:
    wymagaj(uzytkownik, Operacja.UZYCIE_AI_PODGLAD, komunikat="Użycie modelu AI ogląda administrator")
    return uzytkownik


@router.get("", response_class=HTMLResponse)
def lista(
    request: Request,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(czytelnik),
):
    return strona(
        request,
        s,
        "uzycie_ai.html",
        uzytkownik,
        statystyki=statystyki_dzienne(s),
        limit=settings.dzienny_limit_wywolan_modelu,
        koszt_za_milion=settings.koszt_modelu_za_milion_tokenow,
    )
