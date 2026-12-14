# Przegląd OWASP Top 10:2025 — Kwatermistrz

Data przeglądu: 14.12.2026

Zakres bazowy: `origin/main` na commicie `29e52e2` oraz zmiany S22IT1S0P2-183

Lista odniesienia: [OWASP Top 10:2025](https://top10.owasp.org/2025/0x00_2025-Introduction/)

## Charakter i ograniczenia przeglądu

To przegląd kodu i konfiguracji, nie certyfikacja, test penetracyjny ani gwarancja braku podatności. Obejmował kod
FastAPI, trasy `/app` i API, sesje i CSRF, SQLAlchemy/Alembic, RabbitMQ, integracje HTTP, obrazy kontenerowe,
workflow GitHub Actions oraz dokumentację wdrożenia. Nie obejmował aktywnego testowania środowiska Azure,
konfiguracji usług zarządzanych, sekretów, zapór sieciowych ani ochrony gałęzi na GitHubie.

Oceny:

- **problem** — znaleziono stan wymagający działania przed użyciem produkcyjnym;
- **częściowo zabezpieczone** — istnieją zabezpieczenia, ale pozostały istotne luki lub elementy do potwierdzenia;
- **brak stwierdzonego problemu** — w przejrzanym zakresie nie znaleziono konkretnej luki;
- **poza zakresem** — ocena wymaga środowiska lub danych niedostępnych w repozytorium.

## Wyniki

### A01:2025 — Broken Access Control — problem

Sprawdzono zależności uwierzytelniające, kontrole właściciela zasobu, role oraz trasy API i `/app`.

- Pozytywny wzorzec stanowią `uzytkownik_sesji`, `wymagaj_uprawnienia_do_rejestracji` i zwracanie 404 przy próbie
  odczytu cudzej podróży w `src/kwatermistrz/api/zaleznosci.py`.
- Część biznesowych tras API w `src/kwatermistrz/api/wnioski.py`, `api/zatwierdzenia.py` i
  `api/rozliczenia.py` nie ma wspólnej zależności uwierzytelniającej. Przy publicznym API umożliwia to wywołania
  bez sesji lub klucza integracji. Szczególnie wrażliwe są odczyty delegacji i operacje zmieniające stan.

Zalecenie: przed produkcyjnym użyciem sklasyfikować trasy na użytkownika i integracje, następnie wymagać na każdej
sesji z kontrolą obiektu albo osobnego klucza usługi. Dodać negatywne testy IDOR dla każdego zasobu.

### A02:2025 — Security Misconfiguration — częściowo zabezpieczone

Sprawdzono nagłówki, dokumentację OpenAPI, konfigurację aplikacji, kontener i wdrożenie Azure.

- Zmiana S22IT1S0P2-183 dodaje CSP, `X-Content-Type-Options`, `Referrer-Policy` oraz HSTS dla połączeń HTTPS.
- CSP interfejsu nie dopuszcza skryptów inline. `/docs` i `/redoc` mają węższy, jawny wyjątek `unsafe-inline`,
  wymagany przez generowany interfejs dokumentacji FastAPI.
- HSTS zależy od schematu widzianego przez ASGI. Nie jest ustawiany na podstawie niezweryfikowanego
  `X-Forwarded-Proto`.
- Dokumentacja API jest publiczna. To wygodne dla projektu demonstracyjnego, ale w produkcji ujawnia powierzchnię API.

Zalecenie: po wdrożeniu potwierdzić HSTS na publicznym adresie Container Apps i ograniczyć albo wyłączyć `/docs`
w środowisku produkcyjnym, jeżeli nie jest przeznaczone publicznie.

### A03:2025 — Software Supply Chain Failures — problem, częściowa naprawa w tej zmianie

Sprawdzono `pyproject.toml`, Dockerfile i `.github/workflows/ci.yml`.

- Zmiana dodaje blokujący `pip-audit` dla całego rozwiązanego środowiska oraz Gitleaks dla historii repozytorium.
- Jedyny wyjątek Gitleaks jest ograniczony do reguły `generic-api-key`, pliku `tests/test_api.py` i dokładnego,
  fikcyjnego klucza idempotencji `wniosek-abc-123`; nie wyłącza reguły ani innych testów.
- Akcje GitHub używane w workflow zostały przypięte do pełnych SHA commitów.
- Projekt nie ma lockfile; zależności w `pyproject.toml` mają tylko dolne granice. Instalacje i audyty mogą więc
  rozwiązać inny zestaw wersji w różnym czasie.
- `python:3.12-slim` i obraz `uv:0.5.11` w Dockerfile nie są przypięte do digestów.

Zalecenie: dodać okresowo aktualizowany, hashowany lockfile dla środowiska produkcyjnego i przypiąć obrazy bazowe
do digestów. `pip-audit` wykrywa znane podatności, lecz nie gwarantuje wykrycia złośliwego pakietu; ograniczenie
opisuje jego [oficjalny model bezpieczeństwa](https://github.com/pypa/pip-audit#security-model).

### A04:2025 — Cryptographic Failures — częściowo zabezpieczone

Sprawdzono sesje, CSRF, sekrety konfiguracyjne oraz transport do bazy i RabbitMQ.

- Sesje i tokeny CSRF są podpisywane HMAC-SHA256 i porównywane przez `hmac.compare_digest` w
  `src/kwatermistrz/sesje.py`; sekret sesji jest typu `SecretStr` i pochodzi ze środowiska w Azure.
- Ciasteczko sesji jest `HttpOnly`, `SameSite=Lax` i otrzymuje `Secure` przy HTTPS w `web/strony.py`.
- Lokalne wartości domyślne używają `postgresql://` i `amqp://`. Repozytorium nie pozwala potwierdzić, czy
  połączenia produkcyjne PostgreSQL i CloudAMQP wymuszają TLS.

Zalecenie: potwierdzić `sslmode=require` dla PostgreSQL i `amqps://` dla RabbitMQ w ustawieniach produkcyjnych;
ustawić stały, rotowalny `SESSION_SECRET` we wszystkich replikach.

### A05:2025 — Injection — brak stwierdzonego problemu w przejrzanym zakresie

Sprawdzono zapytania SQL, renderowanie Jinja, pola formularzy i wywołanie Photon.

- Zapytania aplikacyjne używają SQLAlchemy i parametrów. Dynamiczna nazwa tabeli w `ewidencja.py` pochodzi z
  klasy modelu, a nie z wejścia HTTP.
- Jinja2 stosuje autoescaping; nie znaleziono `|safe`, `Markup`, `eval`, `exec` ani `innerHTML` z danymi użytkownika.
- CSP ogranicza źródła skryptów, a kod inline został przeniesiony do statycznych plików JavaScript.

Zalecenie: zachować walidację na granicy API oraz testy znaków specjalnych. Każdy nowy surowy SQL lub HTML
poddać osobnemu przeglądowi.

### A06:2025 — Insecure Design — problem

Sprawdzono założenia logowania, limity, integracje i mechanizmy odporności.

- Interfejs jawnie działa w trybie demonstracyjnym: użytkownik wybiera żołnierza z listy bez hasła. Pozwala to
  działać jako dowolna osoba z danych demonstracyjnych.
- Brak wspólnego rate limitingu dla logowania i API. Wiele kosztownych operacji ogranicza się jedynie walidacją
  biznesową lub liczbą ponowień agenta.
- Istnieją mechanizmy idempotencji i ograniczone ponowienia komunikatów, co zmniejsza ryzyko duplikacji.

Zalecenie: zrealizować S22IT1S0P2-176 (logowanie hasłem i blokada konta), następnie dodać współdzielony limiter
dla logowania i wrażliwych operacji. Przed kolejnymi integracjami utrzymywać krótki model zagrożeń.

### A07:2025 — Authentication Failures — problem

Sprawdzono logowanie, sesję, wylogowanie i czas ważności.

- `web/strony.py` tworzy sesję po przesłaniu samego `id_zolnierza`; nie ma hasła, blokady konta ani ochrony przed
  automatycznymi próbami. Jest to świadomie opisany tryb demonstracyjny, ale nie może być uznany za produkcyjne
  uwierzytelnienie.
- Podpisana sesja wygasa po 8 godzinach i jest odporna na prostą modyfikację wartości.

Zalecenie: nie udostępniać danych rzeczywistych przed wdrożeniem S22IT1S0P2-176, bezpiecznego hashowania haseł,
blokady prób oraz rejestrowania zdarzeń bezpieczeństwa.

### A08:2025 — Software or Data Integrity Failures — częściowo zabezpieczone

Sprawdzono integralność sesji, CSRF, komunikatów i łańcucha CI/CD.

- Podpis HMAC zabezpiecza sesję, a zapisujące formularze wymagają tokenu CSRF.
- Idempotency key zabezpiecza rejestrację wniosku przed powtórzeniem.
- Akcje CI są po tej zmianie przypięte do pełnych SHA. Obrazy bazowe i zależności Python nadal nie są zamrożone.
- Nie potwierdzono podpisywania obrazów kontenerowych ani poświadczeń provenance/SBOM.

Zalecenie: dodać lockfile, digesty obrazów oraz generowanie SBOM i podpis obrazu jako osobną, zatwierdzoną zmianę.

### A09:2025 — Security Logging & Alerting Failures — problem

Sprawdzono logi agentów, błędy API i dokumentację monitoringu.

- System zapisuje operacje i decyzje agentów, ale nie ma dziennika logowań, odmów dostępu, zmian ról ani blokad.
- `agents/base.py` zapisuje nazwę i treść nieoczekiwanego wyjątku w opisie operacji. Treść wyjątku może zawierać
  dane techniczne lub wejście i wymaga sanitacji przed trwałym zapisem.
- Dokumentacja Azure opisuje ręczne odczyty logów, bez alertów bezpieczeństwa.

Zalecenie: zrealizować S22IT1S0P2-194 po wdrożeniu logowania hasłem, z minimalizacją danych i kontrolą dostępu;
oddzielić komunikat użytkowy/audytowy od szczegółów diagnostycznych oraz dodać alerty dla serii odmów i błędów.

### A10:2025 — Mishandling of Exceptional Conditions — częściowo zabezpieczone

Sprawdzono transakcje, wyjątki agentów, błędy integracji i ponowienia.

- `db.sesja()` wycofuje transakcję i ponownie zgłasza wyjątek; agenci mają ograniczoną liczbę ponowień.
- Wybrane integracje mają timeouty i jawne komunikaty niedostępności.
- Utrwalanie `type(e).__name__` i `str(e)` może ujawnić szczegóły. Nie ma centralnej polityki mapowania wszystkich
  nieoczekiwanych wyjątków na bezpieczne odpowiedzi i kategorie telemetryczne.

Zalecenie: wprowadzić centralne, nietreściowe identyfikatory błędów, zachować pełny traceback tylko w chronionych
logach diagnostycznych i dodać testy awarii bazy, brokera oraz usług zewnętrznych.

## Zmiany bezpieczeństwa w S22IT1S0P2-183

1. `Dependency audit (pip-audit)` instaluje bieżący zestaw zależności Pythona i kończy job błędem dla każdej
   znanej podatności, również bez przypisanej severity.
2. `Secret scan (Gitleaks)` skanuje pełną historię, nie publikuje raportu zawierającego sekret jako artefaktu i
   kończy job błędem dla każdego wykrycia poza jednym udokumentowanym fałszywym alarmem testu idempotencji.
3. Wszystkie akcje workflow są przypięte do pełnych SHA, zgodnie z
   [zaleceniem GitHub](https://docs.github.com/en/actions/reference/security/secure-use#using-third-party-actions).
4. Middleware FastAPI dodaje nagłówki do odpowiedzi tras, w tym odpowiedzi błędów. Wzorzec modyfikowania
   odpowiedzi w middleware pochodzi z
   [oficjalnej dokumentacji FastAPI](https://fastapi.tiangolo.com/tutorial/middleware/#create-a-middleware).

## Wymagana konfiguracja repozytorium

Failure workflow nie jest sam w sobie ochroną gałęzi. Product Owner powinien w ustawieniach ochrony `main`
włączyć „Require status checks to pass before merging” i oznaczyć jako wymagane:

- `CI/CD / Test`;
- `CI/CD / Dependency audit (pip-audit)`;
- `CI/CD / Secret scan (Gitleaks)`.

Nazwy należy potwierdzić po pierwszym uruchomieniu PR, ponieważ GitHub prezentuje je jako nazwę workflow i joba.
