@echo off
chcp 65001 > nul
setlocal
cd /d "%~dp0"
title Desktop Utility Builder

py -m pip install pyinstaller pywin32
if errorlevel 1 goto failed

py -m unittest -v test_g_macro
if errorlevel 1 goto failed

py -m PyInstaller --noconfirm --clean G_Macro.spec
if errorlevel 1 goto failed

echo.
echo Build complete: "%~dp0dist\Desktop Utility.exe"
if /i not "%~1"=="--no-pause" pause
exit /b 0

:failed
echo Build failed. See the error above.
if /i not "%~1"=="--no-pause" pause
exit /b 1
