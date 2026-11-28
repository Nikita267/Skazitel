@echo off
chcp 65001 >nul
title Skazitel - multiplayer po lokal'noj seti
cd /d %~dp0

echo ==========================================
echo  Skazitel (dostup po seti) na portu %APP_PORT%
echo ==========================================

where python >nul 2>&1
if errorlevel 1 (
    echo Python ne najden v PATH - ustanovite ego i zapustite snova.
    pause
    exit /b 1
)
REM Ports are read from config.json (engine_port / port) — a single source of truth
for /f "tokens=1,2" %%A in ('python -c "import app.config as c; print(c.config.engine_port, c.config.port)" 2^>nul') do (set "ENGINE_PORT=%%A" & set "APP_PORT=%%B")
if not defined ENGINE_PORT set "ENGINE_PORT=5001"
if not defined APP_PORT set "APP_PORT=8431"

REM KoboldCpp uzhe zapushchen? Esli net - podnimaem v otdel'nom okne
powershell -NoProfile -Command "exit [int](-not (Test-NetConnection -ComputerName 127.0.0.1 -Port %ENGINE_PORT% -InformationLevel Quiet -WarningAction SilentlyContinue))" >nul 2>&1
if errorlevel 1 (
    echo KoboldCpp ne zapushchen - startuju dvizhok...
    start "KoboldCpp" cmd /c "stack\run_kobold.bat"
    timeout /t 40 /nobreak >nul
)

REM Adres etogo kompjutera v seti - ego druz'jam i otpravljat
for /f "tokens=2 delims=:" %%a in ('netsh interface ip show addresses ^| findstr /i /c:"adres" /c:"Address" 2^>nul') do (
    for /f "tokens=* delims= " %%b in ("%%a") do echo   adres servera v seti: %%b:%APP_PORT%
)
echo   (tochnuju ssylku-priglashenie dast knopka "Pozvat' druga" v igre)
echo   Esli Windows sprosit pro brandmauer - razreshite dostup dlja chastnyh setej.

REM Nashe prilozhenie, dostupnoe iz lokal'noj seti
start /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:%APP_PORT%"
python -m uvicorn app.main:app --host 0.0.0.0 --port %APP_PORT%
pause
