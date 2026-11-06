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
set "VPY=.venv\Scripts\python.exe"
"%VPY%" -c "import sys; from mis.core.config import load_settings; from mis.engines import fastwhisper as f; s=load_settings(); sys.exit(0 if f.model_ready(s, s.whisper_model) else 1)"
if not errorlevel 1 goto :skipfw
echo.
echo   Transcripcion rapida con faster-whisper: necesita descargar una vez el modelo
echo   de Whisper elegido, unos 1,5 GB para "medium", desde huggingface.co.
echo   Solo se descarga el modelo; tus videos y textos no salen del equipo.
echo   Puedes hacerlo mas tarde en Ajustes ^> Whisper.
choice /c SN /m "Descargar ahora el modelo rapido"
if errorlevel 2 goto :skipfw
"%VPY%" -m mis.cli fw-download
:skipfw
".venv\Scripts\python.exe" -m mis.cli diagnose
echo.
echo Actualizacion terminada.
pause
exit /b 0

:fail
echo La actualizacion ha fallado. Revisa los mensajes anteriores.
pause
exit /b 1
