@echo off
REM 以管理员身份启动悬浮窗（读硬件传感器必须管理员权限）
REM 用法:  start_modern.bat          完整卡片
REM        start_modern.bat mini     迷你模式（只看 CPU/GPU 温度）
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set PY=
set PYW=
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    set PYW=%~dp0.venv\Scripts\pythonw.exe
    set PY=%~dp0.venv\Scripts\python.exe
) else (
    set PYW=pythonw.exe
    set PY=python.exe
)

set ARGS="%~dp0modern_widget.py"
if /i "%~1"=="mini" set ARGS=%ARGS% --mini

net session >nul 2>&1
if %errorlevel%==0 (
    REM 已是管理员：直接用 pythonw 静默启动，不留控制台窗口
    start "" %PYW% %ARGS%
) else (
    echo 正在请求管理员权限（UAC 请点"是"）...
    powershell -NoProfile -Command "Start-Process -FilePath '%PYW%' -ArgumentList '%ARGS%' -Verb RunAs"
)
endlocal
