# Azure – środowisko online

Ten dokument jest dla **administratora** (Product Ownera). Deweloperzy nie potrzebują dostępu do Azure –
ich zmiany trafiają tu automatycznie po scaleniu pull requesta do `main`.

## Stan obecny

| Zasób | Nazwa | Region | Uwagi |
|---|---|---|---|
| Grupa zasobów | `kwatermistrz-rg` | Germany West Central (metadane) | wszystko poniżej należy do tej grupy |
| Środowisko Container Apps | `kw-env` | France Central | typ Express |
| API | `kw-api` | France Central | publiczny adres, skaluje się do zera (pierwsze wywołanie po przerwie trwa kilka–kilkanaście sekund) |
| Agenci | `kw-agenci` | France Central | wszyscy agenci w jednym kontenerze, 1 replika |
| PostgreSQL Flexible Server | `kw-pg-81826`, baza `kwatermistrz` | France Central | Burstable B1ms |
| RabbitMQ | CloudAMQP, plan *Little Lemur* | Azure West Europe | konto CloudAMQP, poza naszą subskrypcją |
| Obrazy | `ghcr.io/karpeciak/kwatermistrz:<sha>` | GitHub | budowane przez CI |
| Budżet | `kwatermistrz-budzet` | subskrypcja | 80 USD/mies., maile przy 50%, 80% i prognozie 100% |
| Model AI | zasób Foundry `kwatermistrz`, wdrożenie `gpt-41-mini` | France Central | `gpt-4.1-mini` (2025-04-14), Global Standard, 10 tys. tokenów/min |
| Budżet AI | `kwatermistrz-ai-budzet` | subskrypcja | 10 USD/mies., tylko zasób `kwatermistrz`, maile przy 50%, 80% i prognozie 100% |
| Tożsamość wdrożeń | `kwatermistrz-github` | Entra ID | rola Contributor tylko w `kwatermistrz-rg` |

**Adres aplikacji:** https://kw-api.livelyflower-540bc67c.francecentral.azurecontainerapps.io
(dokumentacja interaktywna: `/docs`, tylko dla administratora).

```
merge do main ─▶ GitHub Actions: test ─▶ build (obraz do ghcr.io) ─▶ deploy (OIDC, bez haseł)
                                                                        │
                                       az containerapp update kw-api, kw-agenci --image …:<sha>
```

**Dlaczego agenci w jednym kontenerze:** agent musi stale nasłuchiwać kolejki, więc nie może skalować się do zera.
Osiem stale działających kontenerów szybko wyczerpałoby środki Azure for Students. Logicznie agenci pozostają
osobni: własne kolejki, obsługa błędów i wpisy w logach. Osobną aplikację dla agenta tworzy się poleceniem
`kwatermistrz-agenci <nazwa>`.

## Ograniczenia Azure for Students (sprawdzone)

- Zasoby można tworzyć tylko w `francecentral`, `austriaeast`, `germanywestcentral`, `swedencentral`,
  `belgiumcentral` (polityka „Allowed resource deployment regions”).
- PostgreSQL B1ms: zablokowany w `germanywestcentral`, `SkuNotAvailable` w `swedencentral` – działa w `francecentral`.
- Środowisko Container Apps typu **Express** nie obsługuje `--revision-suffix`; nową rewizję wymusza zmiana
  zmiennej środowiskowej (skrypt używa `WDROZENIE`).
- `az containerapp --args` nie przyjmuje wartości zaczynających się od `-` – dlatego agenci startują poleceniem
  `kwatermistrz-agenci`, a nie `python -m …`.
- GitHub może przedstawiać repozytorium w logowaniu OIDC z numerami kont
  (`repo:karpeciak@<id>/kwatermistrz@<id>:…`) – zaufanie w Azure musi mieć oba warianty (robi to skrypt).

## Typowe zadania

Polecenia dla PowerShell po `az login`. Jeśli `az` nie jest widoczne, użyj pełnej ścieżki
`& "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd"`.

**Logi aplikacji** (np. gdy po wdrożeniu coś nie działa):

```powershell
az containerapp logs show -g kwatermistrz-rg -n kw-api --tail 50
az containerapp logs show -g kwatermistrz-rg -n kw-agenci --tail 50
```

**Która wersja działa:**

```powershell
az containerapp list -g kwatermistrz-rg --query "[].{nazwa:name, stan:properties.runningStatus, obraz:properties.template.containers[0].image}" -o table
```

**Ręczne wdrożenie konkretnej wersji** (np. powrót do poprzedniej) – tag to pierwsze 7 znaków commita z `main`:

```powershell
az containerapp update -g kwatermistrz-rg -n kw-api --image ghcr.io/karpeciak/kwatermistrz:<sha>
az containerapp update -g kwatermistrz-rg -n kw-agenci --image ghcr.io/karpeciak/kwatermistrz:<sha>
```

**Odnowienie tokenu GitHub** (Azure przestaje pobierać obrazy po jego wygaśnięciu) albo zmiana adresu RabbitMQ:
wygeneruj nowy token (`read:packages`) i uruchom `infra/utworz-aplikacje.ps1` – zaktualizuje sekrety obu aplikacji.

**Wstrzymanie kosztów** (np. przerwa semestralna) i wznowienie:

```powershell
az containerapp update -g kwatermistrz-rg -n kw-agenci --min-replicas 0
az postgres flexible-server stop -g kwatermistrz-rg -n kw-pg-81826
# wznowienie
az postgres flexible-server start -g kwatermistrz-rg -n kw-pg-81826
az containerapp update -g kwatermistrz-rg -n kw-agenci --min-replicas 1
```

Zatrzymany serwer PostgreSQL Azure uruchamia automatycznie po 7 dniach.

## Klucze symulowanych integracji

W aplikacji `kw-api` ustaw osobne sekrety Container Apps i powiąż je przez `secretref:`
z odpowiednimi zmiennymi środowiskowymi. Klient integracji przekazuje klucz w nagłówku `X-API-Key`.

| Zmienna | Operacje |
|---|---|
| `KLUCZ_API_TRANSPORTU` | `POST /delegacje/{id}/przejazdy/{id_przejazdu}/odwolanie` i zmiany w `POST /zmiany-uslug` dla transportu |
| `KLUCZ_API_ZAKWATEROWANIA` | `POST /zmiany-uslug` dla zakwaterowania |
| `KLUCZ_API_ORGANIZATORA` | `POST /przedsiewziecia/{id}/termin` z integracji organizatora |

Brak sekretu dla danej integracji blokuje jej zgłoszenia kodem `401`. Zmiana terminu przez
zalogowanego przełożonego w `/app` nadal korzysta z uprawnień użytkownika.

## Integracje zewnętrzne

Klucze usług zewnętrznych są sekretami Container Apps, powiązanymi ze zmiennymi środowiskowymi przez `secretref:`.
Nigdy nie wpisuj ich w poleceniu ani w pliku – skrypt [ustaw-klucz.ps1](ustaw-klucz.ps1) pyta o wartość
w ukrytym polu i zapisuje ją tylko w Azure.

| Sekret | Zmienna | Aplikacje | Skąd klucz |
|---|---|---|---|
| `klucz-api-modelu` | `KLUCZ_API_MODELU` (+ `ADRES_API_MODELU`, `MODEL_AI`) | `kw-api`, `kw-agenci` | Foundry, zasób `kwatermistrz` → **Keys and Endpoint**, key1 |
| `klucz-api-plk` | `KLUCZ_API_PLK` | `kw-api` | konto na portalu Otwarte Dane Kolejowe PKP PLK |
| `klucz-liteapi` | `KLUCZ_API_LITEAPI` | `kw-api` | panel LiteAPI → API Keys, klucz **sandbox** |
| `klucz-transportu`, `klucz-zakwaterowania`, `klucz-organizatora` | `KLUCZ_API_*` | `kw-api` | losowe, wygenerowane w Azure (patrz niżej) |
| `session-secret` | `SESSION_SECRET` | `kw-api` | losowy, podpisuje sesje i CSRF |

**Ceny biletów z e-IC** (S22IT1S0P2-247) – zwykła zmienna, nie sekret. Domyślnie `false`; włączenie po sprawdzeniu
regulaminu serwisu i potwierdzeniu przez PO. Ceny pobiera Agent Transportu, więc wystarczy `kw-agenci`:

```powershell
az containerapp update -g kwatermistrz-rg -n kw-agenci --set-env-vars CENY_EIC=true
```

`CENY_EIC=false` wyłącza je tak samo, bez wdrażania kodu. Gdy e-IC nie odpowiada, w logu `kw-agenci` jest ostrzeżenie
„Ceny e-IC … niedostępne”.

Gdy agent (np. Agent Transportu w `kw-agenci`) zacznie sam wołać PKP PLK lub LiteAPI, dodaj ten sam sekret
również tej aplikacji.

**Dodanie lub wymiana klucza** (np. po wycieku albo regeneracji w portalu):

```powershell
.\infra\ustaw-klucz.ps1 -Aplikacja kw-api -Sekret klucz-api-plk -Zmienna KLUCZ_API_PLK
.\infra\ustaw-klucz.ps1 -Aplikacja kw-api -Sekret klucz-liteapi -Zmienna KLUCZ_API_LITEAPI
.\infra\ustaw-klucz.ps1 -Aplikacja kw-api,kw-agenci -Sekret klucz-api-modelu -Zmienna KLUCZ_API_MODELU
```

Skrypt tworzy nową rewizję, więc aplikacja od razu czyta nową wartość. Sprawdzenie, że sekret jest
(bez pokazywania wartości):

```powershell
az containerapp secret list -g kwatermistrz-rg -n kw-api --query "[].name" -o tsv
```

### Azure AI Foundry – model językowy

- Portal: [ai.azure.com](https://ai.azure.com) → projekt w zasobie `kwatermistrz` → **Models + endpoints**
  (wdrożenia) i **Playground → Chat** (ręczne testy promptów, bez kodu). Ten sam zasób widać w portalu Azure jako
  *Azure AI services* w `kwatermistrz-rg`.
- Adres dla kodu: `https://kwatermistrz.cognitiveservices.azure.com/` (zmienna `ADRES_API_MODELU`), wywołanie
  przez SDK `openai` (`AzureOpenAI`, `api_version="2024-10-21"`), `MODEL_AI=gpt-41-mini` to **nazwa wdrożenia**.
- **Klucze:** key1 – produkcja (sekret w Azure), key2 – lokalne testy zespołu, przekazywany prywatnie.
  Po sprincie albo przy podejrzeniu wycieku wygeneruj key2 ponownie
  (`az cognitiveservices account keys regenerate -g kwatermistrz-rg -n kwatermistrz --key-name key2`) i roześlij
  nowy. Wymiana key1 wymaga potem `ustaw-klucz.ps1` dla `kw-api` i `kw-agenci`.
- **Włączenie warstwy AI agentów** (S22IT1S0P2-198) – zwykła zmienna, nie sekret; `false` wyłącza model
  bez usuwania klucza (agenci wracają do reguł):
  ```powershell
  az containerapp update -g kwatermistrz-rg -n kw-agenci --set-env-vars WLACZ_AI=true KOSZT_MODELU_ZA_MILION_TOKENOW=0.80
  az containerapp update -g kwatermistrz-rg -n kw-api --set-env-vars WLACZ_AI=true PODPOWIEDZI_AI_WLACZONE=true KOSZT_MODELU_ZA_MILION_TOKENOW=0.80
  ```
  `KOSZT_MODELU_ZA_MILION_TOKENOW` jest stawką szacunkową dla łącznej liczby tokenów; po zmianie modelu lub
  cennika trzeba ją zaktualizować, aby panel administratora nie pokazywał kosztu `0`.
  Sprawdzenie: `/health` zwraca `"ai": "włączona"`, a log `kw-agenci` przy starcie – „Warstwa AI: gotowa (model …)”.
- **Koszty:** `gpt-4.1-mini` kosztuje ułamki centa za zapytanie; budżet `kwatermistrz-ai-budzet` (10 USD) wysyła
  maile. Limit 10 tys. tokenów/min chroni przed nagłym wzrostem – przy błędach `429` można go podnieść
  (pula dla subskrypcji to 200 tys.):
  ```powershell
  az cognitiveservices account deployment create -g kwatermistrz-rg -n kwatermistrz --deployment-name gpt-41-mini `
      --model-name gpt-4.1-mini --model-version 2025-04-14 --model-format OpenAI --sku-name GlobalStandard --sku-capacity 20
  ```
- **Wyłączenie AI** bez wdrożenia kodu: usuń zmienną `KLUCZ_API_MODELU` z aplikacji
  (`az containerapp update ... --remove-env-vars KLUCZ_API_MODELU`) – kod musi wtedy działać regułowo.
- Model `gpt-4.1-mini` jest wycofywany 14.04.2027; przed tą datą wdroż nowszy i zmień `MODEL_AI`.
- Global Standard może przetwarzać dane poza UE – wysyłamy wyłącznie dane fikcyjne.
- Tworząc zasób od nowa: region tylko z listy dozwolonych (np. `francecentral`), sieć „All networks”.

### PKP PLK i LiteAPI

- **PKP PLK:** `https://pdp-api.plk-sa.pl`, nagłówek `X-API-Key`. Limit 500 zapytań/godz. i 5000/dobę na klucz –
  wspólny dla produkcji i testów lokalnych, jeśli zespół używa tego samego klucza. Stan klucza:
  `GET /api/v1/apikey/info`. Rozkład woła tylko `kw-api` (S22IT1S0P2-229, `rozklad_plk.py`) – agenci dostają
  gotowe dane w komunikacie, więc `kw-agenci` nie potrzebuje tego sekretu. Bez klucza ekran wyszukiwania pokazuje
  komunikat i odsyła do ręcznego dodania wariantu; wyniki są buforowane w procesie przez 10 minut, a `429`
  daje czytelny komunikat. Adres API można zmienić zmienną `PLK_API_URL`.
- **LiteAPI:** `https://api.liteapi.travel/v3.0`, nagłówek `X-API-Key`. Używamy tylko klucza **sandbox**
  (prefiks `sand_`): wyszukiwanie i ceny działają, rezerwacje nie są prawdziwe. Klucza produkcyjnego nie dodajemy.

## Odtworzenie środowiska od zera

1. RabbitMQ: konto na [cloudamqp.com](https://www.cloudamqp.com/) → instancja *Little Lemur* (Azure, West Europe)
   → skopiuj **AMQP URL**.
2. Token GitHub (classic) z uprawnieniem `read:packages`.
3. Grupa i środowisko:
   ```powershell
   az provider register -n Microsoft.App --wait
   az provider register -n Microsoft.OperationalInsights --wait
   az provider register -n Microsoft.DBforPostgreSQL --wait
   az group create -n kwatermistrz-rg -l francecentral
   az containerapp env create -g kwatermistrz-rg -n kw-env -l francecentral
   ```
4. Baza i aplikacje – skrypt pyta o AMQP URL i token, generuje hasło do bazy i zapisuje je tylko w sekretach Azure:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\infra\utworz-aplikacje.ps1
   ```
5. Automatyczne wdrażanie (tożsamość, rola, zaufanie OIDC, zmienne w repozytorium):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\infra\wdrazanie-github.ps1
   ```
6. Budżet: portal Azure → **Cost Management → Budgets → Add**, alerty przy 50% i 80%.
7. Losowe klucze integracji i sesji (`klucz-transportu`, `klucz-zakwaterowania`, `klucz-organizatora`,
   `session-secret`): `.\infra\ustaw-klucz.ps1 -Aplikacja kw-api -Sekret <sekret> -Zmienna <ZMIENNA> -Losowy`.
8. Model AI: w [ai.azure.com](https://ai.azure.com) utwórz zasób Foundry w `kwatermistrz-rg` (France Central),
   wdroż `gpt-4.1-mini` (Global Standard) pod nazwą `gpt-41-mini`, ustaw klucz skryptem, a `ADRES_API_MODELU`
   i `MODEL_AI` przez `az containerapp update --set-env-vars` w obu aplikacjach. Budżet AI jak w punkcie 6,
   z filtrem na zasób.
9. Klucze PKP PLK i LiteAPI: `ustaw-klucz.ps1` jak w sekcji [Integracje zewnętrzne](#integracje-zewnętrzne).
