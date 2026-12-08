@echo off
REM Desk V2 (local, lecture seule MT5) : double-clic pour lancer.
REM 1re fois : cree l'environnement Python dans %USERPROFILE%\.deskv2 (PAS dans le Drive,
REM sinon des milliers de fichiers a synchroniser) et installe les dependances.
REM Ensuite : lance le desk sur http://localhost:8800 et ouvre le navigateur.
REM Joignable aussi depuis les autres appareils (code d'acces, voir app\acces.py).
cd /d "%~dp0"
title Desk V2
echo === Desk V2 (local, lecture seule MT5) ===
REM pas dans AppData : le Python du Microsoft Store y redirige les fichiers ailleurs
set "VENV=%USERPROFILE%\.deskv2\venv"
set "PY=%VENV%\Scripts\python.exe"
REM fichiers .pyc de Python HORS du Drive (sinon la synchro les melange avec le code)
set "PYTHONPYCACHEPREFIX=%USERPROFILE%\.deskv2\pycache"
if exist "%PY%" goto deps

echo Premiere fois : installation, 1 a 2 minutes...
call :trouver_python
if not defined SYSPY goto pas_de_python
echo Python trouve : %SYSPY%
"%SYSPY%" -m venv "%VENV%"
if not exist "%PY%" goto venv_rate

:deps
REM dependances : reinstallees seulement si requirements.txt a change
fc /b requirements.txt "%VENV%\requirements.ok" >nul 2>nul
if not errorlevel 1 goto config
echo Installation des dependances...
"%PY%" -m pip install -q -r requirements.txt
if errorlevel 1 goto pip_rate
copy /y requirements.txt "%VENV%\requirements.ok" >nul

:config
if not exist config.json (
  copy config.exemple.json config.json >nul
  echo config.json cree : ouvre-le pour mettre tes comptes MT5.
)
REM 1) un ancien Desk V2 tourne encore (fenetre pas fermee) : on le ferme.
REM    Seul un python dont la ligne de commande contient "app.main:app" est ferme : JAMAIS les autres (forex_algo...).
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*app.main:app*' } | ForEach-Object { Write-Host ('Ancien Desk V2 ferme (PID ' + $_.ProcessId + ')'); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; $c = Get-NetTCPConnection -LocalPort 8800 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { $w = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess); if ($w.CommandLine -like '*app.main:app*') { Write-Host ('Ancien Desk V2 ferme (PID ' + $c.OwningProcess + ')'); Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }; Start-Sleep -Seconds 2 }"
REM 1b) MT5 des comptes de config.json + agent MT5 du desk en ligne : ouverts seulement s'ils manquent
REM     (app\demarrage.py ; rien n'est jamais ferme). Demande de Baptiste 08/12.
if exist app\demarrage.py "%PY%" -m app.demarrage preparer
REM 2) port : 8800 si libre, sinon le premier libre de 8801 a 8810 (on ne ferme rien d'autre)
set "PORT="
for /f "delims=" %%P in ('powershell -NoProfile -Command "foreach ($p in 8800..8810) { if (-not (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue)) { $p; break } }"') do set "PORT=%%P"
if not defined PORT goto port_pris
if "%PORT%"=="8800" goto port_ok
echo Le port 8800 est pris par un autre programme :
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 8800 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; $w = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess); Write-Host ('   ' + $w.Name + ' - PID ' + $c.OwningProcess + ' - ' + $w.CommandLine)"
echo Le desk utilise donc le port %PORT% a la place.
:port_ok
REM 3a) tous les fichiers du desk sont-ils arrives sur ce PC ? (Google Drive peut en perdre en route)
del erreur_lancement.txt >nul 2>nul
for %%F in (app\__init__.py app\main.py app\calculs.py app\mt5_source.py app\stockage.py app\import_v1.py app\annonces.py app\marche.py app\acces.py app\ordres.py app\reactions.py app\surveillance.py app\notifs.py app\idees.py app\captures.py app\fiche_bt.py app\mm_compute.py app\synchro.py app\static\index.html app\static\lightweight-charts.js) do if not exist "%%F" echo Fichier absent sur ce PC : %%F>> erreur_lancement.txt
if exist erreur_lancement.txt (type erreur_lancement.txt >> journal_lancement.txt & goto fichiers_manquants)
REM 3b) le code se charge-t-il ? (fichier pas encore synchronise par Google Drive, erreur Python...)
REM    l'erreur est aussi ecrite dans erreur_lancement.txt (synchronise sur le Drive : Claude peut la lire)
"%PY%" -c "import sys, platform; print('Python', platform.python_version(), sys.executable); import app.main" > erreur_lancement.txt 2>&1
set "RES=%ERRORLEVEL%"
REM journal de chaque lancement (reussi ou non), lisible par Claude sur le Drive
echo ==== %DATE% %TIME% - dossier %~dp0 - code %RES% >> journal_lancement.txt
type erreur_lancement.txt >> journal_lancement.txt
if not "%RES%"=="0" goto code_rate
del erreur_lancement.txt >nul 2>nul

REM 4) adresses pour ouvrir le desk depuis un autre appareil (telephone, PC de Tim, 4G via Tailscale)
set "HOTE=0.0.0.0"
for /f "delims=" %%H in ('call "%PY%" -c "from app import acces; print(acces.hote('.'))" 2^>nul') do set "HOTE=%%H"
echo.
echo Desk V2 lance (ferme cette fenetre pour l'arreter) :
"%PY%" -c "from app import acces; acces.afficher(%PORT%, '.')"
echo.
REM le navigateur s'ouvre des que le desk repond (avant : 3 s fixes, souvent trop tot)
if exist app\demarrage.py (start "" /b "%PY%" -m app.demarrage ouvrir %PORT%) else (start "" /b cmd /c "timeout /t 3 /nobreak >nul & start http://localhost:%PORT%")
"%PY%" -m uvicorn app.main:app --host %HOTE% --port %PORT%
echo ==== %DATE% %TIME% - le desk s'est arrete (port %PORT%, code %ERRORLEVEL%) >> journal_lancement.txt
echo.
echo Le desk s'est arrete. Le message d'erreur est juste au-dessus : envoie-le a Claude.
pause
exit /b 0

:port_pris
echo.
echo Les ports 8800 a 8810 sont tous pris : redemarre le PC, puis relance lancer.bat.
pause
exit /b 1

:fichiers_manquants
echo.
type erreur_lancement.txt
echo.
echo Google Drive n'a pas encore depose ces fichiers sur le PC.
echo Icone Google Drive (barre des taches) : roue dentee, Suspendre la synchronisation, puis Reprendre.
echo Attends 1 minute et relance lancer.bat. Si ca persiste, dis a Claude : lis l'erreur.
pause
exit /b 1

:code_rate
echo.
type erreur_lancement.txt
echo.
echo Le code du desk ne demarre pas - message ci-dessus (copie dans erreur_lancement.txt).
echo Si Google Drive synchronise encore (icone qui tourne), attends 1 minute et relance.
echo Sinon, dis simplement a Claude de lire erreur_lancement.txt sur le Drive.
pause
exit /b 1

:trouver_python
REM 1) lanceur officiel "py"  2) "python" du PATH (sauf le faux python du Microsoft Store)
REM 3) dossiers d'installation habituels (Python installe sans "Add to PATH")
set "SYSPY="
for /f "delims=" %%P in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "SYSPY=%%P"
if defined SYSPY exit /b 0
for /f "delims=" %%P in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "SYSPY=%%P"
if defined SYSPY exit /b 0
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*" "%ProgramFiles(x86)%\Python3*" "C:\Python3*") do (
  if exist "%%~D\python.exe" set "SYSPY=%%~D\python.exe"
)
exit /b 0

:venv_rate
echo.
echo Python est la, mais la creation de l'environnement a echoue - message ci-dessus.
echo Dossier vise : %VENV%
pause
exit /b 1

:pip_rate
echo.
echo Echec de l'installation des dependances - connexion internet ?
pause
exit /b 1

:pas_de_python
echo.
echo Python introuvable sur ce PC (ni "py", ni "python", ni dans les dossiers habituels).
echo Installe Python 3.12 depuis https://www.python.org en cochant "Add python.exe to PATH",
echo puis relance. Si Python est deja installe ailleurs, dis-moi ou (ou tape : where python).
pause
exit /b 1
