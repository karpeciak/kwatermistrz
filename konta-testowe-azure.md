# Kwatermistrz – konta testowe (Azure)

> **POUFNE.** Nie wrzucaj tego pliku do repozytorium, Jiry, Teams ani czatu zespołu.
> Przekazuj go tylko w zaszyfrowanej bazie haseł (np. KeePassXC) albo osobiście.

Aplikacja: https://kw-api.livelyflower-540bc67c.francecentral.azurecontainerapps.io/app
Logowanie: identyfikator żołnierza + hasło (po scaleniu S22IT1S0P2-176, PR #60).
Dane w systemie są fikcyjne.

## Konta

| Login | Hasło startowe | Osoba | Rola do testów |
|---|---|---|---|
| `ZOL-003` | `4bUD*y25qYBgtghN` | por. Magdalena Szewczyk | wnioskodawca |
| `ZOL-004` | `%-8bg4x6KtWm@GBc` | kpr. Bartosz Wójcik | wnioskodawca |
| `ZOL-005` | `H@w+*5u%FGniyLSh` | sierż. Anna Nowak | wnioskodawca |
| `ZOL-006` | `!w?%t8?Q84Hekpp8` | st. szer. Paweł Dąbrowski | wnioskodawca |
| `ZOL-POKAZ-0712` | `jjA*AdT2Rs6TkvfE` | kpr. Jan Testowy | wnioskodawca |
| `ZOL-001` | `kW-!et2Nj9c2Vh#G` | ppłk Michał Stępień | przełożony (zatwierdza wnioski) |
| `ZOL-002` | `!VmGj9aN!MT*wfVL` | mjr Robert Tomaszewski | zastępca przełożonego, dyżurny |
| `DEMO-KWATERMISTRZ` | `9z2y2*8RwkRh@@BW` | kpt. Joanna Lis | kwatermistrz |
| `DEMO-EWIDENCJA` | `N4ot@XMJ@2EEr%BA` | sierż. Tomasz Maj | ewidencja osobowa |

## Zasady korzystania

1. **Hasło startowe trzeba zmienić przy pierwszym logowaniu.** Kto pierwszy loguje się na dane konto, ustawia
   nowe hasło (min. 12 znaków) i **od razu wpisuje je w tej tabeli / w bazie haseł** zamiast startowego.
2. Poza tym nie zmieniamy haseł kont testowych – korzysta z nich cały zespół.
3. **5 błędnych prób blokuje konto na 15 minut dla wszystkich.** Kopiuj hasło, nie przepisuj.
4. Zablokowane konto albo nieznane hasło – zgłoś PO. PO nadaje nowe hasło startowe:
   `az containerapp exec -g kwatermistrz-rg -n kw-api --command "kwatermistrz-konta reset LOGIN"`
5. Lokalnie te hasła nie działają – na swojej bazie zakładasz konta sam (`kwatermistrz-konta startowe`, CONTRIBUTING).
6. Po zakończeniu projektu albo gdy ktoś odejdzie z zespołu PO resetuje wszystkie hasła.
