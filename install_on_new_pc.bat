@echo off
chcp 936 >nul
setlocal EnableExtensions EnableDelayedExpansion
title CodeFlow 新电脑一键安装
cd /d "%~dp0"

rem ===========================================================================
rem  CodeFlow setup for a FRESH Windows PC
rem
rem  Installs, in order:
rem    1. Python dependencies into a local .venv
rem    2. Ollama (the local inference engine) if it is missing
rem    3. one or two deepseek-coder models
rem
rem  CC Switch is NOT required: the backend detects it and falls back to a
rem  direct Ollama connection when it is absent.
rem
rem  After this script finishes, run start_ollama_tuned.bat (strongly advised
rem  on machines with a GPU) and then start_codeflow.bat.
rem ===========================================================================

set "MODELS_OK="

echo.
echo  ==========================================================
echo    CodeFlow 新电脑安装向导
echo    需要联网：下载 Python 依赖、Ollama 与模型
echo  ==========================================================
echo.

rem --------------------------------------------------------------------------
rem Step 1 - Python
rem --------------------------------------------------------------------------
echo  [1/4] 检查 Python ...

set "PY=python"
python -c "import sys" >nul 2>&1
if errorlevel 1 (
    echo        未找到 Python，尝试用 winget 自动安装 3.11 ...
    where winget >nul 2>&1
    if errorlevel 1 (
        echo.
        echo  [X] 系统没有 winget，无法自动安装 Python。
        echo      请手动安装 Python 3.10 ~ 3.13，安装时勾选 Add Python to PATH，
        echo      然后重新双击本脚本。
        echo      下载地址：https://www.python.org/downloads/
        echo.
        pause
        exit /b 1
    )
    winget install -e --id Python.Python.3.11 --accept-source-agreements --accept-package-agreements
    echo.
    echo  [X] Python 已安装，但 PATH 尚未刷新。
    echo      请关闭本窗口，重新双击本脚本继续安装。
    echo.
    pause
    exit /b 2
)

for /f "delims=" %%V in ('python -V 2^>^&1') do echo        Python 版本：%%V

python -c "import sys;v=sys.version_info;raise SystemExit(0 if (3,10)<=v[:2]<(3,14) else 1)" >nul 2>&1
if errorlevel 1 (
    echo.
    echo  [X] Python 版本不在 3.10 ~ 3.13 之间，请安装受支持的版本。
    echo.
    pause
    exit /b 1
)

if not exist "%~dp0.venv\Scripts\python.exe" (
    echo        正在创建虚拟环境 .venv ...
    python -m venv "%~dp0.venv"
    if errorlevel 1 (
        echo.
        echo  [X] 创建虚拟环境失败，请以普通用户身份重试。
        echo.
        pause
        exit /b 1
    )
)
set "PY=%~dp0.venv\Scripts\python.exe"

echo        正在安装 Python 依赖（首次约 2-5 分钟）...
"%PY%" -m pip install --upgrade pip -q >nul 2>&1
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo        默认源失败，改用清华镜像重试 ...
    "%PY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 (
        echo.
        echo  [X] 依赖安装失败，请检查网络后重新运行本脚本。
        echo.
        pause
        exit /b 1
    )
)
echo        Python 依赖安装完成

rem --------------------------------------------------------------------------
rem Step 2 - Ollama
rem --------------------------------------------------------------------------
echo.
echo  [2/4] 检查 Ollama 推理引擎 ...

where ollama >nul 2>&1
if errorlevel 1 (
    echo        未找到 Ollama，尝试用 winget 自动安装 ...
    where winget >nul 2>&1
    if errorlevel 1 (
        echo.
        echo  [X] 系统没有 winget，无法自动安装 Ollama。
        echo      请手动安装：https://ollama.com/download
        echo      安装后重新双击本脚本。
        echo.
        pause
        exit /b 1
    )
    winget install -e --id Ollama.Ollama --accept-source-agreements --accept-package-agreements
    echo.
    echo  [X] Ollama 已安装，但 PATH 尚未刷新。
    echo      请关闭本窗口，重新双击本脚本继续安装模型。
    echo.
    pause
    exit /b 2
)
echo        Ollama 已就绪

rem --------------------------------------------------------------------------
rem Step 3 - model choice
rem --------------------------------------------------------------------------
echo.
echo  [3/4] 选择要下载的模型
echo.
echo        1.  DeepSeek-Coder 6.7B Instruct  —  约 3.8GB，需要 6GB+ 独显
echo        2.  DeepSeek-Coder 1.3B            —  约 800MB，没有独显也能跑
echo        3.  两个都装                       —  约 4.6GB
echo.
set "MODEL_CHOICE=1"
set /p "MODEL_CHOICE=请输入 1 / 2 / 3，回车确认（默认 1）："

if "%MODEL_CHOICE%"=="1" goto model_big
if "%MODEL_CHOICE%"=="2" goto model_small
if "%MODEL_CHOICE%"=="3" goto model_both
echo        输入无效，按默认选项 1 处理

:model_big
set "MODELS_OK=1"
echo        正在下载 6.7B Instruct ...
ollama pull deepseek-coder:6.7b-instruct
if errorlevel 1 goto model_fail
goto model_done

:model_small
set "MODELS_OK=1"
echo        正在下载 1.3B 轻量版 ...
ollama pull deepseek-coder:1.3b
if errorlevel 1 goto model_fail
goto model_done

:model_both
set "MODELS_OK=1"
echo        正在下载 6.7B Instruct ...
ollama pull deepseek-coder:6.7b-instruct
if errorlevel 1 goto model_fail
echo        正在下载 1.3B 轻量版 ...
ollama pull deepseek-coder:1.3b
if errorlevel 1 goto model_fail
goto model_done

:model_fail
set "MODELS_OK="
echo.
echo  [X] 模型下载失败。检查网络后重新运行本脚本，
echo      或手动执行：ollama pull deepseek-coder:6.7b-instruct
echo.
pause
exit /b 1

:model_done
echo        模型下载完成

rem --------------------------------------------------------------------------
rem Step 4 - done
rem --------------------------------------------------------------------------
echo.
echo  [4/4] 安装完成
echo.
echo  ==========================================================
echo    接下来按顺序做三件事：
echo.
echo    1. 如果 Ollama 托盘图标正在运行，右键选 Quit 退出它
echo    2. 双击 start_ollama_tuned.bat 启动调优后的 Ollama
echo       （有独显时速度可快约 10 倍，没有独显也可以直接跳过）
echo    3. 双击 start_codeflow.bat，浏览器会自动打开界面
echo.
echo    不需要安装 CC Switch：后端会自动回退到 Ollama 直连。
echo    启动服务给别人访问：start_codeflow.bat lan
echo  ==========================================================
echo.
pause
exit /b 0
