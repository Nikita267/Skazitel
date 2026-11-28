@echo off
chcp 65001 >nul
title Skazitel (vneshnie API cherez proxy)
cd /d %~dp0
REM Ports are read from config.json (engine_port / port) — a single source of truth
for /f "tokens=1,2" %%A in ('python -c "import app.config as c; print(c.config.engine_port, c.config.port)" 2^>nul') do (set "ENGINE_PORT=%%A" & set "APP_PORT=%%B")
if not defined ENGINE_PORT set "ENGINE_PORT=5001"
if not defined APP_PORT set "APP_PORT=8431"

REM ================================================================
REM  Zapusk igry, kogda vneshnie API (OpenRouter i dr.) dostupny
REM  tol'ko cherez proxy. Vpishite dannye svoego proxy v chetyreh
REM  strokah nizhe, sohranite fajl - i zapuskajte dvojnym klikom.
REM
REM    PROXY_HOST - adres proxy (IP ili domen)
REM    PROXY_PORT - port proxy
REM    PROXY_USER - login (pustaja stroka, esli proxy bez avtorizacii)
REM    PROXY_PASS - parol'
REM
REM  Esli v logine/parole est' simvoly @ ili : - zamenite ih na
REM  %40 i %3A (znak procenta v bat-fajle pishetsja udvoennym: %%).
REM ================================================================

set "PROXY_HOST="
set "PROXY_PORT="
set "PROXY_USER="
set "PROXY_PASS="

if "%PROXY_HOST%"=="" goto :noproxy
if "%PROXY_PORT%"=="" goto :noproxy

REM schityvaem procent-kodirovannye logoparol' v URL proxy
set "PROXY_AUTH="
if not "%PROXY_USER%"=="" set "PROXY_AUTH=%PROXY_USER%:%PROXY_PASS%@"
set "HTTPS_PROXY=http://%PROXY_AUTH%%PROXY_HOST%:%PROXY_PORT%"
set "HTTP_PROXY=%HTTPS_PROXY%"

REM OBJAZATELNO: lokal'nyj KoboldCpp ne dolzen hodit' cherez proxy
set "NO_PROXY=127.0.0.1,localhost"

echo ==========================================
echo  Skazitel na portu %APP_PORT% (proxy: %PROXY_HOST%:%PROXY_PORT%)
echo ==========================================

REM KoboldCpp uzhe zapushchen? Esli net - podnimaem v otdel'nom okne
powershell -NoProfile -Command "exit [int](-not (Test-NetConnection -ComputerName 127.0.0.1 -Port %ENGINE_PORT% -InformationLevel Quiet -WarningAction SilentlyContinue))" >nul 2>&1
if errorlevel 1 (
    echo KoboldCpp ne zapushchen - startuju dvizhok...
    start "KoboldCpp" cmd /c "stack\run_kobold.bat"
    timeout /t 40 /nobreak >nul
)

REM Nashe prilozhenie
start /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:%APP_PORT%"
python -m uvicorn app.main:app --host 127.0.0.1 --port %APP_PORT%
pause
exit /b 0

:noproxy
echo Ne zadany dannye proxy.
echo Otkrojte fajl v Bloknote i zapolnite PROXY_HOST / PROXY_PORT
echo (instrukcija - README.md, razdel "Zapusk cherez proxy").
pause
exit /b 1
