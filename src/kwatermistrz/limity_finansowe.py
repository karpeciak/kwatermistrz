"""Wybór limitu jednostki dla dnia wyjazdu; niezależny od limitu noclegowego."""

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Delegacja, Jednostka, LimitFinansowy, Rozliczenie, StatusRozliczenia, Zolnierz
from .stawki import szacuj_koszt


def limit_na_dzien(s: Session, jednostka: Jednostka, dzien: date | None) -> LimitFinansowy | None:
    if dzien is None:
        return None
    return s.scalar(
        select(LimitFinansowy).where(
            LimitFinansowy.id_jednostki == jednostka.id_jednostki,
            LimitFinansowy.obowiazuje_od <= dzien,
            LimitFinansowy.obowiazuje_do >= dzien,
        )
    )


def budzet_i_wykorzystanie(s: Session, jednostka: Jednostka, dzien: date | None) -> tuple[Decimal, Decimal]:
    """Zwraca parę z ograniczenia dającego mniejszą kwotę dostępną.

    Poza okresem limitu zachowuje historyczne liczniki budżetu jednostki.
    W obrębie limitu porównuje budżet całej jednostki z limitem okresowym,
    który uwzględnia zaangażowanie zatwierdzonych delegacji oraz rzeczywiste
    wydatki z zatwierdzonych rozliczeń w jego okresie.
    """
    budzet = jednostka.budzet_delegacji or Decimal("0")
    wykorzystany_globalnie = (jednostka.budzet_wykorzystany or Decimal("0")) + (
        jednostka.budzet_wydatkowany or Decimal("0")
    )
    limit = limit_na_dzien(s, jednostka, dzien)
    if limit is None:
        return budzet, wykorzystany_globalnie

    wpisy = s.execute(
        select(Delegacja, Rozliczenie)
        .join(Zolnierz, Delegacja.id_zolnierza == Zolnierz.id_zolnierza)
        .outerjoin(Rozliczenie, Rozliczenie.id_delegacji == Delegacja.id_delegacji)
        .where(
            Delegacja.decyzja == "Zgoda",
            Delegacja.data_wyjazdu >= limit.obowiazuje_od,
            Delegacja.data_wyjazdu <= limit.obowiazuje_do,
            (Delegacja.id_jednostki == jednostka.id_jednostki)
            | (Delegacja.id_jednostki.is_(None) & (Zolnierz.id_jednostki == jednostka.id_jednostki)),
        )
    )
    wykorzystany = Decimal("0")
    for delegacja, rozliczenie in wpisy:
        if rozliczenie is not None and rozliczenie.status != StatusRozliczenia.W_PRZYGOTOWANIU:
            wykorzystany += rozliczenie.kwota_naleznosci or Decimal("0")
        elif delegacja.szacowany_koszt is not None:
            wykorzystany += delegacja.szacowany_koszt
        else:
            wykorzystany += szacuj_koszt(
                delegacja.data_wyjazdu, delegacja.data_powrotu, delegacja.potrzeba_zakwaterowania
            ) or Decimal("0")
    if budzet - wykorzystany_globalnie <= limit.kwota - wykorzystany:
        return budzet, wykorzystany_globalnie
    return limit.kwota, wykorzystany


def budzet_na_dzien(s: Session, jednostka: Jednostka, dzien: date | None) -> Decimal:
    """Nieograniczona historią jednostka korzysta z dotychczasowego budżetu.

    Limit obowiązujący w dniu wyjazdu ogranicza budżet jednostki. Dane
    historyczne bez nowego limitu nadal można zatwierdzać.
    """
    return budzet_i_wykorzystanie(s, jednostka, dzien)[0]
