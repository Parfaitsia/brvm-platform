@echo off
REM ===========================================================================
REM  Pipeline quotidien BRVM
REM
REM  Lance par la tache planifiee Windows "BRVM Daily Scraping".
REM
REM  NOTE : la date du journal est obtenue via PowerShell et non wmic.
REM  wmic a ete retire des versions recentes de Windows 11, ce qui faisait
REM  echouer le script des la premiere ligne — panne du 28 aout 2026,
REM  restee invisible car aucun journal n'etait ecrit.
REM ===========================================================================

setlocal

cd /d "%~dp0"

REM --- Date du jour au format AAAA-MM-JJ ---
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set TODAY=%%i
if "%TODAY%"=="" (
    echo ERREUR : impossible d'obtenir la date. PowerShell est-il disponible ?
    exit /b 1
)

set LOGDIR=logs
set LOGFILE=%LOGDIR%\daily_scraping_%TODAY%.log
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

set PY=.venv\Scripts\python.exe
if not exist "%PY%" (
    echo ERREUR : environnement virtuel introuvable ^(%PY%^)
    exit /b 1
)

echo [%date% %time%] === Demarrage pipeline === >> "%LOGFILE%"

REM --- Conteneurs ---
echo [%date% %time%] Demarrage conteneurs... >> "%LOGFILE%"
docker compose up -d postgres redis >> "%LOGFILE%" 2>&1
timeout /t 20 /nobreak > nul

REM --- 1. Scraping des cours ---
echo [%date% %time%] --- Scraping des cours --- >> "%LOGFILE%"
"%PY%" scripts\run_daily_scraping.py >> "%LOGFILE%" 2>&1
set SCRAPE_CODE=%ERRORLEVEL%

if %SCRAPE_CODE% NEQ 0 (
    echo [%date% %time%] Scraping en echec : etapes suivantes ignorees >> "%LOGFILE%"
    goto :sante
)

REM --- 2. Signaux du modele ---
echo [%date% %time%] --- Generation des signaux --- >> "%LOGFILE%"
"%PY%" scripts\generate_signals.py >> "%LOGFILE%" 2>&1

REM --- 3. Signaux des strategies de comparaison ---
echo [%date% %time%] --- Signaux des strategies alternatives --- >> "%LOGFILE%"
"%PY%" scripts\generate_alt_signals.py >> "%LOGFILE%" 2>&1

REM --- 4. Portefeuilles papier ---
echo [%date% %time%] --- Portefeuilles papier --- >> "%LOGFILE%"
"%PY%" scripts\run_paper_portfolio.py --all >> "%LOGFILE%" 2>&1

REM --- 5. Actualites ---
echo [%date% %time%] --- Collecte des actualites --- >> "%LOGFILE%"
"%PY%" scripts\collect_news.py >> "%LOGFILE%" 2>&1
REM Modele local : aucun quota, la limite peut etre large
"%PY%" scripts\enrich_news.py --limit 30 >> "%LOGFILE%" 2>&1

REM --- 6. Explication des mouvements ---
echo [%date% %time%] --- Explication des mouvements --- >> "%LOGFILE%"
"%PY%" scripts\explain_movements.py >> "%LOGFILE%" 2>&1

REM --- 7. Controle de sante (toujours execute) ---
:sante
echo [%date% %time%] --- Controle de sante --- >> "%LOGFILE%"
"%PY%" scripts\health_check.py >> "%LOGFILE%" 2>&1

echo [%date% %time%] === Fin pipeline === >> "%LOGFILE%"

endlocal
exit /b 0