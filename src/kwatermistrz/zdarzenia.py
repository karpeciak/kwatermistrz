"""Zapis zdarzeń bezpieczeństwa: odmowa dostępu i zmiana roli (S22IT1S0P2-181).

Przeglądanie zdarzeń i pozostałe rodzaje (logowania, blokady, zmiany haseł) dochodzą w S22IT1S0P2-194.
W `szczegoly` nie zapisujemy haseł, tokenów ani parametrów adresu.
"""

from fastapi import Request
from sqlalchemy.orm import Session

from .models import ZdarzenieBezpieczenstwa

ODMOWA_DOSTEPU = "odmowa dostępu"
ZMIANA_ROLI = "zmiana roli"


def adres_ip(request: Request) -> str | None:
    """Adres klienta. W Azure dopisuje go ingress – na końcu nagłówka, wcześniejsze wpisy może podać sam klient."""
    przekazane = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return (przekazane or (request.client.host if request.client else ""))[:45] or None


def zapisz_zdarzenie(
    s: Session, rodzaj: str, *, id_uzytkownika: str | None, szczegoly: str, ip: str | None = None
) -> ZdarzenieBezpieczenstwa:
    zdarzenie = ZdarzenieBezpieczenstwa(rodzaj=rodzaj, id_uzytkownika=id_uzytkownika, szczegoly=szczegoly, adres_ip=ip)
    s.add(zdarzenie)
    s.flush()
    return zdarzenie
