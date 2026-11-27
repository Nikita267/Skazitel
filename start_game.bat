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

echo ==========================================
echo  Сказитель на порту 8431
echo ==========================================

REM KoboldCpp уже запущен? Если нет - поднимаем в отдельном окне
powershell -NoProfile -Command "exit [int](-not (Test-NetConnection -ComputerName 127.0.0.1 -Port 5001 -InformationLevel Quiet -WarningAction SilentlyContinue))" >nul 2>&1
if errorlevel 1 (
    echo KoboldCpp не запущен - стартую движок...
    start "KoboldCpp" cmd /c "stack\run_kobold.bat --auto"
    timeout /t 40 /nobreak >nul
)

REM Наше приложение
start /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8431"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8431
pause
