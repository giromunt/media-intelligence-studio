# Estado de implementación — v0.1

Estados: **probado** (ejecutado con éxito en el entorno de desarrollo), **parcial**, **pendiente**, **bloqueado**, **validar en Windows** (implementado y probado en Linux, falta comprobarlo en el equipo real).

Entorno de desarrollo usado para las pruebas (4 nov 2026): Linux, Python 3.13, FFmpeg 6.1.1 con libass, PySide6 6.12 (`QT_QPA_PLATFORM=offscreen`), yt-dlp 2026.10.26, Deno 2.9.8. Sin acceso a YouTube/X, sin modelos de Whisper reales y sin Ollama: esas piezas se han probado con dobles (ver abajo).

## Resultado de la suite

`python -m pytest` → **80 pruebas superadas** (≈19 s).

| Archivo | Qué cubre |
|---|---|
| `test_subtitles.py` | SRT/VTT (BOM, CP-1252, etiquetas, VTT de YouTube con duplicados), normalización, reparto de líneas, división de segmentos, TXT |
| `test_core.py` | nombres de archivo válidos en Windows, ajustes, política de red local, procesos sin shell, cancelación |
| `test_engines.py` | FFmpeg real (análisis, audio, incrustación, MP4/MKV con pistas), yt-dlp (progreso, errores, yt-dlp simulado), **worker real de Whisper** con paquete `whisper` simulado (directo, reanudación, modelo ausente, memoria, cancelación), traducción con **servidor Ollama simulado** (lotes, contexto, glosario, recuperación de respuestas incompletas) |
| `test_pipeline.py` | trabajos de extremo a extremo, reutilización de etapas, correcciones, VTT existente, solo audio, fallos comunes, cancelar y reanudar |
| `test_ui.py` | ventana principal, diálogos, cola con dos trabajos secuenciales, edición y guardado, recuperación tras cierre |
| `test_cli.py` | procesamiento sin interfaz |
| `test_windows_locks.py` | bloqueos transitorios de archivos de Windows (simulados) y garantía de que un trabajo nunca queda «en curso» tras terminar |

## Criterios de aceptación del MVP (PROJECT_SPEC §8)

| # | Criterio | Estado | Notas |
|---|---|---|---|
| 1 | Abrir sin terminal y detectar FFmpeg/Whisper/yt-dlp con rutas configurables | **validar en Windows** | Diagnóstico probado en Linux. Accesos directos a `media-intelligence-studio.exe` (gui-script, sin consola) creados por `Instalar.bat`; no ejecutado en Windows. |
| 2 | MP4 local con espacios sin bloquear la interfaz | **probado** | Nombres con espacios, acentos, `ñ` y comillas; cola en hilo aparte. |
| 3 | VTT/SRT existente sin volver a transcribir | **probado** | También como único archivo (sin vídeo). |
| 4 | Castellano forzado, segmentos en directo, TXT/VTT/SRT válidos | **probado con Whisper simulado** · **validar en Windows** con `medium` real | La lectura de segmentos en directo depende del modo `verbose` de openai-whisper. |
| 5 | Traducir inglés→castellano conservando tiempos, revisar y guardar | **probado con Ollama simulado** · **validar** calidad real de `gemma3:4b` | Tiempos idénticos por diseño. |
| 6 | MP4 con subtítulos incrustados y otro con pista seleccionable, verificados | **probado** (FFmpeg real) | Verificado con ffprobe: pistas `mov_text`, idioma y pista por defecto; vídeo copiado sin recodificar. |
| 7 | Dos trabajos secuenciales y recuperación tras cerrar | **probado** | Al reabrir, los trabajos en curso quedan «Interrumpido» y se reanudan reutilizando etapas. |
| 8 | Fallos comunes sin cierres | **probado** | URL no disponible, FFmpeg ausente, modelo no instalado, Ollama parado, archivo desaparecido. Destino sin permisos: mensaje implementado, no probado. |
| 9 | Sin IA externa en modo local; confirmación antes de habilitarla | **probado** | Las direcciones no locales se rechazan antes de conectar. No hay proveedores externos en 0.1. |
| 10 | Código, pruebas e instrucciones documentados | **probado** | README, este archivo y ARCHITECTURE.md. |

## Funciones

| Función | Estado |
|---|---|
| Descarga YouTube/X con yt-dlp, calidad, metadatos, errores explicados | **validar en Windows** (sin acceso a esos sitios en el entorno de desarrollo; probado con yt-dlp simulado y con yt-dlp real sin red) |
| Cookies del navegador para contenido con sesión | **validar en Windows** |
| Importación local (selector, arrastrar y soltar, lotes) | probado (arrastrar y soltar: validar en Windows) |
| Whisper: openai-whisper | probado con simulado · validar con `D:\Whisper\.venv` |
| Whisper: faster-whisper | **parcial**: implementado, no probado con el motor real |
| Reanudación de transcripción interrumpida | probado con simulado |
| Traducción Ollama, glosario, marcas de revisión | probado con simulado |
| Editor básico de segmentos (texto y tiempos) | probado |
| TXT/SRT/VTT/JSON, división de líneas largas | probado |
| Vídeo incrustado con estilo configurable | probado (aspecto visual: validar en Windows) |
| Vídeo con pistas seleccionables MP4/MKV | probado |
| Diagnóstico | probado |
| Instalador `.bat` y accesos directos | **validar en Windows** |
| Ejecutable empaquetado (PyInstaller) | pendiente (0.2) |
| Reproductor integrado, editor sincronizado, estilos avanzados | pendiente (0.2) |
| Cola persistente entre sesiones | parcial: los trabajos persisten y se reanudan manualmente |
| Capturas, análisis visual, informes DOCX/PDF | pendiente (0.3) |

## Problemas conocidos y riesgos

- **Corregido (4 nov 2026, primera prueba en Windows):** un trabajo de X se quedaba en «Preparando audio». Causa: en Windows, reemplazar `manifest.json` mientras la interfaz lo lee falla con «Acceso denegado»; el error se producía al iniciar la etapa de audio y otra vez al guardar el fallo, con lo que el estado final no llegaba al disco. Ahora escrituras y lecturas reintentan, el estado final se guarda con reintentos y la cola marca como error cualquier trabajo que termine de forma imprevista. Pendiente de confirmar en Windows.

- **Velocidad**: Whisper `medium` en CPU tarda aproximadamente 1–3 veces la duración del audio; `faster-whisper` (int8) suele ser varias veces más rápido. Cambiable en Ajustes › Whisper.
- **Calidad de `gemma3:4b`** para catalán: por evaluar con material real; las líneas sospechosas se marcan en la tabla.
- **YouTube** cambia con frecuencia: si una descarga falla con un mensaje de «protección», ejecutar `Actualizar.bat`.
- La versión de openai-whisper sin `clip_timestamps` (anterior a 2023-11) no puede reanudar: repetirá la transcripción desde el principio.
- Los archivos `.bat` deben conservar finales de línea CRLF (lo garantiza `.gitattributes`).

## Prueba manual recomendada en Windows

1. `Instalar.bat` → debe terminar con el diagnóstico; anotar cualquier `[ERROR]`.
2. Abrir desde el Escritorio; el botón de estado debe indicar «Herramientas listas».
3. Arrastrar un MP4 corto con espacios en el nombre; idioma «Castellano»; traducir a Inglés; vídeo «Ambos».
4. Comprobar segmentos en directo, cancelar a mitad y pulsar «Reanudar».
5. Corregir una línea traducida, guardar, «Regenerar archivos» y abrir el MP4 con pistas en el reproductor de Windows (seleccionar subtítulos).
6. Pegar un enlace de YouTube y uno de X.
7. Cerrar la aplicación durante un trabajo, volver a abrir y reanudar.
