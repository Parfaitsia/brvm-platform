@echo off
REM ============================================================================
REM Pipeline quotidien BRVM
REM Lance par la tache planifiee Windows "BRVM Daily Scraping" a 19h
REM
REM Enchainement : cours -> signaux -> portefeuilles -> actualites ->
REM                explications -> controle de sante
REM Chaque etape ne s'execute que si le scraping des cours a reussi.
REM ============================================================================

set PROJECT_DIR=C:\Users\Parfait\Documents\brvm\brvm-platform-phase-0-1\brvm
cd /d "%PROJECT_DIR%"

if not exist "logs" mkdir logs

for /f "tokens=2 delims==" %%a in ('wmic OS Get localdatetime /value') do set datetime=%%a
set TODAY=%datetime:~0,4%-%datetime:~4,2%-%datetime:~6,2%
set LOGFILE=logs\daily_scraping_%TODAY%.log

echo [%date% %time%] === Demarrage pipeline === >> "%LOGFILE%"

REM --- Docker actif ? sinon on tente de le lancer ---
docker ps >nul 2>&1
if errorlevel 1 (
    echo [%date% %time%] Docker inactif, demarrage... >> "%LOGFILE%"
    start "" "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    timeout /t 90 /nobreak >nul
)

docker ps >nul 2>&1
if errorlevel 1 (
    echo [%date% %time%] ECHEC : Docker indisponible, abandon >> "%LOGFILE%"
    exit /b 1
)

echo [%date% %time%] Demarrage conteneurs... >> "%LOGFILE%"
docker compose up -d postgres redis >> "%LOGFILE%" 2>&1
timeout /t 20 /nobreak >nul

call ".venv\Scripts\activate.bat"

REM --- ETAPE 1 : cours du jour ---
echo [%date% %time%] --- Scraping des cours --- >> "%LOGFILE%"
python scripts\run_daily_scraping.py >> "%LOGFILE%" 2>&1

if errorlevel 1 (
    echo [%date% %time%] Scraping en echec : etapes suivantes ignorees >> "%LOGFILE%"
    goto :sante
)

REM --- ETAPE 2 : predictions et signaux ---
echo [%date% %time%] --- Generation des signaux --- >> "%LOGFILE%"
python scripts\generate_signals.py >> "%LOGFILE%" 2>&1

REM --- ETAPE 3 : portefeuilles papier ---
echo [%date% %time%] --- Portefeuilles papier --- >> "%LOGFILE%"
python scripts\run_paper_portfolio.py --all >> "%LOGFILE%" 2>&1

REM --- ETAPE 4 : actualites et communiques ---
REM Le resume consomme le quota Groq (100 000 jetons/jour, ~2 250 par
REM resume). La limite de 10 laisse une large marge.
echo [%date% %time%] --- Actualites --- >> "%LOGFILE%"
python scripts\collect_news.py >> "%LOGFILE%" 2>&1
python scripts\enrich_news.py --limit 10 >> "%LOGFILE%" 2>&1

REM --- ETAPE 5 : explication des mouvements ---
echo [%date% %time%] --- Explication des mouvements --- >> "%LOGFILE%"
python scripts\explain_movements.py >> "%LOGFILE%" 2>&1

REM --- ETAPE 6 : controle de sante ---
:sante
echo [%date% %time%] --- Controle de sante --- >> "%LOGFILE%"
python scripts\health_check.py >> "%LOGFILE%" 2>&1

echo [%date% %time%] === Fin pipeline === >> "%LOGFILE%"
call deactivate