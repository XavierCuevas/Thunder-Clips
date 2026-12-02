# ESTADO Y ROADMAP — ShowUrbanoClips

Respaldo: rama git `backup-seguridad-pre-auditoria` (estado previo a esta auditoría).
Tests: `venv\Scripts\python.exe test_headless_app.py` (vídeos sintéticos, no toca tu biblioteca).

## Hallazgos corregidos (sesión 1)
| # | Gravedad | Hallazgo | Estado |
|---|---|---|---|
| 1 | CRÍTICA | `renderizar_clip_manual` usaba `cfg.directorio_base` y `bib.registrar_clip`, que NO existen → exportar un clip manual siempre fallaba | Corregido: carpeta `work_dir/clips_manuales`, registro con `bib.agregar` + `guardar_video` + miniatura |
| 2 | Alta | El mutex se tomaba antes de los imports; un fallo de import lo dejaba bloqueado para siempre | Imports dentro del `try` |
| 3 | Alta | `start=NaN` pasaba validación (`max(0,nan)=0`) | Se valida `isfinite` antes |
| 4 | Alta | `Path("")` existe (`.`) → rutas vacías no se rechazaban | `is_file()` en cargar/silencios/recomendaciones/render |
| 5 | Media | `clip_id` del frontend iba directo al nombre de archivo (path traversal) | Saneado a `[A-Za-z0-9_-]` |
| 6 | Media | El texto del Hook se saneaba como nombre de fichero (`¿Qué?` → `¿Qué_`) | Solo se limpian saltos de línea |
| 7 | Media | Corte lossless registraba clip aunque FFmpeg fallara; sin timeout | Comprueba returncode/tamaño, timeout 30 min |
| 8 | Media | WAV temporal quedaba si Whisper fallaba | Limpieza en `finally` |
| 9 | Media | Clip más allá de la duración del vídeo | Se recorta `end` a la duración real |
| 10 | Baja | Nombres reservados de Windows (CON, NUL…) y punto/espacio final | `sanitizar_nombre_fichero` los protege |

## Pruebas (15/15 OK)
Sanitizado, audio/mudo, silencios, recomendaciones, carga de vídeo (válido/corrupto/vacío), datos inválidos, lossless, path traversal, render 9:16 real (1080x1920), render sin audio, 3 exportaciones simultáneas, matado de FFmpeg huérfano, disco.

## Sesión 2 — simulando a un usuario que usa TODO
Auditoría de contrato frontend↔backend (script estático + test `contrato`). Hallazgos:

| # | Gravedad | Hallazgo | Estado |
|---|---|---|---|
| 11 | CRÍTICA | `app.js` llamaba a 18 métodos que NO existían en `BridgeAPI`: `guardar_edicion_clip` (mini-editor / re-encuadre), `recortar_clip_transcripcion` (sin guard: lanzaba error), `guardar_estado_clip` (favoritos), `guardar_feedback_clip`, cola de vídeos (`agregar/pausar/quitar/limpiar`), cuota diaria, modo pruebas, hardware/perfiles, directos. Varias funciones "funcionaban" en pantalla pero no persistían nada | Implementados todos (con validación, mutex y tests) |
| 12 | Alta | El inspector del carrete (zoom, barra viral, boost de audio) NO afectaba al MP4 exportado | Nuevo `aplicar_efectos_inspector` (1 pase FFmpeg: zoom 115/125, barra de progreso animada, boost de audio, preset fps) |
| 13 | Media | La UI mostraba barra y boost activados por defecto, pero el payload no los traía → no se aplicaban | Default coherente con la UI (activos salvo `false`) |
| 14 | Media | Botones sin `id` (`btn-render-all`, `btn-render-single`, `btn-scan-recomendaciones`): no se deshabilitaban durante el render/análisis | IDs añadidos |
| 15 | Media | Atajos de teclado secuestraban Espacio/flechas en `<select>`, botones y con modales abiertos | Guardas añadidas; nuevos `,` `.` (±1 fotograma) |

Funciones nuevas: presets `tiktok` (60 fps) / `reels` / `shorts` (clave `preset` en la exportación), portada automática `<clip>_cover.jpg` (fotograma más nítido, descarta negros), re-render en caliente de clips editados.

Tests: 27/27 OK (`test_headless_app.py`).

## Sesión 3 — Correlación de errores en vivo (Slots, 2%, Render atrapado, Cola, Carrete CapCut, Log en disco, Cero emojis)

| # | Gravedad | Hallazgo / Problema reportado | Causa raíz correlacionada | Solución implementada |
|---|---|---|---|---|
| 16 | CRÍTICA | **Vídeo IA atascado en 2% y Slot 1 bloqueado mientras el Slot 2 sí iba** | 1) En `iniciarProcesoConAjustes` (`web/app.js`), cuando se abría el modal de configuración de un slot y se daba a iniciar, **no se enviaba `opciones.slot_id`**, por lo que `main.py` asumía siempre `slot_id = 1` en backend mientras la UI ponía el otro slot en `2%`.<br>2) En `Pipeline.run` (`main.py`), las salidas tempranas (error de enlace, sin voz, disco, licencia) hacían `return` sin emitir `("slot_done", slot_id, False)`, dejando la UI en `2%` para siempre.<br>3) Si un hilo del Slot 1 era cancelado en medio de descarga/Whisper, seguía vivo en `_slots_activos[1]` bloqueando futuros inicios en el Slot 1. | 1) `iniciarProcesoConAjustes` pasa `opciones.slot_id` exacto y soporta `slot.url || slot.localPath`.<br>2) Toda salida temprana de `Pipeline.run` emite `slot_done`.<br>3) Si un slot tiene un hilo con `stop.is_set()` atascado, `Controller.iniciar` mata su subproceso, desacopla el hilo viejo e ignora su cierre tardío mediante `token`. |
| 17 | CRÍTICA | **Al reiniciar el programa se borraba la cola y el vídeo activo del slot** | 1) `guardarColasSlotsEnDisco` (`web/app.js`) solo guardaba `s.cola` (espera), no el vídeo cargado en el slot (`s.url`, `s.localPath`, `s.info`, `s.config`). Al pasar un vídeo de la cola al slot (`slot.cola.shift()`), se borraba de `s.cola` y si se reiniciaba en 2%, se perdía de ambos lados.<br>2) `Controller.cola_videos` vivía solo en RAM y `get_init_data` no la devolvía.<br>3) En `Pipeline.run`, `self.stop.set()` se ejecutaba al inicio de `finally:` antes de calcular `exito_final = not self.stop.is_set()`, haciendo que todo trabajo terminado pareciera cancelado. | 1) `guardarColasSlotsEnDisco` y `cargarColasSlotsDesdeDisco` persisten el estado completo de cada slot (`url`, `localPath`, `info`, `config`, `cola`).<br>2) `Controller` persiste `workspace/cola_videos.json` atómicamente y `get_init_data` la entrega al arrancar.<br>3) `exito_final` se evalúa antes de `self.stop.set()`. |
| 18 | CRÍTICA | **Al cancelar el render de un clip manual se quedaba atrapado renderizando sin poder salir** | No existía endpoint de cancelación ni botón en la tarjeta de progreso; y las guardas de navegación (`cambiarPestana`, `volverAHistorialProyectos`) bloqueaban toda salida mientras `_renderEnProgreso` fuera `true`. | Añadidos `cancelar_render_manual` y `estado_render_manual` en `BridgeAPI` (`_CANCELAR_RENDER` + matado de FFmpeg + liberación de `_RENDER_MUTEX`), botón **Cancelar render** en `#manual-render-progress-card` y watchdog cada 5 s que destraba la UI automáticamente. |
| 19 | Alta | **El log se borraba al reiniciar la app** | El logger `zt` solo tenía `ColaHandler` en memoria hacia la UI, sin archivo en disco. | `configurar_log_en_disco` añade `RotatingFileHandler` en `workspace/logs/thunderclips.log` (3 × 2 MB) + hooks de excepciones (`sys.excepthook` y `threading.excepthook`) + API `obtener_log_reciente` y `abrir_carpeta_logs`. |
| 20 | Media | **Botón URL en proyecto manual permitía abrirse aunque ya hubiera un vídeo cargado** | `abrirModalDescargarUrlParaManual` no comprobaba si el proyecto activo ya tenía `video_ruta`. | `_actualizarBloqueoUrlManual()` deshabilita visual y funcionalmente `#btn-url-manual` cuando el proyecto ya tiene vídeo. |
| 21 | Media | **Carrete sin vista previa de fotogramas ni barra de desplazamiento/zoom tipo CapCut** | El carrete era fijo al 100% de ancho sin tira de miniaturas. | Añadidos `#carrete-scroll`, `#carrete-filmstrip` (extracción asíncrona en pausa con caché y sin competir con la reproducción) y zoom `1.0x`–`12.0x` (`carreteZoom`, botones `[-][+]` y `Ctrl + rueda`). |
| 22 | Media | **Lag al reproducir vista previa 9:16 y mover clips** | `actualizarPhonePreview` aplicaba `ctx.filter = 'blur(16px)'` + `shadowBlur = 20` a 60 fps y leía `offsetLeft/Width` (forzando reflow) en cada frame. | Blur por downscale en canvas auxiliar `36x64` cada 180 ms, caché de coordenadas cada 400 ms y sincronización con `requestVideoFrameCallback` a ~30 fps. |
| 23 | Baja | **Emojis en la interfaz y handler `actualizarEstiloSubPreview` mal nombrado** | Había 41 emojis en `index.html`, `app.js` y `web_app.py`; y `#manual-sub-estilo` llamaba a `actualizarEstiloSubPreview` en vez de `actualizarEstiloSubtitulosPreview`. | Eliminados los emojis de la UI (`herramientas/quitar_emojis.py`) y añadido alias + test estático de todos los handlers HTML↔JS. |

## Sesión 4 — Pulido visual y funcional de Estudio CapCut (Capturas 1–5)

| # | Problema detectado en capturas | Solución implementada |
|---|---|---|
| 24 | **Botón duplicado de Recomendaciones IA** dentro de la pestaña *Clips* y en el Hub de *Configuración* | Eliminado de ambos sitios: ahora vive únicamente en su pestaña superior dedicada **`IA`**. |
| 25 | **Preview 9:16 ampliado se veía cuadrado** y **subtítulos con mancha negra** en la palabra activa | Se quitó el `max-height: 380px` heredado al ampliar (`aspect-ratio: 9/16` real a toda altura) y se eliminó el `text-shadow` negro heredado en `.phone-sub-line` que manchaba las letras oscuras sobre el fondo amarillo de Hormozi. |
| 26 | **Menú IA apretado** y **recomendaciones solapadas** o desde el segundo `00:00` | Botones superiores con `white-space: nowrap` y texto compacto (`Iniciar IA` / `Re-escanear IA`). En backend (`obtener_recomendaciones_ia`), filtro de separación mínima de **22s** entre picos, centrado del clip (`pico - 6s` a `pico + 22s`), títulos adaptados a la categoría y puntajes dinámicos (`7.8`–`9.8`). |
| 27 | **Tarjeta de proyecto mostraba el ID crudo (`BrJ4Ic6uLhA`)** y sobraba espacio a la derecha | `iniciar_descarga_manual` guarda `titulo` y `canal` reales del vídeo; la tarjeta del proyecto muestra a la izquierda el nombre/fecha y a la derecha una pastilla limpia con el **Canal y Título del vídeo**. |
| 28 | **No dejaba usar la barra de desplazamiento cuando el vídeo estaba en Play** | `actualizarPlayheadPosition` respetará un bloqueo de `4.5s` (`_carrete.userScrollUntil`) cada vez que el usuario toque o desplace la barra. Además, al cargar vídeos >90s aplica auto-zoom inicial (`2.0x`–`4.0x`) para que la barra sea desplazable desde el primer instante. |
| 29 | **Botones `-0.5s`/`+0.5s` encimados y hueco sobrante en el inspector de clips** | Nueva clase `.inspector-trim-btn` con ancho automático, grid de 6 columnas proporcionales en `.inspector-col-elements` y eliminación de `min-height: 220px` en `.carrete-panel-wide`. |

## Sesión 5 — Persistencia de Proyectos, Limpieza de Slots, Flujo de Salida, Subtítulos de Base y Layout hacia abajo

| # | Problema detectado | Causa raíz | Solución implementada |
|---|---|---|---|
| 30 | **Al reiniciar la app se borraban los proyectos manuales** | `_ruta_proyectos_manuales()` en `web_app.py` usaba `self._ctrl.cfg.directorio_base`, atributo inexistente en `Config`, lanzando `AttributeError` silencioso y cayendo en `localStorage` sobre un puerto aleatorio `0` que cambiaba en cada arranque. | 1) Añadido `directorio_base` en `config.py` y cambiado `_ruta_proyectos_manuales()` a `Path(self._ctrl.cfg.work_dir) / "proyectos_manuales.json"`.<br>2) Servidor HTTP interno vinculado a puerto fijo preferido `18765` + migración automática de `localStorage` a disco. |
| 31 | **Slots 1 y 2 salían con vídeos predeterminados al abrir** | `guardar_colas_slots` escribía siempre en `BASE_DIR / "workspace" / "colas_slots.json"` y al iniciar cargaba `slot.url` antiguos. | Limpiados `workspace/colas_slots.json` y `cola_videos.json`; `guardar_colas_slots` usa `cfg.work_dir` y al arrancar los Slots 1, 2 y 3 se inicializan vacíos (`slot.url = ''`). |
| 32 | **Al cerrar un proyecto, ir a otro menú y volver a Recorte Manual abría directo el último proyecto** | `volverAHistorialProyectos()` ocultaba la vista del editor pero **no limpiaba `_manualProyectoActual = null`**, por lo que `cargarVistaEditorManual()` reabría el proyecto anterior en vez de mostrar el Historial. | `volverAHistorialProyectos()` guarda y limpia `_manualProyectoActual = null`, garantizando que al regresar a Recorte Manual siempre aparezca la pantalla de **Historial de Proyectos**. |
| 33 | **Al seleccionar un clip, el inspector crecía hacia arriba encogiendo el vídeo original, el preview y el menú** | `.editor-capcut-stage-3col` tenía `flex: 1` sin altura protegida, cediendo altura cuando se mostraba `#carrete-clip-inspector`. | Altura protegida fija en `.editor-capcut-stage-3col` (`calc(100vh - 255px)`), reemplazo de `#carrete-default-footer` por el inspector y expansión **hacia abajo** con scroll suave sin restar ni 1 px al reproductor, preview ni configuración. |
| 34 | **Preview 9:16 no aprovechaba la altura de su columna y los overlays se desalineaban en bordes negros** | `.phone-mockup-frame` tenía un tope de `max-height: 380px` y `#stage-video-inner` no ajustaba su caja a los píxeles exactos del vídeo. | Eliminado `max-height: 380px` para que el teléfono se adapte al 100% de la altura de su columna y añadido `_ajustarCajaExactaVideoStage()` con `ResizeObserver` al milímetro. |
| 35 | **Subtítulos mostraban un bloque negro gigante con 9 palabras y no salían subtitulados de base** | El modal inicializaba el texto de ayuda como línea de subtítulo y renderizaba todas las palabras juntas con fondo oscuro. | 1) Auto-transcripción silenciosa con Whisper (`autoTranscribirClipSilencioso`) al cargar el vídeo o añadir/seleccionar un clip.<br>2) Máximo **2 a 3 palabras por golpe** sin caja negra de fondo.<br>3) Controles de **Tamaño (`Normal / Grande / XL`)**, **Posición (`Abajo / Centro / Arriba` + arrastrables con el ratón directamente sobre el teléfono)** y **Color** sincronizados en el preview y en el MP4 final. |
| 36 | **Tarjeta de proyecto apilaba el canal/título abajo en vez de a la derecha** | `.proyecto-card-body` en `style.css` tenía `flex-direction: column` que pisaba el flex horizontal. | Forzado `flex-direction: row !important; justify-content: space-between !important;` en `.proyecto-card-body`. |

## Sesión 6 — Auditoría Integral de Toda la App (Concurrencia CPU/RAM, Transcripción, Directos Multi-Stream, Streaming HTTP 206 y Almacenamiento)

| # | Módulo | Hallazgo / Problema detectado | Solución implementada |
|---|---|---|---|
| 37 | **Subtítulos (`transcriber.py` / `web_app.py`)** | `TypeError: transcribir() missing 1 required positional argument: 'stop'` al transcribir un clip manual (`web_app.py:1302` y `1047`). | `stop: threading.Event \| None = None` ahora es opcional en `transcriber.py` y además se pasa explícitamente en `web_app.py`. |
| 38 | **Concurrencia Multi-Slot + Estudio Manual (`editor.py`)** | Si el usuario corría todos los slots y a la vez editaba un proyecto manual, `editor.py` añadía `-threads 0` al final del comando FFmpeg (pisando `max_hilos_ffmpeg`) y lanzaba todos los FFmpeg a prioridad normal, saturando el 100% de la CPU. | 1) Eliminado `-threads 0` duplicado y reservados 2 hilos libres para la UI.<br>2) Semáforo global `_FFMPEG_RENDER_SEM = threading.Semaphore(2)` (máximo 2 encoders pesados a la vez).<br>3) Prioridad de proceso `BELOW_NORMAL_PRIORITY_CLASS` en Windows para que la interfaz y el reproductor nunca tengan lag. |
| 39 | **Servidor Multimedia HTTP (`web_app.py:RangeMediaHandler`)** | Cuando el `<video>` pedía `Range: bytes=0-` (rango abierto), `RangeMediaHandler` hacía `f.read(size)` cargando el vídeo entero (hasta varios GB) en RAM de golpe en cada salto por la barra de tiempo, y si el socket se cerraba caía en `super().do_GET()` tras haber enviado cabeceras. | Limitado cada bloque abierto HTTP 206 a **8 MB** (`MAX_RANGE_CHUNK = 8 MB`), lectura en streaming de 256 KB y captura limpia de desconexiones (`BrokenPipeError`, `ConnectionResetError`) con **0 picos de RAM**. |
| 40 | **Directos en Vivo (`web_app.py` / `live_stream_manager.py` / `main.py`)** | 1) `iniciar_stream_vivo` llamaba a `self._ctrl.work_dir`, que no existía en `Controller` (`AttributeError`).<br>2) `detener_stream_vivo`, `detener_directo_en_vivo` y `clip_fuego_stream_vivo` no pasaban el parámetro `url` a `live_stream_manager`.<br>3) `get_estados_todos_streams` devolvía solo 1 stream y `estados_todos_los_streams()` duplicaba cada sesión (registrada por `url` y `session_id`).<br>4) `clip_fuego_directo` en `main.py` asignaba `self.hilo = ...` (propiedad sin setter) y llamaba a `self.stat` en lugar de `self.sumar_stat`. | 1) Añadida propiedad `work_dir` y setter de `hilo` en `Controller` + corregido `sumar_stat`.<br>2) Conectados `iniciar_stream_vivo`, `detener_stream_vivo(url)`, `clip_fuego_stream_vivo(url)` y `get_estados_todos_streams()` con deduplicación por `session_id`. |
| 41 | **Almacenamiento y Drive (`storage_manager.py`)** | Ejecutar limpieza (`videos_origen` / `todo_desechable`) podía borrar vídeos de `descargas_manual` usados por proyectos manuales activos y no contemplaba `clips_manuales`. | `_rutas_videos_proyectos_manuales()` protege todos los vídeos vinculados a `proyectos_manuales.json`, preserva `clips_manuales/` y `thumbs_manual/`, e incluye `proyectos_manuales.json` y `colas_slots.json` en el backup/restauración de Google Drive. |
| 42 | **Cola de Vídeos y Perfiles de Hardware (`main.py` / `web_app.py`)** | 1) En `agregar_video_cola` (`main.py:927`), `threading.Thread(target=_enriquecer_item, ...).start()` estaba indentado dentro de `def _enriquecer_item`, por lo que nunca enriquecía título/miniatura en segundo plano.<br>2) En `Pipeline.run`, dos `return` tempranos llamaban a `self.on_done(False)` antes del `finally:` que ya llamaba a `self.on_done(exito_final)`.<br>3) `aplicar_perfil_capacidad` y `configurar_slots_elasticos` no guardaban el perfil ni los slots en `.env`. | 1) Corregida la indentación de `_enriquecer_item`.<br>2) Eliminada la doble invocación de `on_done` en salidas tempranas.<br>3) Persistidos `PERFIL_HARDWARE`, `SLOTS_VIDEOS_ACTIVOS` y `SLOTS_STREAMS_ACTIVOS` en `.env` y devueltos en `get_init_data`. |

---

## Arquitectura Anotada: Flujo de Cuentas y Aprobación por Administrador (0 Bypass · Supabase + HWID)

1. **Bloqueo de Entrada (0 Bypass):**
   * Al abrir la app, antes de cargar el estudio y antes de habilitar `LICENSE_MANAGER` (necesario para que `editor.py` renderice), aparece la pantalla obligatoria de **Iniciar Sesión / Crear Cuenta**. Sin sesión activa y aprobada no se puede saltar al menú ni renderizar por código.
2. **Registro y Verificación de Correo:**
   * El usuario introduce su correo y contraseña (y nombre/alias).
   * Recibe el código/enlace de verificación de correo de Supabase Auth.
3. **Sala de Espera ("Pendiente de Activación"):**
   * Una vez verificado el correo, su perfil en la tabla `cuentas_clientes` se crea con `estado = 'pendiente_aprobacion'` y registra el `hwid` de su PC.
   * En la app le aparece una pantalla limpia: **"Correo verificado. Tu cuenta está pendiente de activación por el administrador"** con un botón `[ Comprobar Estado ]` (y consulta automática cada 15s) + tu contacto de soporte.
4. **Control Total desde tu Gestor (Activación / Timeout / Baneo):**
   * Tú ves en tu panel/gestor las cuentas nuevas y con **1 clic** cambias su estado:
     * **`activo`**: la app entra de inmediato y desbloquea la entropía de renderizado para su HWID.
     * **`timeout` (Pausa por falta de pago / vencimiento)**: le congela el acceso con aviso de renovación pendiente.
     * **`baneado` (Palomo / intento de compartir cuenta)**: revoca el acceso y bloquea su HWID al instante.

---

## Todo lo que tenemos anotado en la lista (Pendientes y Mejoras Listas para Ejecutar)

1. **Sistema de Cuentas con Aprobación Manual + Timeout/Baneo (Supabase + Gestor Admin):** Implementar la pantalla de Login/Registro + Sala de espera + pestaña de control de usuarios en tu Gestor de Licencias.
2. **Selector de Preset de Red Social en la UI (`TikTok 60fps`, `Reels`, `Shorts`):** El motor en `web_app.py` ya soporta `preset="tiktok" | "reels" | "shorts"`; falta solo el selector visual en el estudio o al exportar.
3. **Mini-Soundboard Viral en el Carrete:** Botonera rápida de efectos de sonido locales (Whoosh, Boom, Ding, Censura/Beep) para soltarlos en un segundo exacto del clip.
4. **Tecla `S` (Split / Dividir Clip en el Playhead):** Cortar un clip seleccionado en dos partes justo donde está la aguja roja.
5. **Multistream simultáneo en la pestaña En Vivo:** Actualmente `get_estados_todos_streams` reporta 1 stream activo; ampliarlo si quieres capturar 2 o 3 directos de Kick/Twitch al mismo tiempo.
6. **Exportar Miniatura de Portada (`_cover.jpg`) visible en la Biblioteca:** Mostrar botón para abrir o cambiar la portada generada automáticamente de cada clip.

Tests: **36/36 OK** (`venv\Scripts\python.exe test_headless_app.py`).

