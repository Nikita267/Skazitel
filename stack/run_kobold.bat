@echo off
chcp 65001 >nul
title KoboldCpp - автодетект моделей (мастер + художник)
cd /d %~dp0

REM ================================================================
REM  Модели определяются автоматически по содержимому stack\models\
REM  (крупнейший текстовый GGUF - мастер, диффузионный - художник).
REM  Выбор пишется в stack\models_pick.json и виден в веб-настройках.
REM
REM  Переопределения (по желанию):
REM    run_kobold.bat --image pony-diffusion-v6-xl-Q8_0.gguf
REM    run_kobold.bat --text qwen3-30b...gguf --gpul 20
REM  Посмотреть выбор без запуска: python ..\app\models_detect.py
REM ================================================================

python "%~dp0..\app\models_detect.py" --launch %*
pause
