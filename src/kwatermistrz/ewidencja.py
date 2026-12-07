"""Kontrola duplikatów przy rejestracji, także dla wcześniej nadanych identyfikatorów."""

from sqlalchemy import false, select, text, update
from sqlalchemy.orm import InstrumentedAttribute, Session


def identyfikator_zajety(s: Session, pole: InstrumentedAttribute[str], identyfikator: str) -> bool:
    # Blokada do końca transakcji obejmuje również sprawdzenie nazwy i miejscowości
    # jednostki. Równoległy zapis musi zobaczyć rekord dodany przez pierwszą sesję.
    model = pole.class_
    if s.get_bind().dialect.name == "postgresql":
        s.execute(text(f"LOCK TABLE {model.__tablename__} IN SHARE ROW EXCLUSIVE MODE"))
    else:
        # W SQLite instrukcja zapisu rezerwuje bazę, nawet gdy nie zmienia wierszy.
        s.execute(update(model).where(false()).values({pole: pole}))

    klucz = identyfikator.casefold()
    return any(zapisany.casefold() == klucz for zapisany in s.scalars(select(pole)))
