# Role i uprawnienia (S22IT1S0P2-181)

Macierz ról × ekranów i operacji (podzadanie S22IT1S0P2-184). W kodzie wszystkie reguły są w
[`src/kwatermistrz/uprawnienia.py`](../src/kwatermistrz/uprawnienia.py).

Uprawnienia mają dwa źródła:

- **Powiązanie z delegacją lub osobą.** Każdy zalogowany jest delegowanym i ma dostęp do swoich delegacji.
  Przełożony (albo zastępca po przekazaniu) ma dostęp do wniosków, które trafiły do niego do decyzji.
- **Rola systemowa** (`Zolnierz.rola`) – najwyżej jedna. Nadaje ją administrator.

## Macierz

„–” oznacza, że rola nie daje nic ponad uprawnienia delegowanego.

| Ekran i operacja | Delegowany (każdy) | Przełożony | Kwatermistrz | Księgowy | Administrator | Ewidencja osobowa |
|---|---|---|---|---|---|---|
| Wniosek: złożenie, wersja robocza | własny | – | – | – | – | – |
| Wniosek: podgląd i historia | własny | przypisane do niego | – | – | – | – |
| Decyzja o wniosku, także zbiorcza | – | przypisane do niego | – | – | – | – |
| Podróż: podgląd wariantów, wybór przejazdu | własna | przypisane do niego | – | – | – | – |
| Podróż: dodanie kursu z rozkładu PKP PLK | własna | przypisane do niego | – | – | – | – |
| Podróż: dodanie ręcznego wariantu (oferty) | – | przypisane do niego | – | – | – | – |
| Nocleg: wybór i odrzucenie | własny | – | – | – | – | – |
| Nocleg: zgoda na przekroczenie limitu | – | przypisane do niego | – | – | – | – |
| Zmiana terminu zadania | – | przypisane do niego | – | – | – | – |
| Nowy plan, zmiana w podróży, opóźnienie: odpowiedź | własne; po przekazaniu sprawy odpowiada dyżurny swojej jednostki¹ | – | – | – | – | – |
| Rozliczenie: dane, dokumenty, akceptacja | własne | – | – | – | – | – |
| Rozliczenie: podgląd po przekazaniu do finansów | własne | – | – | swoja jednostka | – | – |
| Przedsięwzięcia i jednostki: lista | tak | – | – | – | – | – |
| Przedsięwzięcia i jednostki: rejestracja | – | – | tak | – | – | – |
| Limity: podgląd | – | – | swoja jednostka | swoja jednostka | – | – |
| Limity: dodanie | – | – | swoja jednostka | – | – | – |
| Żołnierze: lista | swoja jednostka | – | – | – | wszystkie jednostki | – |
| Żołnierze: rejestracja | – | – | – | – | – | swoja jednostka |
| Przynależność: podgląd | własna | bezpośredni podwładni | – | – | – | swoja jednostka |
| Przynależność: zmiana jednostki⁴ | – | – | – | – | – | swoja jednostka |
| Role: nadanie i odebranie | – | – | – | – | tak, oprócz własnej | – |
| Dziennik zdarzeń bezpieczeństwa | – | – | – | – | tak | – |
| Dokumentacja API | – | – | – | – | tak | – |
| Zmiana własnego hasła | tak | – | – | – | – | – |
| Konto: założenie nowemu żołnierzowi² | – | – | – | – | – | swoja jednostka |
| Konto: reset hasła i wyłączenie³ | – | – | – | – | tak | – |

¹ Osoba dyżurna to `jednostka.id_dyzurnego` (S22IT1S0P2-34), a nie rola systemowa. Dziś dostaje powiadomienie
o przekazanej sprawie, a ekranu do odpowiedzi jeszcze nie ma.<br>
² Osobna historyjka – na razie konta zakłada polecenie `kwatermistrz-konta startowe`.<br>
³ Na razie bez ekranu: hasło resetuje polecenie `kwatermistrz-konta reset LOGIN`, a wyłączenia konta jeszcze w nim nie ma.<br>
⁴ S22IT1S0P2-167 (decyzja PO): przeniesienie to czynność kadrowa – wykonuje je ewidencja osobowa jednostki, z której
żołnierz odchodzi. Bezpośredni przełożony nie zmienia już jednostki (było rozwiązanie tymczasowe z S22IT1S0P2-9).
W historii przypisań zapisuje się operator zmiany.

## Odmowa dostępu

- Niedozwolony ekran lub operacja: **403**. Cudza delegacja: **404**, żeby nie zdradzać, że istnieje.
- Obie odmowy trafiają do dziennika zdarzeń bezpieczeństwa: czas, użytkownik, adres IP, metoda i adres strony.
- Brak logowania: **401** w API, a w aplikacji przejście do strony logowania.

## Dziennik zdarzeń bezpieczeństwa (S22IT1S0P2-194)

Ekran **Dziennik** (`/app/dziennik`) widzi tylko administrator. Filtruje po użytkowniku i dniach (czas polski).
Dane są w tabeli `zdarzenie_bezpieczenstwa`.

| Zdarzenie | Kiedy się zapisuje |
|---|---|
| Logowanie | udane logowanie, z informacją, czy hasłem startowym |
| Nieudane logowanie | błędne hasło (także przy zmianie hasła), konto zablokowane, nieaktywne lub nieistniejące |
| Blokada konta | 5 nieudanych prób z rzędu, z godziną końca blokady |
| Zmiana hasła | własna zmiana, założenie konta i reset poleceniem `kwatermistrz-konta` |
| Odmowa dostępu | odpowiedzi 403 i 404 z braku uprawnień |
| Zmiana roli | ekran **Role** i polecenie `kwatermistrz-konta rola` |

- Kolumna „Użytkownik” to osoba, która wykonała operację. Filtr znajduje też zmiany roli i hasła **na** koncie tej osoby.
- „–” w tej kolumnie to polecenie z terminala bez `--operator` albo logowanie z nieznanym identyfikatorem.
  Takiego identyfikatora nie zapisujemy, bo ktoś mógł wpisać w to pole hasło.
- Dziennik nie zawiera haseł, skrótów haseł, tokenów ani parametrów adresu.
- Wpisów nie da się zmienić ani usunąć w aplikacji. Czasu ich przechowywania jeszcze nie ustalono.

## REST API (S22IT1S0P2-182)

W API obowiązuje ta sama macierz co na ekranach.

- **Każdy endpoint wymaga sesji** z `/app/logowanie`. Wyjątki: `/health` oraz integracje dostawców, które podają klucz
  w nagłówku `X-API-Key` (odwołanie przejazdu, zmiana terminu zadania, zmiany usług).
- **Zapis** wymaga też nagłówka `X-CSRF-Token` z wartością pola `csrf` z dowolnego formularza aplikacji.
  „Try it out” w `/docs` go nie wysyła, więc działa tylko dla odczytu, a zapis kończy się odpowiedzią 403.
- **Identyfikator osoby** w żądaniu (`id_zolnierza`, `id_osoby`) musi być identyfikatorem zalogowanego. Inny daje 403.
- **Wniosek** czyta delegowany i osoba, do której trafił do decyzji. **Rozliczenie** czyta delegowany, a po przekazaniu
  także księgowy tej samej jednostki.
- **Dokumentacja API** (`/docs`, `/openapi.json`) jest tylko dla administratora.

Nowy endpoint bez ochrony wykryje `tests/test_dostep_api.py`, który sprawdza każdą ścieżkę z dokumentacji API.

## Nadanie roli

Administrator robi to na ekranie **Role**. Zmiana działa od razu, bez ponownego logowania. Własnej roli nie można
zmienić, więc w systemie zawsze zostaje administrator. Pierwszego wyznacza polecenie:

```bash
kwatermistrz-konta rola ZOL-001 administrator   # `brak` odbiera rolę
```

Konta testowe nowych ról: `DEMO-KSIEGOWY` i `DEMO-ADMIN`. Hasła startowe zakłada `kwatermistrz-konta startowe`.

## Nowy ekran albo operacja

1. Dopisz operację do `Operacja` i do macierzy `UPRAWNIENIA`.
2. Wywołaj `wymagaj(uzytkownik, Operacja.…)` przed odczytem danych lub zapisem. Dla delegacji użyj `jest_delegowanym`
   lub `jest_zatwierdzajacym` i zgłoś `OdmowaDostepu`, a nie zwykły `HTTPException`.
3. W szablonie ukryj link lub przycisk przez `moze(uzytkownik, "…")`.
4. Dopisz ekran do `tests/test_uprawnienia.py` i wiersz do tabeli wyżej.
