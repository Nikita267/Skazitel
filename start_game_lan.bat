@echo off
chcp 65001 >nul
title Сказитель - мультиплеер по локальной сети
cd /d %~dp0

echo ==========================================
echo  Сказитель (доступ по сети) на порту 8431
echo ==========================================

REM KoboldCpp уже запущен? Если нет - поднимаем в отдельном окне
powershell -NoProfile -Command "exit [int](-not (Test-NetConnection -ComputerName 127.0.0.1 -Port 5001 -InformationLevel Quiet -WarningAction SilentlyContinue))" >nul 2>&1
if errorlevel 1 (
    echo KoboldCpp не запущен - стартую движок...
    start "KoboldCpp" cmd /c "stack\run_kobold.bat"
    timeout /t 40 /nobreak >nul
)

REM Адрес этого компьютера в сети - его друзьям и отправлять
for /f "tokens=2 delims=:" %%a in ('netsh interface ip show addresses ^| findstr /i /c:"адрес" /c:"Address" 2^>nul') do (
    for /f "tokens=* delims= " %%b in ("%%a") do echo   адрес сервера в сети: %%b:8431
)
echo   (точную ссылку-приглашение даст кнопка «Позвать друга» в игре)
echo   Если Windows спросит про брандмауэр - разрешите доступ для частных сетей.

REM Наше приложение, доступное из локальной сети
start /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8431"
python -m uvicorn app.main:app --host 0.0.0.0 --port 8431
pause
