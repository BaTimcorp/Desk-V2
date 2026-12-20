# Bouton « Tout lancer sur ce PC » du dashboard (encadré Flux de données) — à installer une fois par PC et par profil.
# Le bouton ouvre deskv2://lancer/<profil> ; Windows passe le lien à lancer_desk.ps1, qui lance le lanceur
# déclaré ici pour CE profil (ses MT5 + son agent). Un profil non déclaré sur ce PC ne lance rien.
# Sans droits admin : tout est pour l'utilisateur Windows actuel (registre HKCU + dossier %USERPROFILE%\.deskv2).
#
# Usage :  powershell -ExecutionPolicy Bypass -File installer_bouton_lancer.ps1 tim "C:\...\Desk V2.ps1"
#          (le lanceur peut être un .ps1, un .bat ou un .lnk)
# Pour tout enlever : Remove-Item -Recurse HKCU:\Software\Classes\deskv2
param(
  [Parameter(Mandatory = $true)][string]$Profil,
  [Parameter(Mandatory = $true)][string]$Lanceur
)
$Profil = $Profil.Trim().ToLower()
if (-not (Test-Path $Lanceur)) { Write-Host "Introuvable : $Lanceur" -ForegroundColor Red; exit 1 }
$Lanceur = (Resolve-Path $Lanceur).Path

$dossier = Join-Path $env:USERPROFILE '.deskv2'
New-Item -ItemType Directory -Force $dossier | Out-Null

# 1. Liste profil -> lanceur de ce PC
$fichier = Join-Path $dossier 'lanceurs.json'
$liste = @{}
if (Test-Path $fichier) { (Get-Content $fichier -Raw -Encoding UTF8 | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $liste[$_.Name] = $_.Value } }
$liste[$Profil] = $Lanceur
$liste | ConvertTo-Json | Set-Content $fichier -Encoding UTF8

# 2. Script appelé par le lien (copié hors du Drive pour ne pas dépendre de la synchro)
$recepteur = Join-Path $dossier 'lancer_desk.ps1'
@'
param([string]$Lien = '')
$Host.UI.RawUI.WindowTitle = 'Desk V2 - lancement'
$profil = ([uri]::UnescapeDataString(($Lien -replace '^deskv2://lancer/?', '').Trim('/ '))).ToLower()
$fichier = Join-Path $env:USERPROFILE '.deskv2\lanceurs.json'
$liste = if (Test-Path $fichier) { Get-Content $fichier -Raw -Encoding UTF8 | ConvertFrom-Json } else { $null }
$lanceur = if ($liste -and $profil) { $liste.$profil } else { $null }
if (-not $lanceur -or -not (Test-Path $lanceur)) {
  Write-Host "Aucun lanceur declare sur ce PC pour le profil '$profil'." -ForegroundColor Yellow
  Write-Host "A faire une fois : outils\installer_bouton_lancer.ps1 $profil ""chemin du lanceur"""
  Start-Sleep -Seconds 12; exit 1
}
Write-Host "Profil $profil : $lanceur"
if ($lanceur -like '*.ps1') { & powershell.exe -ExecutionPolicy Bypass -File $lanceur }
else { Start-Process $lanceur }
'@ | Set-Content $recepteur -Encoding UTF8

# 3. Lien deskv2:// -> lancer_desk.ps1
$cle = 'HKCU:\Software\Classes\deskv2'
New-Item -Path "$cle\shell\open\command" -Force | Out-Null
Set-ItemProperty -Path $cle -Name '(default)' -Value 'URL:Desk V2 - tout lancer'
Set-ItemProperty -Path $cle -Name 'URL Protocol' -Value ''
Set-ItemProperty -Path "$cle\shell\open\command" -Name '(default)' -Value "powershell.exe -ExecutionPolicy Bypass -File `"$recepteur`" `"%1`""

Write-Host "OK : sur ce PC, le bouton du profil '$Profil' lancera $Lanceur" -ForegroundColor Green
Write-Host "Profils declares sur ce PC : $($liste.Keys -join ', ')"
