@echo off
REM ============================================================================
REM Script lance par la tache planifiee Windows pour scraper la BRVM
REM ============================================================================

REM --- Chemin du projet (ADAPTE si tu deplaces le dossier) ---
set PROJECT_DIR=C:\Users\Parfait\Documents\brvm\brvm-platform-phase-0-1\brvm

REM --- Aller dans le dossier du projet ---
cd /d "%PROJECT_DIR%"

REM --- Creer le dossier de logs si absent ---
if not exist "logs" mkdir logs

REM --- Date du jour pour le nom du fichier log ---
for /f "tokens=2 delims==" %%a in ('wmic OS Get localdatetime /value') do set datetime=%%a
set TODAY=%datetime:~0,4%-%datetime:~4,2%-%datetime:~6,2%

REM --- Verifier que Docker tourne (Postgres + Redis necessaires) ---
docker ps >nul 2>&1
if errorlevel 1 (
    echo [%date% %time%] ERREUR : Docker ne tourne pas >> "logs\daily_scraping_%TODAY%.log"
    echo Tentative de demarrage des conteneurs... >> "logs\daily_scraping_%TODAY%.log"
    docker compose up -d postgres redis >> "logs\daily_scraping_%TODAY%.log" 2>&1
    timeout /t 20 /nobreak >nul
)

REM --- Activer le venv et lancer le scraping ---
call ".venv\Scripts\activate.bat"
echo [%date% %time%] Demarrage scraping >> "logs\daily_scraping_%TODAY%.log"
python scripts\run_daily_scraping.py >> "logs\daily_scraping_%TODAY%.log" 2>&1
echo [%date% %time%] Fin scraping (code %errorlevel%) >> "logs\daily_scraping_%TODAY%.log"

REM --- Desactiver le venv ---
call deactivate
