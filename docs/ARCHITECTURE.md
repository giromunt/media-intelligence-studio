# Arquitectura

## Capas

```
src/mis/
  app.py, cli.py          puntos de entrada (interfaz y línea de órdenes)
  worker_entry.py         mis-worker.exe en la versión instalada (procesos auxiliares)
  ui/                     PySide6: ventana, diálogos, editor de segmentos, tema
  jobs/                   modelo de trabajo (manifiesto), almacén, documentos,
                          pipeline por etapas (sin Qt) y cola (Qt)
  engines/                FFmpeg, yt-dlp, Whisper (worker aislado, faster-whisper), Ollama,
                          detección de capturas (scenes), LLM local, diagnóstico
  analysis/               resumen/informe/guía (summary), visión (vision), Word/PDF (render)
  subtitles/              modelo de segmentos y formatos SRT/VTT/TXT/JSON
  core/                   ajustes, rutas, procesos, cancelación, errores, red, idiomas
```

La interfaz solo habla con `jobs.queue.JobQueue`, que ejecuta `jobs.pipeline.Pipeline` en un hilo y reemite sus eventos como señales Qt. El pipeline no importa Qt y se prueba de forma independiente.

## Flujo de un trabajo

| Etapa | Entrada | Salida | Huella (reutilización) |
|---|---|---|---|
| Obtención | URL o archivo | `source/…` o ruta original + metadatos ffprobe/yt-dlp | URL + calidad / ruta + tamaño + fecha |
| Recorte | medio | `work/clip.*` (o nada si se descargó solo el tramo) | medio + inicio + fin + exacto/rápido |
| Audio | medio de trabajo (recorte o fuente) | `work/audio.wav` (16 kHz mono) | identidad del medio |
| Transcripción | WAV o VTT/SRT | `work/transcript.json` | audio + modelo + idioma + motor elegido en Ajustes / hash del VTT |
| Hablantes | `work/audio.wav` | `work/speakers.json` (turnos + nombres + cambios manuales) | audio + número de personas + umbral + modelos |
| Traducción | transcripción efectiva | `work/translations/<idioma>.json` | hash de la transcripción + modelo + glosario, por idioma |
| Exportación | documentos efectivos | `outputs/*.txt/srt/vtt/json` | se regenera siempre (es inmediata) |
| Capturas | medio de trabajo | `work/captures/*.jpg`, `captures.json`, `selection.json` | medio + sensibilidad + intervalo + máximo |
| Análisis | transcripción efectiva + capturas | `work/captures/analysis/<id>.json` (visión, por imagen), `work/analysis/report.json` | segmentos + capturas + modo + idioma + modelos |
| Documentos | análisis + transcripción/traducciones | `outputs/*.transcripcion.<idioma>.docx/pdf`, `*.resumen.*`, `*.informe.*`, `*.guia.*`, `outputs/capturas/` | se regenera siempre (sin IA) |
| Vídeo y audio | medio de trabajo + SRT | `outputs/<título>[.recorte …].<formato>`, `*.pistas.*`, `*.subtitulado-xx.*` | medio + SRT + estilo + formato |

«Efectivo» significa la versión corregida (`*.edited.json`) si existe.

## Decisiones

1. **Python + PySide6.** Reutiliza el ecosistema ya instalado (Whisper, FFmpeg, yt-dlp), interfaz nativa en Windows sin servidor web ni navegador incrustado, y empaquetable con PyInstaller más adelante.
2. **Whisper en un proceso aparte** (`engines/worker/whisper_worker.py`) ejecutado con el Python de `D:\Whisper\.venv`. Evita instalar PyTorch dos veces (~1–2 GB), permite cancelar matando el proceso y aísla fallos de memoria. El worker emite eventos JSON por línea; los segmentos se escriben también en un `.partial.jsonl` para reanudar desde el último segmento (`clip_timestamps`).
3. **El worker vive solo en su carpeta**: al ejecutarse por ruta, Python añade esa carpeta a `sys.path`; así no puede haber choques de nombres con módulos de la app (p. ej. `ffmpeg.py`).
4. **Traducción independiente de Whisper.** Whisper solo traduce a inglés. Se usa Ollama por lotes numerados con salida JSON estructurada, contexto de líneas anteriores y validación estricta de identificadores; si el modelo devuelve otro número de líneas, se reintenta y luego se traduce línea a línea. Los tiempos se heredan del segmento original, por lo que la alineación es exacta.
5. **Política de red local.** `core/netpolicy.py` rechaza cualquier destino de IA que no sea *loopback* y el cliente HTTP desactiva proxies. Los proveedores externos se diseñarán en 0.3 con consentimiento por envío.
6. **Incrustación con FFmpeg sin escapar rutas.** El filtro `subtitles` interpreta `:`/`\`/`'`, incompatibles con rutas de Windows. Se copia el SRT como `burn.srt` y FFmpeg se ejecuta en esa carpeta.
7. **Pistas seleccionables sin recodificar**: MP4 con `mov_text` (compatible con el reproductor de Windows); MKV si el códec no cabe en MP4. Solo se recodifica el audio a AAC cuando el original (p. ej. Opus de YouTube) no es reproducible en MP4.
8. **yt-dlp en proceso aparte con Deno.** Desde noviembre de 2025 yt-dlp necesita un runtime JavaScript para YouTube; se instala el paquete `deno` de PyPI y se pasa con `--js-runtimes`. La URL va siempre tras `--`.
9. **Archivos locales por referencia** (opción de copia en Ajustes) para no duplicar vídeos grandes; nunca se modifican.
10. **Instalación portátil**: `.venv`, `data/` y `workspace/` dentro de la carpeta de la aplicación; nada en el registro de Windows salvo los accesos directos.
11. **Revisión ortográfica con Hunspell** (`engines/spelling.py`, biblioteca `spylls`, Python puro). Los modelos pequeños generan a veces palabras inexistentes; un diccionario las detecta en ~0,1 ms por palabra. Solo para esos segmentos se hace una petición de corrección dirigida, y se acepta si reduce las palabras desconocidas sin alterar cifras. No se señalan palabras presentes en el original (nombres), siglas ni términos del glosario.
12. **Reproductor sobre QGraphicsView** (`ui/player.py`): en Windows `QVideoWidget` es una ventana nativa que no admite superposiciones; con `QGraphicsVideoItem` el subtítulo se dibuja encima. `ui/caption.py` replica la escala de libass (PlayResY = 288), de modo que lo que se ve en el editor y en la vista previa de Ajustes coincide con el vídeo incrustado.
13. **Los tiempos de las traducciones siguen a la transcripción**: la huella de traducción depende solo del texto de origen y, al exportar, cada línea traducida hereda los tiempos (corregidos o no) del segmento original. Corregir un tiempo nunca obliga a retraducir.
14. **Rehacer etapas** mediante `force_stages` en el manifiesto: la etapa ignora su caché una vez y el resto se sigue reutilizando.
15. **Cola persistente**: al cerrar, el trabajo en curso y los pendientes quedan «En cola»; al abrir se reanudan en orden de creación (desactivable en Ajustes).
16. **Escrituras resistentes a bloqueos de Windows** (`replace_with_retry`): el reemplazo atómico de archivos reintenta si otro hilo o un antivirus tiene el archivo abierto.
17. **Modo «solo vídeo o audio»** (`options.mode = "media"`): las etapas de audio, transcripción, traducción y exportación se marcan como no aplicables y la de vídeo produce una copia o conversión en el formato elegido. Un único conjunto de etapas evita duplicar lógica de descarga, recorte y cola.
18. **Formatos** (`engines/ffmpeg.FORMATS`): cada formato declara qué códecs admite sin recodificar y con qué recodificar si no. Copiar es siempre la primera opción (sin pérdida, rápido).
19. **Recorte como etapa de entrada** (`Stage.CLIP`): el tramo se aplica antes de transcribir, de modo que solo se procesa la parte que interesa. Exacto (H.264 CRF 18, visualmente sin pérdida) o rápido (copia, inicio en el fotograma clave anterior). Con enlaces, `--download-sections` evita bajar el vídeo entero. Los tiempos del recorte se guardan en segundos del original; el editor reproduce la fuente y desplaza los subtítulos (`Job.player_offset`) para que todo coincida.
20. **Compatibilidad de manifiestos**: `JobOptions.from_dict` convierte los campos de v0.1/v0.2 (`video_mode`, `soft_container`) a los nuevos (`video_outputs`, `output_format`).
21. **Análisis como tres etapas opcionales** (`jobs/analysis_stages.py`): *Capturas*, *Análisis* y *Documentos* se saltan si no se piden; cada documento (transcripción, resumen, informe, guía, capturas) es una casilla independiente. Una sola pasada del modelo alimenta resumen, informe y guía; el modo es «guía» si se pide guía, «multimodal» si hay capturas y «resumen» en otro caso. Cada etapa sustituye solo sus propias salidas (`variant`), de modo que quitar un documento lo retira sin tocar subtítulos ni vídeos.
22. **Detección de capturas sin IA** (`engines/scenes.py`): FFmpeg entrega fotogramas pequeños en gris cada *n* segundos; se buscan tramos estables, se toma el último fotograma del tramo (diapositiva completa si se construye por pasos), y un dHash descarta repeticiones y pantallas negras. Rápido en CPU y reproducible; la selección manual del usuario se conserva al redetectar.
23. **Visión local con Ollama** (`analysis/vision.py`, `engines/llm.py`): cada captura se envía en base64 a `gemma3:4b` (o el modelo de visión elegido) con la transcripción cercana solo como contexto. Debe copiar el texto visible tal cual y declarar si la imagen es relevante; personas y videollamadas se descartan del informe. Resultado cacheado por hash de imagen + modelo + idioma + contexto. Antes de empezar se comprueba con `/api/show` que el modelo admite imágenes.
24. **Resumen verificable** (`analysis/summary.py`): por tramos de ~5.000 caracteres (cortados en los cambios de diapositiva) para caber en el contexto de un modelo pequeño; los puntos se clasifican en cita/observación/inferencia; las citas no literales pasan a paráfrasis y las cifras sin respaldo se marcan. El informe incluye una sección de notas de verificación.
25. **Word con python-docx y PDF con Qt** (`QTextDocument` + `QPdfWriter`): sin LibreOffice ni navegadores; funciona en el hilo de la cola y desde la línea de órdenes. Los minutos se muestran en tiempo del vídeo original aunque el trabajo esté recortado.
26. **faster-whisper como motor preferente** (`engines/fastwhisper.py`): se instala con la app y se ejecuta con su Python; el modelo convertido (CTranslate2, int8) se descarga solo bajo petición explícita a `data/models/faster-whisper/<modelo>` y el worker lo carga con `local_files_only`. Con «Automático» se usa si el modelo está descargado; si no, se sigue usando openai-whisper de `D:\Whisper\.venv`. La huella de transcripción no cambia, así que descargar el modelo no obliga a retranscribir trabajos ya hechos.
27. **Tiempo restante** (`core/eta.py`): por etapa, a partir del avance real y suavizado; antes de tener avance suficiente, la transcripción usa la velocidad medida en trabajos anteriores de este equipo (`data/stats.json`, por motor y modelo).
28. **Revisión del informe sin rehacer el análisis** (`ui/report_review.py`, `analysis_stages.load_effective_report`): quitar una captura solo filtra la maqueta; añadir una (descartada por la IA o tomada a mano) entra en la huella del análisis porque hay que escribir sobre ella. Los textos revisados se guardan en `report.edited.json` con la huella del análisis sobre el que se editaron; si el análisis se rehace, se apartan a `.bak` en lugar de mezclarse con un texto distinto.
29. **Hablantes con sherpa-onnx** (`engines/speakers.py`, `worker/diarize_worker.py`): ONNX en CPU, sin PyTorch, en proceso aparte (cancelable, aislado de fallos de memoria). Se eligió frente a pyannote/PyTorch por tamaño (≈34 MB de modelos frente a >1 GB) y por no requerir cuenta de Hugging Face. Los turnos se asignan a cada segmento por solapamiento al exportar; la transcripción no se modifica, así que corregir texto no pierde los hablantes y rehacer los hablantes no toca las correcciones. Probado con el audio de ejemplo de sherpa-onnx (4 voces: 4 detectadas con número fijo).
30. **Vocabulario y glosario por trabajo**: el vocabulario se pasa a Whisper como `initial_prompt` (y se mantiene al reanudar); solo entra en la huella de transcripción si no está vacío, para no invalidar trabajos anteriores. El glosario del trabajo se combina con el general (gana el del trabajo) y solo afecta a la traducción.
31. **Versión empaquetada** (`packaging/`): PyInstaller en modo carpeta (arranque rápido) con dos ejecutables que comparten librerías: la app (sin consola) y `mis-worker.exe` (consola, se lanza oculto), que sustituye a `python -m …` en los procesos auxiliares (`tools.app_worker_command`). Los scripts de los workers se incluyen como archivos y se ejecutan con `runpy`; sus imports se recogen automáticamente en el `.spec`. openai-whisper no se incluye (sigue en `D:\Whisper\.venv`).
32. **Instalador por usuario** (Inno Setup, `PrivilegesRequired=lowest`): sin administrador, se actualiza en el sitio y la desinstalación no toca los datos, que viven en `%LOCALAPPDATA%` y la carpeta de trabajo (`paths.is_installed`). Un `portable.txt` junto al ejecutable vuelve al modo portátil.
33. **Actualizaciones** (`core/updates.py`): solo bajo petición o con la casilla activada; última versión publicada en GitHub, instalador verificado con su `.sha256`, instalación silenciosa y reapertura. Con repositorio privado se usa un token de solo lectura guardado con `keyring` (Administrador de credenciales); la descarga firmada no reenvía el token a otro servidor. yt-dlp se actualiza descargando el `yt-dlp.exe` oficial verificado con `SHA2-256SUMS`.
34. **CI en Windows** (`.github/workflows/windows-installer.yml`): pruebas, empaquetado, `selftest`, instalador, instalación silenciosa, arranque, faster-whisper real con el modelo `tiny` y desinstalación. Con una etiqueta `v*` adjunta el instalador a una versión en **borrador**: publicarla es decisión del usuario.
35. **Traductores especializados para el catalán** (`engines/nmt.py`): Gemma 3 4B produce un catalán pobre (castellanismos, calcos del inglés). Los traductores del Projecte Aina (CTranslate2, Apache 2.0) están entrenados con unos 30 millones de pares por idioma y, según sus pruebas publicadas, rinden casi como Google Translate. Funcionan en CPU con int8 y sin GPU, y comparten motor con faster-whisper. Como traducen frase a frase, los segmentos se agrupan en frases completas y la traducción se reparte en proporción a la longitud del original, prefiriendo cortar en pausas. El glosario se aplica sustituyendo el término en el original y comprobándolo en el resultado. El motor se elige por idioma (`translation_engines`); con «automático» se usa Aina solo si está descargado, y la huella de Gemma no cambia (los trabajos anteriores no se retraducen sin motivo). Se descartó SalamandraTA 7B por ahora: más lento en CPU (~4,9 GB), sin capacidad de seguir el esquema JSON por lotes y con licencia GPL-3; queda como alternativa futura.
