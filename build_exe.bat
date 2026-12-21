@echo off
title Build EOR_Broadcast.exe
cd /d "%~dp0"

echo =========================================================================
echo   Building Elbows Out Racing Standalone Broadcast Suite (EOR_Broadcast.exe)
echo =========================================================================
echo.

py -3 -m pip install --upgrade -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install build dependencies.
    pause
    exit /b 1
)

echo.
echo Compiling standalone executable with PyInstaller...
py -3 -m PyInstaller --clean --noconfirm EOR_Broadcast.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

echo.
echo =========================================================================
echo   BUILD COMPLETE: dist\EOR_Broadcast.exe
echo   Double-click dist\EOR_Broadcast.exe to launch the Broadcast Suite!
echo   OBS Browser Sources (2560x1440):
echo     MX-5 : http://127.0.0.1:8080/mx5/overlay
echo     IMSA : http://127.0.0.1:8080/imsa/overlay
echo =========================================================================
pause
