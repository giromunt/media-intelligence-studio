# Media Intelligence Studio — Especificación funcional

**Proyecto:** Media Intelligence Studio  
**Repositorio:** https://github.com/giromunt/media-intelligence-studio  
**Plataforma objetivo:** Windows 10/11, aplicación de escritorio  
**Idioma de la interfaz por defecto:** castellano (España); arquitectura preparada para internacionalización  
**Estado:** especificación inicial, sujeta a decisiones técnicas justificadas y validación funcional.

## 1. Visión y objetivo

Desarrollar una aplicación de escritorio profesional para importar y, cuando sea posible y esté permitido, descargar vídeos; transcribir audio; traducir subtítulos a idiomas elegidos por el usuario; editar y sincronizar subtítulos; exportarlos como archivos externos o integrados en vídeo; y analizar conjuntamente voz, texto y contenido visual (diapositivas, tablas, gráficos, demostraciones de software), produciendo resúmenes y guías ilustradas.

**Principio rector:** un flujo único y comprensible para el usuario, con motores reutilizables que trabajan localmente por defecto. No entregar solo una maqueta ni un envoltorio de comandos: las funciones deben ejecutarse y verificarse de extremo a extremo.

## 2. Entorno y restricciones conocidas

- Windows, procesador AMD Ryzen 7, **16 GB RAM**, **sin GPU dedicada**. Debe funcionar por CPU, sin depender de CUDA.
- Instalación existente en `D:\Whisper`: entorno virtual `.venv`, Whisper (modelo `medium`), FFmpeg, transcripciones, capturas, scripts anteriores y materiales de trabajo. Hay Ollama con `gemma3:4b`; yt-dlp se ha usado anteriormente. **La disponibilidad y versiones deben comprobarse, no suponerse.**
- El código nuevo vivirá en `D:\Whisper\MediaIntelligenceStudio` y nunca debe modificar ni borrar sin autorización el material preexistente en el directorio padre.
- Todos los modelos y datos deben guardarse en ubicaciones configurables. La falta de conexión a Internet no debe impedir las funciones que ya estén instaladas localmente.
- No asumir que los modelos instalados traducen bien o admiten un determinado contexto: evaluar la calidad y los recursos reales.

## 3. Personas y casos de uso

- Usuario de Windows que quiere procesar conferencias, entrevistas, vídeos formativos, grabaciones de reuniones y tutoriales de software.
- Trabajos individuales y lotes; duración variable, incluidos vídeos largos.
- Material en castellano, catalán e inglés, con posibilidad de ampliar idiomas.
- Documentos potencialmente confidenciales: procesamiento local preferente y consentimiento explícito antes de usar cualquier servicio externo.

### Flujos esenciales

1. Pegar un enlace de YouTube/X o elegir uno o más archivos locales y añadirlos a una cola.
2. Descargar o importar el recurso y comprobar sus metadatos.
3. Elegir idioma de origen (automático o forzado), modelo y salida; transcribir con progreso visible.
4. Traducir segmentos conservando tiempos y contexto; revisar/editar resultados.
5. Exportar TXT, SRT, VTT y MP4 con subtítulos incrustados (*burn-in*) o seleccionables (*soft subs*), según formato y compatibilidad.
6. Opcional: detectar cambios de diapositiva/escena, seleccionar capturas, relacionarlas con la transcripción y generar resumen o manual visual en DOCX/PDF.
7. Reabrir un trabajo y reutilizar etapas ya completadas sin volver a descargar, transcribir ni traducir.

## 4. Requisitos funcionales

### 4.1 Fuentes y descargas

- Admisión de vídeo/audio local mediante selector y arrastrar/soltar; formatos habituales como MP4, MKV, MOV, WEBM, MP3, M4A y WAV, sujetos a FFmpeg.
- Integración con yt-dlp para contenido de YouTube y X compatible, ofreciendo URL, metadatos, selección de calidad y carpeta de destino.
- Mostrar errores reales y su causa cuando una página exija acceso, limite la descarga, elimine el vídeo o cambie su funcionamiento. No prometer compatibilidad universal.
- Descargar únicamente contenido que el usuario tenga derecho a obtener; no añadir mecanismos para sortear DRM ni restricciones de acceso.
- Guardar procedencia, fecha, título y propiedades técnicas relevantes del recurso.

### 4.2 Transcripción

- Motor Whisper local disponible inicialmente, con selección de modelo, idioma forzado o detección automática; evitar el error de detección catalán/castellano mediante selección manual.
- Mostrar texto/segmentos y avance durante el procesamiento; si es técnicamente posible, guardar resultados incrementales para recuperación tras interrupciones.
- Exportar texto limpio y segmentos con marcas temporales (TXT, SRT, VTT, opcional JSON estructurado).
- Admitir subtítulos existentes (VTT/SRT) como fuente en vez de repetir Whisper; conservar pistas originales y conversiones reproducibles.
- Identificar por separado transcripción, traducción y correcciones manuales, sin sobrescribir el original.

### 4.3 Traducción

- Idioma destino elegible, inicialmente castellano, catalán e inglés, ampliable; opción de no traducir.
- Traducción local preferente por motor configurable (por ejemplo Ollama o traductor especializado) y proveedor externo opcional y expresamente autorizado.
- Whisper no es, por sí solo, un traductor universal entre pares de idiomas. El motor de traducción debe ser independiente.
- Respetar segmentación y alineación temporal; incorporar contexto entre segmentos para coherencia terminológica, sin perder ni duplicar contenido.
- Preservar nombres propios, terminología y cifras; permitir glosarios personalizados y revisión de segmentos ambiguos.
- Medir/mitigar cortes, líneas demasiado largas, subtítulos ilegibles y desplazamientos temporales. Ofrecer resegmentación y vista comparada original/traducido.

### 4.4 Edición y subtitulado de vídeo

- Reproductor integrado con línea de tiempo y selección sincronizada de subtítulos.
- Edición de texto y tiempos de inicio/fin, búsqueda y reemplazo, deshacer cuando sea viable; previsualización.
- Exportación SRT/VTT; archivo MP4/MKV con pista seleccionable donde lo admita el contenedor; subtítulos incrustados permanentemente mediante FFmpeg.
- Estilo configurable (fuente, tamaño, color, contorno/fondo, márgenes y posición) para incrustación.
- Explicar cuándo es inevitable recodificar (burn-in) y cuándo se puede conservar el vídeo sin recodificación (soft subs/remux), evitando pérdida innecesaria de calidad.
- Mostrar tamaño estimado/estado del archivo y errores de exportación.

### 4.5 Resumen y análisis audiovisual

- Selección de resumen del audio/transcripción, resumen multimodal o guía paso a paso con capturas.
- Detectar cambios visuales y filtrar duplicados; permitir ajustar sensibilidad y revisar manualmente la selección.
- Vincular capturas a timestamps y fragmentos de transcripción próximos; analizar el contenido de diapositivas, tablas, gráficos y pantallas de software sin centrarse en interfaces de videoconferencia irrelevantes.
- **No inventar** cifras, campos, botones o procedimientos; señalar elementos ilegibles y distinguir citas, observaciones e inferencias.
- Resumen jerarquizado por secciones; mantener evidencias y trazabilidad internas. El usuario podrá elegir si incluye timestamps en el entregable final: por defecto, en manuales Word **sin timestamps visibles**, aunque permanezcan en metadatos internos.
- Generar DOCX editable y opcional PDF con capturas originales legibles, títulos, explicación, advertencias y pasos operativos.
- Soporte para vídeos con VTT/SRT existentes: análisis visual sin transcripción redundante.
- Backend local por defecto (p. ej. Ollama), con alternativas externas opcionales previa configuración y consentimiento específico para cada envío. Comparación de resultados entre motores como futura función.

### 4.6 Experiencia de usuario

- Interfaz de escritorio actual, responsiva, estable y accesible; navegación clara por proyectos y trabajos.
- Cola con estado por etapa (pendiente, preparando, descargando, transcribiendo, traduciendo, exportando, analizando, completado, error, cancelado).
- Progreso, tiempo transcurrido y registro de actividad legible; distinguir porcentaje real de estimaciones.
- Cancelación robusta, reinicio/reanudación cuando se pueda; no bloquear interfaz durante tareas CPU/intensivas o procesos externos.
- Historial persistente, preferencias de usuario, gestión de carpetas, detección de dependencias y diagnóstico.
- Posibilidad de trabajar con múltiples vídeos sin sobrescribir resultados de otro trabajo; manejo robusto de rutas con espacios, acentos y nombres largos.

## 5. Requisitos no funcionales

- **Local-first y privacidad:** los datos no salen del equipo sin consentimiento informado. Mostrar con claridad qué proveedor externo recibiría qué información.
- **Seguridad:** jamás guardar tokens en Git o logs; evitar shell injection; invocar ejecutables con argumentos estructurados; sanitizar rutas/salidas; tratar URLs y contenido descargado como no confiable.
- **Rendimiento:** CPU de 16 GB como caso principal, con límites configurables de concurrencia y memoria; procesar lotes sin cargar vídeos completos en RAM.
- **Robustez:** logs rotativos, mensajes de error accionables, limpieza segura de temporales y recuperación frente a fallos parciales.
- **Reproducibilidad:** identificación de modelos, versiones y ajustes en los metadatos de cada trabajo.
- **Mantenibilidad:** separar interfaz, motores, orquestación, persistencia y exportadores. Pruebas automatizadas y pequeñas pruebas reales.
- **Empaquetado:** aplicación ejecutable/instalable para Windows, sin terminal durante el uso; prever licencias y tamaños de binarios/modelos.

## 6. Estructura de resultados y reutilización

Cada trabajo debe tener identificador único y manifiesto persistente, con fuente original, archivos derivados, parámetros, estados, errores y versiones de modelos. Nunca sobrescribir transcripciones originales o archivos importados sin confirmación. Las fases han de ser independientes y reejecutables: una modificación del estilo de subtítulos no puede obligar a repetir transcripción; cambiar idioma destino no puede obligar a descargar de nuevo.

## 7. Prioridades y fases

### MVP 0.1 — Flujo audiovisual funcional

- Interfaz Windows; importación local y URL por yt-dlp.
- Cola básica y progreso no bloqueante.
- Transcripción Whisper y reutilización de VTT/SRT.
- Traducción inicial mediante motor configurable y resultados editables al menos de forma básica.
- Exportación TXT/SRT/VTT y subtítulos incrustados o seleccionables.
- Guardado/recuperación de trabajos y errores explicativos.

### Versión 0.2 — Edición y productividad

- Reproductor y editor sincronizado, glosarios, búsqueda, estilos avanzados.
- Reintentos por etapa, cola persistente y mayor control de modelos/formatos.

### Versión 0.3 — Inteligencia audiovisual

- Detección y selección de capturas relevantes.
- Análisis local de imagen + transcripción; resumen estructurado.
- Guías ilustradas DOCX/PDF; selección de inclusión o eliminación de timestamps.
- Comparación opcional con GPT u otros proveedores, siempre por decisión explícita del usuario.

Las fases son prioridades orientativas: el desarrollador puede proponer una distribución mejor si argumenta ventajas y dependencias. Evitar implementar características incompletas que aparenten funcionar.

## 8. Criterios de aceptación del MVP

1. Abrir la aplicación sin terminal en Windows y detectar FFmpeg/Whisper/yt-dlp, mostrando fallos y rutas configurables.
2. Importar un MP4 local con espacios en el nombre y procesarlo sin bloqueo de la interfaz.
3. Importar un VTT/SRT existente y generar salidas sin volver a transcribir.
4. Forzar castellano como idioma de origen; ver segmentos durante el proceso; producir TXT, VTT y SRT válidos.
5. Traducir una muestra de subtítulos de inglés a castellano conservando tiempos, con posibilidad de revisar y guardar el texto traducido.
6. Exportar un MP4 con subtítulos incrustados y otro formato con pista seleccionable cuando sea compatible; verificar el vídeo resultante.
7. Procesar al menos dos trabajos secuencialmente y recuperar un trabajo tras cerrar y reabrir la aplicación.
8. Manejar fallos comunes (URL no disponible, FFmpeg ausente, modelo no instalado, destino sin permisos) sin cerrarse inesperadamente.
9. Demostrar que no hay solicitudes a servicios de IA externos en modo local; solicitar confirmación antes de habilitarlas.
10. Mantener código, pruebas e instrucciones de instalación documentados en el repositorio.

## 9. Entregables de ingeniería

- Código fuente versionado y modular; README con instalación, ejecución y limitaciones.
- Configuración y `.gitignore` seguros; dependencias reproducibles.
- Suite de pruebas automatizadas relevante, además de comprobaciones reales documentadas.
- Primer ejecutable o procedimiento reproducible para obtenerlo, con guía de uso.
- Registro de decisiones importantes, estado real de funcionalidades, limitaciones y siguientes pasos.

## 10. Criterio de verdad del proyecto

Distinguir en todo momento lo **implementado y probado**, lo implementado parcialmente, lo planificado y lo no viable. No dar por cumplida una función por existir su botón en la interfaz. Priorizar calidad, privacidad y resultados correctos frente al número de funciones visibles.
