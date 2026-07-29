@echo off
REM ============================================================================
REM Pipeline quotidien BRVM : scraping -> signaux
REM Lance par la tache planifiee Windows "BRVM Daily Scraping" a 19h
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

REM --- Conteneurs ---
echo [%date% %time%] Demarrage conteneurs... >> "%LOGFILE%"
docker compose up -d postgres redis >> "%LOGFILE%" 2>&1
timeout /t 20 /nobreak >nul

REM --- Environnement Python ---
call ".venv\Scripts\activate.bat"

REM --- ETAPE 1 : scraping des cours ---
echo [%date% %time%] --- Scraping des cours --- >> "%LOGFILE%"
python scripts\run_daily_scraping.py >> "%LOGFILE%" 2>&1

REM --- ETAPE 2 : signaux (uniquement si le scraping a reussi) ---
if errorlevel 1 (
    echo [%date% %time%] Scraping en echec : generation des signaux ignoree >> "%LOGFILE%"
) else (
    echo [%date% %time%] --- Generation des signaux --- >> "%LOGFILE%"
    python scripts\generate_signals.py >> "%LOGFILE%" 2>&1
)

echo [%date% %time%] --- Explication des mouvements --- >> "%LOGFILE%"
python scripts\explain_movements.py >> "%LOGFILE%" 2>&1

echo [%date% %time%] --- Portefeuille papier --- >> "%LOGFILE%"
python scripts\run_paper_portfolio.py >> "%LOGFILE%" 2>&1

echo [%date% %time%] --- Portefeuilles papier --- >> "%LOGFILE%"
python scripts\run_paper_portfolio.py --all >> "%LOGFILE%" 2>&1

echo [%date% %time%] --- Actualites --- >> "%LOGFILE%"
python scripts\collect_news.py >> "%LOGFILE%" 2>&1
python scripts\enrich_news.py --limit 10 >> "%LOGFILE%" 2>&1

echo [%date% %time%] === Fin pipeline === >> "%LOGFILE%"
call deactivate