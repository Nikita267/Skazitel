@echo off
chcp 65001 >nul
title KoboldCpp - avtodetekt modelej (master + hudozhnik)
cd /d %~dp0

REM ================================================================
REM  Pri zapuske skript predlozhit vybrat modeli mastera i hudozhnika
REM  (prostoj Enter - avtomaticheskij podbor). Polnyj stack (start_game.bat)
REM  tozhe pokazyvaet eto menu (prilozhenie i brauzer startujut
REM  parallel'no, igra dozhdyotsja dvizhok).
REM  Prosto zapustite etot fajl - ostal'noe sdelaet skript:
REM   - modeli opredeljajutsja avtomaticheski po soderzhimomu stack\models
REM     (krupnejshij tekstovyj GGUF - master, diffuzionnyj - hudozhnik);
REM   - esli dvizhok ne podnimaetsja, sam perebiraet bezopasnye varianty;
REM   - log vseh popytok: stack\kobold_launch.log
REM
REM  Ruchnye flagi (ne objazatel'ny):
REM    --text imja.gguf | --image imja.gguf | --gpul N | --ctx N
REM    --no-sd (tol'ko master) | --no-quantkv (bez KV-kvantovanija)
REM ================================================================

where python >nul 2>&1
if errorlevel 1 (
    echo Python ne najden v PATH - ustanovite ego i zapustite snova.
    pause
    exit /b 1
)

python "%~dp0..\app\models_detect.py" --launch --choose %*
pause
