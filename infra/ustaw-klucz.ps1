# Ustawia (albo wymienia) sekret Container Apps i wiąże go ze zmienną środowiskową przez secretref:.
# Wartość wpisujesz w ukrytym polu albo jest losowana (-Losowy). Nie trafia do historii poleceń ani na ekran.
#
# Przykłady (PowerShell, z katalogu repozytorium, po az login):
#   .\infra\ustaw-klucz.ps1 -Aplikacja kw-api -Sekret klucz-api-plk -Zmienna KLUCZ_API_PLK
#   .\infra\ustaw-klucz.ps1 -Aplikacja kw-api,kw-agenci -Sekret klucz-api-modelu -Zmienna KLUCZ_API_MODELU
#   .\infra\ustaw-klucz.ps1 -Aplikacja kw-api -Sekret klucz-transportu -Zmienna KLUCZ_API_TRANSPORTU -Losowy

param(
    [Parameter(Mandatory)][string[]]$Aplikacja,
    [Parameter(Mandatory)][ValidatePattern('^[a-z0-9-]+$')][string]$Sekret,
    [Parameter(Mandatory)][ValidatePattern('^[A-Z0-9_]+$')][string]$Zmienna,
    [switch]$Losowy,
    [string]$RG = "kwatermistrz-rg"
)

$ErrorActionPreference = "Stop"

$az = (Get-Command az -ErrorAction SilentlyContinue).Source
if (-not $az) { $az = "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd" }

if ($Losowy) {
    $bajty = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bajty)
    $wartosc = [Convert]::ToBase64String($bajty)
} else {
    $s = Read-Host -AsSecureString "Wklej wartość dla $Sekret"
    $wartosc = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
    if (-not $wartosc.Trim()) { throw "Pusta wartość – nic nie zmieniono" }
    $wartosc = $wartosc.Trim()
}

# Zmiana zmiennej WDROZENIE wymusza nową rewizję (środowisko Express nie obsługuje --revision-suffix)
$wersja = Get-Date -Format "yyyyMMddHHmmss"

foreach ($app in $Aplikacja) {
    Write-Host "$app`: sekret $Sekret -> $Zmienna" -ForegroundColor Cyan
    & $az containerapp secret set -g $RG -n $app --secrets "$Sekret=$wartosc" --only-show-errors -o none
    if ($LASTEXITCODE) { throw "Nie udało się zapisać sekretu w $app" }
    & $az containerapp update -g $RG -n $app --set-env-vars "$Zmienna=secretref:$Sekret" "WDROZENIE=$wersja" --only-show-errors -o none
    if ($LASTEXITCODE) { throw "Nie udało się powiązać zmiennej w $app" }
}
Remove-Variable wartosc
Write-Host "Gotowe. Sprawdzenie: az containerapp secret list -g $RG -n $($Aplikacja[0]) --query `"[].name`" -o tsv" -ForegroundColor Green
