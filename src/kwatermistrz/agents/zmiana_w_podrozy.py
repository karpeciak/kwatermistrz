"""Powiadomienie delegowanego o zmianie w podróży wraz z rozwiązaniem zastępczym – S22IT1S0P2-34 (podzadania 147–152).

Obsługę wywołuje Agent Monitorujący (AG-08):
1. Dostawca usługi (przewoźnik albo obiekt noclegowy) zgłasza zmianę: `POST /zmiany-uslug` – API identyfikuje
   delegacje w trakcie realizacji, których rezerwacje obejmuje zmiana (podzadanie 147), i dla każdej publikuje
   `zdarzenie.zmiana_uslugi` → `przygotuj_rozwiazanie` (podzadanie 148):
   - usługa dostaje status `ZAKLOCONA`, a system wybiera JEDNO rozwiązanie zastępcze zgodne z warunkami delegacji:
     przejazd na tej samej trasie i w tym samym dniu, odjeżdżający jeszcze przed nami, albo obiekt w miejscowości
     zadania z wolnymi miejscami, dojazdem na czas i ceną w limicie noclegowym – w obu przypadkach z kosztem zmiany
     mieszczącym się w budżecie jednostki,
   - rozwiązanie zapisane ze statusem `ZASTEPCZA`, a w historii delegacji (`ZmianaUslugi`) zdarzenie, koszt,
     zgodność z limitem i termin odpowiedzi; delegowany dostaje powiadomienie (podzadanie 149),
   - opóźnienie przejazdu, które nie ma lepszego zamiennika, zmienia tylko historię (`BEZ_ZMIAN`) – delegowany
     dostaje informację; brak rozwiązania → sprawa u osoby dyżurnej jednostki.
2. Delegowany akceptuje albo odrzuca rozwiązanie (`/app/wnioski/{id}/zmiana-w-podrozy`) → `decyzja.zmiana_uslugi`
   → `zapisz_odpowiedz`:
   - akceptacja (podzadanie 150): stara rezerwacja `ANULOWANA`, zastępcza `WYBRANA`, korekta budżetu jednostki,
     wpis w poleceniu wyjazdu (`zmiany_w_podrozy`, przy noclegu także sekcja `zakwaterowanie`), potwierdzenie dla
     delegowanego i informacja dla przełożonego,
   - odrzucenie: sprawa u osoby dyżurnej.
3. Brak odpowiedzi w terminie (3a–4a, podzadanie 151): cykl Agenta Monitorującego (`zmiany_po_terminie`)
   → `przekaz_po_terminie` – sprawa u osoby dyżurnej jednostki, informacja dla delegowanego.

S22IT1S0P2-203 – plan zastępczy z użyciem AI (podzadania 204–207):
- reguły przygotowują listę wariantów zastępczych w limicie i budżecie (do `MAKS_WARIANTOW`, status `ZASTEPCZA`,
  `ZmianaUslugi.warianty_zastepcze`); propozycją jest najpierw najlepszy wariant według reguł,
- po zatwierdzeniu transakcji model wybiera najlepszy wariant z tej listy i uzasadnia go prostym językiem
  (`rekomendacje_ai.INSTRUKCJA_PLANU_ZASTEPCZEGO`, `ai.decyzja_z_ai` z `dozwolone_warianty`) – wariant spoza listy
  albo zła odpowiedź oznacza wybór według reguł; decyzja w logu z uzasadnieniem i pewnością,
- dopiero wtedy delegowany dostaje powiadomienie z propozycją i powodem wyboru,
- 2a: pewność poniżej `audit.PROG_PEWNOSCI` – propozycja czeka na przełożonego (`DO_ZATWIERDZENIA`,
  `zatwierdz_plan_zastepczy`) do `CZAS_NA_ZATWIERDZENIE`; delegowany od razu wie, że propozycja jest sprawdzana,
  dostaje ją po zgodzie, a bez decyzji w terminie sprawę przejmuje osoba dyżurna,
- 4a–5a: odrzucenie propozycji (`id_odrzucanego`) pokazuje pozostałe warianty do wyboru (`id_wariantu`
  w odpowiedzi); odrzucenie wszystkich (`odrzuc_wszystkie`) – sprawa u osoby dyżurnej. Odrzucenie, które nie pasuje
  do bieżącego stanu (np. ponowione kliknięcie), jest pomijane – tak samo akceptacja innego wariantu niż pokazany
  (`id_wariantu`),
- kurs zastępczy musi być nadal osiągalny (`aktualny`, zapas `ZAPAS_NA_DOJSCIE`) przy zgodzie przełożonego,
  przy akceptacji i na liście pozostałych wariantów; gdy odjechał – pozostałe aktualne warianty albo osoba dyżurna.
"""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai import RODZAJ_MODELU, decyzja_z_ai
from ..audit import PROG_PEWNOSCI, Decyzja
from ..db import godzina_lokalna, sesja, teraz, teraz_lokalnie
from ..messaging import Komunikat, Typ
from ..models import (
    Delegacja,
    ObiektZakwaterowania,
    Polaczenie,
    PolecenieWyjazdu,
    Przedsiewziecie,
    Przejazd,
    Status,
    StatusRezerwacji,
    StatusZmianyUslugi,
    Zakwaterowanie,
    ZmianaUslugi,
    Zolnierz,
)
from ..podroze import nazwa_miejscowosci, ocena, polaczenie_jednej_delegacji, przyjazd, termin
from ..przynaleznosc import jednostka_delegacji
from ..rekomendacje_ai import INSTRUKCJA_PLANU_ZASTEPCZEGO, ZNACZNIK_AI, uzasadnienie_z_odpowiedzi
from ..stawki import LIMIT_NOCLEGOWY
from .base import BladProcesu, Kontekst, pobierz_delegacje
from .zakwaterowanie import kolejnosc, maks_czas_dojazdu, terminowy_dojazd
from .zmiana_przejazdu import dostepny_budzet, poprawne_polaczenie, trasa_przejazdu

USLUGI = ("transport", "zakwaterowanie")
RODZAJE_ZDARZEN = ("odwołanie", "opóźnienie", "zmiana terminu", "brak dostępności")
CZAS_NA_ODPOWIEDZ = timedelta(hours=2)  # termin odpowiedzi delegowanego na rozwiązanie zastępcze
# S22IT1S0P2-203 (2a): termin przełożonego na zatwierdzenie planu – po nim sprawa trafia do osoby dyżurnej
CZAS_NA_ZATWIERDZENIE = timedelta(hours=1)
CZEKA_PO_TERMINIE = (StatusZmianyUslugi.OCZEKUJE, StatusZmianyUslugi.DO_ZATWIERDZENIA)
ZAPAS_NA_DOJSCIE = timedelta(minutes=30)  # przejazd zastępczy musi odjeżdżać najwcześniej za tyle
KONTROLA_ODPOWIEDZI = "kontrola.odpowiedz_na_zmiane"  # wewnętrzny typ zadania cyklicznego
TYP_ROZWIAZANIA = "Rozwiązanie zastępcze w podróży"
TYP_ODPOWIEDZI = "Odpowiedź delegowanego na zmianę w podróży"
TYP_ZATWIERDZENIA = "Zatwierdzenie planu zastępczego przez przełożonego"  # S22IT1S0P2-203 (2a)
MAKS_WARIANTOW = 5  # tyle wariantów zastępczych reguły przekazują modelowi i delegowanemu


# ---------------------------------------------------------------- zapytania wspólne dla agenta, API i ekranu


def zmiany_uslug(s: Session, d: Delegacja) -> list[ZmianaUslugi]:
    """Historia zmian w podróży – od najnowszej."""
    return list(
        s.scalars(
            select(ZmianaUslugi)
            .where(ZmianaUslugi.id_delegacji == d.id_delegacji)
            .order_by(ZmianaUslugi.id_zmiany.desc())
        )
    )


def oczekujaca_zmiana(s: Session, d: Delegacja) -> ZmianaUslugi | None:
    return next((z for z in zmiany_uslug(s, d) if z.status == StatusZmianyUslugi.OCZEKUJE), None)


def _klasa(z: ZmianaUslugi):
    return Przejazd if z.usluga == "transport" else Zakwaterowanie


def _id(r: Przejazd | Zakwaterowanie) -> int:
    return r.id_przejazdu if isinstance(r, Przejazd) else r.id_zakwaterowania


def propozycja(s: Session, z: ZmianaUslugi) -> Przejazd | Zakwaterowanie | None:
    """Wariant zastępczy aktualnie proponowany delegowanemu (None – wybór z pozostałych po odrzuceniu)."""
    if z.usluga == "transport":
        return s.get(Przejazd, z.id_przejazdu_zastepczego) if z.id_przejazdu_zastepczego else None
    return s.get(Zakwaterowanie, z.id_zakwaterowania_zastepczego) if z.id_zakwaterowania_zastepczego else None


def warianty_zastepcze(s: Session, z: ZmianaUslugi, tylko_dostepne: bool = False) -> list[Przejazd | Zakwaterowanie]:
    """S22IT1S0P2-203: warianty przygotowane przez reguły w kolejności reguł (zmiany sprzed 203 – sama propozycja)."""
    ids = z.warianty_zastepcze or ([_id(p)] if (p := propozycja(s, z)) is not None else [])
    wynik = [r for r in (s.get(_klasa(z), i) for i in ids) if r is not None]
    return [r for r in wynik if r.status == StatusRezerwacji.ZASTEPCZA] if tylko_dostepne else wynik


def odjazd(s: Session, w: Przejazd | Zakwaterowanie | None) -> datetime | None:
    """Godzina odjazdu kursu zastępczego (czas polski z rozkładu); nocleg i przejazd bez kursu – None."""
    if not isinstance(w, Przejazd) or not w.id_polaczenia:
        return None
    p = s.get(Polaczenie, w.id_polaczenia)
    return datetime.combine(w.data_przejazdu, p.godzina_odjazdu) if p is not None else None


def aktualny(s: Session, w: Przejazd | Zakwaterowanie | None) -> bool:
    """S22IT1S0P2-203: wariant nadal osiągalny – ten sam zapas na dojście co przy jego wyborze przez reguły."""
    o = odjazd(s, w)
    return o is None or o >= teraz_lokalnie() + ZAPAS_NA_DOJSCIE


def aktualne_warianty(s: Session, z: ZmianaUslugi) -> list[Przejazd | Zakwaterowanie]:
    """Warianty zastępcze, które delegowany może jeszcze wybrać (dostępne i osiągalne)."""
    return [w for w in warianty_zastepcze(s, z, tylko_dostepne=True) if aktualny(s, w)]


def _ustaw_propozycje(s: Session, z: ZmianaUslugi, r: Przejazd | Zakwaterowanie | None) -> None:
    """Propozycja dla delegowanego: wskaźnik, koszt i zgodność z limitem (z reguł) oraz oznaczenie wariantu."""
    for w in warianty_zastepcze(s, z):
        w.rekomendowany = w is r
    if isinstance(r, Przejazd):
        z.id_przejazdu_zastepczego, z.koszt_zastepczy, z.zgodny_z_limitem = r.id_przejazdu, r.koszt, True
    elif isinstance(r, Zakwaterowanie):
        z.id_zakwaterowania_zastepczego, z.koszt_zastepczy = r.id_zakwaterowania, r.koszt_calkowity
        z.zgodny_z_limitem = r.cena_za_dobe <= LIMIT_NOCLEGOWY
    else:
        z.id_przejazdu_zastepczego = z.id_zakwaterowania_zastepczego = None
        z.koszt_zastepczy = z.zgodny_z_limitem = None


def opis_zdarzenia(s: Session, z: ZmianaUslugi) -> str:
    return f"{z.rodzaj_zdarzenia} – {opis_uslugi(s, z)}" + (f" ({z.opis})" if z.opis else "")


def powod_wyboru(r: Przejazd | Zakwaterowanie | None) -> str | None:
    """Uzasadnienie wariantu dla delegowanego – bez technicznego znacznika tekstu od modelu."""
    tekst = (r.uzasadnienie or "") if r is not None else ""
    return (tekst[len(ZNACZNIK_AI) :] if tekst.startswith(ZNACZNIK_AI) else tekst).strip() or None


def osoba_dyzurna(s: Session, d: Delegacja) -> str | None:
    """Osoba dyżurna jednostki delegowanego; bez wpisu w ewidencji – przełożony delegowanego."""
    jednostka = jednostka_delegacji(s, d)
    if jednostka is not None and jednostka.id_dyzurnego:
        return jednostka.id_dyzurnego
    wnioskodawca = s.get(Zolnierz, d.id_zolnierza)
    return wnioskodawca.id_przelozonego if wnioskodawca else None


def przelozony_delegowanego(s: Session, d: Delegacja) -> str | None:
    wnioskodawca = s.get(Zolnierz, d.id_zolnierza)
    return (wnioskodawca.id_przelozonego if wnioskodawca else None) or d.id_zatwierdzajacego


def identyfikuj_delegacje(
    s: Session, usluga: str, data: date, id_polaczenia: str | None = None, id_obiektu: str | None = None
) -> list[tuple[str, int]]:
    """Podzadanie 147: delegacje w trakcie realizacji, których rezerwacje obejmuje zmiana zgłoszona przez dostawcę.

    Zwraca pary (id delegacji, id zarezerwowanej usługi): przejazd danego kursu w danym dniu albo nocleg w danym
    obiekcie obejmujący noc z danego dnia.
    """
    if usluga == "transport":
        wiersze = s.execute(
            select(Przejazd.id_delegacji, Przejazd.id_przejazdu)
            .join(Delegacja, Delegacja.id_delegacji == Przejazd.id_delegacji)
            .where(
                Przejazd.id_polaczenia == id_polaczenia,
                Przejazd.data_przejazdu == data,
                Przejazd.status == StatusRezerwacji.WYBRANA,
                Delegacja.status == Status.W_TRAKCIE,
            )
        )
    else:
        wiersze = s.execute(
            select(Zakwaterowanie.id_delegacji, Zakwaterowanie.id_zakwaterowania)
            .join(Delegacja, Delegacja.id_delegacji == Zakwaterowanie.id_delegacji)
            .where(
                Zakwaterowanie.id_obiektu == id_obiektu,
                Zakwaterowanie.data_od <= data,
                Zakwaterowanie.data_do > data,
                Zakwaterowanie.status == StatusRezerwacji.WYBRANA,
                Delegacja.status == Status.W_TRAKCIE,
            )
        )
    return sorted((str(a), int(b)) for a, b in wiersze)


def _kwota(x: Decimal) -> str:
    return f"{x:.2f} zł"


def _opis_przejazdu(r: Przejazd, p: Polaczenie | None) -> str:
    kurs = f"{p.przewoznik} {p.skad} → {p.dokad}, odjazd {p.godzina_odjazdu:%H:%M}" if p else r.srodek_transportu
    return f"przejazd {r.kierunek.lower()} {r.data_przejazdu:%d.%m.%Y}: {kurs}"


def _opis_noclegu(z: Zakwaterowanie, o: ObiektZakwaterowania | None) -> str:
    nazwa = o.nazwa if o else z.id_obiektu
    adres = f", {o.miejscowosc}" if o else ""
    return f"nocleg {nazwa}{adres}, {z.data_od:%d.%m}–{z.data_do:%d.%m.%Y}"


def opis_uslugi(s: Session, z: ZmianaUslugi, zastepcza: bool = False) -> str:
    """Usługa objęta zmianą albo rozwiązanie zastępcze – opis do powiadomień, ekranu i dokumentacji."""
    if z.usluga == "transport":
        r = s.get(Przejazd, z.id_przejazdu_zastepczego if zastepcza else z.id_przejazdu)
        if r is None:
            return "–"
        return _opis_przejazdu(r, s.get(Polaczenie, r.id_polaczenia) if r.id_polaczenia else None)
    n = s.get(Zakwaterowanie, z.id_zakwaterowania_zastepczego if zastepcza else z.id_zakwaterowania)
    if n is None:
        return "–"
    return _opis_noclegu(n, s.get(ObiektZakwaterowania, n.id_obiektu))


# ---------------------------------------------------------------- dobór rozwiązania zastępczego (podzadanie 148)


def zastepczy_przejazd(
    s: Session, d: Delegacja, r: Przejazd, opoznienie_min: int | None = None
) -> tuple[Polaczenie, Decimal] | None:
    """Najlepszy przejazd na tej samej trasie i w tym samym dniu, osiągalny teraz i mieszczący się w budżecie."""
    oferty = zastepcze_przejazdy(s, d, r, opoznienie_min)
    return oferty[0] if oferty else None


def zastepcze_przejazdy(
    s: Session, d: Delegacja, r: Przejazd, opoznienie_min: int | None = None
) -> list[tuple[Polaczenie, Decimal]]:
    """Przejazdy na tej samej trasie i w tym samym dniu, osiągalne teraz i mieszczące się w budżecie – od najlepszego.

    Przy opóźnieniu zamiennik musi dojechać wcześniej niż opóźniony kurs – inaczej zmiana nic nie daje.
    """
    skad, dokad = trasa_przejazdu(s, d, r)
    stary = s.get(Polaczenie, r.id_polaczenia) if r.id_polaczenia else None
    najwczesniej = teraz_lokalnie() + ZAPAS_NA_DOJSCIE  # rozkład jazdy podaje czas polski, nie UTC
    deadline = termin(s, d) if r.kierunek == "Tam" else None
    granica_przyjazdu = (
        przyjazd(stary, r.data_przejazdu) + timedelta(minutes=opoznienie_min) if stary and opoznienie_min else None
    )
    budzet = dostepny_budzet(s, d)
    oferty = []
    for p in s.scalars(select(Polaczenie)):
        if p.id_polaczenia == r.id_polaczenia or polaczenie_jednej_delegacji(p) or not poprawne_polaczenie(p):
            continue
        if nazwa_miejscowosci(p.skad) != nazwa_miejscowosci(skad) or nazwa_miejscowosci(p.dokad) != nazwa_miejscowosci(
            dokad
        ):
            continue
        if datetime.combine(r.data_przejazdu, p.godzina_odjazdu) < najwczesniej:
            continue
        if deadline is not None and przyjazd(p, r.data_przejazdu) > deadline:
            continue
        if granica_przyjazdu is not None and przyjazd(p, r.data_przejazdu) >= granica_przyjazdu:
            continue
        zmiana = p.koszt - (r.koszt or Decimal("0"))
        if budzet is not None and zmiana > budzet:
            continue
        oferty.append((p, zmiana))
    oferty.sort(key=lambda o: ocena(o[0], r.data_przejazdu, deadline))
    return oferty


def zastepczy_nocleg(
    s: Session, d: Delegacja, z: Zakwaterowanie, od: date
) -> tuple[ObiektZakwaterowania, Decimal, Decimal] | None:
    """Najlepszy obiekt zastępczy według reguł (pierwszy z `zastepcze_noclegi`)."""
    oferty = zastepcze_noclegi(s, d, z, od)
    return oferty[0] if oferty else None


def zastepcze_noclegi(
    s: Session, d: Delegacja, z: Zakwaterowanie, od: date
) -> list[tuple[ObiektZakwaterowania, Decimal, Decimal]]:
    """Obiekty w miejscowości zadania z wolnym miejscem, dojazdem na czas i ceną w limicie – wojskowe pierwsze.

    Dla każdego: obiekt, koszt pobytu od `od` do końca rezerwacji i zmiana kosztu względem dotychczasowego obiektu.
    """
    p = s.get(Przedsiewziecie, d.id_przedsiewziecia) if d.id_przedsiewziecia else None
    stary = s.get(ObiektZakwaterowania, z.id_obiektu)
    miejscowosc = p.miejscowosc if p else (stary.miejscowosc if stary else d.miejsce_docelowe)
    maks_min = maks_czas_dojazdu(p.godzina_rozpoczecia if p else None)
    noce = max(1, (z.data_do - od).days)
    budzet = dostepny_budzet(s, d)
    obiekty = s.scalars(
        select(ObiektZakwaterowania).where(
            ObiektZakwaterowania.miejscowosc == miejscowosc,
            ObiektZakwaterowania.id_obiektu != z.id_obiektu,
            ObiektZakwaterowania.liczba_wolnych_miejsc > 0,
            ObiektZakwaterowania.cena_za_dobe <= LIMIT_NOCLEGOWY,
        )
    ).all()
    wynik = []
    for o in sorted(obiekty, key=kolejnosc):
        if not terminowy_dojazd(o, maks_min):
            continue
        koszt = o.cena_za_dobe * noce
        zmiana = koszt - z.cena_za_dobe * noce
        if budzet is not None and zmiana > budzet:
            continue
        wynik.append((o, koszt, zmiana))
    return wynik


def _przekaz_dyzurnemu(s: Session, d: Delegacja, z: ZmianaUslugi, ktx: Kontekst, powod: str) -> None:
    """4a: sprawę przejmuje osoba dyżurna jednostki, delegowany dostaje informację."""
    z.status = StatusZmianyUslugi.U_DYZURNEGO
    z.id_dyzurnego = osoba_dyzurna(s, d)
    for zastepcza in warianty_zastepcze(s, z, tylko_dostepne=True):  # S22IT1S0P2-203: wszystkie warianty z listy
        zastepcza.status = StatusRezerwacji.ANULOWANA
    if z.rodzaj_zdarzenia == "opóźnienie":
        # Opóźniona usługa nadal jest realizowana – bez akceptacji zamiennika zostaje w planie delegacji
        pierwotna = s.get(Przejazd, z.id_przejazdu) if z.id_przejazdu else s.get(Zakwaterowanie, z.id_zakwaterowania)
        if pierwotna is not None and pierwotna.status == StatusRezerwacji.ZAKLOCONA:
            pierwotna.status = StatusRezerwacji.WYBRANA
    usluga = opis_uslugi(s, z)
    if z.id_dyzurnego:
        ktx.wyslij(
            Typ.POWIADOMIENIE,
            {
                "do": z.id_dyzurnego,
                "tresc": f"Delegacja {d.id_delegacji} w trakcie realizacji: {z.rodzaj_zdarzenia} – {usluga}. "
                f"{powod}. Sprawę przejmuje osoba dyżurna – skontaktuj się z delegowanym.",
            },
        )
    ktx.wyslij(
        Typ.POWIADOMIENIE,
        {
            "do": d.id_zolnierza,
            "tresc": f"Delegacja {d.id_delegacji}: {powod}. Sprawę ({usluga}) przekazano osobie dyżurnej jednostki"
            + (f" ({z.id_dyzurnego})" if z.id_dyzurnego else "")
            + ".",
        },
    )
    ktx.ostrzezenie(f"{powod} – sprawa u osoby dyżurnej {z.id_dyzurnego or '(brak w ewidencji)'}")


# ---------------------------------------------------------------- 1. zgłoszenie zmiany przez dostawcę (147–149)


def przygotuj_rozwiazanie(s: Session, k: Komunikat, ktx: Kontekst) -> None:
    d = pobierz_delegacje(s, k.id_delegacji)
    usluga, rodzaj = k.dane.get("usluga"), k.dane.get("rodzaj")
    if usluga not in USLUGI or rodzaj not in RODZAJE_ZDARZEN:
        raise BladProcesu("Nieznana usługa albo rodzaj zdarzenia zgłoszony przez dostawcę")
    if d.status != Status.W_TRAKCIE:
        ktx.ostrzezenie("Delegacja nie jest w trakcie realizacji – zmianę obsługuje się przed podróżą (-17, -41)")
        return
    id_uslugi = k.dane.get("id_uslugi")
    if usluga == "transport":
        rezerwacja = s.get(Przejazd, id_uslugi)
        pole = ZmianaUslugi.id_przejazdu
    else:
        rezerwacja = s.get(Zakwaterowanie, id_uslugi)
        pole = ZmianaUslugi.id_zakwaterowania
    if rezerwacja is None or rezerwacja.id_delegacji != d.id_delegacji:
        raise BladProcesu("Zgłoszona usługa nie należy do tej delegacji")
    if s.scalar(
        select(ZmianaUslugi.id_zmiany).where(pole == id_uslugi, ZmianaUslugi.status == StatusZmianyUslugi.OCZEKUJE)
    ):
        ktx.opis = "Zmiana tej usługi czeka już na odpowiedź delegowanego – pominięto ponowienie"
        return
    if rezerwacja.status != StatusRezerwacji.WYBRANA:
        ktx.opis = f"Usługa ma status „{rezerwacja.status}” – zmiana nie wymaga obsługi"
        return

    chwila = teraz()
    data_zdarzenia = date.fromisoformat(k.dane["data"]) if k.dane.get("data") else teraz_lokalnie().date()
    opis = str(k.dane.get("opis") or "").strip() or None
    opoznienie = int(k.dane.get("opoznienie_min") or 0) or None
    zmiana = ZmianaUslugi(
        id_delegacji=d.id_delegacji,
        usluga=usluga,
        rodzaj_zdarzenia=rodzaj,
        id_przejazdu=id_uslugi if usluga == "transport" else None,
        id_zakwaterowania=id_uslugi if usluga == "zakwaterowanie" else None,
        data_zdarzenia=data_zdarzenia,
        opis=(f"opóźnienie {opoznienie} min" + (f"; {opis}" if opis else "")) if opoznienie else opis,
        data_zgloszenia=chwila,
        status=StatusZmianyUslugi.OCZEKUJE,
    )
    s.add(zmiana)
    s.flush()
    zdarzenie = opis_zdarzenia(s, zmiana)
    oferty_przejazdu = zastepcze_przejazdy(s, d, rezerwacja, opoznienie) if usluga == "transport" else []

    # Przy opóźnieniu usługa nadal działa – zamiennik tylko, gdy realnie poprawia sytuację
    if rodzaj == "opóźnienie" and (usluga == "zakwaterowanie" or not oferty_przejazdu):
        zmiana.status = StatusZmianyUslugi.BEZ_ZMIAN
        ktx.opis = f"Zgłoszono {zdarzenie}; brak korzystniejszego rozwiązania – plan bez zmian"
        ktx.decyzja(Decyzja(typ=TYP_ROZWIAZANIA, wybrany_wariant="Bez zmian", uzasadnienie=zdarzenie))
        ktx.wyslij(
            Typ.POWIADOMIENIE,
            {
                "do": d.id_zolnierza,
                "tresc": f"Delegacja {d.id_delegacji}: {zdarzenie}. Rezerwacja pozostaje bez zmian.",
            },
        )
        return

    rezerwacja.status = StatusRezerwacji.ZAKLOCONA
    warianty: list[Przejazd | Zakwaterowanie] = []
    if usluga == "transport":
        for p, roznica in oferty_przejazdu[:MAKS_WARIANTOW]:
            warianty.append(
                Przejazd(
                    id_delegacji=d.id_delegacji,
                    kierunek=rezerwacja.kierunek,
                    srodek_transportu=p.srodek_transportu,
                    data_przejazdu=rezerwacja.data_przejazdu,
                    id_polaczenia=p.id_polaczenia,
                    koszt=p.koszt,
                    koszt_indywidualny=p.koszt,
                    status=StatusRezerwacji.ZASTEPCZA,
                    rekomendowany=False,
                    uzasadnienie=f"Rozwiązanie zastępcze: przyjazd {przyjazd(p, rezerwacja.data_przejazdu):%H:%M}, "
                    f"zmiana kosztu {roznica:+.2f} zł",
                    powod_zmiany=f"Zamiennik przejazdu #{rezerwacja.id_przejazdu} ({rodzaj})",
                )
            )
    else:
        od = max(data_zdarzenia, rezerwacja.data_od)
        oferty_noclegu = zastepcze_noclegi(s, d, rezerwacja, od) if od < rezerwacja.data_do else []
        for obiekt, koszt, roznica in oferty_noclegu[:MAKS_WARIANTOW]:
            warianty.append(
                Zakwaterowanie(
                    id_delegacji=d.id_delegacji,
                    id_obiektu=obiekt.id_obiektu,
                    data_od=od,
                    data_do=rezerwacja.data_do,
                    cena_za_dobe=obiekt.cena_za_dobe,
                    koszt_calkowity=koszt,
                    czas_dojazdu_min=obiekt.czas_dojazdu_min,
                    wymaga_odstepstwa=False,
                    status=StatusRezerwacji.ZASTEPCZA,
                    uzasadnienie=f"Rozwiązanie zastępcze za {opis_uslugi(s, zmiana)}: {obiekt.rodzaj.lower()}, "
                    f"{_kwota(obiekt.cena_za_dobe)} za dobę w limicie {_kwota(LIMIT_NOCLEGOWY)}, "
                    f"zmiana kosztu {roznica:+.2f} zł",
                )
            )

    if not warianty:
        ktx.decyzja(
            Decyzja(
                typ=TYP_ROZWIAZANIA, wybrany_wariant="Brak rozwiązania", uzasadnienie=zdarzenie, decyzja_finansowa=True
            )
        )
        _przekaz_dyzurnemu(s, d, zmiana, ktx, f"{zdarzenie}; brak rozwiązania zastępczego w limicie i budżecie")
        return

    s.add_all(warianty)
    s.flush()
    zmiana.warianty_zastepcze = [_id(w) for w in warianty]
    _ustaw_propozycje(s, zmiana, warianty[0])  # najpierw najlepszy według reguł
    zmiana.termin_odpowiedzi = chwila + CZAS_NA_ODPOWIEDZ
    rozwiazanie = opis_uslugi(s, zmiana, zastepcza=True)
    limit = "tak" if zmiana.zgodny_z_limitem else "nie"
    ktx.opis = f"Zgłoszono {zdarzenie}; rozwiązanie zastępcze: {rozwiazanie}" + (
        f" (wariantów: {len(warianty)})" if len(warianty) > 1 else ""
    )
    regulowa = Decyzja(
        typ=TYP_ROZWIAZANIA,
        wybrany_wariant=rozwiazanie,
        liczba_wariantow=len(warianty),
        uzasadnienie=f"{zdarzenie}; koszt {_kwota(zmiana.koszt_zastepczy)}, zgodność z limitem: {limit}",
        decyzja_finansowa=True,
    )
    ktx.decyzja(regulowa)
    _wybierz_z_ai(s, ktx, d, zmiana, warianty, regulowa)


# ---------------------------------------------------------------- wybór wariantu z pomocą modelu (203: 204–205)


def _opis_wariantu(s: Session, w: Przejazd | Zakwaterowanie) -> str:
    if isinstance(w, Przejazd):
        return _opis_przejazdu(w, s.get(Polaczenie, w.id_polaczenia) if w.id_polaczenia else None)
    return _opis_noclegu(w, s.get(ObiektZakwaterowania, w.id_obiektu))


def _wariant_dla_ai(s: Session, numer: int, w: Przejazd | Zakwaterowanie, stary_koszt: Decimal) -> dict[str, Any]:
    """Dane wariantu dla modelu – wyłącznie z rozkładu, ewidencji obiektów i wyliczeń reguł, bez danych osobowych."""
    if isinstance(w, Przejazd):
        p = s.get(Polaczenie, w.id_polaczenia)
        return {
            "numer": numer,
            "przewoznik": p.przewoznik,
            "srodek_transportu": p.srodek_transportu,
            "odjazd": f"{p.godzina_odjazdu:%H:%M}",
            "przyjazd": f"{przyjazd(p, w.data_przejazdu):%H:%M}",
            "czas_min": p.czas_min,
            "liczba_przesiadek": p.liczba_przesiadek,
            "punktualnosc_proc": round(p.punktualnosc * 100),
            "bezpieczenstwo_1_5": p.ocena_bezpieczenstwa,
            "koszt_zl": f"{w.koszt:.2f}",
            "zmiana_kosztu_zl": f"{w.koszt - stary_koszt:+.2f}",
        }
    o = s.get(ObiektZakwaterowania, w.id_obiektu)
    return {
        "numer": numer,
        "obiekt": o.nazwa if o else w.id_obiektu,
        "rodzaj": o.rodzaj if o else None,
        "cena_za_dobe_zl": f"{w.cena_za_dobe:.2f}",
        "koszt_pobytu_zl": f"{w.koszt_calkowity:.2f}",
        "zmiana_kosztu_zl": f"{w.koszt_calkowity - stary_koszt:+.2f}",
        "czas_dojazdu_min": w.czas_dojazdu_min,
    }


def _wybierz_z_ai(
    s: Session,
    ktx: Kontekst,
    d: Delegacja,
    zmiana: ZmianaUslugi,
    warianty: list[Przejazd | Zakwaterowanie],
    regulowa: Decyzja,
) -> None:
    """Przygotowuje dane i rejestruje krok po zatwierdzeniu transakcji: wybór modelu, potem powiadomienie (203)."""
    pierwotna = s.get(_klasa(zmiana), zmiana.id_przejazdu or zmiana.id_zakwaterowania)
    if isinstance(pierwotna, Przejazd):
        stary_koszt = pierwotna.koszt or Decimal("0")
    else:
        stary_koszt = pierwotna.cena_za_dobe * max(1, (warianty[0].data_do - warianty[0].data_od).days)
    deadline = termin(s, d) if isinstance(pierwotna, Przejazd) and pierwotna.kierunek == "Tam" else None
    dane = {
        "zdarzenie": {"rodzaj": zmiana.rodzaj_zdarzenia, "usluga": zmiana.usluga, "opis": zmiana.opis},
        "usluga_objeta_zmiana": _wariant_dla_ai(s, 0, pierwotna, stary_koszt)
        if isinstance(pierwotna, Przejazd)
        else None,
        "rozpoczecie_zajec": f"{deadline:%d.%m %H:%M}" if deadline else None,
        "warianty": [_wariant_dla_ai(s, i, w, stary_koszt) for i, w in enumerate(warianty, start=1)],
    }
    opisy = [_opis_wariantu(s, w) for w in warianty]
    ids = [_id(w) for w in warianty]
    id_zmiany, id_delegacji = zmiana.id_zmiany, d.id_delegacji

    def krok() -> None:
        wybor: dict[str, Any] = {}

        def zastosuj(odpowiedz: dict[str, Any], reg: Decyzja) -> Decyzja:
            numer = odpowiedz.get("wariant")
            if isinstance(numer, bool) or not isinstance(numer, int) or not 1 <= numer <= len(ids):
                raise ValueError("wariant spoza listy przygotowanej przez reguły")
            wybor["numer"], wybor["tekst"] = numer, uzasadnienie_z_odpowiedzi(odpowiedz)
            return replace(
                reg, wybrany_wariant=opisy[numer - 1], uzasadnienie=f"{wybor['tekst']} [Reguły: {reg.uzasadnienie}]"
            )

        wynik = decyzja_z_ai(regulowa, INSTRUKCJA_PLANU_ZASTEPCZEGO, dane, zastosuj, dozwolone_warianty=opisy)
        ktx.decyzje[:] = [wynik if x is regulowa else x for x in ktx.decyzje]
        with sesja() as s2:
            z = s2.get(ZmianaUslugi, id_zmiany, with_for_update=True)
            dd = s2.get(Delegacja, id_delegacji)
            if z is None or z.status != StatusZmianyUslugi.OCZEKUJE or z.data_odpowiedzi is not None:
                return  # sprawa obsłużona w międzyczasie – nie wysyłamy nieaktualnej propozycji
            if wynik.rodzaj == RODZAJ_MODELU and "numer" in wybor:
                wybrany = s2.get(_klasa(z), ids[wybor["numer"] - 1])
                if wybrany is not None and wybrany.status == StatusRezerwacji.ZASTEPCZA:
                    _ustaw_propozycje(s2, z, wybrany)
                    wybrany.uzasadnienie = ZNACZNIK_AI + wybor["tekst"]
                    z.pewnosc_ai = wynik.pewnosc
                    if wynik.pewnosc is not None and wynik.pewnosc < PROG_PEWNOSCI:
                        _do_zatwierdzenia(s2, dd, z, ktx)
                        return
            _powiadom_o_propozycji(s2, dd, z, ktx)

    ktx.po_zatwierdzeniu(krok)


def _powiadom_o_propozycji(s: Session, d: Delegacja, z: ZmianaUslugi, ktx: Kontekst, przedrostek: str = "") -> None:
    """Podzadanie 149 + 203: <delegacja> <zdarzenie> <propozycja> <powód wyboru> <termin odpowiedzi>."""
    powod = powod_wyboru(propozycja(s, z))
    limit = "tak" if z.zgodny_z_limitem else "nie"
    ktx.wyslij(
        Typ.POWIADOMIENIE,
        {
            "do": d.id_zolnierza,
            "tresc": f"{przedrostek}Delegacja {d.id_delegacji}: {opis_zdarzenia(s, z)}. Rozwiązanie zastępcze: "
            f"{opis_uslugi(s, z, zastepcza=True)}, koszt {_kwota(z.koszt_zastepczy)}, zgodność z limitem: {limit}."
            + (f" Dlaczego ten wariant: {powod}" if powod else "")
            + f" Odpowiedz do {godzina_lokalna(z.termin_odpowiedzi)} – po tym czasie sprawę przejmie osoba dyżurna "
            "jednostki.",
        },
    )


def _do_zatwierdzenia(s: Session, d: Delegacja, z: ZmianaUslugi, ktx: Kontekst) -> None:
    """2a: niska pewność wyboru modelu – propozycja trafia do przełożonego przed wysłaniem delegowanemu."""
    przelozony = przelozony_delegowanego(s, d)
    if przelozony is None:
        _przekaz_dyzurnemu(s, d, z, ktx, "Niska pewność wyboru wariantu zastępczego, brak przełożonego w ewidencji")
        return
    z.status = StatusZmianyUslugi.DO_ZATWIERDZENIA
    # termin przełożonego (delegowany dostaje nowy po zgodzie) – nie później niż kurs przestanie być osiągalny
    czas = CZAS_NA_ZATWIERDZENIE
    if (o := odjazd(s, propozycja(s, z))) is not None:
        czas = max(timedelta(0), min(czas, o - ZAPAS_NA_DOJSCIE - teraz_lokalnie()))
    z.termin_odpowiedzi = teraz() + czas
    ktx.ostrzezenie(f"Pewność wyboru {z.pewnosc_ai:.2f} poniżej {PROG_PEWNOSCI} – propozycja u przełożonego")
    ktx.wyslij(
        Typ.POWIADOMIENIE,
        {
            "do": przelozony,
            "tresc": f"Delegacja {d.id_delegacji} (w trakcie): {opis_zdarzenia(s, z)}. System proponuje "
            f"{opis_uslugi(s, z, zastepcza=True)}, ale pewność wyboru ({z.pewnosc_ai:.0%}) jest poniżej progu "
            f"{PROG_PEWNOSCI:.0%}. Zatwierdź propozycję do {godzina_lokalna(z.termin_odpowiedzi)} – po tym czasie "
            f"sprawę przejmie osoba dyżurna: /app/wnioski/{d.id_delegacji}/zmiana-w-podrozy",
        },
    )
    ktx.wyslij(
        Typ.POWIADOMIENIE,
        {
            "do": d.id_zolnierza,
            "tresc": f"Delegacja {d.id_delegacji}: {opis_zdarzenia(s, z)}. System przygotował rozwiązanie zastępcze, "
            "które sprawdza teraz przełożony – dostaniesz je po zatwierdzeniu. Jeśli przełożony nie zdecyduje do "
            f"{godzina_lokalna(z.termin_odpowiedzi)}, sprawę przejmie osoba dyżurna jednostki.",
        },
    )


def zatwierdz_plan_zastepczy(s: Session, k: Komunikat, ktx: Kontekst) -> None:
    """2a: przełożony zatwierdza propozycję (wysłanie delegowanemu) albo jej odmawia (sprawa u osoby dyżurnej)."""
    d = pobierz_delegacje(s, k.id_delegacji)
    if k.dane.get("id_osoby") not in {przelozony_delegowanego(s, d), d.id_zatwierdzajacego} - {None}:
        raise BladProcesu("Plan zastępczy zatwierdza przełożony delegowanego")
    z = s.get(ZmianaUslugi, k.dane.get("id_zmiany"))
    if z is None or z.id_delegacji != d.id_delegacji:
        raise BladProcesu("Nie znaleziono zmiany w podróży tej delegacji")
    if z.status != StatusZmianyUslugi.DO_ZATWIERDZENIA:
        ktx.opis = f"Zmiana ma status „{z.status}” – zatwierdzenie nie jest już potrzebne"
        return
    uwagi = str(k.dane.get("uzasadnienie") or "").strip()
    if not k.dane.get("zgoda"):
        ktx.decyzja(Decyzja(typ=TYP_ZATWIERDZENIA, wybrany_wariant="Odmowa", uzasadnienie=uwagi or "bez uzasadnienia"))
        _przekaz_dyzurnemu(
            s, d, z, ktx, "Przełożony nie zatwierdził planu zastępczego" + (f" ({uwagi})" if uwagi else "")
        )
        return
    z.status = StatusZmianyUslugi.OCZEKUJE
    z.termin_odpowiedzi = teraz() + CZAS_NA_ODPOWIEDZ
    if not aktualny(s, propozycja(s, z)):  # kurs odjechał, zanim przełożony zdecydował
        ktx.decyzja(
            Decyzja(
                typ=TYP_ZATWIERDZENIA,
                wybrany_wariant="Zgoda – propozycja nieaktualna",
                uzasadnienie=f"Osoba: {k.dane['id_osoby']}; {opis_uslugi(s, z, zastepcza=True)} – odjazd minął",
            )
        )
        _propozycja_nieaktualna(s, d, z, ktx)
        return
    ktx.opis = f"Przełożony zatwierdził plan zastępczy: {opis_uslugi(s, z, zastepcza=True)}"
    ktx.decyzja(
        Decyzja(
            typ=TYP_ZATWIERDZENIA,
            wybrany_wariant="Zgoda",
            uzasadnienie=f"Osoba: {k.dane['id_osoby']}; {opis_uslugi(s, z, zastepcza=True)}"
            + (f"; {uwagi}" if uwagi else ""),
        )
    )
    _powiadom_o_propozycji(s, d, z, ktx, przedrostek="Propozycja zatwierdzona przez przełożonego. ")


# ---------------------------------------------------------------- 2. odpowiedź delegowanego (150)


def _dopisz_do_polecenia(s: Session, d: Delegacja, wpis: dict) -> bool:
    polecenie = s.scalar(select(PolecenieWyjazdu).where(PolecenieWyjazdu.id_delegacji == d.id_delegacji))
    if polecenie is None:
        return False
    tresc = dict(polecenie.tresc or {})  # nowy słownik – zmiana kolumny JSON musi być widoczna dla sesji
    tresc["zmiany_w_podrozy"] = [*tresc.get("zmiany_w_podrozy", []), wpis]
    polecenie.tresc = tresc
    return True


def _propozycja_nieaktualna(s: Session, d: Delegacja, z: ZmianaUslugi, ktx: Kontekst) -> None:
    """Proponowany kurs nie jest już osiągalny – pozostałe aktualne warianty do wyboru albo osoba dyżurna."""
    nieaktualna = propozycja(s, z)
    opis = opis_uslugi(s, z, zastepcza=True)
    if nieaktualna is not None:
        nieaktualna.status = StatusRezerwacji.ANULOWANA
    _ustaw_propozycje(s, z, None)
    pozostale = aktualne_warianty(s, z)
    if not pozostale:
        _przekaz_dyzurnemu(s, d, z, ktx, f"Kurs zastępczy {opis} już odjechał, brak innych aktualnych wariantów")
        return
    z.data_odpowiedzi = None
    ktx.ostrzezenie(f"Kurs zastępczy {opis} już odjechał – przedstawiono pozostałe warianty ({len(pozostale)})")
    ktx.wyslij(
        Typ.POWIADOMIENIE,
        {
            "do": d.id_zolnierza,
            "tresc": f"Delegacja {d.id_delegacji}: proponowany kurs ({opis}) nie jest już osiągalny. Wybierz jeden "
            f"z pozostałych wariantów zastępczych ({len(pozostale)}) do {godzina_lokalna(z.termin_odpowiedzi)}: "
            f"/app/wnioski/{d.id_delegacji}/zmiana-w-podrozy",
        },
    )


def zapisz_odpowiedz(s: Session, k: Komunikat, ktx: Kontekst) -> None:
    d = pobierz_delegacje(s, k.id_delegacji)
    if k.dane.get("id_osoby") != d.id_zolnierza:
        raise BladProcesu("Na rozwiązanie zastępcze odpowiada delegowany")
    z = s.get(ZmianaUslugi, k.dane.get("id_zmiany"))
    if z is None or z.id_delegacji != d.id_delegacji:
        raise BladProcesu("Nie znaleziono zmiany w podróży tej delegacji")
    if z.status != StatusZmianyUslugi.OCZEKUJE:
        ktx.opis = f"Zmiana ma status „{z.status}” – odpowiedź nie jest już potrzebna"
        return
    chwila = teraz()
    obecna = propozycja(s, z)
    odrzuc_wszystkie = bool(k.dane.get("odrzuc_wszystkie"))
    if (
        not k.dane.get("akceptacja")
        and not odrzuc_wszystkie
        and (obecna is None or k.dane.get("id_odrzucanego") not in (None, _id(obecna)))
    ):  # S22IT1S0P2-203: odrzucenie innej propozycji niż bieżąca (np. ponowione kliknięcie) – bez zmian
        ktx.opis = "Odrzucenie dotyczy nieaktualnej propozycji – stan sprawy bez zmian"
        return
    if k.dane.get("akceptacja") and obecna is not None and k.dane.get("id_wariantu") not in (None, _id(obecna)):
        # S22IT1S0P2-203: delegowany akceptuje wariant, który widział – nie zmieniony w międzyczasie przez model
        ktx.opis = "Akceptacja dotyczy innego wariantu niż bieżąca propozycja – stan sprawy bez zmian"
        return
    z.data_odpowiedzi = chwila
    if not k.dane.get("akceptacja"):
        powod = str(k.dane.get("uzasadnienie") or "").strip()
        pozostale = [w for w in aktualne_warianty(s, z) if w is not obecna]
        if not odrzuc_wszystkie and pozostale:  # 4a–5a: pozostałe warianty zastępcze do wyboru
            z.data_odpowiedzi = None  # sprawa nadal czeka na odpowiedź delegowanego
            obecna.status = StatusRezerwacji.ANULOWANA
            _ustaw_propozycje(s, z, None)
            ktx.opis = f"Delegowany odrzucił propozycję – przedstawiono pozostałe warianty ({len(pozostale)})"
            ktx.decyzja(
                Decyzja(
                    typ=TYP_ODPOWIEDZI,
                    wybrany_wariant="Odrzucenie propozycji",
                    liczba_wariantow=len(pozostale),
                    uzasadnienie=powod or "bez uzasadnienia",
                )
            )
            ktx.wyslij(
                Typ.POWIADOMIENIE,
                {
                    "do": d.id_zolnierza,
                    "tresc": f"Delegacja {d.id_delegacji}: odrzucono proponowane rozwiązanie. Wybierz jeden "
                    f"z pozostałych wariantów zastępczych ({len(pozostale)}) do {godzina_lokalna(z.termin_odpowiedzi)}"
                    f": /app/wnioski/{d.id_delegacji}/zmiana-w-podrozy",
                },
            )
            return
        ktx.decyzja(Decyzja(typ=TYP_ODPOWIEDZI, wybrany_wariant="Odrzucenie", uzasadnienie=powod or "bez uzasadnienia"))
        _przekaz_dyzurnemu(s, d, z, ktx, "Delegowany odrzucił rozwiązanie zastępcze" + (f" ({powod})" if powod else ""))
        return

    id_wariantu = k.dane.get("id_wariantu")
    if obecna is None and id_wariantu:  # 5a: wybór jednego z pozostałych wariantów
        wybrany = next((w for w in warianty_zastepcze(s, z, tylko_dostepne=True) if _id(w) == id_wariantu), None)
        if wybrany is None:
            raise BladProcesu("Wskazany wariant nie należy do wariantów zastępczych tej zmiany")
        _ustaw_propozycje(s, z, wybrany)
    elif obecna is None:
        raise BladProcesu("Wskaż jeden z wariantów zastępczych")
    if not aktualny(s, propozycja(s, z)):  # S22IT1S0P2-203: kurs odjechał przed akceptacją
        ktx.decyzja(
            Decyzja(
                typ=TYP_ODPOWIEDZI,
                wybrany_wariant="Akceptacja nieaktualnego kursu",
                uzasadnienie=f"{opis_uslugi(s, z, zastepcza=True)} – odjazd minął przed akceptacją",
            )
        )
        _propozycja_nieaktualna(s, d, z, ktx)
        return

    rozwiazanie = opis_uslugi(s, z, zastepcza=True)
    if z.usluga == "transport":
        stara, nowa = s.get(Przejazd, z.id_przejazdu), s.get(Przejazd, z.id_przejazdu_zastepczego)
        roznica = (nowa.koszt or Decimal("0")) - (stara.koszt or Decimal("0"))
    else:
        stara, nowa = s.get(Zakwaterowanie, z.id_zakwaterowania), s.get(Zakwaterowanie, z.id_zakwaterowania_zastepczego)
        noce = max(1, (nowa.data_do - nowa.data_od).days)
        roznica = nowa.koszt_calkowity - stara.cena_za_dobe * noce
        obiekt = s.get(ObiektZakwaterowania, nowa.id_obiektu)
        if obiekt is not None and obiekt.liczba_wolnych_miejsc < 1:
            _przekaz_dyzurnemu(s, d, z, ktx, f"W obiekcie {obiekt.nazwa} zabrakło wolnych miejsc")
            return
    budzet = dostepny_budzet(s, d)
    if roznica > 0 and budzet is not None and roznica > budzet:
        _przekaz_dyzurnemu(s, d, z, ktx, "Rozwiązanie zastępcze przekracza już dostępny budżet jednostki")
        return
    if z.usluga == "zakwaterowanie":  # miejsce w nowym obiekcie zajęte, w dotychczasowym zwolnione
        if obiekt is not None:
            obiekt.liczba_wolnych_miejsc -= 1
        stary_obiekt = s.get(ObiektZakwaterowania, stara.id_obiektu)
        if stary_obiekt is not None and not stara.oferta_liteapi:
            stary_obiekt.liczba_wolnych_miejsc += 1

    # Podzadanie 150: aktualizacja planu delegacji
    if z.usluga == "zakwaterowanie" and nowa.data_od > stara.data_od:
        # Zmiana w trakcie pobytu: noce już spędzone w pierwszym obiekcie zostają w planie i w rozliczeniu
        stara.data_do = nowa.data_od
        stara.koszt_calkowity = stara.cena_za_dobe * (stara.data_do - stara.data_od).days
        stara.status = StatusRezerwacji.WYBRANA
        stara.uzasadnienie = (
            f"{stara.uzasadnienie or ''}\nPobyt skrócony do {stara.data_do:%d.%m.%Y} – zmiana w podróży".strip()
        )
    else:
        stara.status = StatusRezerwacji.ANULOWANA
    nowa.status = StatusRezerwacji.WYBRANA
    for pozostaly in warianty_zastepcze(s, z, tylko_dostepne=True):  # S22IT1S0P2-203: niewybrane warianty
        pozostaly.status = StatusRezerwacji.ANULOWANA
    z.status = StatusZmianyUslugi.ZAAKCEPTOWANA
    zmiany = [f"nowa usługa: {rozwiazanie}"]
    jednostka = jednostka_delegacji(s, d)
    if jednostka is not None and roznica:
        jednostka.budzet_wykorzystany = max(Decimal("0"), (jednostka.budzet_wykorzystany or Decimal("0")) + roznica)
        zmiany.append(f"budżet jednostki {roznica:+.2f} zł")
    wpis = {
        "data": chwila.isoformat(timespec="minutes"),
        "zdarzenie": z.rodzaj_zdarzenia,
        "usluga": opis_uslugi(s, z),
        "rozwiazanie": rozwiazanie,
        "koszt": f"{z.koszt_zastepczy:.2f}" if z.koszt_zastepczy is not None else None,
        "zgodnosc_z_limitem": "tak" if z.zgodny_z_limitem else "nie",
    }
    if _dopisz_do_polecenia(s, d, wpis):
        zmiany.append("polecenie wyjazdu uzupełnione o zmianę")
    if z.usluga == "zakwaterowanie":
        from .zakwaterowanie_alternatywne import uzupelnij_dokumentacje  # sekcja „zakwaterowanie” (-15)

        uzupelnij_dokumentacje(s, d, nowa, s.get(ObiektZakwaterowania, nowa.id_obiektu))

    ktx.opis = "Zaakceptowano rozwiązanie zastępcze – " + "; ".join(zmiany)
    ktx.decyzja(
        Decyzja(
            typ=TYP_ODPOWIEDZI,
            wybrany_wariant="Akceptacja",
            uzasadnienie=f"Osoba: {d.id_zolnierza}; {ktx.opis}",
            decyzja_finansowa=roznica > 0,
        )
    )
    ktx.wyslij(
        Typ.POWIADOMIENIE,
        {"do": d.id_zolnierza, "tresc": f"Potwierdzenie zmiany w delegacji {d.id_delegacji}: " + "; ".join(zmiany)},
    )
    przelozony = przelozony_delegowanego(s, d)
    if przelozony:
        ktx.wyslij(
            Typ.POWIADOMIENIE,
            {
                "do": przelozony,
                "tresc": f"Delegacja {d.id_delegacji} (w trakcie): {z.rodzaj_zdarzenia} – {wpis['usluga']}. "
                f"Delegowany zaakceptował rozwiązanie zastępcze: {rozwiazanie}"
                + (f", zmiana kosztu {roznica:+.2f} zł" if roznica else "")
                + ".",
            },
        )


# ---------------------------------------------------------------- 3. brak odpowiedzi w terminie (151)


def zmiany_po_terminie(s: Session, chwila: datetime) -> list[str]:
    """Delegacje, w których rozwiązanie zastępcze czeka na odpowiedź dłużej niż wyznaczony termin."""
    return sorted(
        set(
            s.scalars(
                select(ZmianaUslugi.id_delegacji).where(
                    ZmianaUslugi.status.in_(CZEKA_PO_TERMINIE), ZmianaUslugi.termin_odpowiedzi <= chwila
                )
            )
        )
    )


def przekaz_po_terminie(s: Session, k: Komunikat, ktx: Kontekst) -> None:
    d = pobierz_delegacje(s, k.id_delegacji)
    chwila = teraz()
    po_terminie = [
        z
        for z in zmiany_uslug(s, d)
        if z.status in CZEKA_PO_TERMINIE and z.termin_odpowiedzi and z.termin_odpowiedzi <= chwila
    ]
    if not po_terminie:
        ktx.opis = "Brak zmian czekających po terminie – kontrola nie jest potrzebna"
        return
    for z in po_terminie:
        if z.status == StatusZmianyUslugi.DO_ZATWIERDZENIA:  # S22IT1S0P2-203 (2a): przełożony nie zdecydował
            ktx.decyzja(
                Decyzja(
                    typ=TYP_ZATWIERDZENIA,
                    wybrany_wariant="Brak decyzji przełożonego",
                    uzasadnienie=f"Termin {godzina_lokalna(z.termin_odpowiedzi)} minął bez decyzji przełożonego",
                )
            )
            _przekaz_dyzurnemu(s, d, z, ktx, "Brak zatwierdzenia planu zastępczego przez przełożonego w terminie")
            continue
        ktx.decyzja(
            Decyzja(
                typ=TYP_ODPOWIEDZI,
                wybrany_wariant="Brak odpowiedzi",
                uzasadnienie=f"Termin {godzina_lokalna(z.termin_odpowiedzi)} minął bez odpowiedzi delegowanego",
            )
        )
        _przekaz_dyzurnemu(s, d, z, ktx, "Brak odpowiedzi na rozwiązanie zastępcze w wyznaczonym czasie")
