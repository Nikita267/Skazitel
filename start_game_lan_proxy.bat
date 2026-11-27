@echo off
chcp 65001 >nul
title Skazitel - set s druz'jami (vneshnie API cherez proxy)
cd /d %~dp0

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
echo  Skazitel (dostup po seti) na portu 8431
echo  proxy dlja vneshnih API: %PROXY_HOST%:%PROXY_PORT%
echo ==========================================

where python >nul 2>&1
if errorlevel 1 (
    echo Python ne najden v PATH - ustanovite ego i zapustite snova.
    pause
    exit /b 1
)

REM KoboldCpp uzhe zapushchen? Esli net - podnimaem v otdel'nom okne
powershell -NoProfile -Command "exit [int](-not (Test-NetConnection -ComputerName 127.0.0.1 -Port 5001 -InformationLevel Quiet -WarningAction SilentlyContinue))" >nul 2>&1
if errorlevel 1 (
    echo KoboldCpp ne zapushchen - startuju dvizhok...
    start "KoboldCpp" cmd /c "stack\run_kobold.bat --auto"
    timeout /t 40 /nobreak >nul
)

REM Adres etogo kompjutera v seti - ego druz'jam i otpravljat
for /f "tokens=2 delims=:" %%a in ('netsh interface ip show addresses ^| findstr /i /c:"adres" /c:"Address" 2^>nul') do (
    for /f "tokens=* delims= " %%b in ("%%a") do echo   adres servera v seti: %%b:8431
)
echo   (tochnuju ssylku-priglashenie dast knopka "Pozvat' druga" v igre)
echo   Esli Windows sprosit pro brandmauer - razreshite dostup dlja chastnyh setej.

REM Nashe prilozhenie, dostupnoe iz lokal'noj seti
start /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8431"
python -m uvicorn app.main:app --host 0.0.0.0 --port 8431
pause
exit /b 0

:noproxy
echo Ne zadany dannye proxy.
echo Otkrojte fajl v Bloknote i zapolnite PROXY_HOST / PROXY_PORT
echo (instrukcija - README.md, razdel "Zapusk cherez proxy").
pause
exit /b 1
