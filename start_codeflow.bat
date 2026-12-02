@echo off
chcp 936 >nul
setlocal EnableExtensions EnableDelayedExpansion
title CodeFlow 一键启动
cd /d "%~dp0"

rem ===========================================================================
rem  CodeFlow one-click launcher for Windows (double-click to run)
rem
rem  Modes:
rem    start_codeflow.bat            -> local only (127.0.0.1:7860)
rem    start_codeflow.bat lan        -> LAN mode, others on the same WiFi can
rem                                     open http://YOUR-IP:7860
rem    start_codeflow.bat share      -> temporary public Gradio link, people
rem                                     anywhere can open it. Inference stays
rem                                     on THIS computer, only the UI is relayed.
rem    start_codeflow.bat stop       -> stop both services
rem
rem  Startup order handled here:
rem    1. check Python and the four dependencies
rem    2. probe Ollama (11434) and CC Switch (8787), start Ollama if needed
rem    3. start the FastAPI backend on 8000 in its own console window
rem    4. wait for /api/health, start Gradio on 7860, open the browser
rem
rem  The two port numbers can be changed below if they are already taken.
rem ===========================================================================

set "API_PORT=8000"
set "UI_PORT=7860"
set "URL=http://127.0.0.1:%UI_PORT%"
set "API_TITLE=CodeFlow API :%API_PORT%"
set "UI_TITLE=CodeFlow UI  :%UI_PORT%"
set "PY=%~dp0.venv\Scripts\python.exe"
set "FALLBACK="
set "UI_HOST=127.0.0.1"
set "UI_SHARE=0"
set "MODE_NAME=本机模式"
set "SHARE_FILE=%~dp0.codeflow_public_url"

if /i "%~1"=="lan" goto mode_lan
if /i "%~1"=="share" goto mode_share
if /i "%~1"=="stop" goto stop_all
goto mode_ready

:mode_lan
set "UI_HOST=0.0.0.0"
set "MODE_NAME=局域网共享模式"
goto mode_ready

:mode_share
set "UI_HOST=0.0.0.0"
set "UI_SHARE=1"
set "MODE_NAME=公网链接模式"
goto mode_ready

:mode_ready

echo.
echo  ==========================================================
echo    CodeFlow  本地 AI 代码助手   ^|   课程实验专用
echo    Python FastAPI + Gradio   +   Ollama 本地推理
echo    当前模式：%MODE_NAME%
echo  ==========================================================
echo.

rem --------------------------------------------------------------------------
rem Step 1 - interpreter and dependencies
rem --------------------------------------------------------------------------
echo  [1/5] 检查运行环境 ...

if not exist "%PY%" (
    echo        [注意] 未找到项目虚拟环境 .venv，尝试使用系统 python
    set "PY=python"
)

"%PY%" -c "import sys" >nul 2>&1
if errorlevel 1 (
    echo.
    echo  [X] 找不到可用的 Python 解释器。
    echo      请在项目目录执行下面两行命令后重试：
    echo          python -m venv .venv
    echo          .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

for /f "delims=" %%V in ('"%PY%" -V 2^>^&1') do echo        Python 版本：%%V

"%PY%" -c "import fastapi, uvicorn, httpx, gradio" >nul 2>&1
if errorlevel 1 (
    echo        [注意] 依赖不完整，正在安装，首次需要几分钟 ...
    "%PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo  [X] 依赖安装失败，请手动执行：
        echo          "%PY%" -m pip install -r requirements.txt
        echo      国内网络可加清华镜像：
        echo          -i https://pypi.tuna.tsinghua.edu.cn/simple
        echo.
        pause
        exit /b 1
    )
)

rem --------------------------------------------------------------------------
rem Step 2 - local model services
rem --------------------------------------------------------------------------
echo  [2/5] 探测本地模型服务 ...

call :port_open 11434
if errorlevel 1 (
    where ollama >nul 2>&1
    if errorlevel 1 (
        echo        [注意] 未检测到 Ollama，请先安装：https://ollama.com/download
    ) else (
        echo        [注意] Ollama 未运行，正在后台拉起 ...
        start "Ollama Serve" /min cmd /c "ollama serve"
        call :wait_port 11434 20
        if errorlevel 1 (
            echo        [注意] Ollama 启动超时，请手动执行 ollama serve
        ) else (
            echo        Ollama  已就绪  127.0.0.1:11434
        )
    )
) else (
    echo        Ollama  已就绪  127.0.0.1:11434
)

call :port_open 8787
if errorlevel 1 (
    echo        CC Switch 未监听 8787，后端将自动回退到 Ollama 直连
) else (
    echo        CC Switch 已就绪  127.0.0.1:8787
)

rem --------------------------------------------------------------------------
rem Step 3 - backend
rem --------------------------------------------------------------------------
echo  [3/5] 启动后端 API 服务 ...

call :port_open %API_PORT%
if not errorlevel 1 (
    call :health_ok
    if not errorlevel 1 (
        echo        已有后端在 %API_PORT% 运行，直接复用
        goto api_ready
    )
    echo        端口 %API_PORT% 有进程但不响应健康检查，等待其释放 ...
    call :wait_port_free %API_PORT% 15
    call :port_open %API_PORT%
    if not errorlevel 1 (
        echo.
        echo  [X] 端口 %API_PORT% 已被其它程序占用，且不是 CodeFlow 后端。
        echo      请修改本文件顶部的 API_PORT，或先关闭占用该端口的程序：
        echo          netstat -ano ^| findstr ":%API_PORT% "
        echo.
        pause
        exit /b 1
    )
)

start "%API_TITLE%" /D "%~dp0" cmd /k ""%PY%" main_api.py"
echo        等待后端就绪，最多 45 秒 ...
call :wait_port %API_PORT% 45
if errorlevel 1 (
    echo        [注意] 独立窗口没起来，改为在当前窗口运行，日志会混在一起
    set "FALLBACK=1"
    start /b "" "%PY%" main_api.py
    call :wait_port %API_PORT% 45
)
if errorlevel 1 (
    echo.
    echo  [X] 后端没有启动成功，请检查上面输出的报错。
    echo      常见原因：端口被占用、依赖未装好、Ollama 未启动。
    echo.
    pause
    exit /b 1
)

:api_ready
echo.
"%PY%" -c "import json,urllib.request as u;d=json.load(u.urlopen('http://127.0.0.1:%API_PORT%/api/health',timeout=5))['data'];print('        backend :',d.get('active_backend') or 'none');print('        models  :',len(d.get('models') or []),'installed')" 2>nul
echo.

rem --------------------------------------------------------------------------
rem Step 4 - front end
rem --------------------------------------------------------------------------
echo  [4/5] 启动前端界面 ...

call :port_open %UI_PORT%
if not errorlevel 1 (
    call :ui_ok
    if not errorlevel 1 (
        echo        已有界面在 %UI_PORT% 运行，直接复用
        goto ui_ready
    )
    echo        端口 %UI_PORT% 有进程但页面无响应，等待其释放 ...
    call :wait_port_free %UI_PORT% 15
)

set "UI_INBROWSER=0"
if "%UI_SHARE%"=="1" (
    if exist "%SHARE_FILE%" del "%SHARE_FILE%" >nul 2>&1
)
start "%UI_TITLE%" /D "%~dp0" cmd /k ""%PY%" gradio_front.py"
echo        等待界面就绪，最多 60 秒 ...
call :wait_port %UI_PORT% 60
if errorlevel 1 (
    echo        [注意] 独立窗口没起来，改为在当前窗口运行，日志会混在一起
    set "FALLBACK=1"
    start /b "" "%PY%" gradio_front.py
    call :wait_port %UI_PORT% 60
)
if errorlevel 1 (
    echo.
    echo  [X] 前端没有启动成功，请检查上面输出的报错。
    echo.
    pause
    exit /b 1
)

:ui_ready

rem --------------------------------------------------------------------------
rem Step 5 - address and browser
rem --------------------------------------------------------------------------
echo  [5/5] 生成访问地址 ...

if "%UI_HOST%"=="127.0.0.1" (
    echo        本机地址：%URL%
    start "" "%URL%"
) else (
    echo        本机地址：http://127.0.0.1:%UI_PORT%
    echo        局域网地址：
    "%PY%" -c "import socket;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.connect(('8.8.8.8',80));print('            http://'+s.getsockname()[0]+':%UI_PORT%');s.close()" 2>nul
    if "%UI_SHARE%"=="1" (
        call :wait_share_url
    )
    echo.
    echo        若别人打不开页面，用管理员命令行放行防火墙：
    echo        netsh advfirewall firewall add rule name=CodeFlow dir=in action=allow protocol=TCP localport=%UI_PORT%
)

echo.
echo  ==========================================================
echo    启动完成，当前模式：%MODE_NAME%
if "%UI_SHARE%"=="1" (
    if defined PUBLIC_URL (
        echo    公网链接：%PUBLIC_URL%
    ) else (
        echo    公网隧道未建立，请查看 "CodeFlow UI" 窗口的提示；
        echo    答辩现场可改用局域网模式：start_codeflow.bat lan
    )
)
echo.
echo    后端窗口  "CodeFlow API"   报错只看这里
echo    前端窗口  "CodeFlow UI"    关闭它即停止前端
echo    停止全部  stop_codeflow.bat  或  start_codeflow.bat stop
echo  ==========================================================
if defined FALLBACK (
    echo.
    echo  当前为同窗口运行模式：关闭本窗口会同时结束服务，请保持本窗口打开。
) else (
    echo.
    echo  本窗口可以关闭，后台服务会继续运行。
)
echo.
echo  提示：若模型回答很慢，说明 Ollama 有一半层跑在 CPU 上。
echo        退出 Ollama 后，先执行下面三行再启动 ollama serve：
echo            set OLLAMA_CONTEXT_LENGTH=4096
echo            set OLLAMA_FLASH_ATTENTION=1
echo            set OLLAMA_KV_CACHE_TYPE=q8_0
echo.
pause
exit /b 0

rem ==========================================================================
rem Subroutines
rem ==========================================================================

:port_open
rem Exit code 0 when 127.0.0.1:%1 accepts a TCP connection.
"%PY%" -c "import socket,sys;s=socket.socket();s.settimeout(0.4);sys.exit(0 if s.connect_ex(('127.0.0.1',%1))==0 else 1)" >nul 2>&1
exit /b %errorlevel%

:wait_port
rem wait_port <port> <seconds> - return 0 once the port is open.
set /a _tries=0
:wait_loop
call :port_open %1
if not errorlevel 1 exit /b 0
set /a _tries+=1
if %_tries% geq %2 exit /b 1
ping -n 2 127.0.0.1 >nul
goto wait_loop

:wait_port_free
rem wait_port_free <port> <seconds> - return 0 once the port is released.
set /a _free_tries=0
:free_loop
call :port_open %1
if errorlevel 1 exit /b 0
set /a _free_tries+=1
if %_free_tries% geq %2 exit /b 1
ping -n 2 127.0.0.1 >nul
goto free_loop

:wait_share_url
rem Wait for gradio_front.py to record the public tunnel URL.
set "PUBLIC_URL="
set /a _url_tries=0
:url_loop
if exist "%SHARE_FILE%" (
    set /p PUBLIC_URL=<"%SHARE_FILE%"
    if defined PUBLIC_URL (
        echo        公网隧道已建立 ...
        exit /b 0
    )
)
set /a _url_tries+=1
if %_url_tries% geq 30 exit /b 1
ping -n 2 127.0.0.1 >nul
goto url_loop

:health_ok
rem Exit code 0 when the backend answers /api/health with ok=true.
"%PY%" -c "import json,sys,urllib.request as u;d=json.load(u.urlopen('http://127.0.0.1:%API_PORT%/api/health',timeout=5));sys.exit(0 if d.get('ok') else 1)" >nul 2>&1
exit /b %errorlevel%

:ui_ok
rem Exit code 0 when the Gradio page returns HTTP 200.
"%PY%" -c "import sys,urllib.request as u;r=u.urlopen('http://127.0.0.1:%UI_PORT%/',timeout=5);sys.exit(0 if r.status==200 else 1)" >nul 2>&1
exit /b %errorlevel%

rem ==========================================================================
rem Stop mode
rem ==========================================================================

:stop_all
echo.
echo  正在停止 CodeFlow 服务 ...
call :kill_port %API_PORT%
call :kill_port %UI_PORT%
echo.
echo  完成。若还有残留的黑色窗口，直接关掉即可。
echo.
pause
exit /b 0

:kill_port
set "_hit=0"
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:"LISTENING" ^| findstr /C:":%1 "') do (
    taskkill /F /PID %%P >nul 2>&1
    set "_hit=1"
)
if "!_hit!"=="1" (
    echo    端口 %1 上的进程已结束
) else (
    echo    端口 %1 上本来就没有服务在跑
)
exit /b 0
