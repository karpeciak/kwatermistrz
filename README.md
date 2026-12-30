# Kwatermistrz

Wieloagentowy system obsługi wyjazdów służbowych w wojsku – od wniosku, przez zatwierdzenie i organizację wyjazdu,
do rozliczenia należności. Projekt zespołowy S22IT1S0P2 (WAT), Product Owner: Kacper (`karpeciak`).

## Gdzie co znajdziesz

| Potrzebujesz… | Zajrzyj do |
|---|---|
| Zobaczyć działającą aplikację | https://kw-api.livelyflower-540bc67c.francecentral.azurecontainerapps.io/app |
| Dokumentację API (interaktywną, po zalogowaniu jako administrator) | https://kw-api.livelyflower-540bc67c.francecentral.azurecontainerapps.io/docs |
| **Zacząć pracę jako deweloper** – instalacja, pierwsze uruchomienie, gałęzie, pull requesty, migracje bazy | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Sprawdzić, kto w sprincie pracuje w których plikach | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Korzystać z modelu AI (Azure AI Foundry), rozkładów PKP PLK lub hoteli LiteAPI | [Integracje zewnętrzne](#integracje-zewnętrzne-ai-pkp-plk-liteapi) poniżej |
| Administrować środowiskiem w Azure (logi, wersje, koszty, odtworzenie) | [infra/azure.md](infra/azure.md) |
| Sprawdzić, która rola co może | [docs/uprawnienia.md](docs/uprawnienia.md) |
| Historyjki i backlog | Jira, tablica S22IT1S0P2 |

Wersja online odpowiada gałęzi `main` i aktualizuje się automatycznie po scaleniu pull requesta. Logujesz się
identyfikatorem żołnierza i hasłem: wnioskodawca – np. **por. Magdalena Szewczyk (`ZOL-003`)**, przełożony
zatwierdzający – **ppłk Michał Stępień (`ZOL-001`)**. Hasło startowe dostajesz prywatnie od PO, a przy pierwszym
logowaniu ustawiasz własne (co najmniej 12 znaków). Po dłuższej przerwie pierwsze wejście trwa
kilka–kilkanaście sekund.

## Jak to działa

```
przeglądarka ──▶ kw-api: interfejs (/app) + API (/docs) ──▶ RabbitMQ ──▶ kw-agenci
                              │                                              │
                              └────────────────▶ PostgreSQL ◀────────────────┘
```

- **Agenci** to niezależne części systemu, każdy odpowiada za jeden etap (wniosek, zatwierdzenie, transport,
  zakwaterowanie, rozliczenie, zgodność, monitorowanie). Komunikują się wyłącznie wiadomościami przez RabbitMQ.
- **Koordynator** prowadzi delegację przez etapy: roboczy → złożony → w akceptacji → zatwierdzony → zorganizowany →
  w trakcie → do rozliczenia → rozliczony (oraz do uzupełnienia / odrzucony).
- **Logi:** każda operacja agenta trafia do `log_operacji`, każda decyzja (z uzasadnieniem, pewnością i wersją modelu)
  do `log_decyzji`. Przebieg wniosku widać w aplikacji w „Historii obsługi”.
- **Technologie:** Python, FastAPI, SQLAlchemy + Alembic, Jinja2 + HTMX, RabbitMQ, PostgreSQL, Docker,
  GitHub Actions, Azure Container Apps.

## Struktura repozytorium

```
kwatermistrz/
├── README.md                 ← ten plik: przegląd projektu
├── CONTRIBUTING.md           ← instrukcja dla deweloperów
├── pyproject.toml            ← zależności i konfiguracja narzędzi (pytest, ruff)
├── alembic.ini               ← konfiguracja migracji bazy
├── Dockerfile                ← obraz aplikacji (API i agenci – jeden obraz)
├── docker-compose.yml        ← cały system lokalnie (wymaga Dockera)
├── .env.example              ← wzór ustawień przy uruchamianiu poza Dockerem
├── .github/
│   ├── workflows/ci.yml      ← CI/CD: testy → obraz → wdrożenie do Azure
│   ├── pull_request_template.md
│   └── CODEOWNERS            ← kto przegląda pull requesty
├── infra/                    ← środowisko w Azure (dla administratora)
│   ├── azure.md              ← opis środowiska i typowe zadania
│   ├── utworz-aplikacje.ps1  ← tworzenie / aktualizacja bazy i aplikacji
│   ├── ustaw-klucz.ps1       ← dodanie / wymiana klucza (sekret + zmienna)
│   └── wdrazanie-github.ps1  ← konfiguracja automatycznego wdrażania
├── src/kwatermistrz/         ← kod aplikacji
│   ├── agents/               ← agenci – jeden plik na agenta / historyjkę
│   ├── api/                  ← API (FastAPI) – moduł na obszar procesu
│   ├── web/                  ← interfejs użytkownika (/app): strony, szablony, styl
│   ├── migracje/             ← migracje bazy (Alembic)
│   ├── models.py             ← model danych (tabele)
│   ├── messaging.py          ← typy komunikatów i połączenie z RabbitMQ
│   ├── audit.py              ← zapis logu operacji i decyzji
│   ├── walidacja.py          ← reguły sprawdzania wniosku
│   ├── stawki.py             ← stawki i limity należności
│   ├── seed.py               ← dane przykładowe i słownikowe
│   ├── db.py, config.py      ← połączenie z bazą, ustawienia
└── tests/                    ← testy (pytest) – uruchamiane w CI przy każdym pull requeście
```

### Agenci (`src/kwatermistrz/agents/`)

| Plik | Agent | Za co odpowiada |
|---|---|---|
| `koordynator.py` | AG-01 Koordynator | przebieg delegacji przez etapy, zlecanie zadań |
| `wnioski.py`, `polecenie.py` | AG-02 Agent Wniosków | sprawdzenie wniosku, polecenie wyjazdu |
| `zatwierdzenia.py` | AG-03 Agent Zatwierdzeń | przełożony, przypomnienia, zastępstwo, jednokrotna decyzja |
| `transport.py` | AG-04 Agent Transportu | porównanie i wybór wariantu podróży |
| `zakwaterowanie.py` | AG-05 Agent Zakwaterowania | dobór noclegu w limicie z terminowym dojazdem |
| `rozliczenia.py`, `dokumenty_kosztowe.py` | AG-06 Agent Rozliczeń | wyliczenie należności, wykrywanie duplikatów |
| `zgodnosc.py` | AG-07 Agent Zgodności | weryfikacja wyliczenia, przekazanie do finansów |
| `monitorujacy.py`, `zmiana_*.py`, `opoznienia.py` | AG-08 Agent Monitorujący | zmiany i opóźnienia w trakcie wyjazdu |
| `base.py`, `run.py` | – | wspólna obsługa agentów (logi, ponowienia), uruchamianie |

Na górze każdego pliku agenta jest opis, co ma robić w ramach swojej historyjki.

### API (`src/kwatermistrz/api/`) i interfejs (`src/kwatermistrz/web/`)

| Plik | Zawartość |
|---|---|
| `api/main.py` | składanie aplikacji, start (migracje, dane), `/health` |
| `api/wnioski.py` | składanie wniosku, podgląd, przebieg |
| `api/zatwierdzenia.py` | decyzje przełożonego |
| `api/organizacja.py` | polecenie wyjazdu, przejazd, zakwaterowanie |
| `api/rozliczenia.py` | rozliczenie, dokumenty, weryfikacja |
| `api/integracje.py` | klucze `X-API-Key` dla symulowanych integracji (transport, zakwaterowanie, organizator) |
| `web/strony.py` | trasy stron `/app/…` |
| `web/szablony/` | szablony HTML (Jinja2) |
| `web/statyczne/` | arkusz stylów |

## Integracje zewnętrzne (AI, PKP PLK, LiteAPI)

Sprint 3 dodaje trzy zewnętrzne usługi. Klucze produkcyjne są już w sekretach Azure (`kw-api`, a klucz modelu
także w `kw-agenci`), więc kod czyta je ze zmiennych środowiskowych przez `config.py`, jako `SecretStr`.
Szczegóły dla administratora są w [infra/azure.md](infra/azure.md#integracje-zewnętrzne).

Pola w `config.py` dodaje pierwsza historyjka, która z danej usługi korzysta (pola modelu AI są już dodane –
S22IT1S0P2-198, razem z przełącznikiem `wlacz_ai`). Nazwy wynikają ze zmiennych:
`adres_api_modelu: str | None`, `klucz_api_modelu: SecretStr | None`, `model_ai: str = "gpt-41-mini"`,
`klucz_api_plk: SecretStr | None`, `klucz_api_liteapi: SecretStr | None` (domyślnie `None`).

| Usługa | Do czego | Zmienne | Historyjka |
|---|---|---|---|
| Azure AI Foundry, model `gpt-4.1-mini` | podpowiedzi i uzasadnienia agentów | `ADRES_API_MODELU`, `KLUCZ_API_MODELU`, `MODEL_AI` | S22IT1S0P2-198, -222 |
| PKP PLK – Otwarte Dane Kolejowe | rozkłady jazdy pociągów | `KLUCZ_API_PLK` | S22IT1S0P2-229 |
| LiteAPI (sandbox) | wyszukiwanie hoteli, bez prawdziwej rezerwacji | `KLUCZ_API_LITEAPI` | S22IT1S0P2-234 |
| PKP Intercity – serwis e-IC | aktualne ceny biletów TLK/IC/EIC/EIP (bez klucza) | `CENY_EIC` (domyślnie `false`) | S22IT1S0P2-247 |

### Zasady wspólne

- **Klucz nigdy nie trafia do repozytorium, Jiry ani czatu zespołu.** Lokalnie trzymasz go tylko w swoim `.env`
  (plik jest w `.gitignore`). Klucz do testów lokalnych dostajesz prywatnie od PO.
- **Testy (pytest, CI) nie łączą się z prawdziwymi usługami.** Klienta API zastępuj atrapą (np. `monkeypatch`
  albo `httpx.MockTransport`). CI nie ma żadnych kluczy.
- **Brak klucza nie może wywrócić aplikacji.** Jeżeli zmienna jest pusta, funkcja jest wyłączona albo pokazuje
  komunikat „usługa niedostępna”, a reszta procesu działa jak dotąd.
- Ustaw limit czasu (np. 10 s) i obsłuż błędy `401`, `429` i `5xx`. Nie loguj kluczy ani pełnych odpowiedzi z danymi osób.

### Model AI – Azure AI Foundry

Zasób `kwatermistrz` (France Central), wdrożenie `gpt-41-mini` (model `gpt-4.1-mini`, Global Standard,
limit 10 tys. tokenów na minutę). Budżet AI: 10 USD miesięcznie.

```python
from openai import AzureOpenAI  # pakiet openai

klient = AzureOpenAI(
    azure_endpoint=ustawienia.adres_api_modelu,  # ADRES_API_MODELU
    api_key=ustawienia.klucz_api_modelu.get_secret_value(),  # KLUCZ_API_MODELU
    api_version="2024-10-21",
    timeout=10,
)
odp = klient.chat.completions.create(
    model=ustawienia.model_ai,  # MODEL_AI = nazwa wdrożenia, nie modelu
    messages=[{"role": "system", "content": "Odpowiadasz po polsku."}, {"role": "user", "content": "..."}],
    max_tokens=300,
)
```

- W `model=` podajesz **nazwę wdrożenia** (`gpt-41-mini`), nie nazwę modelu.
- Do modelu wysyłaj tylko dane potrzebne do zadania, bez PESEL, numerów dokumentów i danych kontaktowych.
  Przetwarzanie Global Standard może odbywać się poza UE; dopuszczamy to wyłącznie dla danych fikcyjnych.
- Decyzja z udziałem AI jest zapisywana w `log_decyzji` jako `Probabilistyczna`, z pewnością i wersją modelu
  (`wersja_modelu`). Poniżej progu `PROG_PEWNOSCI` (0,75) wymaga zatwierdzenia przez człowieka.
- Lokalnie: w `.env` wpisz `ADRES_API_MODELU`, `MODEL_AI` i klucz testowy (**key2**) od PO. Produkcja używa key1.

**Warstwa AI w kodzie (S22IT1S0P2-198).** Agenci nie tworzą własnego klienta – korzystają z modułu
`src/kwatermistrz/ai.py`. Agent najpierw podejmuje decyzję według reguł, a `decyzja_z_ai` prosi model o jej
uszczegółowienie; przy wyłączonej warstwie, awarii lub złej odpowiedzi zostaje decyzja regułowa z adnotacją.

```python
from ..ai import decyzja_z_ai

regulowa = Decyzja(typ="Wybór przejazdu", wybrany_wariant=kurs, uzasadnienie="Najtańszy terminowy kurs.")


def zastosuj(odp: dict, d: Decyzja) -> Decyzja:  # sprawdza odpowiedź; ValueError = odrzucenie
    return replace(d, uzasadnienie=odp["uzasadnienie"])


ktx.decyzja(decyzja_z_ai(regulowa, "Uzasadnij wybór przejazdu w 2 zdaniach.", dane_bez_danych_osobowych, zastosuj))
```

Wywołanie modelu wewnątrz transakcji agenta trzymałoby blokady w bazie przez czas odpowiedzi, dlatego
S22IT1S0P2-208 dodał `Kontekst.po_zatwierdzeniu(krok)`: krok działa w osobnym wątku po zatwierdzeniu transakcji,
a przed zapisem logu decyzji. Gotowy wzorzec dla uzasadnienia rekomendacji to `rekomendacje_ai.uzasadnij`
(używają go Agent Transportu i Agent Zakwaterowania): reguły wybierają wariant i liczą koszt, model pisze tylko
krótkie uzasadnienie, które ekran oznacza jako „AI”.

Gdy model ma **wybrać** wariant (S22IT1S0P2-203, plan zastępczy w podróży), reguły najpierw przygotowują listę
dopuszczalnych wariantów i przekazują ją jako `decyzja_z_ai(..., dozwolone_warianty=opisy)`. Model może wskazać
tylko wariant z tej listy – każda inna zmiana wyniku reguł jest odrzucana jak dotąd. Przy pewności poniżej
`PROG_PEWNOSCI` propozycja trafia najpierw do przełożonego.

- Warstwę włącza `WLACZ_AI=true` (domyślnie wyłączona); stan widać w `/health` (`"ai"`), a przy starcie agentów
  w logu jest wynik sprawdzenia połączenia.
- Anonimizacja rozpoznaje dane osobowe po nazwach pól oraz wzorce PESEL i numerów dokumentów w tekście.
  Imię lub nazwisko wpisane wyłącznie w wolnym tekście nie jest automatycznie rozpoznawane, dlatego takie dane
  trzeba usunąć albo przekazać w nazwanym polu przed wywołaniem modelu.
- Model zawsze zwraca JSON z polem `pewnosc`; decyzja modelu trafia do `log_decyzji` jako `Probabilistyczna`
  z wersją modelu. W historii wniosku widać „model AI …” albo „według reguł”.
- W testach: `ai.ustaw_klienta(KlientTestowy({...}))` z `tests/pomoc_ai.py` (przykłady w `tests/test_warstwa_ai.py`).

### Rozkłady jazdy – PKP PLK Otwarte Dane Kolejowe

- Adres: `https://pdp-api.plk-sa.pl`, klucz w nagłówku `X-API-Key`.
  Specyfikacja: `https://pdp-api.plk-sa.pl/swagger/v1/swagger.json`.
- Limit klucza: **500 zapytań na godzinę i 5000 na dobę, wspólny dla wszystkich** (produkcja i testy lokalne).
  Słowniki (stacje, miasta, przewoźnicy) pobieraj rzadko i trzymaj w pamięci podręcznej; sprawdzaj `/api/v1/data-version`.
- Przydatne endpointy: `/api/v1/dictionaries/stations`, `/dictionaries/cities`, `/dictionaries/carriers`,
  `/api/v1/schedules`, `/schedules/shortened`, `/schedules/route/{scheduleId}/{orderId}`, `/api/v1/operations`,
  `/api/v1/disruptions`. Stan klucza: `/api/v1/apikey/info`.
- API **nie podaje cen biletów**: koszt przejazdu wylicza dalej Agent Transportu.

```python
import httpx

with httpx.Client(
    base_url="https://pdp-api.plk-sa.pl", headers={"X-API-Key": ustawienia.klucz_api_plk.get_secret_value()}, timeout=10
) as http:
    przewoznicy = http.get("/api/v1/dictionaries/carriers").raise_for_status().json()
```

### Ceny biletów PKP Intercity – e-IC

Decyzja PO (21.12): koszt połączenia PKP Intercity to aktualna cena biletu z serwisu e-IC (`ceny_eic.py`).
PKP IC nie udostępnia API partnerom (integracje UWH wstrzymane do IV kw. 2027), więc korzystamy z publicznej bramki,
z której korzysta strona ebilet.intercity.pl (`api-gateway.intercity.pl/server/public/endpoint`: `Pociagi`,
`Sprzedaz`). Interfejs jest nieudokumentowany – może się zmienić bez zapowiedzi.

- Tylko połączenia bezpośrednie PKP Intercity, bilet normalny, klasa 2, stacje główne miast z
  `dane/stacje_ic.csv` (miasta z tabeli odległości). Polregio i inni przewoźnicy – stawka za km.
- Ceny pobiera Agent Transportu w osobnym wątku przed transakcją (nie wstrzymuje innych agentów), dwa zapytania
  na kierunek i dzień, limit 5 s, z buforem (1 h, po błędzie 5 min). Przeliczanie kosztów czyta tylko bufor.
- Gdy się nie uda: **„Nie udało się pobrać aktualnej ceny. Stawka liczona według km”** i koszt km × stawka (240).
  Gdy ceny pobrano, ale nie ma w nich kursu: „Brak ceny dla tego połączenia. Stawka liczona według km”.
- Bez klucza i bez danych osobowych w zapytaniach.
- **Domyślnie wyłączone** (`CENY_EIC=false`): koszt liczy się stawką za km, bez zapytań do e-IC i bez komunikatu.
  Na produkcji włączamy po sprawdzeniu regulaminu serwisu i potwierdzeniu przez PO – polecenie w `infra/azure.md`.
  Lokalnie: `CENY_EIC=true` w `.env` i ponowne utworzenie kontenera agenta (`docker compose up -d transport`).
- Testy i CI tylko na atrapach (`conftest.py` wyłącza ceny e-IC, `tests/test_ceny_eic.py` używa `httpx.MockTransport`).

### Hotele – LiteAPI (sandbox)

W lokalnym `.env` ustaw `KLUCZ_API_LITEAPI` na klucz sandbox uzyskany od PO.
Po zmianie konfiguracji odtwórz kontener API. W Azure aplikacja korzysta z sekretu
przekazywanego pod tą samą nazwą. Testy `tests/test_hotele.py` działają bez klucza i sieci.

Jako delegowany otwórz zatwierdzony wniosek wymagający noclegu, a następnie
**Zakwaterowanie → Wyszukaj hotel w LiteAPI**. Możesz zmienić miasto i daty.
Wyszukiwarka sprawdza do 20 hoteli w Polsce dla jednej osoby i wyświetla najtańszą
wycenę w PLN dla każdego hotelu. Wycena jest ważna przez 15 minut przy dodawaniu.
Oferta w limicie trafia do propozycji. Przy przekroczeniu limitu wpisz uzasadnienie,
aby przekazać wybór przełożonemu. W razie awarii ponów wyszukiwanie na tym samym formularzu.

- Adres: `https://api.liteapi.travel/v3.0`, klucz w nagłówku `X-API-Key`. Klucz sandbox (zaczyna się od `sand_`)
  zwraca prawdziwe hotele i przykładowe ceny, ale nic nie rezerwuje i nie pobiera opłat.
- Przydatne endpointy: `GET /data/hotels?countryCode=PL&cityName=Warsaw` (lista hoteli),
  `POST /hotels/rates` (ceny na termin i liczbę osób), `GET /data/hotel?hotelId=...` (szczegóły).
- **Nie wywołujemy endpointów rezerwacji** (`book.liteapi.travel`). Wybrany hotel tylko zapisujemy w delegacji
  i sprawdzamy limit noclegu (`stawki.py`).

```python
with httpx.Client(
    base_url="https://api.liteapi.travel/v3.0",
    headers={"X-API-Key": ustawienia.klucz_api_liteapi.get_secret_value()},
    timeout=10,
) as http:
    hotele = (
        http.get("/data/hotels", params={"countryCode": "PL", "cityName": "Warsaw", "limit": 20})
        .raise_for_status()
        .json()["data"]
    )
```
