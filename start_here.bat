@echo off
REM 自提权启动（使用项目自带的 .venv，不依赖系统 PATH 里的 python）
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set PYW=%~dp0.venv\Scripts\pythonw.exe
if not exist "%PYW%" (
    echo 未找到 %PYW%
    echo 请先创建虚拟环境并安装依赖:
    echo   uv venv .venv --python 3.12
    echo   uv pip install --python .venv/Scripts/python.exe -r requirements.txt
    pause
    exit /b 1
)

net session >nul 2>&1
if %errorlevel%==0 (
    start "" "%PYW%" "%~dp0cpu_temp_widget.py"
) else (
    echo 正在请求管理员权限（UAC 请点"是"）...
    powershell -NoProfile -Command "Start-Process -FilePath '%PYW%' -ArgumentList '\"%~dp0cpu_temp_widget.py\"' -Verb RunAs"
)
endlocal
