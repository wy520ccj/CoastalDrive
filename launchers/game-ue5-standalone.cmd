@echo off
setlocal
set "UE5_DIR=%~dp0..\ue5\Packaged\Windows"
set "UE5_EXE=%UE5_DIR%\CoastalCareerUE.exe"
if not exist "%UE5_EXE%" (
    set "UE5_DIR=%~dp0..\ue5\Packaged\WindowsNoEditor"
    set "UE5_EXE=%~dp0..\ue5\Packaged\WindowsNoEditor\CoastalCareerUE.exe"
)
if not exist "%UE5_EXE%" (
    echo [CoastalDrive UE5] Packaged game not found: %UE5_EXE%
    echo   Run: .venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --config Shipping
    pause
    exit /b 1
)
tasklist /FI "IMAGENAME eq CoastalCareerUE-Win64-Shipping.exe" 2>nul | find /I "CoastalCareerUE-Win64-Shipping.exe" >nul
if not errorlevel 1 (
    echo [CoastalDrive UE5] Game is already running; skipping duplicate launch.
    exit /b 0
)
start "" /D "%UE5_DIR%" "%UE5_EXE%" -ResX=1600 -ResY=900 -windowed
endlocal
