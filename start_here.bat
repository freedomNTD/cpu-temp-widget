@echo off
REM 一键上手：以管理员身份启动悬浮窗（现代界面）
REM 用法:  start_here.bat          完整卡片
REM        start_here.bat mini     迷你模式
chcp 65001 >nul
cd /d "%~dp0"
call "%~dp0start_modern.bat" %*
