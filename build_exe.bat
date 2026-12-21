@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    python -m venv .venv
)

echo Installing dependencies and PyInstaller...
".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller

echo Building single-file Windows executable...
".venv\Scripts\pyinstaller.exe" ^
    --noconsole ^
    --onefile ^
    --name "NirvanaLucidControl" ^
    --add-data "assets;assets" ^
    --add-data "protocol_config.json;." ^
    main.py

echo.
echo Build complete! Output: dist\NirvanaLucidControl.exe
pause
