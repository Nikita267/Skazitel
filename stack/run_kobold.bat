@echo off
chcp 65001 >nul
title KoboldCpp - Qwen3-30B + image model
cd /d %~dp0

REM ================================================================
REM  КОНФИГУРАЦИЯ. Раскомментируйте ОДИН блок "goto" ниже.
REM  Текстовая модель (30B) одна на все конфиги; меняется только
REM  модель картинок и gpulayers (сколько слоёв LLM в VRAM,
REM  остальное - в ОЗУ; меньше gpulayers = медленнее текст,
REM  но больше места для картинок).
REM ================================================================

REM === 1) Z-IMAGE NSFW v2 (по умолчанию): предложения на русском, 8 шагов, без цензуры
goto config_zimage

REM === 2) ИГРА БЫСТРАЯ: Pony Q8 - теги, без цензуры
REM goto config_pony

REM === 3) QWEN-IMAGE 2.1 TURBO: максимум качества, пишет текст на картинках
REM goto config_qwenimage

:config_pony
set SDMODEL=models\pony-diffusion-v6-xl-Q8_0.gguf
set SDVAE=--sdvaeauto
set SDLLM=
set GPUL=26
set SDSTEPS=25
goto run

:config_zimage
set SDMODEL=models\z-image-Q8_0.gguf
set SDVAE=--sdvae models\z_image_vae.safetensors
set SDLLM=--sdllm models\qwen3-4b-instruct-2507-q4_k_m.gguf
set GPUL=12
set SDSTEPS=8
goto run

:config_qwenimage
set SDMODEL=models\qwen-image-2.1-turbo-Q4_K_S.gguf
set SDVAE=--sdvae models\qwen_image_2.1_vae_bf16.safetensors
set SDLLM=--sdllm models\Qwen3VL-8B-Instruct-Q4_K_M.gguf
set GPUL=13
set SDSTEPS=8
goto run

:run
koboldcpp.exe ^
 --model "models\qwen3-30b-a3b-q4_k_m.gguf" ^
 --sdmodel "%SDMODEL%" ^
 %SDVAE% ^
 %SDLLM% ^
 --usecuda ^
 --gpulayers %GPUL% ^
 --contextsize 16384 ^
 --quantkv q8_0 ^
 --sdflashattention ^
 --host 127.0.0.1 --port 5001

pause
