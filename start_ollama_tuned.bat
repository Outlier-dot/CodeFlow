@echo off
chcp 936 >nul
setlocal EnableExtensions
title CodeFlow Ollama 调优启动
cd /d "%~dp0"

rem ===========================================================================
rem  Start Ollama with the tuned settings verified on an 8GB GPU.
rem
rem  Default context is 16K, whose KV cache alone needs about 8GB on a 6.7B
rem  model. On an 8GB card that pushes half the layers onto the CPU and drops
rem  speed from ~54 tok/s to ~5.6 tok/s. These settings fix that.
rem
rem  This script kills the tray copy of Ollama first, because the environment
rem  variables below are read only when the server process starts.
rem ===========================================================================

echo.
echo  即将关闭当前 Ollama，并用调优参数重新启动。
echo  正在运行的推理会被中断，托盘图标会暂时消失（属正常现象）。
echo.
echo  按 Ctrl+C 取消，或直接回车继续 ...
pause >nul

taskkill /IM ollama.exe /F >nul 2>&1
ping -n 2 127.0.0.1 >nul

set "OLLAMA_CONTEXT_LENGTH=4096"
set "OLLAMA_FLASH_ATTENTION=1"
set "OLLAMA_KV_CACHE_TYPE=q8_0"
set "OLLAMA_MAX_LOADED_MODELS=1"
set "OLLAMA_NUM_PARALLEL=1"

start "Ollama tuned" /min cmd /c "ollama serve"

echo.
echo  Ollama 已按以下参数启动：
echo      OLLAMA_CONTEXT_LENGTH=4096
echo      OLLAMA_FLASH_ATTENTION=1
echo      OLLAMA_KV_CACHE_TYPE=q8_0
echo      OLLAMA_MAX_LOADED_MODELS=1
echo.
echo  现在可以双击 start_codeflow.bat 启动 CodeFlow 了。
echo.
echo  这个窗口可以关闭，Ollama 会继续在后台运行。
echo.
pause
exit /b 0
