# Media Intelligence Studio

Aplicación de escritorio para Windows que descarga o importa vídeos, los transcribe con Whisper, traduce los subtítulos con un modelo local (Ollama) y genera TXT, SRT, VTT y vídeos MP4/MKV con subtítulos incrustados o seleccionables. Todo se procesa en el propio ordenador.

> Estado: **versión 0.1 (MVP)**. Qué está probado y qué falta validar en Windows: [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md). Arquitectura y decisiones: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Requisitos: [`PROJECT_SPEC.md`](PROJECT_SPEC.md).

## Qué hace la versión 0.1

- **Fuentes**: enlaces de YouTube y X (yt-dlp, con selección de calidad), vídeos y audios locales (MP4, MKV, MOV, WEBM, MP3, M4A, WAV…) por selector o arrastrando a la ventana, y archivos VTT/SRT existentes.
- **Transcripción** con Whisper local (openai-whisper o faster-whisper), idioma forzado o automático, segmentos visibles en directo y reanudación tras una interrupción.
- **Traducción** a castellano, catalán, inglés, francés, alemán, italiano o portugués con Ollama en local (por defecto `gemma3:4b`), por lotes con contexto, glosario y marcas de revisión (cifras que no coinciden, líneas sin traducir).
- **Revisión**: tabla original/traducción editable; las correcciones se guardan aparte y nunca sobrescriben el resultado automático.
- **Exportación**: TXT limpio, SRT, VTT y JSON con tiempos; vídeo con **pistas seleccionables** (sin recodificar) y/o con **subtítulos incrustados** (estilo configurable).
- **Cola de trabajos** no bloqueante, con progreso, tiempo transcurrido, registro por trabajo, cancelación y errores explicados.
- **Reutilización**: cada etapa guarda su resultado; al reprocesar solo se repite lo que ha cambiado (añadir un idioma no vuelve a transcribir; cambiar el estilo no vuelve a traducir).
- **Diagnóstico** de FFmpeg, yt-dlp, Deno, Whisper y Ollama, con indicaciones para resolver cada problema.

## Instalación en Windows

Requisitos previos (ya los tienes en `D:\Whisper`): Python 3.10–3.13, FFmpeg, el entorno de Whisper y Ollama con `gemma3:4b`.

1. Descarga el código en `D:\Whisper\MediaIntelligenceStudio`:
   - con Git: `git clone -b dev/v0.1 https://github.com/giromunt/media-intelligence-studio D:\Whisper\MediaIntelligenceStudio`
   - o sin Git: en GitHub, botón **Code › Download ZIP** de la rama `dev/v0.1`, y descomprime el contenido en esa carpeta.
2. Haz doble clic en **`Instalar.bat`**. Crea un entorno aislado `.venv` dentro de la carpeta, instala PySide6, yt-dlp y Deno, crea accesos directos en el Escritorio y el menú Inicio, y muestra un diagnóstico.
3. Abre **Media Intelligence Studio** desde el Escritorio (no aparece ninguna consola).

Otros archivos útiles: `Iniciar.bat` (abre la aplicación) y `Actualizar.bat` (descarga la última versión del código si usas Git y actualiza yt-dlp, que conviene renovar cuando YouTube cambia).

La instalación no modifica nada fuera de su carpeta. `D:\Whisper` se usa en solo lectura: la aplicación busca allí FFmpeg y usa `D:\Whisper\.venv` para ejecutar Whisper.

### Primer uso

1. Pulsa el botón de estado de herramientas (arriba a la derecha). Si algo aparece en rojo, sigue la indicación; lo más habitual es ajustar en **Ajustes › Whisper** la carpeta del modelo `medium` o en **Ajustes › Herramientas** la ruta de `ffmpeg.exe`.
2. Pega un enlace o arrastra un vídeo, elige el idioma del audio (recomendado en catalán/castellano), los idiomas destino y los resultados, y pulsa **Añadir a la cola**.
3. Al terminar, revisa los subtítulos en la pestaña **Subtítulos**, corrige con doble clic, **Guardar correcciones** y **Regenerar archivos**. **Abrir carpeta de resultados** muestra los archivos.

## Dónde se guarda todo

```
MediaIntelligenceStudio\
  data\settings.json, data\logs\       ajustes y registros (no se suben a Git)
  workspace\jobs\<id>\
      manifest.json                    estado, parámetros, versiones de motores
      job.log                          registro legible del trabajo
      source\                          descargas (los archivos locales se usan en su sitio)
      work\                            audio.wav, transcript.json, translations\, *.edited.json
      outputs\                         TXT, SRT, VTT, JSON, MP4/MKV
  workspace\papelera\                  trabajos quitados de la lista (recuperables)
```

## Privacidad

- La transcripción y la traducción se ejecutan en local. La aplicación **rechaza** cualquier dirección de IA que no sea de este equipo (`localhost`), antes de abrir la conexión; hay una prueba automática que lo verifica.
- Conexiones externas que sí hace, siempre por acción del usuario: descargar el vídeo que pides (yt-dlp) y, solo si lo activas en Ajustes, descargar modelos de Whisper que falten.
- No se implementan mecanismos para eludir DRM. Las cookies del navegador (opcionales) solo sirven para contenido al que ya tienes acceso.

## Desarrollo

```bat
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python -m mis.cli diagnose
.venv\Scripts\python -m mis.cli process "D:\videos\charla.mp4" --lang es --to en --video both
```

Las pruebas usan FFmpeg real (vídeos generados con nombres con espacios, acentos y comillas), el *worker* real de Whisper con un modelo simulado y un servidor Ollama simulado en `localhost`.
