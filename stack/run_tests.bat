@echo off
chcp 65001 >nul
title Сказитель — все тесты
cd /d %~dp0..
python stack\run_tests.py
pause
