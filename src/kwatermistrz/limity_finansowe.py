"""Wybór limitu jednostki dla dnia wyjazdu; niezależny od limitu noclegowego."""

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Jednostka, LimitFinansowy


def budzet_na_dzien(s: Session, jednostka: Jednostka, dzien: date | None) -> Decimal:
    """Nieograniczona historią jednostka korzysta z dotychczasowego budżetu.

    Limit obowiązujący w dniu wyjazdu ogranicza budżet jednostki. Dane
    historyczne bez nowego limitu nadal można zatwierdzać.
    """
    budzet = jednostka.budzet_delegacji or Decimal("0")
    if dzien is None:
        return budzet
    limit = s.scalar(
        select(LimitFinansowy.kwota).where(
            LimitFinansowy.id_jednostki == jednostka.id_jednostki,
            LimitFinansowy.obowiazuje_od <= dzien,
            LimitFinansowy.obowiazuje_do >= dzien,
        )
    )
    return min(budzet, limit) if limit is not None else budzet
