@echo off
setlocal
set "UE5_DIR=B:\AI agent\CoastalDriveUE5\Packaged\Windows"
set "UE5_EXE=%UE5_DIR%\CoastalCareerUE.exe"
if not exist "%UE5_EXE%" (
    echo [CoastalDrive UE5] Packaged game not found: %UE5_EXE%
    echo   Run: .venv\Scripts\python.exe tools\ue5\build_standalone_ue5_game.py --config Shipping
    pause
    exit /b 1
)
start "" /D "%UE5_DIR%" "%UE5_EXE%" -ResX=1600 -ResY=900 -windowed
endlocal
