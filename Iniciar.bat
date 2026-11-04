@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\media-intelligence-studio.exe" (
    echo Primero ejecuta Instalar.bat
    pause
    exit /b 1
)
start "" ".venv\Scripts\media-intelligence-studio.exe"
