@echo off
chcp 65001 >nul
title CropGuard - One Click Start
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-all.ps1" %*
if errorlevel 1 pause
endlocal
