@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Media Intelligence Studio - Instalacion
cd /d "%~dp0"

echo ============================================================
echo   Media Intelligence Studio - instalacion
echo ============================================================
echo.
echo Se creara un entorno aislado (.venv) dentro de esta carpeta.
echo No se modifica nada fuera de ella (D:\Whisper queda intacto).
echo.

rem --- 1. Buscar Python 3.10 o superior ------------------------------------
set "PY="
for %%V in (3.12 3.11 3.13 3.10) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
    if exist "..\.venv\Scripts\python.exe" (
        "..\.venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1 && set "PY=..\.venv\Scripts\python.exe"
    )
)
if not defined PY (
    echo [ERROR] No se ha encontrado Python 3.10 o superior.
    echo         Instalalo desde https://www.python.org/downloads/ marcando
    echo         "Add python.exe to PATH" y vuelve a ejecutar este archivo.
    goto :fail
)
for /f "delims=" %%I in ('%PY% -c "import sys; print(sys.version.split()[0])"') do set "PYVER=%%I"
echo [1/4] Python encontrado: %PY% (version %PYVER%)

rem --- 2. Entorno virtual de la aplicacion -----------------------------------
if not exist ".venv\Scripts\python.exe" (
    echo [2/4] Creando el entorno .venv ...
    %PY% -m venv .venv || goto :fail
) else (
    echo [2/4] El entorno .venv ya existe; se actualizara.
)
set "VPY=.venv\Scripts\python.exe"

rem --- 3. Dependencias (PySide6, yt-dlp, Deno) -------------------------------
echo [3/4] Instalando dependencias (puede tardar unos minutos la primera vez) ...
"%VPY%" -m pip install --disable-pip-version-check -q --upgrade pip || goto :fail
"%VPY%" -m pip install --disable-pip-version-check -q -e . || goto :fail

echo       Diccionarios ortograficos para revisar traducciones (unos 10 MB, LibreOffice):
"%VPY%" -m mis.cli dictionaries

echo.
echo   Transcripcion rapida con faster-whisper: necesita descargar una vez el modelo
echo   de Whisper elegido, unos 1,5 GB para "medium", desde huggingface.co.
echo   Solo se descarga el modelo; tus videos y textos no salen del equipo.
echo   Puedes hacerlo mas tarde en Ajustes ^> Whisper.
choice /c SN /m "Descargar ahora el modelo rapido"
if errorlevel 2 goto :skipfw
"%VPY%" -m mis.cli fw-download
:skipfw

rem --- 4. Accesos directos ---------------------------------------------------
echo [4/4] Creando accesos directos en el Escritorio y el menu Inicio ...
"%VPY%" scripts\create_shortcuts.py

echo.
echo Comprobacion rapida de herramientas:
"%VPY%" -m mis.cli diagnose
echo.
echo ============================================================
echo   Instalacion terminada.
echo   Abre "Media Intelligence Studio" desde el Escritorio.
echo   (Whisper se usara desde D:\Whisper\.venv si existe;
echo    puedes cambiarlo en Ajustes ^> Whisper.)
echo ============================================================
echo.
choice /c SN /m "Abrir la aplicacion ahora"
if errorlevel 2 goto :end
start "" ".venv\Scripts\media-intelligence-studio.exe"
goto :end

:fail
echo.
echo La instalacion no ha terminado correctamente. Revisa los mensajes anteriores.
pause
exit /b 1

:end
endlocal
exit /b 0
