@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "APP_VERSION=0.9.0"
set "DIST_DIR=dist\NirvanaLucidControl"
set "EXE_PATH=%DIST_DIR%\NirvanaLucidControl.exe"
set "RELEASE_DIR=release"
set "ZIP_PATH=%RELEASE_DIR%\NirvanaLucidControl-%APP_VERSION%-win64-portable.zip"

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: .venv not found. Create it and install requirements.txt first.
    exit /b 1
)

echo Stopping any running NirvanaLucidControl.exe instance...
powershell -NoProfile -Command "Get-Process NirvanaLucidControl -ErrorAction SilentlyContinue | Stop-Process -Force" >nul 2>&1
ping -n 2 127.0.0.1 >nul

echo Building Nirvana Lucid Control %APP_VERSION% (--onedir windowed)...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean nirvana_lucid_control.spec
if errorlevel 1 (
    echo ERROR: PyInstaller build failed.
    exit /b 1
)

if not exist "%EXE_PATH%" (
    echo ERROR: Expected output not found: %EXE_PATH%
    exit /b 1
)

echo Verifying no personal files leaked into dist\...
if exist "%DIST_DIR%\config.json" (
    echo ERROR: config.json leaked into %DIST_DIR%!
    exit /b 1
)
if exist "%DIST_DIR%\_internal\config.json" (
    echo ERROR: config.json leaked into _internal!
    exit /b 1
)
if exist "%DIST_DIR%\boat_ch3.txt" (
    echo ERROR: boat_ch3.txt leaked into %DIST_DIR%!
    exit /b 1
)
if exist "%DIST_DIR%\_internal\boat_ch3.txt" (
    echo ERROR: boat_ch3.txt leaked into _internal!
    exit /b 1
)

if not exist "%RELEASE_DIR%" mkdir "%RELEASE_DIR%"
if exist "%ZIP_PATH%" del /f /q "%ZIP_PATH%"

echo Packaging portable archive: %ZIP_PATH%
powershell -NoProfile -Command "$ProgressPreference='SilentlyContinue'; Compress-Archive -Path '%DIST_DIR%\*' -DestinationPath '%ZIP_PATH%' -Force"
if errorlevel 1 (
    echo ERROR: Failed to create portable zip archive.
    exit /b 1
)
if not exist "%ZIP_PATH%" (
    echo ERROR: Portable zip archive was not created: %ZIP_PATH%
    exit /b 1
)

echo SHA-256 checksum:
powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 '%ZIP_PATH%').Hash + '  ' + '%ZIP_PATH%'"

echo.
echo Build complete!
echo   App folder: %DIST_DIR%
echo   Portable:   %ZIP_PATH%
exit /b 0
