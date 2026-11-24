@echo off
rem 双击即用：转调 start.ps1（绕过执行策略，不改系统设置）
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 (
    echo.
    echo [start] 启动失败，按任意键关闭窗口
    pause >nul
)
