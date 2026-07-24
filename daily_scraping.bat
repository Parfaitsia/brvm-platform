@echo off
REM ============================================================================
REM Scraping quotidien BRVM — version robuste avec demarrage Docker
REM ============================================================================

set PROJECT_DIR=C:\Users\Parfait\Documents\brvm\brvm-platform-phase-0-1\brvm
cd /d "%PROJECT_DIR%"

if not exist "logs" mkdir logs

for /f "tokens=2 delims==" %%a in ('wmic OS Get localdatetime /value') do set datetime=%%a
set TODAY=%datetime:~0,4%-%datetime:~4,2%-%datetime:~6,2%
set LOGFILE=logs\daily_scraping_%TODAY%.log

echo [%date% %time%] === Demarrage === >> "%LOGFILE%"

REM --- Verifier si Docker repond ---
docker ps >nul 2>&1
if errorlevel 1 (
    echo [%date% %time%] Docker inactif, tentative de demarrage... >> "%LOGFILE%"
    start "" "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    echo [%date% %time%] Attente demarrage Docker (90s)... >> "%LOGFILE%"
    timeout /t 90 /nobreak >nul
)

REM --- Re-verifier ---
docker ps >nul 2>&1
if errorlevel 1 (
    echo [%date% %time%] ECHEC : Docker toujours indisponible, abandon >> "%LOGFILE%"
    exit /b 1
)

REM --- Demarrer les conteneurs si besoin ---
echo [%date% %time%] Demarrage conteneurs... >> "%LOGFILE%"
docker compose up -d postgres redis >> "%LOGFILE%" 2>&1
timeout /t 20 /nobreak >nul

REM --- Lancer le scraping ---
call ".venv\Scripts\activate.bat"
echo [%date% %time%] Lancement scraping... >> "%LOGFILE%"
python scripts\run_daily_scraping.py >> "%LOGFILE%" 2>&1
echo [%date% %time%] Fin scraping (code %errorlevel%) >> "%LOGFILE%"

call deactivate