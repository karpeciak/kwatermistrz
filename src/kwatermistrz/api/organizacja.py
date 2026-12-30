"""Organizacja wyjazdu – S22IT1S0P2-38 (polecenie wyjazdu), -27 (wybór wariantu podróży), -39 (zakwaterowanie).

Zrobione:
- S22IT1S0P2-38: `GET /delegacje/{id}/polecenie` – polecenie wyjazdu dla delegowanego (`PolecenieWyjazdu`).
- S22IT1S0P2-39: `GET /delegacje/{id}/zakwaterowanie` – propozycje obiektów (koszt, czas dojazdu),
  `POST /delegacje/{id}/wybor-zakwaterowania` – wybór obiektu (z uzasadnieniem przy odstępstwie)
  → komunikat `Typ.WYBOR_ZAKWATEROWANIA`.

- S22IT1S0P2-27: `GET /delegacje/{id}/warianty-podrozy` – propozycje z rekomendacją (`Przejazd`, status propozycja),
  `POST /delegacje/{id}/wybor-podrozy` – wybór wariantu z przyczyną albo odrzucenie wszystkich
  → komunikat `Typ.WYBOR_TRANSPORTU`.
- S22IT1S0P2-17: `POST /delegacje/{id}/przejazdy/{id_przejazdu}/odwolanie` – komunikat przewoźnika o odwołaniu
  zarezerwowanego przejazdu → `Typ.ODWOLANIE_PRZEJAZDU`; `GET /delegacje/{id}/przejazdy-alternatywne` – propozycje
  zastępcze; `POST /delegacje/{id}/wybor-przejazdu-alternatywnego` – wybór albo odrzucenie wszystkich
  → `Typ.WYBOR_PRZEJAZDU_ALTERNATYWNEGO`.
- S22IT1S0P2-41: `POST /przedsiewziecia/{id}/termin` – organizator zmienia termin zadania → `Typ.ZMIANA_TERMINU`
  dla każdej zaplanowanej delegacji; `GET /delegacje/{id}/nowy-plan` – porównanie dotychczasowego i nowego planu;
  `POST /delegacje/{id}/decyzja-nowego-planu` – potwierdzenie albo brak możliwości udziału
  → `Typ.DECYZJA_NOWEGO_PLANU`.
- S22IT1S0P2-40: `POST /delegacje/{id}/wybor-obiektu` – wybór obiektu z katalogu z kontrolą limitu noclegowego
  → `Typ.WYBOR_OBIEKTU`; `POST /delegacje/{id}/decyzja-odstepstwa` – przełożony zgadza się na odstępstwo od limitu
  albo odmawia → `Typ.DECYZJA_ODSTEPSTWA`.
- S22IT1S0P2-42: `GET /delegacje/{id}/zlecenie-transportu` – stan opóźnionego zlecenia (ponowienia, przewidywany
  termin); `POST /delegacje/{id}/oczekiwanie-na-zlecenie` – oczekiwanie albo rezygnacja → `Typ.DECYZJA_OCZEKIWANIA`.
- S22IT1S0P2-15: `POST /delegacje/{id}/odrzucenie-zakwaterowania` – delegowany odrzuca wszystkie obiekty
  → `Typ.ODRZUCENIE_ZAKWATEROWANIA` (sprawa u osoby odpowiedzialnej).
- S22IT1S0P2-34: `POST /zmiany-uslug` – dostawca (przewoźnik, obiekt noclegowy) zgłasza zmianę usługi; system
  identyfikuje delegacje w trakcie realizacji → `Typ.ZMIANA_USLUGI` dla każdej; `GET /delegacje/{id}/zmiany-w-podrozy`
  – historia zmian z rozwiązaniami zastępczymi; `POST /delegacje/{id}/odpowiedz-na-zmiane` – akceptacja albo
  odrzucenie rozwiązania → `Typ.DECYZJA_ZMIANY_USLUGI`.
- S22IT1S0P2-239: `POST /delegacje/{id}/odleglosc` – ponowne wyznaczenie odległości trasy (usługa mapowa) albo liczba
  km wpisana ręcznie, gdy usługa była niedostępna (scenariusz 2a).
- S22IT1S0P2-229: `GET /delegacje/{id}/polaczenia-kolejowe` – połączenia z rozkładu PKP PLK dla kierunku
  (propozycja stacji i daty z delegacji), `POST /delegacje/{id}/polaczenia-kolejowe` – dodanie wybranego połączenia
  z ceną biletu jako wariantu podróży → `Typ.PROPOZYCJA_TRANSPORTU` (źródło „rozkład PKP PLK”, bez zakupu biletu).
"""

from datetime import date, time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.limit_noclegu import (
    ZAJETE,
    katalog_obiektow,
    noclegi,
    propozycje_w_limicie,
    przelozony,
    wniosek_o_odstepstwo,
)
from ..agents.opoznienia import W_TOKU, zlecenie_transportu
from ..agents.zmiana_przejazdu import ETAPY_PRZED_PODROZA, przejazdy_alternatywne
from ..agents.zmiana_terminu import delegacje_przedsiewziecia, oczekujaca_zmiana, ostatnia_zmiana
from ..agents.zmiana_w_podrozy import (
    RODZAJE_ZDARZEN,
    USLUGI,
    aktualne_warianty,
    identyfikuj_delegacje,
    opis_uslugi,
    powod_wyboru,
    propozycja,
    przelozony_delegowanego,
    zmiany_uslug,
)
from ..audit import zapisz_operacje
from ..db import teraz
from ..koszty_przejazdu import przelicz_koszty
from ..messaging import Broker, Komunikat, Typ
from ..models import (
    ObiektZakwaterowania,
    Polaczenie,
    PolecenieWyjazdu,
    Przedsiewziecie,
    Przejazd,
    Status,
    StatusRezerwacji,
    StatusZmianyUslugi,
    Zakwaterowanie,
    Zolnierz,
)
from ..odleglosci import (
    OdlegloscNiedostepna,
    przejazdy_delegacji,
    ustaw_odleglosc_recznie,
    uzupelnij_odleglosci,
    wyznacz_odleglosc,
)
from ..podroze import (
    DOMYSLNA_OCENA_BEZPIECZENSTWA,
    DOMYSLNA_PUNKTUALNOSC,
    BladPodrozy,
    Kryterium,
    WariantPodrozyIn,
    WariantRozkladuIn,
    WyborPodrozy,
    granice_przejazdu,
    powod_blokady_przejazdu,
    poza_terminem_delegacji,
    sprawdz_decyzje,
    sprawdz_dodanie_wariantu,
    termin,
    trasa_delegacji,
    zestawienie,
)
from ..przynaleznosc import jednostka_delegacji
from ..rozklad_plk import ZRODLO, BladRozkladu, RozkladNiedostepny, szukaj_polaczen, znajdz_polaczenie
from ..uprawnienia import OdmowaDostepu, jest_delegowanym
from .integracje import uwierzytelnij_integracje, wymagaj_integracji
from .zaleznosci import (
    dostep_delegowanego,
    dostep_do_podrozy,
    get_broker,
    get_sesja,
    pobierz_delegacje,
    sprawdz_csrf,
    uzytkownik_sesji,
)

router = APIRouter(tags=["Organizacja wyjazdu"])


@router.get("/delegacje/{id_delegacji}/warianty-podrozy")
def warianty_podrozy(
    id_delegacji: str,
    kryterium: Kryterium = "standardowe",
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    return zestawienie(s, dostep_do_podrozy(s, id_delegacji, uzytkownik), kryterium)


async def przyjmij_wybor(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, wybor: WyborPodrozy, *, delegowany: bool = False
):
    d = dostep_do_podrozy(s, id_delegacji, u, zapis=not delegowany)
    if delegowany and not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, "Ten ekran jest przeznaczony dla delegowanego")
    try:
        sprawdz_decyzje(s, d, wybor)
    except BladPodrozy as e:
        raise HTTPException(409, str(e)) from e
    await broker.publikuj(
        Komunikat(
            typ=Typ.WYBOR_TRANSPORTU,
            id_delegacji=id_delegacji,
            dane={**wybor.model_dump(), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Decyzja przekazana do agenta transportu"}


async def przyjmij_wariant(s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, wariant: WariantPodrozyIn):
    d = dostep_do_podrozy(s, id_delegacji, u, zapis=True)
    try:
        sprawdz_dodanie_wariantu(s, d)
    except BladPodrozy as e:
        raise HTTPException(409, str(e)) from e
    await broker.publikuj(
        Komunikat(
            typ=Typ.PROPOZYCJA_TRANSPORTU,
            id_delegacji=id_delegacji,
            dane={**wariant.model_dump(mode="json"), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True}


@router.post("/delegacje/{id_delegacji}/warianty-podrozy", status_code=202)
async def dodaj_wariant_podrozy(
    id_delegacji: str,
    wariant: WariantPodrozyIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_wariant(s, broker, id_delegacji, uzytkownik, wariant)


@router.post("/delegacje/{id_delegacji}/wybor-podrozy", status_code=202)
async def wybor_podrozy(
    id_delegacji: str,
    wybor: WyborPodrozy,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    """Sesja z /app/logowanie; X-CSRF-Token z formularza strony podróży."""
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_wybor(s, broker, id_delegacji, uzytkownik, wybor)


# ---------------------------------------------------------------- S22IT1S0P2-229: rozkład PKP PLK


class PolaczenieKolejoweIn(BaseModel):
    """Wybrane połączenie z rozkładu: dane kursu serwer pobiera z rozkładu; dodający wskazuje tylko kurs.

    S22IT1S0P2-245: bez punktualności i oceny bezpieczeństwa – szacunek systemu, tylko do odczytu.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    klucz: UUID
    kierunek: Literal["Tam", "Powrót"]
    skad: str = Field(min_length=2, max_length=80)
    dokad: str = Field(min_length=2, max_length=80)
    data: date
    id_kursu: str = Field(pattern=r"^\d{1,10}-\d{1,10}$")
    # S22IT1S0P2-240: bez ceny biletu – koszt wylicza Agent Transportu z odległości trasy i stawki za km


def propozycja_wyszukiwania(s: Session, d, kierunek: str) -> dict:
    """Krok 2: stacje z miejscowości jednostki i miejsca przedsięwzięcia, data z delegacji."""
    skad, dokad = trasa_delegacji(s, d)
    if kierunek == "Powrót":
        skad, dokad = dokad, skad
    return {
        "kierunek": kierunek,
        "skad": skad,
        "dokad": dokad,
        "data": d.data_wyjazdu if kierunek == "Tam" else d.data_powrotu,
        "od_godziny": None,
    }


def delegacja_do_wyszukania(s: Session, id_delegacji: str, u: Zolnierz):
    """Delegowany albo osoba akceptująca; zatwierdzona delegacja bez zapisanej decyzji o podróży."""
    d = dostep_do_podrozy(s, id_delegacji, u)
    try:
        sprawdz_dodanie_wariantu(s, d)
    except BladPodrozy as e:
        raise HTTPException(409, str(e)) from e
    return d


def oznacz_polaczenia(s: Session, d, kierunek: str, polaczenia: list[dict]) -> dict:
    """Reguła z przeglądu PO: Tam – przyjazd nie po rozpoczęciu, Powrót – odjazd nie przed zakończeniem.

    Połączenia niespełniające reguły są widoczne, ale nie można ich dodać (`powod_blokady`). Przejazd poza datami
    delegacji jest dozwolony – `poza_terminem_delegacji` informuje, że czas podróży do należności liczymy z godzin
    wybranych przejazdów (S22IT1S0P2-242), więc ta doba zostanie uwzględniona.
    """
    granice = granice_przejazdu(s, d)
    for p in polaczenia:
        p["powod_blokady"] = powod_blokady_przejazdu(granice, kierunek, p["odjazd"], p["przyjazd"])
        p["zgodny_z_terminem"] = p["powod_blokady"] is None
        p["poza_terminem_delegacji"] = poza_terminem_delegacji(d, p["odjazd"].date())
    return granice


def wyszukaj_polaczenia(s: Session, d, kryteria: dict) -> dict:
    try:
        polaczenia = szukaj_polaczen(kryteria["skad"], kryteria["dokad"], kryteria["data"], kryteria["od_godziny"])
    except BladRozkladu as e:
        raise HTTPException(422, str(e)) from e
    except RozkladNiedostepny as e:
        raise HTTPException(503, str(e)) from e
    granica, opis = oznacz_polaczenia(s, d, kryteria["kierunek"], polaczenia)[kryteria["kierunek"]]
    return {
        "kryteria": kryteria,
        "termin_rozpoczecia": termin(s, d),
        "granica": {"moment": granica, "opis": opis},
        "termin_delegacji": {"od": d.data_wyjazdu, "do": d.data_powrotu},
        "zrodlo": ZRODLO,
        "polaczenia": polaczenia,
    }


@router.get("/delegacje/{id_delegacji}/polaczenia-kolejowe")
def polaczenia_kolejowe(
    id_delegacji: str,
    kierunek: Literal["Tam", "Powrót"] = "Tam",
    skad: str | None = None,
    dokad: str | None = None,
    data: date | None = None,
    od_godziny: time | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    """Połączenia bezpośrednie z rozkładu PKP PLK; brak parametru = propozycja z delegacji. Bez cen biletów."""
    d = delegacja_do_wyszukania(s, id_delegacji, uzytkownik)
    kryteria = propozycja_wyszukiwania(s, d, kierunek)
    kryteria |= {k: v for k, v in {"skad": skad, "dokad": dokad, "data": data, "od_godziny": od_godziny}.items() if v}
    return wyszukaj_polaczenia(s, d, kryteria)


async def przyjmij_polaczenie_kolejowe(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, wybor: PolaczenieKolejoweIn
) -> WariantRozkladuIn:
    d = delegacja_do_wyszukania(s, id_delegacji, u)
    try:
        p = znajdz_polaczenie(wybor.skad, wybor.dokad, wybor.data, wybor.id_kursu)
    except BladRozkladu as e:
        raise HTTPException(422, str(e)) from e
    except RozkladNiedostepny as e:
        raise HTTPException(503, str(e)) from e
    if p is None:
        raise HTTPException(409, "Tego połączenia nie ma już w rozkładzie dla podanych kryteriów. Wyszukaj ponownie.")
    oznacz_polaczenia(s, d, wybor.kierunek, [p])
    if p["powod_blokady"]:
        raise HTTPException(422, "Tego połączenia nie można dodać. " + p["powod_blokady"])
    opis_kursu = " ".join(filter(None, (p["numer_pociagu"], p["nazwa"])))
    uwaga_terminu = (
        f" Przejazd poza terminem delegacji ({d.data_wyjazdu:%d.%m.%Y}–{d.data_powrotu:%d.%m.%Y}) – "
        "rozliczenie liczy czas podróży z godzin wybranych przejazdów, więc ta doba zostanie uwzględniona."
        if p["poza_terminem_delegacji"]
        else ""
    )
    wariant = WariantRozkladuIn(
        klucz=wybor.klucz,
        kierunek=wybor.kierunek,
        przewoznik=p["przewoznik"][:100],
        srodek_transportu="kolej",
        godzina_odjazdu=p["odjazd"].time(),
        czas_min=p["czas_min"],
        liczba_przesiadek=0,
        punktualnosc=DOMYSLNA_PUNKTUALNOSC,
        ocena_bezpieczenstwa=DOMYSLNA_OCENA_BEZPIECZENSTWA,
        zrodlo=(
            f"Rozkład PKP PLK (Otwarte Dane Kolejowe): pociąg {opis_kursu}, "
            f"{p['stacja_odjazdu']} {p['odjazd']:%d.%m.%Y %H:%M} → {p['stacja_przyjazdu']} "
            f"{p['przyjazd']:%d.%m.%Y %H:%M}, bez przesiadek. Koszt wylicza system z odległości trasy i stawki "
            f"za km; punktualność i ocena bezpieczeństwa to szacunek systemu. Bilet nie jest kupowany ani rezerwowany."
            f"{uwaga_terminu}"
        )[:1000],
        zrodlo_rozkladu="PKP PLK",
        numer_kursu=p["numer_pociagu"][:40],
        data_przejazdu=p["odjazd"].date(),
        skad=p["stacja_odjazdu"][:100],
        dokad=p["stacja_przyjazdu"][:100],
    )
    await broker.publikuj(
        Komunikat(
            typ=Typ.PROPOZYCJA_TRANSPORTU,
            id_delegacji=id_delegacji,
            dane={**wariant.model_dump(mode="json"), "id_osoby": u.id_zolnierza},
        )
    )
    return wariant


@router.post("/delegacje/{id_delegacji}/polaczenia-kolejowe", status_code=202)
async def dodaj_polaczenie_kolejowe(
    id_delegacji: str,
    wybor: PolaczenieKolejoweIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    """Dodaje połączenie z rozkładu PKP PLK jako wariant podróży. Cena biletu od dodającego; bez zakupu biletu."""
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    wariant = await przyjmij_polaczenie_kolejowe(s, broker, id_delegacji, uzytkownik, wybor)
    return {"przyjeto": True, "id_polaczenia": wariant.id_polaczenia}


# ---------------------------------------------------------------- S22IT1S0P2-239: odległość trasy w km


class OdlegloscIn(BaseModel):
    """Brak `km` = ponów wyznaczenie z usługi mapowej; `km` = odległość wpisana ręcznie (scenariusz 2a)."""

    model_config = ConfigDict(extra="forbid")

    km: int | None = Field(None, ge=1, le=5000)


def aktualizuj_odleglosc(s: Session, id_delegacji: str, u: Zolnierz, km: int | None) -> dict:
    """Delegowany albo osoba akceptująca uzupełnia odległość wariantów – bez ponownego przygotowania wariantów."""
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not przejazdy_delegacji(s, d):
        raise HTTPException(409, "Delegacja nie ma jeszcze wariantów przejazdu.")
    if km is None:
        jednostka = jednostka_delegacji(s, d)
        if jednostka is None or not d.miejsce_docelowe:
            raise HTTPException(409, "Brak miejscowości jednostki lub miejsca delegacji.")
        try:
            odleglosc = wyznacz_odleglosc(s, jednostka.miejscowosc, d.miejsce_docelowe)
        except OdlegloscNiedostepna as e:
            raise HTTPException(503, f"{e} Spróbuj ponownie później albo wpisz liczbę km.") from e
        zmienione = uzupelnij_odleglosci(s, d, odleglosc)
        opis = f"Wyznaczono odległość: {odleglosc.opis}, zmieniono warianty: {zmienione}"
    else:
        zmienione = ustaw_odleglosc_recznie(s, d, km, u.id_zolnierza)
        opis = f"Odległość {km} km wpisana ręcznie przez {u.id_zolnierza}, warianty: {zmienione}"
    # S22IT1S0P2-240: nowa odległość = nowy koszt wariantów i ponowna rekomendacja
    koszty = przelicz_koszty(s, d)
    if koszty:
        opis += "; koszt: " + "; ".join(koszty)
        rekomendowane = {w["id_przejazdu"] for w in zestawienie(s, d)["warianty"] if w["rekomendowany"]}
        for r in przejazdy_delegacji(s, d):
            if r.status == StatusRezerwacji.PROPOZYCJA:
                r.rekomendowany = r.id_przejazdu in rekomendowane
    zapisz_operacje(
        s,
        id_korelacji=f"COR-{d.id_delegacji}",
        id_delegacji=d.id_delegacji,
        id_agenta="AG-04",
        etap=d.status,
        operacja="Uzupełnienie odległości trasy",
        wynik="Sukces",
        czas_trwania_ms=0,
        nr_proby=1,
        komunikat=opis,
        id_komunikatu=None,
    )
    s.commit()
    return {
        "zmienione": zmienione,
        "warianty": [(r.id_przejazdu, r.odleglosc_km) for r in przejazdy_delegacji(s, d)],
        "koszty": [(r.id_przejazdu, r.koszt_indywidualny) for r in przejazdy_delegacji(s, d)],
    }


@router.post("/delegacje/{id_delegacji}/odleglosc")
def uzupelnij_odleglosc(
    id_delegacji: str,
    dane: OdlegloscIn,
    request: Request,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    """Ponowne wyznaczenie odległości trasy albo liczba km wpisana ręcznie (S22IT1S0P2-239, scenariusz 2a)."""
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return aktualizuj_odleglosc(s, id_delegacji, uzytkownik, dane.km)


# ---------------------------------------------------------------- S22IT1S0P2-17: odwołanie przejazdu


class OdwolanieIn(BaseModel):
    """Komunikat przewoźnika o odwołaniu zarezerwowanego kursu."""

    przyczyna: str = Field(min_length=3, max_length=500)
    przewoznik: str | None = Field(None, max_length=100)


class WyborAlternatywyIn(BaseModel):
    id_przejazdu: int | None = Field(None, gt=0)
    odrzuc_wszystkie: bool = False
    uzasadnienie: str = Field("", max_length=500)

    @model_validator(mode="after")
    def sprawdz(self):
        if self.odrzuc_wszystkie:
            if self.id_przejazdu is not None:
                raise ValueError("Odrzucenie wszystkich nie może zawierać wybranego przejazdu")
            if not self.uzasadnienie.strip():
                raise ValueError("Podaj przyczynę odrzucenia wszystkich przejazdów alternatywnych")
        elif self.id_przejazdu is None:
            raise ValueError("Wybierz przejazd alternatywny")
        return self


@router.post("/delegacje/{id_delegacji}/przejazdy/{id_przejazdu}/odwolanie", status_code=202)
async def odwolanie_przejazdu(
    id_delegacji: str,
    id_przejazdu: int,
    odwolanie: OdwolanieIn,
    uprawnienia: set[str] = Depends(uwierzytelnij_integracje),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
):
    """Przewoźnik odwołuje zarezerwowany przejazd przed rozpoczęciem podróży (integracja symulowana).

    Agent Monitorujący zapisze odwołanie, przygotuje przejazdy alternatywne i powiadomi delegowanego.
    """
    wymagaj_integracji(uprawnienia, "transport")
    d = pobierz_delegacje(s, id_delegacji)
    r = s.get(Przejazd, id_przejazdu)
    if r is None or r.id_delegacji != id_delegacji:
        raise HTTPException(404, "Nie znaleziono przejazdu tej delegacji")
    if r.status != StatusRezerwacji.WYBRANA:
        raise HTTPException(409, "Odwołać można tylko zarezerwowany przejazd")
    if d.status not in ETAPY_PRZED_PODROZA or r.data_przejazdu < teraz().date():
        raise HTTPException(409, "Podróż już się rozpoczęła – zmianę obsługuje się w trakcie wyjazdu")
    przyczyna = odwolanie.przyczyna.strip()
    if odwolanie.przewoznik:
        przyczyna = f"{odwolanie.przewoznik.strip()}: {przyczyna}"
    await broker.publikuj(
        Komunikat(
            typ=Typ.ODWOLANIE_PRZEJAZDU,
            id_delegacji=id_delegacji,
            dane={"id_przejazdu": id_przejazdu, "przyczyna": przyczyna},
        )
    )
    return {"przyjeto": True, "komunikat": "Odwołanie przekazane do Agenta Monitorującego"}


def opis_alternatywy(s: Session, r: Przejazd) -> dict:
    p = s.get(Polaczenie, r.id_polaczenia) if r.id_polaczenia else None
    return {
        "id_przejazdu": r.id_przejazdu,
        "kierunek": r.kierunek,
        "data_przejazdu": r.data_przejazdu,
        "srodek_transportu": r.srodek_transportu,
        "przewoznik": p.przewoznik if p else None,
        "godzina_odjazdu": p.godzina_odjazdu if p else None,
        "godzina_przyjazdu": p.godzina_przyjazdu if p else None,
        "koszt": r.koszt,
        "rekomendowany": r.rekomendowany,
        "uzasadnienie": r.uzasadnienie,
    }


@router.get("/delegacje/{id_delegacji}/przejazdy-alternatywne")
def alternatywy_przejazdu(
    id_delegacji: str,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    d = dostep_do_podrozy(s, id_delegacji, uzytkownik)
    return [opis_alternatywy(s, r) for r in przejazdy_alternatywne(s, d)]


async def przyjmij_wybor_alternatywy(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, wybor: WyborAlternatywyIn
) -> dict:
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, "Przejazd alternatywny wybiera delegowany")
    propozycje = przejazdy_alternatywne(s, d)
    if not propozycje:
        raise HTTPException(409, "Brak przejazdów alternatywnych oczekujących na wybór")
    if not wybor.odrzuc_wszystkie and all(p.id_przejazdu != wybor.id_przejazdu for p in propozycje):
        raise HTTPException(409, "Wybierz jeden z przedstawionych przejazdów alternatywnych")
    await broker.publikuj(
        Komunikat(
            typ=Typ.WYBOR_PRZEJAZDU_ALTERNATYWNEGO,
            id_delegacji=id_delegacji,
            dane={**wybor.model_dump(), "uzasadnienie": wybor.uzasadnienie.strip(), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Wybór przekazany do Agenta Monitorującego"}


@router.post("/delegacje/{id_delegacji}/wybor-przejazdu-alternatywnego", status_code=202)
async def wybor_przejazdu_alternatywnego(
    id_delegacji: str,
    wybor: WyborAlternatywyIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_wybor_alternatywy(s, broker, id_delegacji, uzytkownik, wybor)


# ---------------------------------------------------------------- S22IT1S0P2-38: polecenie wyjazdu


@router.get("/delegacje/{id_delegacji}/polecenie")
def polecenie_wyjazdu(
    id_delegacji: str, s: Session = Depends(get_sesja), uzytkownik: Zolnierz = Depends(uzytkownik_sesji)
):
    """Polecenie wyjazdu służbowego sporządzone przez Agenta Wniosków po zatwierdzeniu wniosku."""
    dostep_do_podrozy(s, id_delegacji, uzytkownik)
    p = s.scalar(select(PolecenieWyjazdu).where(PolecenieWyjazdu.id_delegacji == id_delegacji))
    if p is None:
        raise HTTPException(404, "Polecenie wyjazdu nie zostało jeszcze sporządzone")
    return {
        "numer": p.numer,
        "id_delegacji": p.id_delegacji,
        "data_sporzadzenia": p.data_sporzadzenia,
        "wersja_wzoru": p.wersja_wzoru,
        "tresc": p.tresc,
    }


# ---------------------------------------------------------------- S22IT1S0P2-39: zakwaterowanie


class WyborZakwaterowaniaIn(BaseModel):
    id_zakwaterowania: int
    uzasadnienie: str | None = Field(None, max_length=500)


@router.get("/delegacje/{id_delegacji}/zakwaterowanie")
def propozycje_zakwaterowania(
    id_delegacji: str, s: Session = Depends(get_sesja), uzytkownik: Zolnierz = Depends(uzytkownik_sesji)
):
    """Propozycje Agenta Zakwaterowania: obiekty w limicie, a gdy ich brak – warianty wymagające odstępstwa."""
    dostep_do_podrozy(s, id_delegacji, uzytkownik)
    noclegi = s.scalars(
        select(Zakwaterowanie)
        .where(Zakwaterowanie.id_delegacji == id_delegacji)
        .order_by(Zakwaterowanie.id_zakwaterowania)
    ).all()
    obiekty = {o.id_obiektu: o for o in s.scalars(select(ObiektZakwaterowania)).all()}
    return [
        {
            "id_zakwaterowania": z.id_zakwaterowania,
            "id_obiektu": z.id_obiektu,
            "nazwa": obiekty[z.id_obiektu].nazwa if z.id_obiektu in obiekty else None,
            "rodzaj": obiekty[z.id_obiektu].rodzaj if z.id_obiektu in obiekty else None,
            "data_od": z.data_od,
            "data_do": z.data_do,
            "cena_za_dobe": z.cena_za_dobe,
            "koszt_calkowity": z.koszt_calkowity,
            "czas_dojazdu_min": z.czas_dojazdu_min,
            "wymaga_odstepstwa": z.wymaga_odstepstwa,
            "status": z.status,
            "uzasadnienie": z.uzasadnienie,
        }
        for z in noclegi
    ]


@router.post("/delegacje/{id_delegacji}/wybor-zakwaterowania", status_code=202)
async def wybierz_zakwaterowanie(
    id_delegacji: str,
    wybor: WyborZakwaterowaniaIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    """Wybór obiektu przez delegowanego; wariant z odstępstwem (3a) wymaga uzasadnienia i trafia do przełożonego."""
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    d = dostep_delegowanego(s, id_delegacji, uzytkownik, "Zakwaterowanie wybiera delegowany")
    if d.status != Status.ZATWIERDZONY:
        raise HTTPException(409, "Zakwaterowanie wybiera się po zatwierdzeniu wniosku")
    z = s.get(Zakwaterowanie, wybor.id_zakwaterowania)
    if z is None or z.id_delegacji != id_delegacji:
        raise HTTPException(404, "Nie znaleziono propozycji zakwaterowania")
    juz_wybrane = s.scalar(
        select(Zakwaterowanie.id_zakwaterowania).where(
            Zakwaterowanie.id_delegacji == id_delegacji,
            Zakwaterowanie.status.in_([StatusRezerwacji.WYBRANA, StatusRezerwacji.DO_DECYZJI_PRZELOZONEGO]),
        )
    )
    # S22IT1S0P2-40 (2a): wniosek o odstępstwo dla wstrzymanego obiektu, gdy nie ma obiektów w limicie
    wniosek_dla_wstrzymanego = z.status == StatusRezerwacji.WSTRZYMANA and not propozycje_w_limicie(s, d)
    if juz_wybrane is not None or (z.status != StatusRezerwacji.PROPOZYCJA and not wniosek_dla_wstrzymanego):
        raise HTTPException(409, "Zakwaterowanie zostało już wybrane")
    uzasadnienie = (wybor.uzasadnienie or "").strip()
    if z.wymaga_odstepstwa and not uzasadnienie:
        raise HTTPException(422, "Ten obiekt wymaga odstępstwa od limitu – podaj uzasadnienie wyboru")

    dane = {"id_zakwaterowania": z.id_zakwaterowania, "uzasadnienie": uzasadnienie or None}
    await broker.publikuj(Komunikat(typ=Typ.WYBOR_ZAKWATEROWANIA, id_delegacji=id_delegacji, dane=dane))
    return {"przyjeto": True}


# ---------------------------------------------------------------- S22IT1S0P2-40: limit noclegowy i odstępstwo


class WyborObiektuIn(BaseModel):
    id_obiektu: str = Field(min_length=1, max_length=20)


async def przyjmij_wybor_obiektu(s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, id_obiektu: str) -> dict:
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, "Obiekt zakwaterowania wybiera delegowany")
    if d.status != Status.ZATWIERDZONY:
        raise HTTPException(409, "Zakwaterowanie wybiera się po zatwierdzeniu wniosku")
    if all(o.id_obiektu != id_obiektu for o in katalog_obiektow(s, d)):
        raise HTTPException(409, "Wybierz obiekt z katalogu w miejscowości zadania")
    await broker.publikuj(
        Komunikat(
            typ=Typ.WYBOR_OBIEKTU,
            id_delegacji=id_delegacji,
            dane={"id_obiektu": id_obiektu, "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Wybór przekazany – system sprawdzi limit noclegowy i budżet jednostki"}


@router.post("/delegacje/{id_delegacji}/wybor-obiektu", status_code=202)
async def wybor_obiektu(
    id_delegacji: str,
    wybor: WyborObiektuIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    """Delegowany wybiera obiekt spoza propozycji; obiekt ponad limitem – rezerwacja zostanie wstrzymana."""
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_wybor_obiektu(s, broker, id_delegacji, uzytkownik, wybor.id_obiektu)


class DecyzjaOdstepstwaIn(BaseModel):
    zgoda: bool
    uzasadnienie: str = Field("", max_length=500)

    @model_validator(mode="after")
    def sprawdz(self):
        if not self.zgoda and not self.uzasadnienie.strip():
            raise ValueError("Podaj przyczynę odmowy odstępstwa")
        return self


async def przyjmij_decyzje_odstepstwa(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, decyzja: DecyzjaOdstepstwaIn
) -> dict:
    d = pobierz_delegacje(s, id_delegacji)
    if u.id_zolnierza != przelozony(s, d):
        raise OdmowaDostepu(403, "O odstępstwie od limitu decyduje przełożony delegowanego")
    if wniosek_o_odstepstwo(s, d) is None:
        raise HTTPException(409, "Brak wniosku o odstępstwo oczekującego na decyzję")
    await broker.publikuj(
        Komunikat(
            typ=Typ.DECYZJA_ODSTEPSTWA,
            id_delegacji=id_delegacji,
            dane={"zgoda": decyzja.zgoda, "uzasadnienie": decyzja.uzasadnienie.strip(), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Decyzja przekazana do Agenta Zakwaterowania"}


@router.post("/delegacje/{id_delegacji}/decyzja-odstepstwa", status_code=202)
async def decyzja_odstepstwa(
    id_delegacji: str,
    decyzja: DecyzjaOdstepstwaIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_decyzje_odstepstwa(s, broker, id_delegacji, uzytkownik, decyzja)


# ---------------------------------------------------------------- S22IT1S0P2-41: zmiana terminu zadania


class ZmianaTerminuIn(BaseModel):
    """Nowy termin przedsięwzięcia podany przez organizatora zadania."""

    data_rozpoczecia: date
    data_zakonczenia: date
    godzina_rozpoczecia: time | None = None
    powod: str | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def sprawdz(self):
        if self.data_zakonczenia < self.data_rozpoczecia:
            raise ValueError("Data zakończenia nie może poprzedzać daty rozpoczęcia")
        return self


@router.post("/przedsiewziecia/{id_przedsiewziecia}/termin", status_code=202)
async def zmiana_terminu_zadania(
    id_przedsiewziecia: str,
    zmiana: ZmianaTerminuIn,
    uprawnienia: set[str] = Depends(uwierzytelnij_integracje),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
):
    """Organizator zmienia termin zadania (integracja symulowana, jak komunikat przewoźnika w S22IT1S0P2-17).

    Agent Monitorujący przygotuje nowy plan każdej zaplanowanej delegacji i poprosi delegowanego o potwierdzenie.
    """
    wymagaj_integracji(uprawnienia, "organizator")
    delegacje = await przyjmij_zmiane_terminu(s, broker, id_przedsiewziecia, zmiana)
    return {"przyjeto": True, "delegacje": delegacje}


async def przyjmij_zmiane_terminu(s: Session, broker: Broker, id_przedsiewziecia: str, zmiana: ZmianaTerminuIn):
    """Zapis nowego terminu i zdarzenie dla każdej zaplanowanej delegacji – wspólne dla API i ekranu przełożonego."""
    p = s.get(Przedsiewziecie, id_przedsiewziecia)
    if p is None:
        raise HTTPException(404, "Nie znaleziono przedsięwzięcia")
    if zmiana.data_rozpoczecia <= teraz().date():
        raise HTTPException(422, "Nowy termin musi rozpoczynać się w przyszłości")
    godzina = zmiana.godzina_rozpoczecia or p.godzina_rozpoczecia
    if (zmiana.data_rozpoczecia, zmiana.data_zakonczenia, godzina) == (
        p.data_rozpoczecia,
        p.data_zakonczenia,
        p.godzina_rozpoczecia,
    ):
        raise HTTPException(409, "Termin zadania się nie zmienił")
    dane = {
        "stary_start": p.data_rozpoczecia.isoformat(),
        "stary_koniec": p.data_zakonczenia.isoformat(),
        "nowy_start": zmiana.data_rozpoczecia.isoformat(),
        "nowy_koniec": zmiana.data_zakonczenia.isoformat(),
        "powod": (zmiana.powod or "").strip() or None,
    }
    if p.pierwotna_data_zakonczenia is None:
        p.pierwotna_data_zakonczenia = p.data_zakonczenia
    p.data_rozpoczecia, p.data_zakonczenia, p.godzina_rozpoczecia = (
        zmiana.data_rozpoczecia,
        zmiana.data_zakonczenia,
        godzina,
    )
    delegacje = [d.id_delegacji for d in delegacje_przedsiewziecia(s, id_przedsiewziecia)]
    s.commit()  # agent musi widzieć nowy termin, zanim dostanie zdarzenie
    for id_delegacji in delegacje:
        await broker.publikuj(Komunikat(typ=Typ.ZMIANA_TERMINU, id_delegacji=id_delegacji, dane=dane))
    return delegacje


def porownanie_planow(s: Session, d) -> dict | None:
    """Ostatnia zmiana terminu delegacji z porównaniem planów – wspólne dla API i ekranu."""
    z = ostatnia_zmiana(s, d)
    if z is None:
        return None
    return {
        "id_zmiany": z.id_zmiany,
        "status": z.status,
        "powod": z.powod,
        "data_zgloszenia": z.data_zgloszenia,
        "dotychczasowy": z.stary_plan,
        "nowy": z.nowy_plan,
        "roznica_kosztu": z.roznica_kosztu,
        "uzasadnienie": z.uzasadnienie,
    }


@router.get("/delegacje/{id_delegacji}/nowy-plan")
def nowy_plan(
    id_delegacji: str,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    wynik = porownanie_planow(s, dostep_do_podrozy(s, id_delegacji, uzytkownik))
    if wynik is None:
        raise HTTPException(404, "Termin zadania tej delegacji nie był zmieniany")
    return wynik


class DecyzjaPlanuIn(BaseModel):
    potwierdz: bool
    uzasadnienie: str = Field("", max_length=500)

    @model_validator(mode="after")
    def sprawdz(self):
        if not self.potwierdz and not self.uzasadnienie.strip():
            raise ValueError("Podaj przyczynę braku możliwości udziału w nowym terminie")
        return self


async def przyjmij_decyzje_planu(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, decyzja: DecyzjaPlanuIn
) -> dict:
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, "O nowym planie decyduje delegowany")
    if oczekujaca_zmiana(s, d) is None:
        raise HTTPException(409, "Brak nowego planu oczekującego na decyzję")
    await broker.publikuj(
        Komunikat(
            typ=Typ.DECYZJA_NOWEGO_PLANU,
            id_delegacji=id_delegacji,
            dane={
                "potwierdz": decyzja.potwierdz,
                "uzasadnienie": decyzja.uzasadnienie.strip(),
                "id_osoby": u.id_zolnierza,
            },
        )
    )
    return {"przyjeto": True, "komunikat": "Decyzja przekazana do Agenta Monitorującego"}


@router.post("/delegacje/{id_delegacji}/decyzja-nowego-planu", status_code=202)
async def decyzja_nowego_planu(
    id_delegacji: str,
    decyzja: DecyzjaPlanuIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_decyzje_planu(s, broker, id_delegacji, uzytkownik, decyzja)


# ---------------------------------------------------------------- S22IT1S0P2-42: opóźnienie realizacji zlecenia


@router.get("/delegacje/{id_delegacji}/zlecenie-transportu")
def stan_zlecenia_transportu(
    id_delegacji: str,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    z = zlecenie_transportu(s, dostep_do_podrozy(s, id_delegacji, uzytkownik))
    if z is None:
        raise HTTPException(404, "Zlecenie transportu tej delegacji nie przekroczyło czasu realizacji")
    return {
        "status": z.status,
        "data_zlecenia": z.data_zlecenia,
        "liczba_ponowien": z.liczba_ponowien,
        "przewidywany_termin": z.przewidywany_termin,
        "data_zakonczenia": z.data_zakonczenia,
        "incydent": z.incydent,
    }


class OczekiwanieIn(BaseModel):
    czekam: bool
    powod: str = Field("", max_length=500)


async def przyjmij_decyzje_oczekiwania(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, decyzja: OczekiwanieIn
) -> dict:
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, "O oczekiwaniu na realizację zlecenia decyduje delegowany")
    z = zlecenie_transportu(s, d)
    if z is None or z.status not in W_TOKU:
        raise HTTPException(409, "Brak opóźnionego zlecenia oczekującego na decyzję")
    await broker.publikuj(
        Komunikat(
            typ=Typ.DECYZJA_OCZEKIWANIA,
            id_delegacji=id_delegacji,
            dane={"czekam": decyzja.czekam, "powod": decyzja.powod.strip(), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Decyzja przekazana do Agenta Monitorującego"}


@router.post("/delegacje/{id_delegacji}/oczekiwanie-na-zlecenie", status_code=202)
async def oczekiwanie_na_zlecenie(
    id_delegacji: str,
    decyzja: OczekiwanieIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_decyzje_oczekiwania(s, broker, id_delegacji, uzytkownik, decyzja)


# ---------------------------------------------------------------- S22IT1S0P2-15: odrzucenie wszystkich obiektów


class OdrzucenieZakwaterowaniaIn(BaseModel):
    przyczyna: str = Field(min_length=3, max_length=500)


async def przyjmij_odrzucenie_zakwaterowania(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, przyczyna: str
) -> dict:
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, "Propozycje zakwaterowania odrzuca delegowany")
    if d.status != Status.ZATWIERDZONY or noclegi(s, d, *ZAJETE):
        raise HTTPException(409, "Zakwaterowanie zostało już wybrane")
    if not noclegi(s, d, StatusRezerwacji.PROPOZYCJA, StatusRezerwacji.WSTRZYMANA):
        raise HTTPException(409, "Brak propozycji zakwaterowania do odrzucenia")
    await broker.publikuj(
        Komunikat(
            typ=Typ.ODRZUCENIE_ZAKWATEROWANIA,
            id_delegacji=id_delegacji,
            dane={"przyczyna": przyczyna.strip(), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Sprawa zakwaterowania zostanie przekazana osobie odpowiedzialnej"}


@router.post("/delegacje/{id_delegacji}/odrzucenie-zakwaterowania", status_code=202)
async def odrzucenie_zakwaterowania(
    id_delegacji: str,
    odrzucenie: OdrzucenieZakwaterowaniaIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_odrzucenie_zakwaterowania(s, broker, id_delegacji, uzytkownik, odrzucenie.przyczyna)


# ---------------------------------------------------------------- S22IT1S0P2-34: zmiana usługi w trakcie podróży


class ZmianaUslugiIn(BaseModel):
    """Zgłoszenie dostawcy usługi: <zdarzenie> ::= <rodzaj zdarzenia> <usługa objęta zmianą> <data zdarzenia>."""

    usluga: str = Field(description="transport albo zakwaterowanie")
    rodzaj: str = Field(description="odwołanie, opóźnienie, zmiana terminu albo brak dostępności")
    data: date
    id_polaczenia: str | None = Field(None, max_length=20)
    id_obiektu: str | None = Field(None, max_length=20)
    opoznienie_min: int | None = Field(None, gt=0, le=24 * 60)
    opis: str | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def sprawdz(self):
        if self.usluga not in USLUGI:
            raise ValueError("Usługa: transport albo zakwaterowanie")
        if self.rodzaj not in RODZAJE_ZDARZEN:
            raise ValueError("Rodzaj zdarzenia: " + ", ".join(RODZAJE_ZDARZEN))
        if self.usluga == "transport" and not self.id_polaczenia:
            raise ValueError("Podaj kurs (id_polaczenia), którego dotyczy zmiana")
        if self.usluga == "zakwaterowanie" and not self.id_obiektu:
            raise ValueError("Podaj obiekt noclegowy (id_obiektu), którego dotyczy zmiana")
        if self.rodzaj == "opóźnienie" and self.usluga == "transport" and not self.opoznienie_min:
            raise ValueError("Podaj opóźnienie w minutach")
        return self


@router.post("/zmiany-uslug", status_code=202)
async def zmiana_uslugi(
    zmiana: ZmianaUslugiIn,
    uprawnienia: set[str] = Depends(uwierzytelnij_integracje),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
):
    """Dostawca usługi zgłasza zmianę albo odwołanie (integracja symulowana, jak komunikat przewoźnika w -17).

    System identyfikuje delegacje w trakcie realizacji, których rezerwacje obejmuje zmiana, a Agent Monitorujący
    przygotowuje dla każdej rozwiązanie zastępcze i powiadamia delegowanego.
    """
    wymagaj_integracji(uprawnienia, zmiana.usluga)
    trafione = identyfikuj_delegacje(s, zmiana.usluga, zmiana.data, zmiana.id_polaczenia, zmiana.id_obiektu)
    if not trafione:
        raise HTTPException(404, "Zmiana nie dotyczy żadnej delegacji w trakcie realizacji")
    for id_delegacji, id_uslugi in trafione:
        await broker.publikuj(
            Komunikat(
                typ=Typ.ZMIANA_USLUGI,
                id_delegacji=id_delegacji,
                dane={
                    "usluga": zmiana.usluga,
                    "rodzaj": zmiana.rodzaj,
                    "id_uslugi": id_uslugi,
                    "data": zmiana.data.isoformat(),
                    "opoznienie_min": zmiana.opoznienie_min,
                    "opis": (zmiana.opis or "").strip(),
                },
            )
        )
    return {"przyjeto": True, "delegacje": [i for i, _ in trafione]}


def _opis_wariantu_zastepczego(s: Session, z, w) -> dict:
    """S22IT1S0P2-203: wariant zastępczy na ekranie – opis, koszt z reguł, uzasadnienie (ze znacznikiem AI)."""
    if isinstance(w, Przejazd):
        p = s.get(Polaczenie, w.id_polaczenia) if w.id_polaczenia else None
        opis = f"{p.przewoznik} {p.skad} → {p.dokad}, odjazd {p.godzina_odjazdu:%H:%M}" if p else w.srodek_transportu
        return {"id": w.id_przejazdu, "opis": opis, "koszt": w.koszt, "uzasadnienie": w.uzasadnienie}
    o = s.get(ObiektZakwaterowania, w.id_obiektu)
    opis = f"{o.nazwa}, {o.miejscowosc} ({o.rodzaj.lower()})" if o else w.id_obiektu
    return {"id": w.id_zakwaterowania, "opis": opis, "koszt": w.koszt_calkowity, "uzasadnienie": w.uzasadnienie}


def opis_zmiany(s: Session, z) -> dict:
    obecna = propozycja(s, z)
    return {
        "id_zmiany": z.id_zmiany,
        "usluga": z.usluga,
        "rodzaj_zdarzenia": z.rodzaj_zdarzenia,
        "data_zdarzenia": z.data_zdarzenia,
        "usluga_objeta_zmiana": opis_uslugi(s, z),
        "rozwiazanie_zastepcze": opis_uslugi(s, z, zastepcza=True)
        if z.id_przejazdu_zastepczego or z.id_zakwaterowania_zastepczego
        else None,
        "koszt": z.koszt_zastepczy,
        "zgodnosc_z_limitem": None if z.zgodny_z_limitem is None else ("tak" if z.zgodny_z_limitem else "nie"),
        "termin_odpowiedzi": z.termin_odpowiedzi,
        "status": z.status,
        "id_dyzurnego": z.id_dyzurnego,
        # S22IT1S0P2-203: powód wyboru propozycji, pewność modelu i pozostałe warianty (wybór po odrzuceniu)
        "id_propozycji": (obecna.id_przejazdu if isinstance(obecna, Przejazd) else obecna.id_zakwaterowania)
        if obecna is not None
        else None,
        "uzasadnienie": obecna.uzasadnienie if obecna is not None else None,
        "powod_wyboru": powod_wyboru(obecna),
        "pewnosc_ai": z.pewnosc_ai,
        "warianty": [
            _opis_wariantu_zastepczego(s, z, w)
            for w in aktualne_warianty(s, z)  # kursy, które już odjechały, nie trafiają na listę
            if w is not obecna
        ],
    }


@router.get("/delegacje/{id_delegacji}/zmiany-w-podrozy")
def zmiany_w_podrozy(
    id_delegacji: str,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    d = dostep_do_podrozy(s, id_delegacji, uzytkownik)
    return [opis_zmiany(s, z) for z in zmiany_uslug(s, d)]


class OdpowiedzNaZmianeIn(BaseModel):
    id_zmiany: int = Field(gt=0)
    akceptacja: bool
    uzasadnienie: str = Field("", max_length=500)
    id_wariantu: int | None = Field(None, gt=0)  # S22IT1S0P2-203 (5a): wybór z pozostałych wariantów
    # S22IT1S0P2-203 (4a): czego dotyczy odrzucenie – bieżąca propozycja albo wszystkie warianty
    id_odrzucanego: int | None = Field(None, gt=0)
    odrzuc_wszystkie: bool = False


async def przyjmij_odpowiedz_na_zmiane(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, odpowiedz: OdpowiedzNaZmianeIn
) -> dict:
    d = dostep_do_podrozy(s, id_delegacji, u)
    if not jest_delegowanym(u, d):
        raise OdmowaDostepu(403, "Na rozwiązanie zastępcze odpowiada delegowany")
    z = next((x for x in zmiany_uslug(s, d) if x.id_zmiany == odpowiedz.id_zmiany), None)
    if z is None:
        raise HTTPException(404, "Nie znaleziono zmiany w podróży tej delegacji")
    if z.status != StatusZmianyUslugi.OCZEKUJE:
        raise HTTPException(
            409, "Rozwiązanie nie czeka już na odpowiedź – sprawę zamknięto albo przejęła osoba dyżurna"
        )
    if odpowiedz.akceptacja:  # S22IT1S0P2-203: akceptacja wskazuje wariant, który delegowany widział
        obecna = propozycja(s, z)
        if odpowiedz.id_wariantu is None:
            raise HTTPException(409, "Wskaż akceptowany wariant (id_wariantu) – odśwież stronę")
        if obecna is not None:
            id_obecnej = obecna.id_przejazdu if isinstance(obecna, Przejazd) else obecna.id_zakwaterowania
            if odpowiedz.id_wariantu != id_obecnej:
                raise HTTPException(409, "Propozycja już się zmieniła – odśwież stronę")
        else:
            dostepne = {
                w.id_przejazdu if isinstance(w, Przejazd) else w.id_zakwaterowania for w in aktualne_warianty(s, z)
            }
            if odpowiedz.id_wariantu not in dostepne:
                raise HTTPException(409, "Wskazany wariant nie jest już dostępny – wybierz inny z listy")
    elif not odpowiedz.odrzuc_wszystkie:  # odrzucenie bieżącej propozycji – wiadomo, której
        obecna = propozycja(s, z)
        if obecna is None:
            raise HTTPException(409, "Wybierz jeden z pozostałych wariantów albo odrzuć wszystkie")
        id_obecnej = obecna.id_przejazdu if isinstance(obecna, Przejazd) else obecna.id_zakwaterowania
        if odpowiedz.id_odrzucanego not in (None, id_obecnej):
            raise HTTPException(409, "Propozycja już się zmieniła – odśwież stronę")
        odpowiedz = odpowiedz.model_copy(update={"id_odrzucanego": id_obecnej})
    await broker.publikuj(
        Komunikat(
            typ=Typ.DECYZJA_ZMIANY_USLUGI,
            id_delegacji=id_delegacji,
            dane={**odpowiedz.model_dump(), "uzasadnienie": odpowiedz.uzasadnienie.strip(), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Odpowiedź przekazana do Agenta Monitorującego"}


class ZatwierdzeniePlanuIn(BaseModel):
    """S22IT1S0P2-203 (2a): decyzja przełożonego o propozycji wybranej przez model z niską pewnością."""

    id_zmiany: int = Field(gt=0)
    zgoda: bool
    uzasadnienie: str = Field("", max_length=500)


async def przyjmij_zatwierdzenie_planu(
    s: Session, broker: Broker, id_delegacji: str, u: Zolnierz, decyzja: ZatwierdzeniePlanuIn
) -> dict:
    d = dostep_do_podrozy(s, id_delegacji, u)
    if u.id_zolnierza not in {przelozony_delegowanego(s, d), d.id_zatwierdzajacego} - {None}:
        raise OdmowaDostepu(403, "Plan zastępczy zatwierdza przełożony delegowanego")
    z = next((x for x in zmiany_uslug(s, d) if x.id_zmiany == decyzja.id_zmiany), None)
    if z is None:
        raise HTTPException(404, "Nie znaleziono zmiany w podróży tej delegacji")
    if z.status != StatusZmianyUslugi.DO_ZATWIERDZENIA:
        raise HTTPException(409, "Propozycja nie czeka już na zatwierdzenie")
    await broker.publikuj(
        Komunikat(
            typ=Typ.DECYZJA_PLANU_ZASTEPCZEGO,
            id_delegacji=id_delegacji,
            dane={**decyzja.model_dump(), "uzasadnienie": decyzja.uzasadnienie.strip(), "id_osoby": u.id_zolnierza},
        )
    )
    return {"przyjeto": True, "komunikat": "Decyzja przekazana do Agenta Monitorującego"}


@router.post("/delegacje/{id_delegacji}/zatwierdzenie-planu-zastepczego", status_code=202)
async def zatwierdzenie_planu_zastepczego(
    id_delegacji: str,
    decyzja: ZatwierdzeniePlanuIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_zatwierdzenie_planu(s, broker, id_delegacji, uzytkownik, decyzja)


@router.post("/delegacje/{id_delegacji}/odpowiedz-na-zmiane", status_code=202)
async def odpowiedz_na_zmiane(
    id_delegacji: str,
    odpowiedz: OdpowiedzNaZmianeIn,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(uzytkownik_sesji),
):
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token"))
    return await przyjmij_odpowiedz_na_zmiane(s, broker, id_delegacji, uzytkownik, odpowiedz)
