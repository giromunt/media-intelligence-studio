# Media Intelligence Studio

Aplicación de escritorio para Windows que descarga o importa vídeos, los transcribe con Whisper, traduce los subtítulos con un modelo local (Ollama), genera TXT, SRT, VTT y vídeos con subtítulos incrustados o seleccionables, y crea —si lo pides— resúmenes, informes con capturas y transcripciones en Word y PDF. Todo se procesa en el propio ordenador.

> Estado: **versión 0.7**. Qué está probado y qué falta validar en Windows: [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md). Arquitectura y decisiones: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Requisitos: [`PROJECT_SPEC.md`](PROJECT_SPEC.md).

## Qué hace

- **Fuentes**: enlaces de YouTube y X (yt-dlp, con selección de calidad), vídeos y audios locales (MP4, MKV, MOV, WEBM, MP3, M4A, WAV…) por selector o arrastrando a la ventana, y archivos VTT/SRT existentes.
- **Transcripción** con Whisper local: **faster-whisper** (3–4 veces más rápido en CPU) cuando su modelo está descargado, o openai-whisper de `D:\Whisper\.venv`. Idioma forzado o automático, segmentos en directo, **tiempo restante estimado** y reanudación tras una interrupción.
- **Traducción** a castellano, catalán, inglés, francés, alemán, italiano o portugués con Ollama en local (por defecto `gemma3:4b`), por lotes con contexto, glosario y marcas de revisión (cifras que no coinciden, líneas sin traducir).
- **Revisión ortográfica** de cada traducción con diccionarios de LibreOffice: si el modelo inventa una palabra, se le pide que la corrija y, si no lo consigue, la línea queda marcada con una sugerencia.
- **Editor con reproductor**: el vídeo muestra el subtítulo con el estilo con que se incrustará; clic en una línea para saltar a ese momento, ajustar inicio/fin al instante actual, deshacer/rehacer, buscar y reemplazar. Las correcciones se guardan aparte y nunca sobrescriben el resultado automático.
- **Solo vídeo o audio**: descarga o convierte sin transcribir, en MP4, MKV, MOV, WebM, MP3, M4A o WAV; se copia sin recodificar siempre que el formato lo admite.
- **Recorte**: quédate con un tramo (desde/hasta al crear el trabajo, o marcando entrada y salida mientras ves el vídeo). Con enlaces, se descarga solo ese tramo.
- **Documentos e informes (opcionales, cada uno por separado)**, en Word y/o PDF, con o sin minutos:
  - *Transcripción completa* (y la de cada traducción), en párrafos legibles.
  - *Resumen*: resumen ejecutivo, puntos clave y citas con su minuto.
  - *Informe con capturas*: lo que se dijo junto a cada diapositiva, gráfico o pantalla.
  - *Guía paso a paso* para tutoriales y demostraciones de programas.
  - *Capturas como imágenes*: un JPG por cada imagen distinta (las repetidas se descartan).

  Se generan con Ollama en local (`gemma3:4b` también «ve» las capturas). Las citas se comprueban contra la transcripción (si no son literales pasan a paráfrasis) y las cifras contra el audio y las capturas (si no aparecen, se marcan «cifra no verificada»). Cambiar el formato o los minutos vuelve a maquetar sin volver a llamar al modelo.
- **Interfaz en castellano, catalán o inglés** (Ajustes › General › Idioma de la interfaz).
- **Tres módulos**: al abrir eliges «Vídeos y audio», «Libros EPUB» o «Podcasts»; cada uno se cambia desde la barra superior.
- **Podcasts (v0.9)**: pega el enlace de un canal de iVoox (o la dirección de cualquier RSS de podcast), marca los episodios y la app los descarga y transcribe en segundo plano con Whisper (modelo `small` por defecto, más rápido para episodios largos). Después escribes una palabra o frase y ves en qué podcast, episodio y minuto se dijo; doble clic para escucharlo desde ese punto. Solo episodios públicos (los de pago no salen en el RSS). Por defecto el mp3 se borra tras indexar y se escucha en línea. Todo el índice es local (SQLite en `workspace\podcasts`).
- **Traducción de libros EPUB**: en el módulo Libros pulsa «Traducir un libro…» (o arrastra un `.epub`), elige el idioma y obtienes otro EPUB traducido con el mismo formato: capítulos, índice, estilos, imágenes, cursivas y enlaces. Usa los modelos que ya tienes (Aina para el catalán, OPUS-MT de inglés a castellano, el modelo de Ollama para el resto), en local. Se puede cancelar y reanudar: cada párrafo traducido se guarda al momento. No admite libros con DRM.
- **Traducción al catalán con Aina**: para el catalán se usa un traductor especializado del Projecte Aina (Generalitat y BSC), en local, más fiel y rápido que Gemma. Se descarga una vez en *Ajustes › Traducción* (unos 1,9 GB por par de idiomas: inglés, castellano, francés, alemán, italiano o portugués → catalán). En el Editor, «Otra traducción…» compara las frases elegidas con el otro motor y deja quedarse con la mejor.
- **Revisión del informe** (pestaña *Informe*): marca qué capturas salen, añade un fotograma desde el Editor («Capturar fotograma») y corrige título, resumen, apartados y puntos antes de crear el Word/PDF. Tus textos se guardan aparte y no se pierden al volver a crear los documentos.
- **Hablantes**: identifica quién habla (en local, con número de personas automático o fijo), pon nombres y corrige frases en el Editor; los nombres aparecen en TXT, JSON y Word/PDF y, si quieres, en los subtítulos.
- **Vocabulario y glosario por trabajo**: nombres y siglas que Whisper debe escribir bien, y un glosario de traducción propio del trabajo que se suma al general.
- **Control de trabajos**: cambiar idiomas, modelo o vídeo de un trabajo existente, rehacer una etapa concreta y reanudar la cola automáticamente al abrir.
- **Exportación**: TXT limpio, SRT, VTT y JSON con tiempos; vídeo **sin subtítulos**, con **pistas seleccionables** (sin recodificar) y/o con **subtítulos incrustados** (estilo configurable), en el formato elegido.
- **Cola de trabajos** no bloqueante, con progreso, tiempo transcurrido, registro por trabajo, cancelación y errores explicados.
- **Reutilización**: cada etapa guarda su resultado; al reprocesar solo se repite lo que ha cambiado (añadir un idioma no vuelve a transcribir; cambiar el estilo no vuelve a traducir).
- **Diagnóstico** de FFmpeg, yt-dlp, Deno, Whisper y Ollama, con indicaciones para resolver cada problema.

## Instalación en Windows

### Con el instalador (recomendado)

1. Descarga `MediaIntelligenceStudio-Setup-0.7.0.exe` (ver más abajo de dónde sale) y ábrelo. Se instala para tu usuario, sin permisos de administrador, en `%LOCALAPPDATA%\Programs\Media Intelligence Studio`, con acceso en el menú Inicio y, si quieres, en el Escritorio.
2. La primera vez, si encuentra tu copia anterior (p. ej. `D:\Whisper\MediaIntelligenceStudio`), te ofrece **seguir usando sus trabajos y ajustes**. No mueve ni borra nada de esa carpeta.
3. Lleva incluidos Python, faster-whisper, la identificación de hablantes, yt-dlp, Deno y los diccionarios. Sigue usando lo que ya tienes: Ollama (con `gemma3:4b`), FFmpeg y, si no descargas el modelo rápido, el Whisper de `D:\Whisper\.venv`.
4. **Actualizar**: *Ajustes › General › Buscar actualizaciones* descarga la versión nueva, comprueba su suma SHA-256, la instala y vuelve a abrir la aplicación. yt-dlp se actualiza aparte en *Ajustes › Herramientas*.
5. **Desinstalar**: como cualquier programa (*Configuración › Aplicaciones*). Tus ajustes (`%LOCALAPPDATA%\MediaIntelligenceStudio`) y trabajos (por defecto `C:\Users\<tú>\Media Intelligence Studio`) se conservan.

**De dónde sale el instalador.** Cada vez que se sube código a una rama `dev/…`, GitHub lo compila en un Windows limpio, lo instala en silencio, comprueba que arranca, transcribe con faster-whisper y se desinstala bien (*Actions › Instalador de Windows*). El resultado se descarga en esa ejecución, en *Artifacts*. Para que «Buscar actualizaciones» lo encuentre, hay que **publicar una versión** (etiqueta `v0.5.0`: el flujo deja un borrador con el instalador y su `.sha256` para que lo publiques tú). Como el repositorio es privado, la aplicación necesita además un *token* de GitHub de solo lectura (*Contents: Read*), que se guarda en el Administrador de credenciales de Windows.

### Desde el código (copia portátil, como hasta la v0.4)

Requisitos previos (ya los tienes en `D:\Whisper`): Python 3.10–3.13, FFmpeg, el entorno de Whisper y Ollama con `gemma3:4b`.

1. Descarga el código en `D:\Whisper\MediaIntelligenceStudio`:
   - con Git: `git clone -b dev/v0.7 https://github.com/giromunt/media-intelligence-studio D:\Whisper\MediaIntelligenceStudio`
   - o sin Git: en GitHub, botón **Code › Download ZIP** de la rama `dev/v0.7`, y descomprime el contenido en esa carpeta.
2. Haz doble clic en **`Instalar.bat`**. Crea un entorno aislado `.venv` dentro de la carpeta, instala PySide6, yt-dlp, Deno, faster-whisper, el corrector ortográfico y lo necesario para Word, descarga los diccionarios (unos 10 MB, de LibreOffice), **pregunta** si quieres descargar el modelo rápido de Whisper (unos 1,5 GB desde huggingface.co; puedes hacerlo después en Ajustes › Whisper), crea accesos directos y muestra un diagnóstico.
3. Abre **Media Intelligence Studio** desde el Escritorio (no aparece ninguna consola).

Otros archivos útiles: `Iniciar.bat` (abre la aplicación) y `Actualizar.bat` (descarga la última versión del código si usas Git, instala las dependencias nuevas, actualiza yt-dlp —conviene renovarlo cuando YouTube cambia— y ofrece descargar el modelo rápido si aún no lo tienes).

La instalación no modifica nada fuera de su carpeta. `D:\Whisper` se usa en solo lectura: la aplicación busca allí FFmpeg y usa `D:\Whisper\.venv` para ejecutar Whisper.

### Primer uso

1. Pulsa el botón de estado de herramientas (arriba a la derecha). Si algo aparece en rojo, sigue la indicación; lo más habitual es ajustar en **Ajustes › Whisper** la carpeta del modelo `medium` o en **Ajustes › Herramientas** la ruta de `ffmpeg.exe`.
2. Pega un enlace o arrastra un vídeo, elige el idioma del audio (recomendado en catalán/castellano), los idiomas destino y los resultados, y pulsa **Añadir a la cola**.
3. Al terminar, revisa en la pestaña **Editor**: reproduce el vídeo, haz clic en una línea para ir a ese momento, corrige con doble clic, **Guardar correcciones** (Ctrl+S) y **Regenerar archivos**. Las líneas resaltadas en amarillo están marcadas para revisar (cifras distintas, ortografía). **Abrir carpeta** muestra los resultados.

## Dónde se guarda todo

En la versión instalada, `data\` es `%LOCALAPPDATA%\MediaIntelligenceStudio` y la carpeta de trabajo, la que elijas en *Ajustes › General*. En la copia portátil:

```
MediaIntelligenceStudio\
  data\settings.json, data\logs\       ajustes y registros (no se suben a Git)
  workspace\jobs\<id>\
      manifest.json                    estado, parámetros, versiones de motores
      job.log                          registro legible del trabajo
      source\                          descargas (los archivos locales se usan en su sitio)
      work\                            audio.wav, transcript.json, translations\, *.edited.json
      work\captures\, work\analysis\    capturas, selección, análisis y textos revisados (report.edited.json)
      work\speakers.json              hablantes: turnos, nombres y cambios manuales
      outputs\                         TXT, SRT, VTT, JSON, vídeos, .docx/.pdf, capturas\
  data\models\faster-whisper\         modelo rápido de Whisper (si lo descargas)
  data\models\speakers\               modelos de hablantes (si los descargas)
  data\models\translation\            traductores Aina (si los descargas)
  workspace\papelera\                  trabajos quitados de la lista (recuperables)
```

## Privacidad

- La transcripción, la traducción, la descripción de capturas y los resúmenes se ejecutan en local. La aplicación **rechaza** cualquier dirección de IA que no sea de este equipo (`localhost`), antes de abrir la conexión; hay una prueba automática que lo verifica.
- Conexiones externas que sí hace, siempre por acción del usuario: descargar el vídeo que pides (yt-dlp), los diccionarios ortográficos durante la instalación o actualización (github.com/LibreOffice) el modelo rápido de faster-whisper (huggingface.co) los modelos de hablantes (github.com/k2-fsa) y los traductores Aina (huggingface.co) solo cuando pulsas «Descargar» y lo confirmas, la consulta de actualizaciones (github.com) solo si la pides o la activas, y, solo si lo activas en Ajustes, modelos de Whisper que falten. Ninguna de ellas envía tus vídeos, audios o textos.
- No se implementan mecanismos para eludir DRM. Las cookies del navegador (opcionales) solo sirven para contenido al que ya tienes acceso.

## Desarrollo

```bat
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python -m mis.cli diagnose
.venv\Scripts\python -m mis.cli process "D:\videos\charla.mp4" --lang es --to en --video both
.venv\Scripts\python -m mis.cli process https://youtu.be/xxxx --mode media --format mp4 --start 12:30 --end 14:05
.venv\Scripts\python -m mis.cli process "D:\videos\clase.mp4" --lang es --docs summary report --doc-formats docx pdf --captures
.venv\Scripts\python -m mis.cli fw-download --model medium
.venv\Scripts\python -m mis.cli nmt-download en-ca
.venv\Scripts\python -m mis.cli book "D:\libros\novela.epub" --to ca
pyinstaller packaging\mis.spec --noconfirm   :: versión empaquetada en dist\MediaIntelligenceStudio
iscc /DMyAppVersion=0.5.0 packaging\installer.iss
```

Las pruebas usan FFmpeg real (vídeos generados con nombres con espacios, acentos y comillas), el *worker* real de Whisper con paquetes `whisper` y `faster_whisper` simulados, un servidor Ollama simulado en `localhost` (texto e imágenes) y una presentación sintética para la detección de capturas.
