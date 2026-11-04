@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Media Intelligence Studio - Actualizar
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Primero ejecuta Instalar.bat
    pause
    exit /b 1
)

where git >nul 2>&1
if %errorlevel%==0 (
    if exist ".git" (
        echo Descargando la ultima version del codigo ...
        git pull --ff-only
    )
) else (
    echo git no esta instalado: solo se actualizaran las dependencias.
)

echo Actualizando dependencias y yt-dlp (YouTube cambia con frecuencia) ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -e . || goto :fail
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade "yt-dlp[default]" deno || goto :fail
".venv\Scripts\python.exe" -m mis.cli dictionaries
".venv\Scripts\python.exe" -m mis.cli diagnose
echo.
echo Actualizacion terminada.
pause
exit /b 0

:fail
echo La actualizacion ha fallado. Revisa los mensajes anteriores.
pause
exit /b 1
