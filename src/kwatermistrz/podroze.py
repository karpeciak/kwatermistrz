"""Wspólne reguły porównania i walidacji podróży (S22IT1S0P2-27, -57).

Terminowość jest warunkiem nadrzędnym. Wśród połączeń spełniających termin
standardowo porównujemy koszt, bezpieczeństwo, przesiadki, punktualność i czas.
Brak godziny zakończenia zajęć w modelu wymaga ręcznej kontroli czasu powrotu.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal
from unicodedata import normalize
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .koszty_przejazdu import opis_kosztu
from .models import (
    Delegacja,
    LogDecyzji,
    LogOperacji,
    Polaczenie,
    Przedsiewziecie,
    Przejazd,
    Status,
    StatusRezerwacji,
)
from .przynaleznosc import jednostka_delegacji
from .stawki import POJAZDY_JEDNOSTKI

Kryterium = Literal["standardowe", "koszt", "czas", "bezpieczenstwo", "punktualnosc"]
KRYTERIA = {
    "standardowe": "Standardowe",
    "koszt": "Najniższy koszt",
    "czas": "Najkrótszy czas",
    "bezpieczenstwo": "Bezpieczeństwo",
    "punktualnosc": "Punktualność",
}
KIERUNKI = ("Tam", "Powrót")
PROG_ROZNICY_CZASU_MIN = 60  # próg prezentacji MVP; do uzgodnienia z PO
SRODKI_TRANSPORTU = {
    "kolej": "Kolej",
    "autobus": "Autobus",
    "transport wojskowy": "Transport wojskowy",
    "pojazd służbowy": "Pojazd z jednostki",
    "samochód prywatny": "Pojazd prywatny",
}


class BladPodrozy(ValueError):
    pass


def nazwa_miejscowosci(wartosc: str) -> str:
    return " ".join(normalize("NFC", wartosc).split()).casefold()


def nazwa_transportu(wartosc: str | None) -> str:
    slowo = nazwa_miejscowosci(wartosc or "")
    return {"pociąg": "kolej", "pociag": "kolej", "pojazd z jednostki": "pojazd służbowy"}.get(slowo, slowo)


def preferencja(d: Delegacja) -> str:
    return nazwa_transportu(d.srodek_transportu or d.dane_wniosku.get("srodek_transportu"))


def zgodny_transport(d: Delegacja, srodek: str) -> bool:
    return not preferencja(d) or nazwa_transportu(srodek) == preferencja(d)


# S22IT1S0P2-245: punktualność i ocena bezpieczeństwa to szacunek systemu – ekran pokazuje je tylko do odczytu.
# Rozkład PKP PLK ich nie podaje; formularze nie pozwalają ich zmieniać (wcześniej -27 i -229 miały pola edytowalne).
DOMYSLNA_PUNKTUALNOSC = Decimal("85")
POJAZD_PRYWATNY = "samochód prywatny"
DOMYSLNA_OCENA_BEZPIECZENSTWA = 5
POLA_OCENY_SYSTEMU = ("punktualnosc", "ocena_bezpieczenstwa")

# Połączenia utworzone dla jednej delegacji leżą w tej samej tabeli co wspólna ewidencja połączeń
PREFIKS_OFERTY = "M-"  # oferta ręczna albo kurs dodany z rozkładu PKP PLK
PREFIKS_WLASNY = "W-"  # S22IT1S0P2-246: własny dojazd samochodem prywatnym


def polaczenie_jednej_delegacji(p: Polaczenie) -> bool:
    """Połączenie konkretnej delegacji, a nie wspólnej ewidencji – agenci nie proponują go innym delegacjom."""
    return p.id_polaczenia.startswith((PREFIKS_OFERTY, PREFIKS_WLASNY))


class WariantPodrozyIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    klucz: UUID
    kierunek: Literal["Tam", "Powrót"]
    przewoznik: str = Field(min_length=1, max_length=100)
    srodek_transportu: Literal["kolej", "autobus", "transport wojskowy", "pojazd służbowy", "samochód prywatny"]
    godzina_odjazdu: time
    czas_min: int = Field(gt=0, le=2880)
    koszt: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    liczba_przesiadek: int = Field(ge=0, le=20)
    punktualnosc: Decimal = Field(DOMYSLNA_PUNKTUALNOSC, ge=0, le=100)
    ocena_bezpieczenstwa: int = Field(DOMYSLNA_OCENA_BEZPIECZENSTWA, ge=1, le=5)
    zrodlo: str = Field(min_length=3, max_length=1000)

    @model_validator(mode="after")
    def bez_strefy(self):
        if self.godzina_odjazdu.tzinfo is not None:
            raise ValueError("Podaj lokalną godzinę odjazdu bez strefy")
        return self

    @property
    def id_polaczenia(self) -> str:
        return PREFIKS_OFERTY + self.klucz.hex[:18]


class WariantRozkladuIn(WariantPodrozyIn):
    """Połączenie z rozkładu PKP PLK (S22IT1S0P2-229) – dane kursu z rozkładu.

    S22IT1S0P2-240: bez ceny – koszt wylicza Agent Transportu z odległości trasy i stawki za km.
    """

    koszt: None = None
    zrodlo_rozkladu: Literal["PKP PLK"]
    numer_kursu: str = Field(min_length=1, max_length=40)
    data_przejazdu: date
    skad: str = Field(min_length=2, max_length=100)
    dokad: str = Field(min_length=2, max_length=100)

    @model_validator(mode="after")
    def tylko_kolej(self):
        if self.srodek_transportu != "kolej" or self.liczba_przesiadek != 0:
            raise ValueError("Połączenie z rozkładu PKP PLK to bezpośredni przejazd koleją")
        return self


def wariant_z_komunikatu(dane: dict) -> WariantPodrozyIn:
    pola = {k: v for k, v in dane.items() if k != "id_osoby"}
    return (WariantRozkladuIn if "zrodlo_rozkladu" in pola else WariantPodrozyIn).model_validate(pola)


def granice_przejazdu(s: Session, d: Delegacja) -> dict:
    """Najpóźniejszy przyjazd (Tam) i najwcześniejszy odjazd (Powrót) połączenia z rozkładu (przegląd PO, -229).

    Data przejazdu może wykraczać poza termin delegacji (np. dojazd dzień wcześniej). Tam: przyjazd nie później
    niż rozpoczęcie przedsięwzięcia. Powrót: odjazd nie wcześniej niż dzień zakończenia przedsięwzięcia (model nie ma
    godziny zakończenia). Bez przedsięwzięcia w miejscu delegacji granicami są dzień wyjazdu i dzień powrotu.
    """
    p = s.get(Przedsiewziecie, d.id_przedsiewziecia) if d.id_przedsiewziecia else None
    if not (p and nazwa_miejscowosci(p.miejscowosc) == nazwa_miejscowosci(d.miejsce_docelowe or "")):
        p = None
    rozpoczecie = termin(s, d)
    if rozpoczecie is not None:
        tam, opis_tam = rozpoczecie, f"po rozpoczęciu przedsięwzięcia ({rozpoczecie:%d.%m.%Y %H:%M})"
    elif p is not None:
        tam = datetime.combine(p.data_rozpoczecia + timedelta(days=1), time())
        opis_tam = f"po dniu rozpoczęcia przedsięwzięcia ({p.data_rozpoczecia:%d.%m.%Y})"
    else:
        tam = datetime.combine(d.data_wyjazdu + timedelta(days=1), time())
        opis_tam = f"po dniu wyjazdu delegacji ({d.data_wyjazdu:%d.%m.%Y})"
    koniec = p.data_zakonczenia if p is not None else d.data_powrotu
    opis_powrotu = (
        f"przed dniem zakończenia przedsięwzięcia ({koniec:%d.%m.%Y})"
        if p is not None
        else f"przed dniem powrotu delegacji ({koniec:%d.%m.%Y})"
    )
    return {
        "Tam": (tam, opis_tam),
        "Powrót": (datetime.combine(koniec, time()), opis_powrotu),
    }


def powod_blokady_przejazdu(granice: dict, kierunek: str, odjazd: datetime, przyjazd: datetime) -> str | None:
    """Dlaczego połączenia nie można dodać – None, gdy spełnia regułę dla kierunku."""
    granica, opis = granice[kierunek]
    if kierunek == "Tam" and przyjazd > granica:
        return f"Przyjazd {przyjazd:%d.%m.%Y %H:%M} – {opis}."
    if kierunek == "Powrót" and odjazd < granica:
        return f"Odjazd {odjazd:%d.%m.%Y %H:%M} – {opis}."
    return None


def poza_terminem_delegacji(d: Delegacja, data_przejazdu: date) -> bool:
    """Przejazd poza datami delegacji – rozliczenie i tak liczy czas z godzin przejazdów (S22IT1S0P2-242)."""
    if d.data_wyjazdu is None or d.data_powrotu is None:
        return False
    return not (d.data_wyjazdu <= data_przejazdu <= d.data_powrotu)


def czas_podrozy_z_przejazdow(s: Session, d: Delegacja) -> dict:
    """S22IT1S0P2-242: czas podróży do należności – od odjazdu wybranego przejazdu Tam do przyjazdu wybranego Powrót.

    Decyzja PO: liczymy z godzin przejazdów, także poza terminem delegacji, bez ponownej akceptacji. Brak wybranego
    przejazdu w kierunku (indywidualne uzgodnienie, pojazd prywatny, odwołanie bez zastępczego) = `None` w tym kierunku.
    """
    wynik = {"wyjazd": None, "powrot": None, "przejazd_tam": None, "przejazd_powrot": None}
    for r, pol in s.execute(
        select(Przejazd, Polaczenie)
        .join(Polaczenie, Polaczenie.id_polaczenia == Przejazd.id_polaczenia)
        .where(Przejazd.id_delegacji == d.id_delegacji, Przejazd.status == StatusRezerwacji.WYBRANA)
    ).all():
        if r.srodek_transportu == POJAZD_PRYWATNY:
            continue  # S22IT1S0P2-246: godziny własnego dojazdu są orientacyjne – czas podaje delegowany
        # Z dokładnością do minuty – jak formularz rozliczenia (datetime-local); dane sprzed #55 mogą mieć sekundy
        odjazd = datetime.combine(r.data_przejazdu, pol.godzina_odjazdu).replace(second=0, microsecond=0)
        przyjazd = odjazd + timedelta(minutes=pol.czas_min)
        kurs = " ".join(filter(None, (pol.przewoznik, r.numer_kursu)))
        if r.kierunek == "Tam" and (wynik["wyjazd"] is None or odjazd < wynik["wyjazd"]):
            wynik["wyjazd"] = odjazd
            wynik["przejazd_tam"] = f"{kurs}, {pol.skad} → {pol.dokad}, odjazd {odjazd:%d.%m.%Y %H:%M}"
        if r.kierunek == "Powrót" and (wynik["powrot"] is None or przyjazd > wynik["powrot"]):
            wynik["powrot"] = przyjazd
            wynik["przejazd_powrot"] = f"{kurs}, {pol.skad} → {pol.dokad}, przyjazd {przyjazd:%d.%m.%Y %H:%M}"
    return wynik


def _do_minuty(moment: datetime) -> datetime:
    return moment.replace(second=0, microsecond=0)


def zrodlo_czasu_podrozy(czas: dict, wyjazd: datetime | None, powrot: datetime | None) -> str:
    """Skąd pochodzi zapisany czas podróży – do logu decyzji i weryfikacji (Agent Zgodności)."""
    czesci = []
    for nazwa, zapisany, z_przejazdu, opis in (
        ("wyjazd", wyjazd, czas["wyjazd"], czas["przejazd_tam"]),
        ("powrót", powrot, czas["powrot"], czas["przejazd_powrot"]),
    ):
        if zapisany is not None and z_przejazdu is not None and _do_minuty(zapisany) == _do_minuty(z_przejazdu):
            czesci.append(f"{nazwa} z wybranego przejazdu ({opis})")
        elif z_przejazdu is not None:
            czesci.append(f"{nazwa} podał delegowany (przejazd: {z_przejazdu:%d.%m.%Y %H:%M})")
        else:
            czesci.append(f"{nazwa} podał delegowany (brak wybranego przejazdu)")
    return "; ".join(czesci)


def trasa_delegacji(s: Session, d: Delegacja) -> tuple[str, str]:
    jednostka = jednostka_delegacji(s, d)
    return (jednostka.miejscowosc if jednostka else "", d.miejsce_docelowe or "")


def decyzja_do_uzgodnienia(s: Session, d: Delegacja) -> bool:
    ostatnia = s.scalar(
        select(LogDecyzji)
        .join(LogOperacji)
        .where(
            LogOperacji.id_delegacji == d.id_delegacji,
            LogOperacji.id_agenta == "AG-04",
            LogDecyzji.typ_decyzji == "Zapis wyboru podróży",
        )
        .order_by(LogDecyzji.id_decyzji.desc())
    )
    return ostatnia is not None and ostatnia.wybrany_wariant == "Do uzgodnienia"


def sprawdz_dodanie_wariantu(s: Session, d: Delegacja) -> None:
    if d.status != Status.ZATWIERDZONY:
        raise BladPodrozy("Oferty można dodawać po zatwierdzeniu wniosku")
    if not d.data_wyjazdu or not d.data_powrotu or not d.miejsce_docelowe:
        raise BladPodrozy("Wniosek musi zawierać miejsce i daty podróży")
    if any(r.status != StatusRezerwacji.PROPOZYCJA for r in przejazdy(s, d)) or decyzja_do_uzgodnienia(s, d):
        raise BladPodrozy("Decyzja dotycząca podróży została już zapisana")


class WyborPodrozy(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id_tam: int | None = Field(default=None, gt=0)
    id_powrot: int | None = Field(default=None, gt=0)
    odrzuc_wszystkie: bool = False
    uzasadnienie: str = Field(default="", max_length=2000)
    kryterium: Kryterium = "standardowe"
    zgoda_na_zmiane_transportu: bool = False

    @model_validator(mode="after")
    def sprawdz_wybor(self):
        if self.odrzuc_wszystkie:
            if self.id_tam is not None or self.id_powrot is not None:
                raise ValueError("Odrzucenie wszystkich nie może zawierać wybranego przejazdu")
            if not self.uzasadnienie:
                raise ValueError("Podaj przyczynę odrzucenia wszystkich wariantów")
        elif self.id_tam is None or self.id_powrot is None:
            raise ValueError("Wybierz przejazd tam i z powrotem")
        return self


def przejazdy(s: Session, d: Delegacja) -> list[Przejazd]:
    return list(
        s.scalars(select(Przejazd).where(Przejazd.id_delegacji == d.id_delegacji).order_by(Przejazd.id_przejazdu))
    )


def termin(s: Session, d: Delegacja) -> datetime | None:
    p = s.get(Przedsiewziecie, d.id_przedsiewziecia) if d.id_przedsiewziecia else None
    if (
        p
        and p.godzina_rozpoczecia
        and nazwa_miejscowosci(p.miejscowosc) == nazwa_miejscowosci(d.miejsce_docelowe or "")
        and (d.data_wyjazdu is None or d.data_wyjazdu <= p.data_rozpoczecia)
        and (d.data_powrotu is None or p.data_rozpoczecia <= d.data_powrotu)
    ):
        return datetime.combine(p.data_rozpoczecia, p.godzina_rozpoczecia)
    return None


def przyjazd(p: Polaczenie, data) -> datetime:
    return datetime.combine(data, p.godzina_odjazdu) + timedelta(minutes=p.czas_min)


def ocena(p: Polaczenie, data, deadline: datetime | None, kryterium: str = "standardowe") -> tuple:
    spozniony = deadline is not None and przyjazd(p, data) > deadline
    wspolne = (p.koszt, -p.ocena_bezpieczenstwa, p.liczba_przesiadek, -p.punktualnosc, p.czas_min)
    priorytet = {
        "standardowe": (),
        "koszt": (),
        "czas": (p.czas_min,),
        "bezpieczenstwo": (-p.ocena_bezpieczenstwa,),
        "punktualnosc": (-p.punktualnosc,),
    }[kryterium]
    return (spozniony, *priorytet, *wspolne, p.id_polaczenia)


def ocena_wariantu(w: dict, kryterium: str = "standardowe") -> tuple:
    """S22IT1S0P2-240: jak `ocena`, ale z kosztem wariantu (km × stawka albo cena oferty) zamiast ceny z ewidencji.

    Koszt do uzupełnienia (brak odległości) przegrywa z każdym wyliczonym kosztem (1a).
    """
    koszt = w["koszt"] if w["koszt"] is not None else Decimal("Infinity")
    wspolne = (koszt, -w["bezpieczenstwo"], w["liczba_przesiadek"], -w["punktualnosc"], w["czas_min"])
    priorytet = {
        "standardowe": (),
        "koszt": (),
        "czas": (w["czas_min"],),
        "bezpieczenstwo": (-w["bezpieczenstwo"],),
        "punktualnosc": (-w["punktualnosc"],),
    }[kryterium]
    return (w["spozniony"], *priorytet, *wspolne, w["id_polaczenia"])


def zestawienie(s: Session, d: Delegacja, kryterium: str = "standardowe") -> dict:
    deadline = termin(s, d)
    warianty = []
    for r in przejazdy(s, d):
        p = s.get(Polaczenie, r.id_polaczenia) if r.id_polaczenia else None
        if p is None:
            continue
        limit = deadline if r.kierunek == "Tam" else None
        spozniony = limit is not None and przyjazd(p, r.data_przejazdu) > limit
        warianty.append(
            {
                "id_przejazdu": r.id_przejazdu,
                "id_polaczenia": r.id_polaczenia,
                "kierunek": r.kierunek,
                "data_przejazdu": r.data_przejazdu,
                "skad": p.skad,
                "dokad": p.dokad,
                "srodek_transportu": r.srodek_transportu,
                "przewoznik": p.przewoznik,
                "godzina_odjazdu": p.godzina_odjazdu,
                "przyjazd": przyjazd(p, r.data_przejazdu),
                "czas_min": p.czas_min,
                # S22IT1S0P2-240: koszt na osobę (pojazdy jednostki – część kosztu pojazdu), opis wyliczenia
                "koszt": r.koszt_indywidualny if r.koszt_indywidualny is not None else r.koszt,
                "koszt_pojazdu": r.koszt if r.srodek_transportu in POJAZDY_JEDNOSTKI else None,
                "opis_kosztu": opis_kosztu(s, r, p),
                "zrodlo_ceny": r.zrodlo_ceny,  # S22IT1S0P2-247: cena z e-IC albo komunikat o stawce za km
                "liczba_przesiadek": p.liczba_przesiadek,
                "punktualnosc": p.punktualnosc,
                "bezpieczenstwo": p.ocena_bezpieczenstwa,
                "status": r.status,
                "uzasadnienie": r.uzasadnienie
                if zgodny_transport(d, r.srodek_transportu)
                else "Inny środek niż we wniosku — wymaga zgody na zmianę i uzasadnienia.",
                "zrodlo": r.powod_zmiany
                if p.id_polaczenia.startswith("M-")
                else "Ewidencja połączeń; dane przykładowe, bez potwierdzenia dostępności przewoźnika lub jednostki.",
                "spozniony": spozniony,
                # S22IT1S0P2-249: wybór dozwolony (decyzja PO w 242), ale bez rekomendacji i z oznaczeniem
                "poza_terminem": poza_terminem_delegacji(d, r.data_przejazdu),
                "odleglosc_km": r.odleglosc_km,  # S22IT1S0P2-239
                "zrodlo_odleglosci": r.zrodlo_odleglosci,
                "rekomendowany": False,
                "zgodny_z_preferencja": zgodny_transport(d, r.srodek_transportu),
            }
        )
    pary = [
        (tam, powrot)
        for tam in warianty
        if tam["kierunek"] == "Tam" and not tam["spozniony"]
        for powrot in warianty
        if powrot["kierunek"] == "Powrót"
        and datetime.combine(powrot["data_przejazdu"], powrot["godzina_odjazdu"])
        >= max(tam["przyjazd"], deadline or tam["przyjazd"])
    ]
    zgodne_pary = [para for para in pary if all(w["zgodny_z_preferencja"] and not w["poza_terminem"] for w in para)]

    def klucz_pary(para):
        return tuple(ocena_wariantu(w, kryterium) for w in para)

    for najlepszy in min(zgodne_pary, key=klucz_pary) if zgodne_pary else ():
        najlepszy["rekomendowany"] = True
        najlepszy["podstawa_rekomendacji"] = (
            f"Priorytet: {KRYTERIA[kryterium]}. "
            "Zgodność z preferowanym transportem i terminem; następnie koszt, bezpieczeństwo, "
            "przesiadki, punktualność i czas."
        )
    return {
        "kryterium": kryterium,
        "warianty": warianty,
        "istotna_roznica_czasu": any(
            len(czasy := [w["czas_min"] for w in warianty if w["kierunek"] == kierunek]) > 1
            and max(czasy) - min(czasy) > PROG_ROZNICY_CZASU_MIN
            for kierunek in KIERUNKI
        ),
        "brak_kierunkow": [k for k in KIERUNKI if not any(w["kierunek"] == k for w in warianty)],
        "mozna_zatwierdzic": bool(pary),
        "brak_spojnej_pary": bool(warianty) and not pary,
        "brak_spojnej_preferowanej_pary": bool(warianty) and not zgodne_pary,
        "termin_rozpoczecia": deadline,
        "trasa": trasa_delegacji(s, d),
        "preferowany_transport": preferencja(d),
        "brak_preferowanego": [
            k
            for k in KIERUNKI
            if preferencja(d)
            and not any(w["kierunek"] == k and w["zgodny_z_preferencja"] and not w["spozniony"] for w in warianty)
        ],
        "do_uzgodnienia": decyzja_do_uzgodnienia(s, d),
        "uwaga": "Przed zatwierdzeniem sprawdź, czy odjazd powrotny następuje po zakończeniu zadania.",
    }


def sprawdz_decyzje(s: Session, d: Delegacja, wybor: WyborPodrozy) -> list[Przejazd]:
    if d.status != Status.ZATWIERDZONY:
        raise BladPodrozy("Wybór podróży jest dostępny dla zatwierdzonej delegacji")
    rows = przejazdy(s, d)
    if decyzja_do_uzgodnienia(s, d):
        raise BladPodrozy("Podróż została już przekazana do uzgodnienia")
    if any(r.status != StatusRezerwacji.PROPOZYCJA for r in rows):
        raise BladPodrozy("Decyzja dotycząca podróży została już zapisana")
    if wybor.odrzuc_wszystkie:
        return []
    wybrane = [next((r for r in rows if r.id_przejazdu == i), None) for i in (wybor.id_tam, wybor.id_powrot)]
    if any(r is None for r in wybrane) or [r.kierunek for r in wybrane] != list(KIERUNKI):
        raise BladPodrozy("Wybierz istniejące warianty tej delegacji we właściwych kierunkach")
    if any(not zgodny_transport(d, r.srodek_transportu) for r in wybrane):
        if not wybor.zgoda_na_zmiane_transportu or not wybor.uzasadnienie:
            raise BladPodrozy(
                "Wybór zmienia wnioskowany środek transportu. Zaznacz zgodę na zmianę i podaj uzasadnienie "
                "albo uzupełnij ofertę preferowanego transportu."
            )
    podsumowanie = zestawienie(s, d, wybor.kryterium)
    ids_rekomendowane = {w["id_przejazdu"] for w in podsumowanie["warianty"] if w["rekomendowany"]}
    p_tam, p_powrot = [s.get(Polaczenie, r.id_polaczenia) for r in wybrane]
    if p_tam is None or p_powrot is None:
        raise BladPodrozy("Brak danych wybranego połączenia")
    koniec_tam = przyjazd(p_tam, wybrane[0].data_przejazdu)
    deadline = termin(s, d)
    if deadline is not None and koniec_tam > deadline:
        raise BladPodrozy("Przejazd nie zapewnia dotarcia na rozpoczęcie szkolenia")
    if datetime.combine(wybrane[1].data_przejazdu, p_powrot.godzina_odjazdu) < max(koniec_tam, deadline or koniec_tam):
        odjazd_powrotu = datetime.combine(wybrane[1].data_przejazdu, p_powrot.godzina_odjazdu)
        najwczesniej = max(koniec_tam, deadline or koniec_tam)
        raise BladPodrozy(
            f"Powrót rusza {odjazd_powrotu:%d.%m.%Y o %H:%M}, a najwcześniejszy możliwy odjazd "
            f"po przyjeździe i rozpoczęciu zadania to {najwczesniej:%d.%m.%Y o %H:%M}. "
            "Wybierz późniejszy powrót albo wcześniejszy dojazd."
        )
    if any(r.id_przejazdu not in ids_rekomendowane for r in wybrane) and not wybor.uzasadnienie:
        raise BladPodrozy("Podaj uzasadnienie wyboru innego niż rekomendowany")
    return wybrane
