@echo off
chcp 65001 >nul
title Сказитель
cd /d %~dp0

where python >nul 2>&1
if errorlevel 1 (
    echo Python ne najden v PATH - ustanovite ego, sm. README - Bystryj start.
    pause
    exit /b 1
)
REM Ports are read from config.json (engine_port / port) � a single source of truth
for /f "tokens=1,2" %%A in ('python -c "import app.config as c; print(c.config.engine_port, c.config.port)" 2^>nul') do (set "ENGINE_PORT=%%A" & set "APP_PORT=%%B")
if not defined ENGINE_PORT set "ENGINE_PORT=5001"
if not defined APP_PORT set "APP_PORT=8431"

echo ==========================================
echo  Сказитель на порту %APP_PORT%
echo ==========================================

REM KoboldCpp уже запущен? Если нет - поднимаем в отдельном окне
powershell -NoProfile -Command "exit [int](-not (Test-NetConnection -ComputerName 127.0.0.1 -Port %ENGINE_PORT% -InformationLevel Quiet -WarningAction SilentlyContinue))" >nul 2>&1
if errorlevel 1 (
    echo KoboldCpp не запущен - стартую движок...
    start "KoboldCpp" cmd /c "stack\run_kobold.bat"
    timeout /t 40 /nobreak >nul
)

REM Наше приложение
start /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:%APP_PORT%"
python -m uvicorn app.main:app --host 127.0.0.1 --port %APP_PORT%
pause
