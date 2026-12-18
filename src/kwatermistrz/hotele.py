"""Dodawanie wycen LiteAPI do delegacji bez zamawiania pobytu."""

import hashlib
import hmac
import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import teraz
from .liteapi import Oferta
from .models import Delegacja, ObiektZakwaterowania, StatusRezerwacji, Zakwaterowanie


def _podpis(d: Delegacja, dane: str) -> str:
    kontekst = json.dumps(["LiteAPI", d.id_delegacji, d.id_zolnierza, dane])
    return hmac.new(settings.session_secret.get_secret_value().encode(), kontekst.encode(), hashlib.sha256).hexdigest()


def podpisz(d: Delegacja, oferta: Oferta) -> str:
    dane = urlsafe_b64encode(oferta.model_dump_json().encode()).decode()
    return f"{dane}.{_podpis(d, dane)}"


def odczytaj(d: Delegacja, token: str) -> Oferta:
    dane, _, podpis = token.partition(".")
    if not podpis.isascii() or not hmac.compare_digest(_podpis(d, dane), podpis):
        raise HTTPException(422, "Nieprawidłowa oferta. Wyszukaj hotel ponownie.")
    oferta = Oferta.model_validate_json(urlsafe_b64decode(dane))
    if teraz() - oferta.pobrano > timedelta(minutes=15):
        raise HTTPException(409, "Wycena wygasła. Wyszukaj hotel ponownie.")
    return oferta


def dodaj_propozycje(s: Session, d: Delegacja, oferta: Oferta) -> Zakwaterowanie:
    istniejace = s.scalars(
        select(Zakwaterowanie).where(
            Zakwaterowanie.id_delegacji == d.id_delegacji,
            Zakwaterowanie.status == StatusRezerwacji.PROPOZYCJA,
            Zakwaterowanie.data_od == oferta.od,
            Zakwaterowanie.data_do == oferta.do,
        )
    )
    if any(z.oferta_liteapi and z.oferta_liteapi["hotel"] == oferta.hotel for z in istniejace):
        raise HTTPException(409, "Ten hotel jest już w propozycjach na wybrany termin.")
    obiekt = ObiektZakwaterowania(
        id_obiektu=uuid4().hex[:20],
        nazwa=oferta.nazwa,
        rodzaj="LiteAPI",
        miejscowosc=oferta.miasto,
        cena_za_dobe=oferta.cena,
    )
    s.add(obiekt)
    s.flush()
    z = Zakwaterowanie(
        id_delegacji=d.id_delegacji,
        id_obiektu=obiekt.id_obiektu,
        data_od=oferta.od,
        data_do=oferta.do,
        cena_za_dobe=oferta.cena,
        koszt_calkowity=oferta.suma,
        status=StatusRezerwacji.PROPOZYCJA,
        wymaga_odstepstwa=oferta.ponad_limit,
        oferta_liteapi={"hotel": oferta.hotel, "adres": oferta.adres, "pobrano": oferta.pobrano.isoformat()},
    )
    s.add(z)
    s.flush()
    return z
