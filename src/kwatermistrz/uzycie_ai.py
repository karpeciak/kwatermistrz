"""Dzienne, pozbawione danych osobowych statystyki użycia modelu AI (S22IT1S0P2-213)."""

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .models import UzycieModeluAI


def statystyki_dzienne(s: Session):
    u = UzycieModeluAI
    return s.execute(
        select(
            u.dzien.label("dzien"),
            func.count(u.id_uzycia).label("wywolania"),
            func.coalesce(func.sum(u.tokeny), 0).label("tokeny"),
            func.coalesce(func.sum(u.koszt), 0).label("koszt"),
            func.sum(case((u.status == "błąd", 1), else_=0)).label("bledy"),
        )
        .group_by(u.dzien)
        .order_by(u.dzien.desc())
    ).all()
