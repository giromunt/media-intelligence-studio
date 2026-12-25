# Estado de implementación — v0.11

Estados: **probado** (ejecutado con éxito en el entorno de desarrollo), **parcial**, **pendiente**, **bloqueado**, **validar en Windows** (implementado y probado en Linux, falta comprobarlo en el equipo real).

Entorno de desarrollo usado para las pruebas (v0.1–v0.3: 4–5 nov 2026; v0.4 y v0.5: 6 nov 2026): Linux, Python 3.13, FFmpeg 6.1.1 con libass, PySide6 6.12 (`QT_QPA_PLATFORM=offscreen`), yt-dlp 2026.10.26, Deno 2.9.8, faster-whisper 1.2.1, python-docx 1.2.0, numpy 2.5.3, sherpa-onnx 2.0.1, PyInstaller 6.16.0. Sin acceso a YouTube/X ni a huggingface.co, sin modelos de Whisper reales y sin Ollama: esas piezas se han probado con dobles (ver abajo).

## Resultado de la suite

`python -m pytest` → **175 pruebas superadas y 1 omitida** (≈65 s, 6 nov 2026). La omitida usa los modelos reales de hablantes: se ha ejecutado aparte con `MIS_REAL_SPEAKER_TEST` y ha pasado (4 voces detectadas de 4 en el audio de ejemplo de sherpa-onnx).

**Windows (GitHub Actions, windows-latest, Python 3.12, 6 nov 2026):** 174 superadas, 2 omitidas (modelos reales). Además, la compilación instala el programa en silencio y comprueba que arranca (`selftest`). Después descarga el modelo `tiny` de faster-whisper y transcribe con él dentro de la app instalada, ejecuta el diagnóstico y desinstala. Todo correcto; instalador de unos 165 MB. Las ejecuciones en Windows detectaron 3 problemas, ya corregidos: dos pruebas no eran compatibles con Windows; la ventana principal pedía más ancho del que hay en una pantalla de 1280 px con las fuentes de Windows; y la prueba de instalación esperaba a la app abierta por el instalador.

| Archivo | Qué cubre |
|---|---|
| `test_subtitles.py` | SRT/VTT (BOM, CP-1252, etiquetas, VTT de YouTube con duplicados), normalización, reparto de líneas, división de segmentos, TXT |
| `test_core.py` | nombres de archivo válidos en Windows, ajustes, política de red local, procesos sin shell, cancelación |
| `test_engines.py` | FFmpeg real (análisis, audio, incrustación, MP4/MKV con pistas), yt-dlp (progreso, errores, yt-dlp simulado), **worker real de Whisper** con paquete `whisper` simulado (directo, reanudación, modelo ausente, memoria, cancelación), traducción con **servidor Ollama simulado** (lotes, contexto, glosario, recuperación de respuestas incompletas) |
| `test_pipeline.py` | trabajos de extremo a extremo, reutilización de etapas, correcciones, VTT existente, solo audio, fallos comunes, cancelar y reanudar |
| `test_ui.py` | ventana principal, diálogos, cola con dos trabajos secuenciales, edición y guardado, recuperación tras cierre |
| `test_cli.py` | procesamiento sin interfaz |
| `test_spelling.py` | revisión ortográfica: detección, corrección dirigida, marca con sugerencia; **diccionarios reales de LibreOffice** (es, ca) con el caso «amenándolo» |
| `test_ui_layout.py` | ventanas y diálogos caben en pantallas de 1280×680 (1080p al 150 %), 1097×590 (175 %) y 1366×728; las filas de botones se reparten en varias líneas |
| `test_v03.py` | modo «solo vídeo o audio» en los 7 formatos (códecs verificados con ffprobe), copia sin recodificar, recorte exacto y rápido, recorte fuera de rango, recorte con transcripción, cambiar/quitar recorte reutilizando la descarga, descarga de solo un tramo con yt-dlp, migración de manifiestos antiguos, diálogo, marcas de entrada/salida en el editor de extremo a extremo, CLI |
| `test_v02.py` | miniaturas, rehacer etapas, tiempos sin retraducir, editor (deshacer, reemplazar, Inicio/Fin = ahora, ±0,1 s, clic para saltar), reproductor con vídeo real, cola reanudada tras cerrar, logo, vista previa de estilo |
| `test_scenes.py` | detección de capturas en una presentación sintética real (FFmpeg): diapositivas distintas, repetición descartada, diapositiva construida en dos pasos (se captura la completa), fundido a negro ignorado, sensibilidad, cancelación |
| `test_v04.py` | documentos opcionales de extremo a extremo (ninguno por defecto; solo transcripción sin IA; con/sin minutos; resumen Word+PDF; informe con capturas y visión; guía; capturas descartadas por irrelevantes; modelo sin visión; modelo de análisis ausente; transcripciones de traducciones; recorte con minutos del original), verificación de citas y cifras, re-maquetado sin llamadas al modelo, PDF generado desde el hilo de la cola, selección y descarga de faster-whisper (paquete simulado, carga sin conexión), tiempo restante e historial de velocidad, diálogo de documentos, barra de etapas |
| `test_v05.py` | revisión del informe (quitar captura sin llamar al modelo, textos revisados usados y conservados, rehacer el análisis aparta los retoques, fotograma manual vuelve a analizar, panel de la pestaña Informe, incluir una captura descartada por la IA), hablantes (asignación por solapamiento, de extremo a extremo con sherpa-onnx simulado en TXT/SRT/JSON/Word, nombres y cambios manuales sin reidentificar, modelos ausentes, descarga verificada que extrae solo el modelo), vocabulario para Whisper, glosario del trabajo, huella de transcripción compatible, posición de subtítulos, versión instalada (procesos con `mis-worker`, datos fuera del programa, modo portátil), migración desde la copia portátil, actualizaciones (consulta, descarga verificada, suma incorrecta, repositorio privado), actualización de yt-dlp verificada |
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
| Whisper: faster-whisper | **v0.4**: selección, descarga y worker probados con paquete simulado · **validar en Windows** con el modelo real (velocidad y calidad) |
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
| Capturas, análisis visual, informes DOCX/PDF | **v0.4** (ver abajo) |

## Novedades v0.11

| Función | Estado | Notas |
|---|---|---|
| Pausa global («Pausar / Reanudar» en la barra superior) | probado en Linux (SIGSTOP) · validar en Windows | `core/pause.py`. Congela los procesos hijo en marcha con su árbol (Windows: NtSuspendProcess, descendientes por Toolhelp32 y hora de creación) y las colas no empiezan nada nuevo. Descargas y resúmenes esperan en el siguiente punto seguro |
| Al abrir, buscar episodios nuevos y actualizar cifras | probado (offscreen) | 6 s después de abrir, en segundo plano. Opción para ponerlos en cola automáticamente (desactivada por defecto) |
| Escuchas, «me gusta» y comentarios de iVoox | probado con HTML real de iVoox (dic. 2026) | se leen de las páginas del canal (cifras redondeadas como en la web: 8,7k). Columnas ordenables. Si la web cambia, el RSS sigue funcionando |

| Tamaño del mp3 (columna) y conservar el mp3 por episodio (0.11.1) | probado (offscreen) | tamaño del `enclosure length` del RSS, o estimado a 128 kbps («~») para los episodios sacados de la web. Menú contextual: conservar (si ya está indexado se descarga ahora), mostrar en la carpeta y borrar. Se guarda en `Documentos\\Media Intelligence Studio\\Podcasts\\<podcast>\\Audio` |

**Comprobado en el PC (0.11.0, 17 dic 2026):** al abrir encontró 1 episodio nuevo en TDC y 1 en Triángulo Inofensivo, columnas de escuchas y «me gusta» con orden numérico (TDC 256: 51,5k escuchas). La pausa congeló la transcripción (CPU total 27 %). No se llegó a comprobar «Reanudar» en el PC porque el usuario tomó el ratón.

| Descargas cortadas, transcripciones incompletas y «Volver a transcribir» (0.11.2) | probado (dobles) · validar en el PC | Caso real: TDC 191 (3 h 22 min) quedó indexado con 12 min porque iVoox cortó la descarga sin error y el archivo corto se aceptó (FFmpeg extrajo el audio en 1 s). Ahora la descarga comprueba los bytes y reanuda con `Range` (4 intentos), el indexador compara la duración real con la del RSS y vuelve a descargar, los episodios con transcripción < 90 % de la duración salen como «Incompleta» y se pueden marcar para rehacer, y hay «Volver a transcribir…» en el menú del episodio |

| Enlace de escucha de iVoox en lugar del del RSS (0.11.3) | comprobado en el navegador del PC | Causa real del 191/192: el enlace del RSS (`…_mf_<id>_feed_1.mp3`) redirige a Triton Digital (anuncios), que entrega un mp3 de 12 MB / 12:37 con `Content-Length` coherente. `https://www.ivoox.com/listen_mn_<id>_1.mp3` va al CDN de iVoox y da el archivo entero (193.942.328 bytes, 3:22:01). Se prueba primero ese y, si falla o sale corto, el del RSS. También para escuchar en línea |
| Archivo completo de iVoox aunque el RSS no llegue a 250 (0.11.4) | pruebas automáticas · pendiente en el PC | El tope del RSS cambia por canal: Coffee Break da 100 de 896 (45 páginas en iVoox), L'Arrabassada 65 de 84. Antes solo se miraban las páginas del canal si el RSS traía 250. Ahora se compara siempre con el listado de iVoox (que ya se leía para escuchas y «me gusta») y se añade lo que falta; si no falta nada no se lee ninguna página de episodio |
| RTVE por páginas (0.11.4) | pruebas automáticas · pendiente en el PC | Documentos RNE viene del RSS de la API de RTVE, que da 20 audios. Admite `?page=N&size=60` (comprobado en el navegador del PC: 883 audios, 15 páginas). Se lee una vez al añadir el canal o en la primera revisión; luego basta el RSS normal |
| Solo descargar el mp3 (0.12.0) | pruebas automáticas · pendiente en el PC | Botón «Solo descargar el mp3» (episodios marcados) y opción del menú contextual (uno o varios seleccionados). Descarga uno detrás de otro, con progreso, «Detener» y pausa; misma comprobación de mp3 entero que al indexar (enlace de escucha de iVoox primero, se descarta un archivo cortado). El estado del episodio no cambia: si después se indexa, aprovecha el mp3 y lo conserva |
| Carpeta de mp3 propia (0.12.0) | pruebas automáticas · pendiente en el PC | Ajustes › Whisper › «Carpeta de los mp3 de podcasts» (p. ej. `\\NAS\Podcasts`): `<carpeta>\<podcast>\<episodio>.mp3`. Vacía = «Audio» junto a las transcripciones, como antes |
| Cierre de procesos en Windows (0.12.0) | pruebas automáticas (CI Windows) | `taskkill /T /F` podía fallar sin avisar y dejar ffmpeg vivo: `test_detection_can_be_cancelled` se quedaba colgada en la lectura de stderr (CI de 0.11.3 y 0.11.4). Ahora, si sigue vivo a los 3 s, `TerminateProcess` directo. Además, el ffmpeg del CI es un «shim» de Chocolatey que lanza el real como hijo: aunque se cierre el shim, el hijo puede mantener abierta la tubería. La salida restante se lee con límite de tiempo (`read_rest`). Límite de 4 min por prueba en el CI |

Pruebas: `tests/test_v011.py` (9), `tests/test_v012.py` (6). Suite completa en Linux: 257 superadas, 2 omitidas. Suite completa en Linux: 249 superadas, 2 omitidas.

## Novedades v0.10 (risas y resúmenes de podcasts)

| Función | Estado | Notas |
|---|---|---|
| Detección de risas con YAMNet (Google, Apache 2.0) en ONNX Runtime | probado con dobles · CI convierte y compara con TensorFlow · validar en Windows | `engines/laughs.py`, `worker/laugh_worker.py`. El modelo se convierte en la CI (`packaging/build_yamnet.py`) y va dentro del instalador: no se descarga nada en el PC. Se analiza el mismo WAV de Whisper antes de borrar el audio |
| Curva de risas por minuto y momentos con más risas (separados 90 s, sin la música) | probado | clic en la curva o en el minuto para escuchar |
| Resumen con Ollama: participantes, resumen breve y extenso, temas con minuto | probado con dobles · validar con Ollama real | por bloques de 10 min y un paso final con el título y la descripción del RSS. Si Ollama falla el episodio sigue indexado y se puede completar después |
| Completar episodios ya indexados (sin repetir Whisper) | probado | «Marcar los que les falta resumen o risas». Las risas vuelven a descargar el audio un momento |
| Resúmenes en el buscador y en la cabecera del TXT | probado | |

**Primer episodio real (TDC 24, 2 h 19 min, 0.10.0, 13 dic 2026):** risas + resumen en ~18 min tras Whisper (66 min). Problemas: (1) ningún momento de risa (curva casi a cero). La calibración de la CI con risas reales de ESC-50 mostró que una risa por debajo de la voz da 0,02–0,13 por marco y la voz sola < 0,01, así que el umbral de 0,12 sobre la media era demasiado alto. Corregido en 0.10.1 (umbral 0,02 por marco y suma en ventana de 6 s, marcos guardados para reanalizar). (2) Resumen con 64 «participantes» (incluidos mencionados y marcas) y 70 temas genéricos. Corregido en 0.10.1 (solo quien habla, máx. 6, «mencionados» aparte, 5–12 temas concretos, autor del canal en el contexto). Los análisis antiguos se marcan para rehacer.

**Comprobación 0.10.1/0.10.2 en el PC (13 dic 2026, TDC 24):** risas rehechas en ~30 s (volviendo a descargar el mp3): 3 momentos (min 14:42, 17:01, 2:15:46), máximo por marco 0,245, curva visible en la ficha. Resumen v3 (gemma3:4b, ~14 min): participantes = solo el invitado del título (Noel Ceballos), 10 mencionados, 14 temas uno por bloque de 0 a 130 min, resumen breve y extenso que recorren todo el episodio. Sigue habiendo nombres mal oídos entre los mencionados (límite del modelo de 4B y de la transcripción). La cola se reanudó en el 23 desde el 41 % (transcripción parcial).

Pruebas: `tests/test_v010.py` (13). Suite completa en Linux: 242 superadas, 2 omitidas. Suite completa en Linux: 237 superadas, 2 omitidas.

## Novedades v0.9 (módulo de podcasts)

| Función | Estado | Notas |
|---|---|---|
| Añadir canal por enlace de iVoox (página, enlace corto `go.ivoox.com`) o RSS directo | probado con dobles · validar en Windows | `mis/podcasts/feeds.py`. El sandbox no llega a iVoox: la lectura real del RSS se comprueba en el PC |
| Lista de episodios con fecha, duración y estado; marcar los N más recientes; estimación de tiempo | probado (offscreen) | estimación orientativa por modelo (small ≈ 0,45 h por hora de audio en CPU) |
| Cola de indexado en segundo plano: descarga → WAV 16 kHz → Whisper (idioma del RSS) → fragmentos | probado con dobles · validar en Windows | `mis/podcasts/indexer.py`, `queue.py`. Espera si la cola de vídeos trabaja. Reanuda al abrir. Reutiliza la transcripción guardada |
| Buscador (SQLite FTS5): sin acentos ni mayúsculas, frase exacta, prefijo, excluir | probado | fragmentos de ~30 s, resultados agrupados por episodio con el minuto |
| Escuchar desde el minuto (archivo local o en línea si el mp3 se borró) | parcial · validar en Windows | QtMultimedia |
| Transcripción de cada episodio en TXT (`Documentos\\Media Intelligence Studio\\Podcasts\\<podcast>\\Transcripciones\\<episodio>.txt`) | probado en Windows (0.9.1) | párrafos de ~30 s con su minuto, UTF-8 con BOM y CRLF. Se crean también para los ya indexados. Carpeta configurable |
| Episodios antiguos de iVoox fuera del RSS (el RSS público solo lleva los 250 últimos) | probado con dobles · validar en Windows (0.9.2) | se recorren las páginas del canal (20 por página) y la página de cada episodio que falta (título, fecha, duración). Audio en `…_mf_<id>_feed_1.mp3`, comprobado que redirige al CDN. Se hace una sola vez por canal |
| Búsqueda por tema (semántica, con embeddings de Ollama) | pendiente | siguiente entrega |

Pruebas: `tests/test_v09.py` (7). Suite completa en Linux: 227 superadas, 2 omitidas. CI en Windows (pruebas, sincronía e instalador): correcto.

**Prueba en el PC del usuario (11 dic 2026, instalador 0.9.0):** enlace corto `go.ivoox.com/sq/320674` → «Los Aristócratas», 121 episodios con fecha y duración. Episodio 113 (59:47) descargado e indexado con `small` en unos 19 min (0,32 h por hora de audio, la estimación decía 27 min), tras descargar el modelo (485 MB, con aviso previo). Búsqueda `"angel codon"` encuentra «Ángel Codón» en 0:26 y 0:57. Doble clic reproduce en línea desde 0:54. Detectado: Whisper escribió «Victor Uniz» por «Víctor Olid» → desde 505e396 se pasan el título y el autor del canal como vocabulario (pendiente de comprobar en el PC).

## Novedades v0.7

Petición del usuario (16 nov 2026): traducir libros EPUB completos en local, devolviendo el EPUB con el mismo formato, con los modelos ya instalados.

| Función | Estado |
|---|---|
| Leer el EPUB, extraer párrafos/títulos/índice y volver a escribirlo sin tocar nada más | probado con libro sintético y con **2 libros reales** de dominio público (Moby-Dick, 213.000 palabras; Children's Literature, 55.000): mismo número de unidades, XML bien formado, resto de archivos idéntico |
| Cursivas, negritas, enlaces, saltos de línea e imágenes dentro del párrafo | probado (marcas conservadas por el modelo; recolocación si las pierde) · con formato anidado recolocado se conserva solo el exterior |
| Traducción con el modelo de Ollama (párrafos con contexto y glosario) | probado con Ollama simulado · **validar** calidad y tiempo reales con `gemma3:4b` (estimación: ~10.000 palabras/hora en CPU, sin medir) |
| Traducción con Aina (inglés y otros → catalán) | probado con modelo simulado; **modelo real en la CI de Windows**: libro de 54.733 palabras traducido en 12,2 min (75 palabras/s), 1.084 párrafos, 0 sin traducir, XML válido |
| Reanudar tras cancelar o apagar; textos repetidos una sola vez | probado |
| Comillas de diálogo con Aina | la primera prueba real mostró que Aina **pierde las comillas** de los diálogos; ahora se reponen al principio y al final de cada frase · las comillas en mitad de una frase («—dijo ella—») pueden seguir faltando: **validar** |
| Libros con DRM: se rechazan con explicación | probado |
| Diálogo «Traducir libro», arrastrar EPUB, Opciones, pestañas adaptadas, portada como miniatura | probado en Linux · validar en Windows |
| `mis.cli book libro.epub --to ca` | implementado (misma función que el trabajo); sin prueba automática propia |
| Texto alternativo de imágenes (`alt`), texto dentro de SVG/imágenes, `<pre>`/código | **no se traducen** (limitación conocida) |
| Otros formatos (MOBI/AZW3, PDF) | no admitidos; conviértelos a EPUB con Calibre |

## Novedades v0.6

Petición del usuario (9 nov 2026): las traducciones al catalán eran mejorables; los vídeos suelen estar en inglés.

| Función | Estado |
|---|---|
| Traductor Aina inglés→catalán (y castellano, francés, alemán, italiano, portugués → catalán) con CTranslate2 | probado con modelo **real** en Windows (CI, ver muestra) y con simulado en el flujo completo |
| Agrupar subtítulos en frases y repartir la traducción | probado |
| Glosario con Aina (sustitución previa + comprobación y marca) | probado (lógica) · validar con términos reales |
| Motor por idioma en Ajustes › Traducción; descarga con consentimiento, revisión fijada y SHA-256 | probado (descarga real en CI: 10 s; simulada en pruebas) |
| «Otra traducción…» en el Editor: comparar con el otro motor y elegir | probado (diálogo y lógica) · validar en uso |
| Diagnóstico y `mis.cli nmt-download` | probado |

**Muestra real (CI en Windows, 12 subtítulos, 3,2 s incluida la carga del modelo):**

| Inglés | Catalán (Aina) |
|---|---|
| In case anyone is wondering what kind of senator James Talarico will be, | Per si algú es pregunta quina mena de senador serà James Talarico, |
| What is the fourth commandment? | Quin és el quart manament? |
| And we're scheduled to give this bill a final vote on what day of the week? | I està previst que votem aquest projecte de llei quin dia de la setmana? |
| I'm not gonna lie, the numbers this quarter were way better than we expected, | No mentiré, les xifres d'aquest trimestre van ser molt millors del que esperàvem, |
| You can't just walk in here and threaten him like that. | No pots entrar aquí i amenaçar-lo així. |

## Novedades v0.5

Alcance pedido por el usuario (6 nov 2026): revisar capturas e informe, hablantes y glosarios, e instalador .exe con actualización desde la app.

| Función | Estado |
|---|---|
| Pestaña Informe: marcar/desmarcar capturas; quitar solo re-maqueta | probado |
| «Capturar fotograma» en el Editor (captura manual, vuelve a analizar) | probado |
| Editar título, resumen ejecutivo, apartados, puntos y pasos; guardado aparte; «Volver al texto automático» | probado |
| Identificación de hablantes con sherpa-onnx (proceso aparte, número fijo o automático) | probado con modelos **reales** en Linux (audio de ejemplo, 4 voces) y con simulado en el flujo completo · **validar** con tus vídeos en castellano/catalán (calidad del agrupamiento automático) |
| Nombres de hablantes y cambio por frase en el Editor | probado (lógica); diálogo y menú: validar en Windows |
| «Nombre:» en TXT, JSON, Word/PDF de la transcripción y, opcional, en subtítulos y vídeos | probado |
| Descarga de modelos de hablantes con consentimiento, SHA-256 y extracción segura | probado (descarga real desde github.com hecha en el entorno de desarrollo) |
| Vocabulario del trabajo para Whisper (`initial_prompt`) | probado con Whisper simulado · validar efecto real |
| Glosario de traducción por trabajo (se suma al general) | probado |
| Subtítulos incrustados arriba o abajo | probado (estilo FFmpeg y vista previa) |
| Versión empaquetada (PyInstaller): app + `mis-worker` | probada en Linux (`selftest`, yt-dlp, hablantes con modelos reales) y en Windows por la CI (`selftest`, faster-whisper real) |
| Instalador Inno Setup por usuario, desinstalación que conserva datos | probado por la CI en Windows (instalación silenciosa, arranque, faster-whisper real con `tiny`, desinstalación) · **validar** la instalación con asistente en tu equipo |
| Primer arranque: reutilizar trabajos y ajustes de la copia portátil | probado (lógica) · validar en Windows |
| Buscar e instalar actualizaciones (GitHub Releases, SHA-256, token en el Administrador de credenciales) | probado con GitHub simulado · **bloqueado** hasta que se publique la primera versión (requiere tu autorización) y, con repositorio privado, un token |
| Actualizar yt-dlp desde la app (versión instalada) | probado con descarga simulada |
| Comprobación de actualizaciones al abrir | implementado, desactivado por defecto |

## Novedades v0.4

Alcance pedido por el usuario (5 nov 2026): (1) resumen e informe en Word/PDF con Gemma local, (2) capturas de diapositivas y gráficos junto a lo que se dijo, (3) transcripción más rápida con faster-whisper y tiempo restante, y logo «Voz a texto». Requisito expreso: cada documento es una opción independiente que se puede añadir o quitar. Parte del código de análisis procede de la rama `wip/analisis-multimodal`.

| Función | Estado |
|---|---|
| Opciones independientes: transcripción (+ traducciones), resumen, informe con capturas, guía paso a paso, capturas como imágenes; Word y/o PDF; con o sin minutos; idioma del resumen | probado |
| Quitar un documento lo retira de los resultados sin tocar subtítulos ni vídeos | probado |
| Detección de capturas (cambios de imagen, sin repetidas) | probado con vídeo sintético · **validar** con presentaciones y grabaciones de pantalla reales (ajustar sensibilidad) |
| Descripción de capturas con `gemma3:4b` (visión local) | probado con Ollama simulado (se comprueba que se envía el JPEG real) · **validar** calidad real de lectura de textos y cifras |
| Resumen / informe / guía por tramos con verificación de citas y cifras | probado con modelo simulado · **validar** calidad y tiempos reales con `gemma3:4b` en CPU |
| Word (python-docx) y PDF (Qt) con capturas numeradas y pie de figura | probado (archivos abiertos y comprobados en las pruebas) · **validar** aspecto en Word/visor de Windows |
| Cambiar formatos/minutos re-maqueta sin volver a llamar al modelo | probado |
| faster-whisper por defecto si su modelo está descargado; si no, openai-whisper como antes | probado con paquete simulado |
| Descarga del modelo rápido solo con consentimiento (Ajustes › Whisper, `Instalar.bat`/`Actualizar.bat`, `mis fw-download`), cancelable y atómica | probado con paquete simulado · **validar** descarga real (≈1,5 GB) |
| Tiempo restante por etapa, con estimación previa por velocidad histórica | probado (cálculo) · validar en uso real |
| Ajustes › Análisis (modelos, sensibilidad, intervalo, máximo) y diagnóstico de visión/modelo rápido | probado |
| Logo «Voz a texto», iconos regenerados, paleta índigo | probado en Linux · validar icono en Windows |
| Editor de selección de capturas (incluir/excluir manualmente) | **v0.5** (pestaña Informe) |
| Envío opcional a GPT u otros servicios externos | **pendiente** (requiere consentimiento por envío; no implementado) |

## Novedades v0.3

El usuario redefinió el alcance de la 0.3 (4 nov 2026): edición mínima y formatos antes que el análisis multimodal. El trabajo empezado de análisis multimodal (capturas, visión, informe) está guardado sin terminar en la rama `wip/analisis-multimodal`; `PROJECT_SPEC.md` no se ha modificado.

| Función | Estado |
|---|---|
| Modo «Solo vídeo o audio»: descargar/convertir sin transcribir ni subtitular | probado |
| Formato de salida: MP4, MKV, MOV, WebM, MP3, M4A, WAV; copia sin recodificar cuando el códec cabe | probado (FFmpeg real) |
| «Vídeo sin subtítulos» también en el modo subtítulos (junto a pistas e incrustados, combinables) | probado |
| Recorte desde/hasta en el diálogo, exacto (recodifica) o rápido (sin recodificar) | probado |
| Recorte visual en el editor: Entrada/Salida = ahora, tramo resaltado en la barra, Aplicar recorte | probado |
| Descargar solo el tramo con yt-dlp (`--download-sections`) | probado con yt-dlp simulado · validar con YouTube/X reales |
| Cambiar el recorte de un trabajo con subtítulos: retranscribe solo el tramo; las correcciones previas se apartan (.bak) | probado |
| Varios tramos o montaje de cortes | pendiente |

## Novedades v0.2

| Función | Estado |
|---|---|
| Revisión ortográfica de traducciones (Hunspell/LibreOffice) con corrección dirigida y sugerencias | probado (con el modelo simulado; diccionarios reales es/ca probados) · validar con `gemma3:4b` |
| Temperatura de traducción 0,1 (migración automática de ajustes) | probado |
| Logo e icono (ventana, barra de tareas, accesos directos) | probado en Linux · validar icono del acceso directo en Windows |
| Miniaturas de vídeo, cabecera con póster, barra superior con marca | probado |
| Reproductor integrado (QtMultimedia) con subtítulo superpuesto con el estilo de incrustación | probado con vídeo real (backend FFmpeg de Qt) · validar audio y reproducción en Windows |
| Editor sincronizado: clic para saltar, seguimiento, Inicio/Fin = ahora, ±0,1 s, deshacer/rehacer, buscar y reemplazar | probado |
| Los tiempos de las traducciones siguen a la transcripción; corregir tiempos no retraduce | probado |
| Opciones del trabajo editables y «Rehacer» por etapa | probado |
| Cola persistente: se reanuda sola al abrir | probado |
| Vista previa del estilo de subtítulos en Ajustes | probado |
| Glosarios por trabajo, estilos avanzados (posición, fuentes por idioma) | pendiente |
| Ejecutable empaquetado (PyInstaller) | **v0.5** |

## Problemas conocidos y riesgos

- **Tamaño**: instalador de unos 165 MB; instalado ocupa varios cientos de MB (Qt, CTranslate2, ONNX Runtime, PyAV y Deno). Es el precio de no depender de Python ni de `.bat`.
- **Hablantes en modo automático**: el agrupamiento puede juntar o separar voces (con el audio de ejemplo, el umbral por defecto 0,30 acierta; 0,40 junta voces). Indicar el número de personas es lo fiable; el umbral se ajusta en Ajustes › Hablantes.
- **Actualizaciones con repositorio privado**: GitHub no deja descargar versiones sin autenticación; hace falta un token de solo lectura. Si el repositorio fuera público, no haría falta.
- **SmartScreen**: el instalador no está firmado digitalmente; Windows puede mostrar «Windows protegió su PC» la primera vez (*Más información › Ejecutar de todas formas*). Firmarlo requiere un certificado de firma de código.

- **Corregido (6 nov 2026, prueba en Windows):** «Quitar de la lista» fallaba con *WinError 32* porque el reproductor integrado tenía abierto el vídeo del trabajo, y el traslado (copiar y borrar) dejaba la carpeta a medio borrar con una copia completa en la papelera. Ahora se suelta el vídeo antes, el traslado es todo o nada y los restos antiguos se apartan a `papelera\<id>-restos` al abrir. Pendiente de confirmar en Windows.

- **Tiempo del análisis en CPU** (estimación, no medida aún en el equipo real): con `gemma3:4b`, cada tramo de ~5.000 caracteres tarda del orden de 30–90 s y cada captura descrita 20–60 s. Un vídeo de una hora con 40 capturas puede llevar 30–60 min; «Describir las capturas con IA» se puede desactivar para ir más rápido.
- **Modelos pequeños**: el resumen puede omitir matices; por eso las citas y cifras se verifican y el informe lo indica. Los errores de interpretación no numéricos no se detectan automáticamente.
- **Capturas**: con vídeo de cámara (personas) casi no hay cambios estables y se generan pocas capturas; en vídeos con mucho movimiento pueden aparecer capturas poco útiles (la visión las descarta como no relevantes).
- La primera transcripción con faster-whisper tarda algo más (carga del modelo); la estimación previa del tiempo mejora tras el primer trabajo.

- **Corregido (5 nov 2026, prueba en Windows):** el diálogo «Nuevo trabajo / Opciones» no cabía en pantallas con escalado y los botones quedaban fuera de alcance; la ventana principal exigía 1427×952 px. Ahora todas las ventanas se ajustan a la pantalla disponible, los diálogos tienen desplazamiento con los botones siempre visibles, las filas de botones pasan a varias líneas y el panel del trabajo se desplaza si la ventana es baja.
- **Corregido:** cambiar de vídeo en el reproductor podía bloquear la aplicación de forma intermitente (pausa del primer fotograma dentro de la señal de estado de Qt).
- **Corregido:** al reanudar la cola tras cerrar, dos trabajos creados en el mismo segundo podían reanudarse en orden inverso.

- **WebM** recodifica a VP9 cuando el original no lo es: es lento en CPU (del orden de tiempo real o más).
- **Corte rápido**: el tramo empieza en el fotograma clave anterior al inicio pedido (puede adelantarse unos segundos); para precisión usar el corte exacto.

- **Corregido (4 nov 2026, primera prueba en Windows):** un trabajo de X se quedaba en «Preparando audio». Causa: en Windows, reemplazar `manifest.json` mientras la interfaz lo lee falla con «Acceso denegado»; el error se producía al iniciar la etapa de audio y otra vez al guardar el fallo, con lo que el estado final no llegaba al disco. Ahora escrituras y lecturas reintentan, el estado final se guarda con reintentos y la cola marca como error cualquier trabajo que termine de forma imprevista. Pendiente de confirmar en Windows.

- **Velocidad**: Whisper `medium` en CPU tarda aproximadamente 1–3 veces la duración del audio; `faster-whisper` (int8) suele ser varias veces más rápido. Cambiable en Ajustes › Whisper.
- **Calidad de `gemma3:4b`**: inventa palabras ocasionalmente (caso real: «amenándolo»). Desde v0.2 se detectan con diccionario y se corrigen o marcan; los errores de sentido (palabras que existen pero no corresponden) no se detectan automáticamente. Si se repiten, valorar `gemma3:12b` (más lento, ~8 GB de RAM).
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

### v0.4

8. `Actualizar.bat` → aceptar la descarga del modelo rápido (o hacerlo en Ajustes › Whisper). El diagnóstico debe mostrar «Transcripción rápida (faster-whisper)» en verde.
9. Transcribir el mismo vídeo de unos minutos que con v0.3 y comparar el tiempo; comprobar que aparece «quedan ~N min».
10. Con una presentación grabada (diapositivas), marcar **Resumen** e **Informe con capturas**, Word y PDF. Revisar: capturas sin repetidas, minutos correctos, citas literales, sección «Notas de verificación».
11. En el mismo trabajo, **Opciones…** → quitar el PDF y desmarcar «Mostrar los minutos» → debe terminar en segundos (sin volver a analizar).
12. Marcar solo **Transcripción completa** (sin subtítulos) → Word con el texto en párrafos.

### v0.5

13. Descargar el instalador desde *Actions › Instalador de Windows › Artifacts*, instalarlo y abrirlo: debe ofrecer los trabajos de la copia anterior.
14. Pestaña **Informe** de un trabajo con capturas: desmarcar una, corregir un punto, «Actualizar documentos» (segundos, sin IA). En el Editor, «Capturar fotograma» y volver a actualizar (esta vez sí analiza).
15. Ajustes › Hablantes › descargar modelos; crear un trabajo de una entrevista con «Identificar quién habla» y el número de personas; poner nombres en el Editor y «Regenerar archivos».
16. Vocabulario con un nombre que Whisper suela escribir mal; comprobar el resultado.
17. Ajustes › Herramientas › «Actualizar yt-dlp» y descargar un vídeo de YouTube.

## v0.7.1 — prueba real en el PC del usuario (17-11-2026)

- **probado** Instalador 0.7.1 sobre 0.7.0 en Windows 11 (por usuario, sin tocar `D:\Whisper`); la app ofrece seguir con la copia anterior y conserva sus 3 trabajos.
- **probado** Descarga y preparación de OPUS-MT desde Ajustes › Traducción en la app instalada (865 MB de descarga, unos 250 MB en disco). Con 0.7.0 fallaba al instante en este PC; corregido verificando HTTPS con los certificados de Windows (`mis/core/net.py`, truststore con certifi de reserva). La causa exacta no quedó registrada con 0.7.0 (ahora sí se registra).
- **probado** Libro EPUB corto (289 palabras, 24 párrafos) inglés → castellano con OPUS-MT: 4 s; formato, índice, cursivas y metadatos conservados.
- **probado (CI, Windows, CPU)** Libro real de 54.733 palabras con OPUS-MT: 19,5 min; subtítulos en→es correctos.
- **parcial** Calidad del castellano: fluida, pero en diálogos se pierden comillas interiores («“¿Le has preguntado…? sugirió»), se mezclan comillas rectas y tipográficas, queda algún espacio antes de coma y no hay coherencia de nombres/términos (Marta/Martha, «keeper» → «portero»). El glosario del libro mitiga lo último.
- **problemas conocidos** La app permite abrir dos instancias a la vez; el selector de «Importar archivos…» empieza en la carpeta del programa; la tanda «Pruebas en Windows» de CI se quedó colgada una vez (cancelada a los 30 min, sin diagnosticar).

## v0.7.2 — módulos, diálogos y una sola ventana (17-11-2026)

- **probado (pruebas automáticas)** Pantalla de inicio al abrir: tarjetas «Vídeos y audio» y «Libros EPUB». Cada módulo muestra solo sus trabajos y sus controles (en Libros, «Traducir un libro…»); se cambia con las pestañas de la barra superior y el logo vuelve al inicio. Un trabajo creado o soltado lleva a su módulo. La cola sigue en marcha en cualquier pantalla.
- **probado (pruebas automáticas)** Diálogos en libros con traductor especializado (Aina y OPUS-MT): el párrafo se parte en tramos «lo dicho / narración», se traduce cada tramo sin comillas y se reponen las del original; coma y punto tras la comilla de cierre en castellano y catalán; sin espacios antes de la puntuación. Limitaciones: no se tratan las comillas simples (‘…’) ni las citas anidadas (se traducen como antes); los tramos sueltos pierden algo de contexto.
- **probado (pruebas automáticas)** Una sola ventana: abrir la app por segunda vez muestra la que ya está abierta (`QLocalServer`).
- **probado (pruebas automáticas)** «Importar archivos…» empieza en la última carpeta usada o en Descargas.
- **pendiente** Coherencia de nombres y términos entre frases (Marta/Martha, «keeper»): solo con glosario. Ajustes tarda unos segundos en abrirse.
- **probado (PC del usuario, 17-11-2026 11:43)** Instalador 0.7.2: pantalla de inicio con los dos módulos y recuento de trabajos (3 vídeos, 1 libro); abrir la app otra vez no crea una segunda ventana; módulo Libros con «Traducir un libro…». EPUB de prueba retraducido con OPUS-MT en 4 s: todas las comillas de los diálogos en su sitio, coma tras la comilla de cierre y sin espacios sobrantes. Queda: algún tramo suelto pierde contexto («I have not» → «No tengo») y nombres incoherentes (Marta/Martha) sin glosario.
- **corregido** En los libros ya no aparece el recuadro «Transcripción en directo» mientras se traducen.

## v0.7.3 — la app se quedaba colgada con archivos en un NAS desconectado (24-11-2026)

- **causa (comprobada en el PC)** Los trabajos Classe3…Classe8 apuntan a `\\AriBenCanaan\HDD 4Tb 1\MM\…wav` (unidad Y:, desconectada). Al quitar un trabajo, la lista selecciona el siguiente y el reproductor intenta abrir su audio en el NAS: Windows deja la interfaz esperando a la red. En 0.7.2 también pasaba al arrancar (la pantalla de inicio cargaba por debajo el primer trabajo). `app.log` muestra seis arranques el 24-11 entre 05:26 y 05:40 sin ninguna otra línea; no hay informe de error de Windows (no se cerró: se quedó parada).
- **corregido** Las rutas de red se comprueban en un hilo con 1,5 s como máximo y la unidad que no responde se evita durante 60 s (`mis/core/reach.py`). Si el original de un trabajo de solo audio no está disponible, el reproductor usa la copia local `work/audio.wav`; si es un vídeo, muestra «El archivo está en una unidad de red que no responde (…)».
- **corregido** La pantalla de inicio no abre ningún trabajo (ni su vídeo) hasta entrar en un módulo.
- **corregido** Abrir la app con otra copia colgada ya no termina en silencio: la copia abierta contesta «ok»; si no contesta en 2,5 s se ofrece cerrarla (comprobando que el PID guardado sigue siendo la app) y arrancar de nuevo.
- **diagnóstico** Si la interfaz se queda parada más de 20 s, `logs/bloqueos.log` guarda dónde estaba cada hilo.
- **probado (pruebas automáticas)** 211 pruebas; detección de copia colgada con procesos reales.

## v0.8.0 — idioma de la interfaz: castellano, catalán o inglés (01-12-2026)

- **probado (pruebas automáticas)** Ajustes › General › «Idioma de la interfaz» (Castellano, Català, English). Se aplica al reiniciar; la app ofrece «Reiniciar ahora» y la cola se reanuda sola.
- Diseño: el texto castellano es la clave (`mis/i18n.py`, `tr("…")`); catálogos `mis/locales/en.json` y `ca.json` (≈920 textos). Los procesos auxiliares heredan el idioma (`MIS_LANG`). Los botones estándar de Qt usan su traducción (qtbase_ca / inglés nativo).
- Alcance: ventanas, diálogos, mensajes de error y avisos, estados y registro de los trabajos. No cambia: los documentos y subtítulos (siguen el idioma elegido en cada trabajo), las instrucciones internas a los modelos de IA ni el registro técnico (`app.log`).
- **probado (pruebas automáticas)** Todos los textos marcados tienen traducción en los dos catálogos y las traducciones conservan sus marcadores; recorrido automático de las ventanas principales en inglés sin textos en castellano.
- **pendiente** Revisión de estilo por una persona nativa (sobre todo catalán); algunos textos compuestos por trozos (p. ej. listas generadas) pueden quedar con concordancias mejorables.
- **probado (PC del usuario, 01-12-2026)** Instalador 0.8.0: Ajustes › General › Idioma → Català; cerrando y abriendo la app, la interfaz sale en catalán (inicio, Llibres, Configuració). Fallo encontrado: con «Reiniciar ahora» la copia nueva heredaba `MIS_LANG` del proceso anterior y seguía en castellano. **Corregido en 0.8.1** (la ventana principal lee siempre el idioma de los ajustes y el reinicio no pasa `MIS_LANG`). Se dejó el PC en castellano, como estaba.

## v0.8.2 — subtítulos sincronizados con la voz (04-12-2026)

- **causa (comprobada con el vídeo del usuario, 6:21, X)** Los tiempos de segmento de faster-whisper son aproximados: con habla continua el inicio de cada frase se pega al final de la anterior. En el primer minuto los subtítulos llegaban de media 2,5 s tarde (hasta 3,7 s). Audio y vídeo del original y del MKV generado empiezan a la vez (no era un desfase de pistas).
- **corregido** Tiempos por palabra (`word_timestamps`) en faster-whisper y openai-whisper; el segmento empieza en su primera palabra y los largos se parten por palabras con su tiempo real.
- **probado (PC del usuario)** Mismo vídeo retranscrito con 0.8.2: el inicio de los segmentos cae en el arranque de la voz (contraste de energía al inicio 1,0 dB → 7,2 dB); desaparece además una frase repetida que Whisper había inventado a los 29 s. Coste: la transcripción tarda más (5 min 31 s → 8 min 9 s con medium en CPU).
- **probado (CI)** `packaging/sync_check.py` con habla limpia: ambos métodos ≈0,22 s (esa prueba no reproduce el problema; queda como control de regresión).
- **pendiente** Detección de idioma: el vídeo (castellano) se detectó como catalán (0,97); los subtítulos están en castellano pero etiquetados «Català». Conviene indicar el idioma del audio en Opciones.

**Comprobación 0.9.1 en el PC (11 dic 2026):** la transcripción del episodio 113 cubre 00:00:00–01:00:26 (1.657 segmentos, 10.546 palabras, sin huecos de más de 67 s). El mp3 se borró tras indexar (carpeta `audio` vacía). Al abrir la 0.9.1 se creó `113 - Charla del maratón Vincent Finch.txt` (56.137 caracteres) y se abre con doble clic. Al final del episodio Whisper repite «INSELECTUAL» sobre la música de cierre.

## v0.13 (rama `dev/v0.13`): TranslateGemma y SalamandraTA para comparar con Aina

| Función | Estado | Notas |
|---|---|---|
| Comparación en la CI (12 subtítulos) | probado | Flujo aparte `translation-compare.yml` (solo cuando cambia la comparación o a mano). Ejecutor de GitHub, CPU de 4 núcleos: Aina 0,7 s; TranslateGemma 4B 41,9 s; SalamandraTA 43,6 s (llama.cpp) y 43,1 s (Ollama), sin contar la carga. SalamandraTA: el mismo GGUF v3 Q4_K_M da el mismo texto en Ollama que en llama.cpp (también con ChatML a mano) |
| Traductores de frase en Ollama (`engines/llmtrans.py`) | pruebas automáticas | Misma interfaz que `NMTTranslator`; `sentence_groups` + una petición por frase + `split_proportional` (común en `nmt.assemble`), temperatura 0, sin JSON. TranslateGemma con el formato de su ficha de Ollama; SalamandraTA con sus plantillas de frase y de terminología |
| Glosario | pruebas automáticas | TranslateGemma: como Aina (sustituir antes y comprobar después). SalamandraTA: «Required Terminology» / «Source Text» con los términos presentes en la frase, y comprobación después |
| Ajustes › Traducción | pruebas automáticas · pendiente en el PC | Dos opciones nuevas para el catalán; botón «Descargar» con tamaño, licencia, progreso y cancelar (API de Ollama, sin PowerShell). TranslateGemma 12B solo si el equipo tiene más de 16 GB (se mide con `GlobalMemoryStatusEx`) |
| Huellas | pruebas automáticas | `translate-llm` con motor, modelo y digest; Aina y Gemma sin cambios (comprobado en la prueba) |
| Libros y diagnóstico | pruebas automáticas | Los libros siguen con Aina o Gemma aunque se elija un motor nuevo; el diagnóstico informa del motor elegido y de si está en Ollama |
| Editor › «Otra traducción…» con varios motores | pruebas automáticas · pendiente en el PC | Se marcan los motores; una columna por motor con el tiempo sin la carga y CPU/GPU (aviso de `OLLAMA_IGPU_ENABLE=1` si un modelo de Ollama corre en CPU); una elección por fila, se aplica como edición con deshacer; de uno en uno, descargando cada modelo de la memoria |
| Descarga real de los modelos en Windows | pendiente | Probado contra un Ollama simulado; la descarga de 3,3 GB / 4,9 GB / 8,1 GB no se ha hecho en el PC |

