"""S22IT1S0P2-234. Wyłącznie wyszukiwanie i wycena pobytu jednej osoby."""

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator

from .config import settings
from .db import teraz
from .stawki import LIMIT_NOCLEGOWY


class NiedostepneHotele(Exception):
    pass


class Kryteria(BaseModel):
    miasto: str = Field(min_length=1, max_length=100)
    od: date
    do: date

    @model_validator(mode="after")
    def sprawdz_termin(self):
        if self.do <= self.od:
            raise ValueError("Wymeldowanie musi nastąpić po zameldowaniu.")
        return self


class Oferta(Kryteria):
    hotel: str = Field(min_length=1, max_length=200)
    nazwa: str = Field(min_length=1, max_length=200)
    adres: str = Field(min_length=1, max_length=500)
    suma: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    pobrano: datetime

    @property
    def cena(self) -> Decimal:
        return (self.suma / (self.do - self.od).days).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @property
    def ponad_limit(self) -> bool:
        return self.suma > LIMIT_NOCLEGOWY * (self.do - self.od).days


def _ceny(pokoje):
    for pokoj in pokoje:
        kwoty = [pokoj.get("offerRetailRate")]
        if not kwoty[0]:
            for taryfa in pokoj.get("rates", []):
                kwoty.extend(taryfa.get("retailRate", {}).get("total", []))
        for kwota in kwoty:
            if isinstance(kwota, dict) and kwota.get("currency") == "PLN":
                cena = Decimal(str(kwota["amount"]))
                if cena.is_finite() and 0 < cena < 100_000_000:
                    yield cena.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _dane(odpowiedz: httpx.Response) -> list:
    dane = odpowiedz.raise_for_status().json()["data"]
    if not isinstance(dane, list):
        raise NiedostepneHotele
    return dane


def szukaj(k: Kryteria, *, transport: httpx.BaseTransport | None = None) -> list[Oferta]:
    klucz = settings.klucz_api_liteapi
    if not klucz or not klucz.get_secret_value().startswith("sand_"):
        raise NiedostepneHotele
    try:
        with httpx.Client(
            base_url="https://api.liteapi.travel/v3.0",
            headers={"X-API-Key": klucz.get_secret_value()},
            timeout=10,
            transport=transport,
        ) as http:
            lista = _dane(http.get("/data/hotels", params={"countryCode": "PL", "cityName": k.miasto, "limit": 20}))
            hotele = {h["id"]: h for h in lista if h.get("id") and h.get("name") and h.get("address")}
            if not hotele:
                return []
            ceny = _dane(
                http.post(
                    "/hotels/rates",
                    json={
                        "hotelIds": list(hotele),
                        "checkin": k.od.isoformat(),
                        "checkout": k.do.isoformat(),
                        "currency": "PLN",
                        "guestNationality": "PL",
                        "occupancies": [{"adults": 1}],
                    },
                )
            )
        oferty = []
        pobrano = teraz()
        for wynik in ceny:
            hotel = hotele.get(wynik["hotelId"])
            if not hotel:
                continue
            suma = min(_ceny(wynik["roomTypes"]), default=None)
            if suma:
                try:
                    oferty.append(
                        Oferta(
                            **k.model_dump(),
                            hotel=hotel["id"],
                            nazwa=hotel["name"],
                            adres=hotel["address"],
                            suma=suma,
                            pobrano=pobrano,
                        )
                    )
                except ValidationError:
                    continue
        return sorted(oferty, key=lambda oferta: oferta.suma)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError, UnicodeError):
        # Nie przekazujemy dalej treści odpowiedzi ani nagłówków dostawcy.
        raise NiedostepneHotele from None
