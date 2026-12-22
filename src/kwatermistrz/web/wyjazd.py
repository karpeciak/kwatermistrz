"""Organizacja wyjazdu w interfejsie – wybór przejazdu (S22IT1S0P2-27, podzadanie -45)
i zakwaterowania (S22IT1S0P2-39, podzadanie -99).

Ekrany pokazują propozycje przygotowane przez agentów – `Przejazd` i `Zakwaterowanie` ze statusem
`StatusRezerwacji.PROPOZYCJA` – i przekazują wybór delegowanego komunikatem:
- `wybor.transport`: wspólny WyborPodrozy (id_tam, id_powrot, uzasadnienie,
  odrzuc_wszystkie, zgoda_na_zmiane_transportu) i id_osoby z podpisanej sesji;
  zapis przejazdu – Agent Transportu (S22IT1S0P2-57),
- `wybor.zakwaterowanie`: `{"id_zakwaterowania": ..., "uzasadnienie": ...}`;
  zapis rezerwacji – `agents/rezerwacja.py` (S22IT1S0P2-99).
Wyszukiwanie wariantów i obiektów należy do agentów (S22IT1S0P2-27, -97, -98) – ekrany tylko je prezentują.
"""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import hotele, liteapi
from ..agents.limit_noclegu import (
    katalog_obiektow,
    miejscowosc_zadania,
    propozycje_w_limicie,
    przelozony,
    wniosek_o_odstepstwo,
    wstrzymana_rezerwacja,
)
from ..agents.zakwaterowanie_alternatywne import komunikat_brak_wojskowych, miejscowosc_delegacji
from ..agents.zmiana_przejazdu import dostepny_budzet, odwolane_przejazdy, przejazdy_alternatywne
from ..agents.zmiana_terminu import delegacje_przedsiewziecia
from ..agents.zmiana_w_podrozy import zmiany_uslug
from ..api.organizacja import (
    DecyzjaOdstepstwaIn,
    DecyzjaPlanuIn,
    OczekiwanieIn,
    OdpowiedzNaZmianeIn,
    WyborAlternatywyIn,
    ZatwierdzeniePlanuIn,
    ZmianaTerminuIn,
    opis_zmiany,
    porownanie_planow,
    przyjmij_decyzje_oczekiwania,
    przyjmij_decyzje_odstepstwa,
    przyjmij_decyzje_planu,
    przyjmij_odpowiedz_na_zmiane,
    przyjmij_odrzucenie_zakwaterowania,
    przyjmij_wybor,
    przyjmij_wybor_alternatywy,
    przyjmij_wybor_obiektu,
    przyjmij_zatwierdzenie_planu,
    przyjmij_zmiane_terminu,
)
from ..api.zaleznosci import chron_formularze, dostep_do_podrozy, get_broker, get_sesja, sprawdz_csrf
from ..messaging import Broker, Komunikat, Typ
from ..models import (
    Delegacja,
    ObiektZakwaterowania,
    Polaczenie,
    Przedsiewziecie,
    Przejazd,
    Status,
    StatusRezerwacji,
    StatusZmianyUslugi,
    Zakwaterowanie,
    Zolnierz,
)
from ..podroze import WyborPodrozy, zestawienie
from ..stawki import LIMIT_NOCLEGOWY
from ..uprawnienia import OdmowaDostepu, jest_delegowanym, jest_zatwierdzajacym
from .strony import biezacy_uzytkownik, strona

router = APIRouter(prefix="/app", include_in_schema=False, dependencies=[Depends(chron_formularze)])

# Wybór przejazdu i noclegu jest możliwy po zatwierdzeniu; po zorganizowaniu ekrany są tylko do wglądu
ETAPY_ORGANIZACJI = (Status.ZATWIERDZONY, Status.ZORGANIZOWANY)
KIERUNKI = ("Tam", "Powrót")
WYNIK_WYBOR = "wybor-przekazany"
WYNIK_ODRZUCENIE = "warianty-odrzucone"
WYNIK_ZMIANA = "zmiana-przejazdu"
WYNIK_ODRZUCENIE_ALTERNATYW = "alternatywy-odrzucone"
WYNIK_PLAN_POTWIERDZONY = "plan-potwierdzony"
WYNIK_BRAK_UDZIALU = "brak-udzialu"
WYNIK_OBIEKT = "obiekt-wybrany"
WYNIK_ODSTEPSTWO = "odstepstwo-rozpatrzone"
WYNIK_ODRZUCENIE_NOCLEGOW = "noclegi-odrzucone"
KOMUNIKATY = {
    "hotel": "Dodano propozycję hotelu z LiteAPI. Nie dokonano rezerwacji ani płatności.",
    "hotel-odstepstwo": "Dodano hotel i wysłano wybór do decyzji przełożonego.",
    WYNIK_WYBOR: "Wybór przekazany – system zapisze go i uzupełni dokumentację delegacji.",
    WYNIK_ODRZUCENIE: "Odrzucono zaproponowane warianty – przejazd zostanie uzgodniony indywidualnie.",
    WYNIK_ZMIANA: "Wybór przekazany – system anuluje odwołaną rezerwację, zarezerwuje nowy przejazd "
    "i zaktualizuje dokumentację delegacji.",
    WYNIK_ODRZUCENIE_ALTERNATYW: "Odrzucono przejazdy alternatywne – sprawę przejmie osoba odpowiedzialna "
    "za organizację delegacji.",
    WYNIK_PLAN_POTWIERDZONY: "Potwierdzono nowy plan – system anuluje nieaktualne rezerwacje, zarezerwuje nowe "
    "i zaktualizuje polecenie wyjazdu.",
    WYNIK_BRAK_UDZIALU: "Zgłoszono brak możliwości udziału – realizacja delegacji zostanie wstrzymana, "
    "a sprawę przejmie przełożony.",
    WYNIK_OBIEKT: "Wybór przekazany – system sprawdzi limit noclegowy i budżet jednostki.",
    WYNIK_ODSTEPSTWO: "Decyzja przekazana – system zarezerwuje obiekt albo poinformuje delegowanego o odmowie.",
    WYNIK_ODRZUCENIE_NOCLEGOW: "Odrzucono proponowane obiekty – nocleg zorganizuje osoba odpowiedzialna "
    "za organizację delegacji.",
}


def delegacja_do_organizacji(s: Session, id_delegacji: str, uzytkownik: Zolnierz) -> Delegacja:
    """Delegacja delegowanego na etapie organizacji wyjazdu – inni użytkownicy jej nie widzą."""
    d = s.get(Delegacja, id_delegacji)
    if d is None or not jest_delegowanym(uzytkownik, d):
        raise OdmowaDostepu(404, "Nie znaleziono delegacji")
    if d.status not in ETAPY_ORGANIZACJI:
        raise HTTPException(409, "Wyjazd nie jest na etapie organizacji")
    return d


def _na_liczbe(tekst: str) -> int | None:
    try:
        return int(tekst)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- przejazd (S22IT1S0P2-45)


def dane_przejazdu(s: Session, d: Delegacja) -> dict:
    porownanie = zestawienie(s, d)
    przejazdy = s.scalars(
        select(Przejazd)
        .where(Przejazd.id_delegacji == d.id_delegacji)
        .order_by(Przejazd.data_przejazdu, Przejazd.rekomendowany.desc(), Przejazd.id_przejazdu)
    ).all()
    id_polaczen = {p.id_polaczenia for p in przejazdy if p.id_polaczenia}
    polaczenia = {
        x.id_polaczenia: x for x in s.scalars(select(Polaczenie).where(Polaczenie.id_polaczenia.in_(id_polaczen)))
    }
    propozycje = [p for p in przejazdy if p.status == StatusRezerwacji.PROPOZYCJA]
    kierunki = sorted(
        {p.kierunek for p in propozycje}, key=lambda k: KIERUNKI.index(k) if k in KIERUNKI else len(KIERUNKI)
    )
    wybrane = [p for p in przejazdy if p.status == StatusRezerwacji.WYBRANA]
    do_uzgodnienia = any(p.status == StatusRezerwacji.DO_UZGODNIENIA for p in przejazdy)
    return dict(
        d=d,
        warianty={k: [p for p in propozycje if p.kierunek == k] for k in kierunki},
        polaczenia=polaczenia,
        wybrane=wybrane,
        odwolane=[p for p in przejazdy if p.status == StatusRezerwacji.ODWOLANA],  # S22IT1S0P2-17
        do_uzgodnienia=do_uzgodnienia,
        rekomendowane={w["id_przejazdu"] for w in porownanie["warianty"] if w["rekomendowany"]},
        mozna_wybrac=d.status == Status.ZATWIERDZONY and bool(propozycje) and not wybrane and not do_uzgodnienia,
    )


@router.get("/wnioski/{id_delegacji}/przejazd", response_class=HTMLResponse)
def przejazd(
    id_delegacji: str,
    request: Request,
    wynik: str | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """S22IT1S0P2-45: porównanie wariantów podróży z rekomendacją systemu."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    return strona(request, s, "przejazd.html", uzytkownik, **dane_przejazdu(s, d), komunikat=KOMUNIKATY.get(wynik))


@router.post("/wnioski/{id_delegacji}/przejazd", response_class=HTMLResponse)
async def wybierz_przejazd(
    id_delegacji: str,
    request: Request,
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Wybór wariantu dla każdego kierunku; inny niż rekomendowany wymaga podania przyczyny."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    kontekst = dane_przejazdu(s, d)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    uzasadnienie = str(formularz.get("uzasadnienie") or "").strip()
    zaznaczone: dict[str, int | None] = {
        kierunek: _na_liczbe(str(formularz.get(f"wybor_{nr}") or ""))
        for nr, kierunek in enumerate(kontekst["warianty"], start=1)
    }

    komunikat = None
    wybrane: list[Przejazd] = []
    if not kontekst["mozna_wybrac"]:
        komunikat = "Przejazd został już wybrany albo nie ma propozycji do wyboru."
    else:
        for kierunek, warianty in kontekst["warianty"].items():
            wariant = next((p for p in warianty if p.id_przejazdu == zaznaczone[kierunek]), None)
            if wariant is None:
                komunikat = f"Wybierz wariant przejazdu: {kierunek.lower()}."
                break
            wybrane.append(wariant)
        else:
            ma_rekomendacje = {
                k
                for k, lista in kontekst["warianty"].items()
                if any(x.id_przejazdu in kontekst["rekomendowane"] for x in lista)
            }
            inny_niz_rekomendowany = any(
                p.id_przejazdu not in kontekst["rekomendowane"] and p.kierunek in ma_rekomendacje for p in wybrane
            )
            if inny_niz_rekomendowany and not uzasadnienie:
                komunikat = "Wybrano wariant inny niż rekomendowany – podaj przyczynę wyboru."
    if komunikat:
        return strona(
            request,
            s,
            "przejazd.html",
            uzytkownik,
            **kontekst,
            komunikat=komunikat,
            blad=True,
            zaznaczone=set(zaznaczone.values()),
            uzasadnienie=uzasadnienie,
        )

    try:
        wybor = WyborPodrozy(
            id_tam=next((p.id_przejazdu for p in wybrane if p.kierunek == "Tam"), None),
            id_powrot=next((p.id_przejazdu for p in wybrane if p.kierunek == "Powrót"), None),
            uzasadnienie=uzasadnienie,
            zgoda_na_zmiane_transportu=formularz.get("zgoda_na_zmiane_transportu") == "true",
        )
        await przyjmij_wybor(s, broker, d.id_delegacji, uzytkownik, wybor, delegowany=True)
    except (ValidationError, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code != 409:
            raise
        komunikat = str(e.detail) if isinstance(e, HTTPException) else "Wybierz przejazd tam i z powrotem."
        return strona(
            request,
            s,
            "przejazd.html",
            uzytkownik,
            **kontekst,
            komunikat=komunikat,
            blad=True,
            zaznaczone=set(zaznaczone.values()),
            uzasadnienie=uzasadnienie,
        )
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/przejazd?wynik={WYNIK_WYBOR}", status_code=303)


@router.post("/wnioski/{id_delegacji}/przejazd/odrzucenie", response_class=HTMLResponse)
async def odrzuc_warianty_przejazdu(
    id_delegacji: str,
    request: Request,
    przyczyna: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Scenariusz 6a: żaden wariant nie odpowiada delegowanemu – sprawa do indywidualnego uzgodnienia."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    kontekst = dane_przejazdu(s, d)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    komunikat = None
    if not kontekst["mozna_wybrac"]:
        komunikat = "Przejazd został już wybrany albo nie ma propozycji do wyboru."
    elif not przyczyna.strip():
        komunikat = "Podaj przyczynę odrzucenia wszystkich wariantów."
    if komunikat:
        return strona(request, s, "przejazd.html", uzytkownik, **kontekst, komunikat=komunikat, blad=True)

    try:
        await przyjmij_wybor(
            s,
            broker,
            d.id_delegacji,
            uzytkownik,
            WyborPodrozy(odrzuc_wszystkie=True, uzasadnienie=przyczyna.strip()),
            delegowany=True,
        )
    except HTTPException as e:
        if e.status_code != 409:
            raise
        return strona(request, s, "przejazd.html", uzytkownik, **kontekst, komunikat=str(e.detail), blad=True)
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/przejazd?wynik={WYNIK_ODRZUCENIE}", status_code=303)


# ---------------------------------------------------------------- przejazd alternatywny (S22IT1S0P2-136)


def dane_alternatyw(s: Session, d: Delegacja) -> dict:
    odwolane = odwolane_przejazdy(s, d)
    propozycje = przejazdy_alternatywne(s, d)
    id_polaczen = {p.id_polaczenia for p in odwolane + propozycje if p.id_polaczenia}
    polaczenia = {
        x.id_polaczenia: x for x in s.scalars(select(Polaczenie).where(Polaczenie.id_polaczenia.in_(id_polaczen)))
    }
    return dict(
        d=d,
        odwolane=odwolane,
        propozycje=propozycje,
        polaczenia=polaczenia,
        budzet=dostepny_budzet(s, d),
        mozna_wybrac=bool(propozycje),
    )


@router.get("/wnioski/{id_delegacji}/przejazd-alternatywny", response_class=HTMLResponse)
def przejazd_alternatywny(
    id_delegacji: str,
    request: Request,
    wynik: str | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """S22IT1S0P2-136: informacja o odwołaniu przejazdu i wybór przejazdu zastępczego."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    return strona(
        request, s, "przejazd_alternatywny.html", uzytkownik, **dane_alternatyw(s, d), komunikat=KOMUNIKATY.get(wynik)
    )


async def _przekaz_wybor_alternatywy(
    request: Request, s: Session, broker: Broker, d: Delegacja, uzytkownik: Zolnierz, wybor_dane: dict, wynik: str
):
    kontekst = dane_alternatyw(s, d)
    try:
        wybor = WyborAlternatywyIn(**wybor_dane)
        await przyjmij_wybor_alternatywy(s, broker, d.id_delegacji, uzytkownik, wybor)
    except (ValidationError, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code != 409:
            raise
        komunikat = (
            str(e.detail) if isinstance(e, HTTPException) else e.errors()[0]["msg"].removeprefix("Value error, ")
        )
        return strona(
            request,
            s,
            "przejazd_alternatywny.html",
            uzytkownik,
            **kontekst,
            komunikat=komunikat,
            blad=True,
            zaznaczony=wybor_dane.get("id_przejazdu"),
            uzasadnienie=wybor_dane.get("uzasadnienie", ""),
        )
    return RedirectResponse(f"/app/wnioski/{d.id_delegacji}/przejazd-alternatywny?wynik={wynik}", status_code=303)


@router.post("/wnioski/{id_delegacji}/przejazd-alternatywny", response_class=HTMLResponse)
async def wybierz_przejazd_alternatywny(
    id_delegacji: str,
    request: Request,
    id_przejazdu: str = Form(""),
    uzasadnienie: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Kroki 3–4: delegowany wybiera zamiennik; resztę (anulowanie, rezerwacja, dokumentacja) robi agent."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    dane = {"id_przejazdu": _na_liczbe(id_przejazdu), "uzasadnienie": uzasadnienie.strip()}
    return await _przekaz_wybor_alternatywy(request, s, broker, d, uzytkownik, dane, WYNIK_ZMIANA)


@router.post("/wnioski/{id_delegacji}/przejazd-alternatywny/odrzucenie", response_class=HTMLResponse)
async def odrzuc_przejazdy_alternatywne(
    id_delegacji: str,
    request: Request,
    przyczyna: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Scenariusz 3a–4a: żaden zamiennik nie odpowiada – sprawę przejmuje osoba odpowiedzialna."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    dane = {"odrzuc_wszystkie": True, "uzasadnienie": przyczyna.strip()}
    return await _przekaz_wybor_alternatywy(request, s, broker, d, uzytkownik, dane, WYNIK_ODRZUCENIE_ALTERNATYW)


# ---------------------------------------------------------------- nowy plan po zmianie terminu (S22IT1S0P2-159)


@router.get("/wnioski/{id_delegacji}/nowy-plan", response_class=HTMLResponse)
def nowy_plan(
    id_delegacji: str,
    request: Request,
    wynik: str | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """S22IT1S0P2-41: porównanie dotychczasowego i nowego planu po zmianie terminu zadania."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    plan = porownanie_planow(s, d)
    if plan is None:
        raise HTTPException(404, "Termin zadania tej delegacji nie był zmieniany")
    return strona(request, s, "nowy_plan.html", uzytkownik, d=d, plan=plan, komunikat=KOMUNIKATY.get(wynik))


@router.post("/wnioski/{id_delegacji}/nowy-plan", response_class=HTMLResponse)
async def decyzja_o_nowym_planie(
    id_delegacji: str,
    request: Request,
    potwierdz: str = Form(""),
    uzasadnienie: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Krok 3 (potwierdzenie) albo 3a (brak możliwości udziału) – resztę wykonuje Agent Monitorujący."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    try:
        decyzja = DecyzjaPlanuIn(potwierdz=potwierdz == "tak", uzasadnienie=uzasadnienie)
        await przyjmij_decyzje_planu(s, broker, d.id_delegacji, uzytkownik, decyzja)
    except (ValidationError, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code != 409:
            raise
        komunikat = (
            str(e.detail) if isinstance(e, HTTPException) else e.errors()[0]["msg"].removeprefix("Value error, ")
        )
        return strona(
            request,
            s,
            "nowy_plan.html",
            uzytkownik,
            d=d,
            plan=porownanie_planow(s, d),
            komunikat=komunikat,
            blad=True,
            uzasadnienie=uzasadnienie,
        )
    wynik = WYNIK_PLAN_POTWIERDZONY if decyzja.potwierdz else WYNIK_BRAK_UDZIALU
    return RedirectResponse(f"/app/wnioski/{d.id_delegacji}/nowy-plan?wynik={wynik}", status_code=303)


# ---------------------------------------------------------------- zmiana terminu przez przełożonego (S22IT1S0P2-41)


def przedsiewziecie_przelozonego(
    s: Session, id_delegacji: str, uzytkownik: Zolnierz
) -> tuple[Delegacja, Przedsiewziecie]:
    """Termin zadania zmienia przełożony, który zatwierdził delegację – zamiast wywołania API organizatora."""
    d = s.get(Delegacja, id_delegacji)
    if d is None or not jest_zatwierdzajacym(uzytkownik, d) or jest_delegowanym(uzytkownik, d):
        raise OdmowaDostepu(404, "Nie znaleziono delegacji")
    if d.status not in ETAPY_ORGANIZACJI:
        raise HTTPException(409, "Termin zadania można zmienić po zatwierdzeniu, przed rozpoczęciem podróży")
    p = s.get(Przedsiewziecie, d.id_przedsiewziecia) if d.id_przedsiewziecia else None
    if p is None:
        raise HTTPException(404, "Delegacja nie jest powiązana z przedsięwzięciem")
    return d, p


def _strona_zmiany_terminu(request: Request, s: Session, uzytkownik: Zolnierz, d, p, **kontekst):
    return strona(
        request,
        s,
        "zmiana_terminu.html",
        uzytkownik,
        d=d,
        p=p,
        delegacje=delegacje_przedsiewziecia(s, p.id_przedsiewziecia),
        **kontekst,
    )


@router.get("/wnioski/{id_delegacji}/termin-zadania", response_class=HTMLResponse)
def zmiana_terminu_zadania(
    id_delegacji: str,
    request: Request,
    wynik: int | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    d, p = przedsiewziecie_przelozonego(s, id_delegacji, uzytkownik)
    komunikat = None
    if wynik is not None:
        komunikat = (
            f"Zmieniono termin zadania – system przygotuje nowy plan dla delegacji: {wynik} "
            "i poprosi delegowanych o potwierdzenie."
        )
    return _strona_zmiany_terminu(request, s, uzytkownik, d, p, komunikat=komunikat)


@router.post("/wnioski/{id_delegacji}/termin-zadania", response_class=HTMLResponse)
async def zmien_termin_zadania(
    id_delegacji: str,
    request: Request,
    data_rozpoczecia: str = Form(""),
    data_zakonczenia: str = Form(""),
    godzina_rozpoczecia: str = Form(""),
    powod: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Krok 1 S22IT1S0P2-41 z interfejsu: nowy termin przedsięwzięcia → nowy plan każdej zaplanowanej delegacji."""
    d, p = przedsiewziecie_przelozonego(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    wpisane = dict(
        data_rozpoczecia=data_rozpoczecia,
        data_zakonczenia=data_zakonczenia,
        godzina_rozpoczecia=godzina_rozpoczecia or None,
        powod=powod.strip() or None,
    )
    try:
        delegacje = await przyjmij_zmiane_terminu(s, broker, p.id_przedsiewziecia, ZmianaTerminuIn(**wpisane))
    except (ValidationError, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code not in (409, 422):
            raise
        if isinstance(e, HTTPException):
            komunikat = str(e.detail)
        elif any(b["type"] == "value_error" for b in e.errors()):
            komunikat = next(b["msg"] for b in e.errors() if b["type"] == "value_error").removeprefix("Value error, ")
        else:
            komunikat = "Podaj poprawną datę rozpoczęcia i zakończenia zadania."
        odp = _strona_zmiany_terminu(request, s, uzytkownik, d, p, komunikat=komunikat, blad=True, wpisane=wpisane)
        odp.status_code = 422
        return odp
    return RedirectResponse(f"/app/wnioski/{d.id_delegacji}/termin-zadania?wynik={len(delegacje)}", status_code=303)


# ---------------------------------------------------------------- zakwaterowanie (S22IT1S0P2-99)


def dane_zakwaterowania(s: Session, d: Delegacja) -> dict:
    noclegi = s.scalars(
        select(Zakwaterowanie)
        .where(Zakwaterowanie.id_delegacji == d.id_delegacji)
        .order_by(Zakwaterowanie.wymaga_odstepstwa, Zakwaterowanie.koszt_calkowity, Zakwaterowanie.id_zakwaterowania)
    ).all()
    id_obiektow = {z.id_obiektu for z in noclegi}
    obiekty = {
        o.id_obiektu: o
        for o in s.scalars(select(ObiektZakwaterowania).where(ObiektZakwaterowania.id_obiektu.in_(id_obiektow)))
    }
    propozycje = [z for z in noclegi if z.status == StatusRezerwacji.PROPOZYCJA]
    wybrane = next((z for z in noclegi if z.status == StatusRezerwacji.WYBRANA), None)
    oczekuje = next((z for z in noclegi if z.status == StatusRezerwacji.DO_DECYZJI_PRZELOZONEGO), None)
    # S22IT1S0P2-40: rezerwacja wstrzymana ponad limitem i katalog obiektów do samodzielnego wyboru
    wstrzymana = wstrzymana_rezerwacja(s, d)
    if wstrzymana is not None:
        obiekty[wstrzymana.id_obiektu] = s.get(ObiektZakwaterowania, wstrzymana.id_obiektu)
    w_limicie = propozycje_w_limicie(s, d)
    wolne = d.status == Status.ZATWIERDZONY and not wybrane and not oczekuje
    return dict(
        d=d,
        w_limicie=w_limicie,
        z_odstepstwem=[z for z in propozycje if z.wymaga_odstepstwa],
        obiekty=obiekty,
        wybrane=wybrane,
        oczekuje=oczekuje,
        mozna_wybrac=wolne and bool(propozycje),
        mozna_szukac=wolne and d.potrzeba_zakwaterowania,
        wstrzymana=wstrzymana if wolne else None,
        odstepstwo_dla_wstrzymanej=wolne and wstrzymana is not None and not w_limicie,
        katalog=katalog_obiektow(s, d) if wolne else [],
        limit=LIMIT_NOCLEGOWY,
        # S22IT1S0P2-15: same obiekty cywilne w limicie (brak miejsc wojskowych) i odrzucenie wszystkich
        brak_wojskowych=komunikat_brak_wojskowych(miejscowosc_delegacji(s, d))
        if wolne and w_limicie and all(obiekty[z.id_obiektu].rodzaj != "Wojskowy" for z in w_limicie)
        else None,
        do_uzgodnienia=any(z.status == StatusRezerwacji.DO_UZGODNIENIA for z in noclegi) and not wybrane,
    )


@router.get("/wnioski/{id_delegacji}/zakwaterowanie", response_class=HTMLResponse)
def zakwaterowanie(
    id_delegacji: str,
    request: Request,
    wynik: str | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """S22IT1S0P2-99: obiekty w limicie noclegowym z kosztem i czasem dojazdu na miejsce zadania."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    kontekst = dane_zakwaterowania(s, d)
    return strona(request, s, "zakwaterowanie.html", uzytkownik, **kontekst, komunikat=KOMUNIKATY.get(wynik))


@router.post("/wnioski/{id_delegacji}/zakwaterowanie", response_class=HTMLResponse)
async def wybierz_zakwaterowanie(
    id_delegacji: str,
    request: Request,
    id_zakwaterowania: str = Form(""),
    uzasadnienie: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Wybór obiektu; wariant wymagający odstępstwa (3a) wymaga uzasadnienia i trafia do przełożonego."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    kontekst = dane_zakwaterowania(s, d)
    numer = _na_liczbe(id_zakwaterowania)
    dostepne = kontekst["w_limicie"] + kontekst["z_odstepstwem"]
    if kontekst["odstepstwo_dla_wstrzymanej"]:  # S22IT1S0P2-40 (2a): wniosek o odstępstwo dla wstrzymanego obiektu
        dostepne.append(kontekst["wstrzymana"])
    wybor = next((z for z in dostepne if z.id_zakwaterowania == numer), None)
    uzasadnienie = uzasadnienie.strip()
    komunikat = None
    if not kontekst["mozna_wybrac"] and not kontekst["odstepstwo_dla_wstrzymanej"]:
        komunikat = "Zakwaterowanie zostało już wybrane albo nie ma propozycji do wyboru."
    elif wybor is None:
        komunikat = "Wybierz obiekt zakwaterowania."
    elif wybor.wymaga_odstepstwa and not uzasadnienie:
        komunikat = "Ten obiekt wymaga odstępstwa od limitu – podaj uzasadnienie wyboru."
    if komunikat:
        return strona(
            request,
            s,
            "zakwaterowanie.html",
            uzytkownik,
            **kontekst,
            komunikat=komunikat,
            blad=True,
            zaznaczony=numer,
            uzasadnienie=uzasadnienie,
        )

    dane = {"id_zakwaterowania": wybor.id_zakwaterowania, "uzasadnienie": uzasadnienie or None}
    await broker.publikuj(Komunikat(typ=Typ.WYBOR_ZAKWATEROWANIA, id_delegacji=d.id_delegacji, dane=dane))
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/zakwaterowanie?wynik={WYNIK_WYBOR}", status_code=303)


# ---------------------------------------------------------------- limit noclegowy i odstępstwo (S22IT1S0P2-40)


@router.post("/wnioski/{id_delegacji}/zakwaterowanie/katalog", response_class=HTMLResponse)
async def wybierz_obiekt_z_katalogu(
    id_delegacji: str,
    request: Request,
    id_obiektu: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Podzadanie 153: delegowany wybiera inny obiekt; ponad limitem system wstrzyma rezerwację."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    try:
        await przyjmij_wybor_obiektu(s, broker, d.id_delegacji, uzytkownik, id_obiektu.strip())
    except HTTPException as e:
        if e.status_code != 409:
            raise
        return strona(
            request, s, "zakwaterowanie.html", uzytkownik, **dane_zakwaterowania(s, d), komunikat=e.detail, blad=True
        )
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/zakwaterowanie?wynik={WYNIK_OBIEKT}", status_code=303)


def wniosek_dla_przelozonego(s: Session, id_delegacji: str, uzytkownik: Zolnierz) -> tuple[Delegacja, dict]:
    d = s.get(Delegacja, id_delegacji)
    if d is None or uzytkownik.id_zolnierza != przelozony(s, d):
        raise OdmowaDostepu(404, "Nie znaleziono delegacji")
    z = wniosek_o_odstepstwo(s, d)
    obiekt = s.get(ObiektZakwaterowania, z.id_obiektu) if z else None
    noce = max(1, (z.data_do - z.data_od).days) if z else 0
    return d, dict(
        d=d,
        z=z,
        obiekt=obiekt,
        limit=LIMIT_NOCLEGOWY,
        nadwyzka=(z.koszt_calkowity - LIMIT_NOCLEGOWY * noce) if z else None,
        budzet=dostepny_budzet(s, d),
    )


@router.get("/wnioski/{id_delegacji}/odstepstwo", response_class=HTMLResponse)
def odstepstwo(
    id_delegacji: str,
    request: Request,
    wynik: str | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Podzadanie 155: przełożony rozpatruje wniosek o odstępstwo od limitu noclegowego."""
    _d, kontekst = wniosek_dla_przelozonego(s, id_delegacji, uzytkownik)
    return strona(request, s, "odstepstwo.html", uzytkownik, **kontekst, komunikat=KOMUNIKATY.get(wynik))


@router.post("/wnioski/{id_delegacji}/odstepstwo", response_class=HTMLResponse)
async def decyzja_o_odstepstwie(
    id_delegacji: str,
    request: Request,
    zgoda: str = Form(""),
    uzasadnienie: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    d, kontekst = wniosek_dla_przelozonego(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    try:
        decyzja = DecyzjaOdstepstwaIn(zgoda=zgoda == "tak", uzasadnienie=uzasadnienie)
        await przyjmij_decyzje_odstepstwa(s, broker, d.id_delegacji, uzytkownik, decyzja)
    except (ValidationError, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code != 409:
            raise
        komunikat = (
            str(e.detail) if isinstance(e, HTTPException) else e.errors()[0]["msg"].removeprefix("Value error, ")
        )
        return strona(
            request, s, "odstepstwo.html", uzytkownik, **kontekst, komunikat=komunikat, blad=True, uwagi=uzasadnienie
        )
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/odstepstwo?wynik={WYNIK_ODSTEPSTWO}", status_code=303)


# ---------------------------------------------------------------- opóźnienie realizacji zlecenia (S22IT1S0P2-163)


@router.post("/wnioski/{id_delegacji}/zlecenie-transportu", response_class=HTMLResponse)
async def decyzja_o_oczekiwaniu(
    id_delegacji: str,
    request: Request,
    czekam: str = Form(""),
    powod: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Krok 3: delegowany czeka na realizację zlecenia albo rezygnuje (3a) – resztę wykonuje Agent Monitorujący."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    try:
        await przyjmij_decyzje_oczekiwania(
            s, broker, d.id_delegacji, uzytkownik, OczekiwanieIn(czekam=czekam == "tak", powod=powod)
        )
    except HTTPException as e:
        if e.status_code != 409:
            raise
        return RedirectResponse(f"/app/wnioski/{id_delegacji}", status_code=303)
    wynik = "zlecenie-oczekiwanie" if czekam == "tak" else "zlecenie-wycofane"
    return RedirectResponse(f"/app/wnioski/{id_delegacji}?wynik={wynik}", status_code=303)


@router.post("/wnioski/{id_delegacji}/zakwaterowanie/odrzucenie", response_class=HTMLResponse)
async def odrzuc_zakwaterowanie(
    id_delegacji: str,
    request: Request,
    przyczyna: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """S22IT1S0P2-15 (3a–4a): żaden obiekt nie odpowiada delegowanemu – sprawę przejmuje osoba odpowiedzialna."""
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    komunikat = None
    if len(przyczyna.strip()) < 3:
        komunikat = "Podaj przyczynę odrzucenia wszystkich obiektów."
    else:
        try:
            await przyjmij_odrzucenie_zakwaterowania(s, broker, d.id_delegacji, uzytkownik, przyczyna)
        except HTTPException as e:
            if e.status_code != 409:
                raise
            komunikat = e.detail
    if komunikat:
        return strona(
            request, s, "zakwaterowanie.html", uzytkownik, **dane_zakwaterowania(s, d), komunikat=komunikat, blad=True
        )
    return RedirectResponse(
        f"/app/wnioski/{id_delegacji}/zakwaterowanie?wynik={WYNIK_ODRZUCENIE_NOCLEGOW}", status_code=303
    )


# ---------------------------------------------------------------- zmiana w podróży (S22IT1S0P2-34, podzadanie 149)

WYNIK_AKCEPTACJA = "zmiana-zaakceptowana"
WYNIK_ODRZUCENIE_ZMIANY = "zmiana-odrzucona"
WYNIK_ODRZUCENIE_PROPOZYCJI = "propozycja-odrzucona"  # S22IT1S0P2-203 (4a–5a)
WYNIK_ZATWIERDZENIE_PLANU = "plan-zatwierdzony"  # S22IT1S0P2-203 (2a)
WYNIK_ODMOWA_PLANU = "plan-odrzucony"
KOMUNIKATY_ZMIANY = {
    WYNIK_AKCEPTACJA: "Akceptacja przekazana – system zaktualizuje plan i dokumentację delegacji oraz poinformuje "
    "przełożonego.",
    WYNIK_ODRZUCENIE_ZMIANY: "Odrzucenie przekazane – sprawę przejmie osoba dyżurna jednostki.",
    WYNIK_ODRZUCENIE_PROPOZYCJI: "Odrzucenie przekazane – za chwilę zobaczysz pozostałe warianty zastępcze do wyboru.",
    WYNIK_ZATWIERDZENIE_PLANU: "Zgoda przekazana – propozycja trafi do delegowanego.",
    WYNIK_ODMOWA_PLANU: "Odmowa przekazana – sprawę przejmie osoba dyżurna jednostki.",
}


def dane_zmian(s: Session, d: Delegacja) -> dict:
    zmiany = [opis_zmiany(s, z) for z in zmiany_uslug(s, d)]
    return dict(
        d=d,
        zmiany=zmiany,
        oczekujaca=next((z for z in zmiany if z["status"] == StatusZmianyUslugi.OCZEKUJE), None),
        plan_do_zatwierdzenia=next((z for z in zmiany if z["status"] == StatusZmianyUslugi.DO_ZATWIERDZENIA), None),
    )


@router.get("/wnioski/{id_delegacji}/zmiana-w-podrozy", response_class=HTMLResponse)
def zmiana_w_podrozy(
    id_delegacji: str,
    request: Request,
    wynik: str | None = None,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Powiadomienie o zmianie w podróży z rozwiązaniem zastępczym i historia zmian delegacji."""
    d = dostep_do_podrozy(s, id_delegacji, uzytkownik)
    return strona(
        request, s, "zmiana_w_podrozy.html", uzytkownik, **dane_zmian(s, d), komunikat=KOMUNIKATY_ZMIANY.get(wynik)
    )


@router.post("/wnioski/{id_delegacji}/zmiana-w-podrozy", response_class=HTMLResponse)
async def odpowiedz_na_zmiane_w_podrozy(
    id_delegacji: str,
    request: Request,
    id_zmiany: str = Form(""),
    odpowiedz: str = Form(""),
    uzasadnienie: str = Form(""),
    id_wariantu: str = Form(""),
    id_odrzucanego: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """Akceptacja albo odrzucenie rozwiązania zastępczego przez delegowanego (203: także wybór z pozostałych)."""
    d = dostep_do_podrozy(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    akceptacja = odpowiedz == "akceptuje"
    try:
        dane = OdpowiedzNaZmianeIn(
            id_zmiany=_na_liczbe(id_zmiany) or 0,
            akceptacja=akceptacja,
            uzasadnienie=uzasadnienie,
            id_wariantu=_na_liczbe(id_wariantu) if akceptacja else None,
            id_odrzucanego=_na_liczbe(id_odrzucanego) if odpowiedz == "odrzucam" else None,
            odrzuc_wszystkie=odpowiedz == "odrzucam_wszystkie",
        )
        zmiana = next((z for z in zmiany_uslug(s, d) if z.id_zmiany == dane.id_zmiany), None)
        pozostale = opis_zmiany(s, zmiana)["warianty"] if zmiana is not None else []
        mial_propozycje = zmiana is not None and (
            zmiana.id_przejazdu_zastepczego or zmiana.id_zakwaterowania_zastepczego
        )
        await przyjmij_odpowiedz_na_zmiane(s, broker, id_delegacji, uzytkownik, dane)
    except (ValidationError, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code not in (404, 409):
            raise
        komunikat = str(e.detail) if isinstance(e, HTTPException) else "Wskaż zmianę, na którą odpowiadasz."
        return strona(
            request, s, "zmiana_w_podrozy.html", uzytkownik, **dane_zmian(s, d), komunikat=komunikat, blad=True
        )
    if akceptacja:
        wynik = WYNIK_AKCEPTACJA
    else:
        wybor_z_listy = mial_propozycje and pozostale and not dane.odrzuc_wszystkie
        wynik = WYNIK_ODRZUCENIE_PROPOZYCJI if wybor_z_listy else WYNIK_ODRZUCENIE_ZMIANY
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/zmiana-w-podrozy?wynik={wynik}", status_code=303)


@router.post("/wnioski/{id_delegacji}/zmiana-w-podrozy/zatwierdzenie", response_class=HTMLResponse)
async def zatwierdzenie_planu_zastepczego(
    id_delegacji: str,
    request: Request,
    id_zmiany: str = Form(""),
    decyzja: str = Form(""),
    uzasadnienie: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    """S22IT1S0P2-203 (2a): przełożony zatwierdza propozycję wybraną przez model z niską pewnością albo odmawia."""
    d = dostep_do_podrozy(s, id_delegacji, uzytkownik)
    formularz = await request.form()
    sprawdz_csrf(request, request.headers.get("X-CSRF-Token") or formularz.get("csrf"))
    zgoda = decyzja == "zgoda"
    try:
        dane = ZatwierdzeniePlanuIn(id_zmiany=_na_liczbe(id_zmiany) or 0, zgoda=zgoda, uzasadnienie=uzasadnienie)
        await przyjmij_zatwierdzenie_planu(s, broker, id_delegacji, uzytkownik, dane)
    except (ValidationError, HTTPException) as e:
        if isinstance(e, HTTPException) and e.status_code not in (404, 409):
            raise
        komunikat = str(e.detail) if isinstance(e, HTTPException) else "Wskaż propozycję, którą zatwierdzasz."
        return strona(
            request, s, "zmiana_w_podrozy.html", uzytkownik, **dane_zmian(s, d), komunikat=komunikat, blad=True
        )
    wynik = WYNIK_ZATWIERDZENIE_PLANU if zgoda else WYNIK_ODMOWA_PLANU
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/zmiana-w-podrozy?wynik={wynik}", status_code=303)


HOTELE = "/wnioski/{id_delegacji}/zakwaterowanie/hotele"


def _delegacja_hotelu(s, id_delegacji, uzytkownik):
    d = delegacja_do_organizacji(s, id_delegacji, uzytkownik)
    if not dane_zakwaterowania(s, d)["mozna_szukac"]:
        raise HTTPException(409, "Wyszukiwanie wymaga zatwierdzonej delegacji z noclegiem do wyboru.")
    return d


@router.get(HOTELE, response_class=HTMLResponse)
def wyszukiwarka_hoteli(
    id_delegacji: str,
    request: Request,
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    d = _delegacja_hotelu(s, id_delegacji, uzytkownik)
    dane = dict(miasto=miejscowosc_zadania(s, d) or "", od=d.data_wyjazdu or "", do=d.data_powrotu or "")
    return strona(request, s, "hotele.html", uzytkownik, d=d, dane=dane, limit=LIMIT_NOCLEGOWY)


@router.post(HOTELE, response_class=HTMLResponse)
def wyszukaj_hotele(
    id_delegacji: str,
    request: Request,
    miasto: str = Form(""),
    od: str = Form(""),
    do: str = Form(""),
    s: Session = Depends(get_sesja),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    d = _delegacja_hotelu(s, id_delegacji, uzytkownik)
    dane = dict(miasto=miasto.strip(), od=od, do=do)
    blad = ""
    wyniki = []
    try:
        kryteria = liteapi.Kryteria.model_validate(dane)
        wyniki = [(o, hotele.podpisz(d, o)) for o in liteapi.szukaj(kryteria)]
    except ValidationError:
        blad = "Wpisz miejscowość i obie daty. Wymeldowanie musi nastąpić po zameldowaniu."
    except liteapi.NiedostepneHotele:
        blad = "Wyszukiwarka LiteAPI jest niedostępna. Spróbuj ponownie później."
    return strona(
        request, s, "hotele.html", uzytkownik, d=d, dane=dane, wyniki=wyniki, blad=blad, limit=LIMIT_NOCLEGOWY
    )


@router.post(HOTELE + "/dodaj", response_class=HTMLResponse)
async def dodaj_hotel(
    id_delegacji: str,
    request: Request,
    token: str = Form(""),
    uzasadnienie: str = Form(""),
    s: Session = Depends(get_sesja),
    broker: Broker = Depends(get_broker),
    uzytkownik: Zolnierz = Depends(biezacy_uzytkownik),
):
    d = _delegacja_hotelu(s, id_delegacji, uzytkownik)
    try:
        oferta = hotele.odczytaj(d, token)
        if oferta.ponad_limit and not uzasadnienie.strip():
            raise HTTPException(422, "Uzasadnij wybór hotelu ponad limitem.")
        if oferta.ponad_limit and not przelozony(s, d):
            raise HTTPException(409, "Brak przełożonego do zatwierdzenia odstępstwa.")
        z = hotele.dodaj_propozycje(s, d, oferta)
    except HTTPException as exc:
        dane = dict(miasto=miejscowosc_zadania(s, d) or "", od=d.data_wyjazdu or "", do=d.data_powrotu or "")
        odpowiedz = strona(
            request, s, "hotele.html", uzytkownik, d=d, dane=dane, blad=exc.detail, limit=LIMIT_NOCLEGOWY
        )
        odpowiedz.status_code = exc.status_code
        return odpowiedz
    wynik = "hotel"
    if oferta.ponad_limit:
        dane = {"id_zakwaterowania": z.id_zakwaterowania, "uzasadnienie": uzasadnienie.strip()}
        s.commit()  # Agent odczytuje propozycję w osobnej sesji.
        await broker.publikuj(Komunikat(typ=Typ.WYBOR_ZAKWATEROWANIA, id_delegacji=id_delegacji, dane=dane))
        wynik = "hotel-odstepstwo"
    return RedirectResponse(f"/app/wnioski/{id_delegacji}/zakwaterowanie?wynik={wynik}", status_code=303)
