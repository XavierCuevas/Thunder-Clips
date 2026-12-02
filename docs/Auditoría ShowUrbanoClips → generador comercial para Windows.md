# Auditoría ShowUrbanoClips → generador comercial para Windows

Análisis sobre el código real del proyecto, sin modificar ningún archivo. Fecha: 3 de noviembre de 2026.

Leyenda: **\[Comprobado\]** = verificado leyendo el código, tus logs o una fuente oficial · **\[Por probar\]** = riesgo razonable que necesita pruebas · **\[Recomendación\]** = mi opinión · **\[Verificar\]** = depende de una condición vigente de un proveedor o de un abogado/contador.

## Resumen ejecutivo

**Tu duda principal (pago único vs suscripción):** pago único, con 12 meses de actualizaciones incluidas y renovación opcional de actualizaciones. Cada cliente usa su propia clave de Gemini. Licencia por clave de activación con 2 equipos y tolerancia offline. Anti-crack proporcional: firma de la licencia + activación + versiones; sin DRM pesado. La razón de fondo: tu producto no tiene servidor propio que justifique una cuota mensual, y las suscripciones sin valor continuo se cancelan.

**Estado real:** el generador funciona de punta a punta en tu equipo (vídeos de 54 y 80 minutos), pero **todavía no está listo para venderse**. Seis bloqueantes:

1. Rutas atadas a la carpeta del código (`.env`, `workspace`, `assets`, modelo de caras): fallan en `Program Files`.
2. Si el archivo de la biblioteca se corrompe, se pierde todo en la siguiente escritura.
3. El audio completo se carga en RAM: un directo de 24 h es imposible tal cual.
4. FFmpeg: la versión que usas es GPL; no se puede empaquetar sin cumplir esa licencia.
5. La descarga por URL (yt-dlp) choca con las condiciones de YouTube; es el mayor riesgo legal del producto.
6. Valores por defecto con marcas de terceros (marca de agua «AlofokeShowClips», glosario con nombres propios).

**Cobrar desde República Dominicana:** hay plataformas intermediarias (vendedor registrado) que listan RD para pagos: Lemon Squeezy, Gumroad y Polar. Stripe directo no es abierto a todos en RD. Costos fijos del negocio: cercanos a cero.

## 1. Diagnóstico del estado actual

Proyecto de unos 16 módulos Python con interfaz CustomTkinter. Flujo probado en tu equipo (ThinkPad, i5-6300U, sin GPU dedicada):

| Módulo | Función | Estado |
| --- | --- | --- |
| `downloader.py` | yt-dlp, audio y vídeo en paralelo, reintentos 10/30/60 s | **\[Comprobado\]** funciona; depende de YouTube |
| `transcriber.py` | Faster-Whisper local con tiempos por palabra, glosario | **\[Comprobado\]** funciona |
| `analyzer.py` | Gemini por ventanas de 15 min, puntaje, títulos, hashtags, cadena de modelos | **\[Comprobado\]** funciona |
| `correccion.py` | Gemini escucha cada clip y corrige subtítulos | **\[Comprobado\]** funciona |
| `editor.py` | Recorte 9:16 con seguimiento de cara, split-screen, karaoke, marca de agua, fundidos, QSV/NVENC/CPU | **\[Comprobado\]** funciona con QSV |
| `library.py` | Vídeos y clips en JSON con caché y migración | **\[Comprobado\]** funciona |
| `gasto.py` | Estimación de gasto de Gemini con tope diario | **\[Comprobado\]** funciona (estimado) |
| `publisher.py`, `meta.py`, `discord_bot.py`, cola en `main.py` | Publicación, aprobación | Probado a medias: sin una publicación exitosa real |

**Rendimiento observado en tus logs (vídeo de 80 min):** descarga de vídeo 6 min (en paralelo), Whisper `base` ≈ 25 min (4777 s de audio ≈ 0,31× tiempo real), Gemini 6 ventanas ≈ 25 s, render de 10 clips ≈ 26 min (cerca de 1× tiempo real por clip con QSV). Total ≈ 52 min.

**No existe en el proyecto:** pruebas automatizadas, logs a archivo, versiones fijadas de dependencias, instalador, sistema de licencias, actualizaciones, textos legales.

## 2. Cambios necesarios para el producto comercial

1. **Modo generador:** sacar la publicación del flujo principal con una bandera (detalle en la sección 3).
2. **Rutas de usuario:** configuración, biblioteca, caché, logs y modelos en `%APPDATA%` / `%LOCALAPPDATA%`, nunca junto al código.
3. **Entrada primaria = archivo local** (arrastrar y soltar). La descarga por URL pasa a opción avanzada con aviso de responsabilidad (sección 6).
4. **Transcripción por trozos** para no cargar horas de audio en RAM.
5. **Primer arranque guiado:** clave de Gemini, descarga del modelo de Whisper según el equipo, comprobación de FFmpeg.
6. **Robustez de datos:** copia de seguridad y validación de la biblioteca, logs a archivo, botón «exportar diagnóstico».
7. **Valores por defecto neutros:** sin marca de agua ni glosario de terceros.
8. **Licencias, actualizaciones, instalador, textos legales** (secciones 6 a 9).

## 3. Funciones: conservar, pausar o modificar

| Función | Decisión | Archivos |
| --- | --- | --- |
| Descarga, transcripción, análisis, edición, karaoke, marca de agua, fundidos, split-screen | **Conservar** | `downloader`, `transcriber`, `analyzer`, `correccion`, `editor` |
| Biblioteca por vídeo, miniaturas, arrastrar clip, copiar título/descripción, regenerar | **Conservar** | `library`, `gui` |
| Configuración de modelos y preferencias | **Modificar** (neutrales, en AppData) | `config`, `gui` |
| YouTube, Instagram, Facebook, TikTok (n8n) | **Pausar** | `publisher`, `meta`, `n8n_workflow.json` |
| Aprobación (Discord), cola de subida | **Pausar** | `discord_bot`, cola en `main.py`, vista Cola en `gui.py` |
| Tokens de redes, comentarios automáticos | **Pausar** | `config` (campos `META_*`, `DISCORD_*`, `PUB_*`) |
| Presupuesto de Gemini | **Conservar** y mejorar (precios actualizables) | `gasto` |

**Cómo aislarlo sin romper nada \[Recomendación\]:**

- Una bandera `MODO_GENERADOR = True` en un módulo `features.py`.
- En `main.py`: no arrancar el hilo `_scheduler`, saltar la etapa 5 del pipeline y ocultar los métodos de cola. `publisher` y `meta` se importan arriba en `main.py`: pasarlos a importación diferida.
- En `gui.py`: ocultar la vista «Cola de subida», la pestaña «Publicación» y los botones Aprobar / Publicar. «Aprobar» se convierte en «Marcar como favorito».
- En el Panel: la etapa «Aprobación» pasa a «Listo»; las estadísticas «Publicados/Rechazados» pasan a «Favoritos/Descartados».
- `library.py` ya guarda estados genéricos: se pueden conservar los de cola para la versión futura.
- Mover el código pausado a `extras/publicacion/`, sin borrarlo.
- Ningún módulo del generador depende de la publicación: **\[Comprobado\]** por las importaciones; falta confirmarlo ejecutando con la bandera activa.

## 4. Auditoría de errores y estabilidad

### Problemas comprobados

| # | Hallazgo | Evidencia | Gravedad |
| --- | --- | --- | --- |
| 1 | Si `biblioteca.json` se corrompe, `_leer()` devuelve una biblioteca vacía y la siguiente escritura la sobrescribe: se pierde todo | `library.py` | Alta |
| 2 | `.env`, `workspace`, `assets` y el modelo de caras se resuelven junto al código; en `Program Files` no hay permiso de escritura | `config.py`, `editor.py`, `gui.py` | Alta (bloquea el instalador) |
| 3 | El audio completo se lee a memoria (int16 y luego float32): ≈ 345 MB por hora de audio en el pico. Un directo de 24 h ≈ 8 GB | `transcriber._leer_wav` | Alta para directos largos |
| 4 | El modelo YuNet se descarga de internet sin verificar integridad (hash) | `editor._asegurar_modelo` | Media (seguridad) |
| 5 | Valores por defecto con marcas de terceros (`AlofokeShowClips`, glosario con nombres) | `config.py`, `gui.py` | Alta legal |
| 6 | La lista de modelos de Gemini está escrita en el código y ya falló: `gemini-2.0-flash` devolvió 404 en todas tus corridas | tus logs | Media |
| 7 | La tabla de precios de Gemini está escrita en el código y se desactualiza | `gasto.py` | Baja |
| 8 | Sin logs a archivo: no hay forma de dar soporte a un cliente | todo el proyecto | Media |
| 9 | Sin pruebas automatizadas ni dependencias fijadas (`requirements.txt` sin versiones exactas) | proyecto | Media |
| 10 | Si Gemini devuelve un JSON inválido en una ventana, esa ventana se salta con un aviso: el usuario recibe menos clips sin saber por qué | `analyzer.analizar` | Media |
| 11 | La caché (`cache/`, `job_*`) no tiene política de limpieza: crece sin límite | `main.py` | Media |
| 12 | Historial real: la cola de publicación se colgó en silencio y bloqueó todo (ya mitigado con un vigilante de 5 min) | tu log del 31/10 | Resuelto |

### Riesgos por probar (no los doy por errores)

- **Concurrencia de la biblioteca:** al guardar la configuración se crea otra instancia de `Biblioteca`; el pipeline puede seguir con la anterior. Dos instancias con candados distintos escribiendo el mismo archivo. **\[Por probar\]**
- **Codificadores por hardware:** `_codificador()` solo prueba QSV y NVENC. AMD (AMF) cae a CPU. Controladores antiguos pueden fallar a mitad del render (hay reintento en CPU por clip). **\[Por probar\]**
- **Memoria en equipos de 8 GB:** Whisper + OpenCV + FFmpeg a la vez. **\[Por probar\]**
- **Rutas con acentos o caracteres especiales** en OpenCV (`VideoCapture`) y en nombres de archivo. **\[Por probar\]**
- **Fuentes:** los subtítulos usan Arial; en equipos sin esa fuente el filtro `ass` puede sustituirla. **\[Por probar\]**
- **Escalado de pantalla (DPI)** en pantallas de alta resolución con CustomTkinter. **\[Por probar\]**
- **Interrupciones:** la transcripción y el vídeo se reutilizan desde caché, pero un render a medias se rehace desde cero. **\[Comprobado por lectura\]**
- **Compatibilidad:** Python 3.12 exige Windows 10 o superior. Faltaría incluir el runtime de Visual C++ en el instalador. **\[Verificar\]**

## 5. Gemini API: costes, cuotas y límites

**Hechos:**

- Las respuestas de Gemini con modelo retirado dan 404. Los errores 429/5xx se reintentan 3 veces (20/40/60 s) y luego se pasa al siguiente modelo. **\[Comprobado\]** en el código y tus logs.
- Precio de referencia de `gemini-3.5-flash-lite`: 0,30 USD por millón de tokens de entrada y 2,50 de salida (fuentes de precios consultadas esta semana). **\[Verificar\]** en la página oficial antes de publicar cifras.
- Tu app registra el consumo real (`gasto.json`): con ese dato mide el costo real por vídeo antes de fijar precio. Mi estimación en pruebas simuladas fue de centavos por hora de vídeo; **no es una medición real**.

**Uso comercial y privacidad \[Verificar con los términos vigentes\]:** en el nivel gratuito, Google puede usar el contenido enviado para mejorar sus productos y personas pueden revisarlo; en el nivel de pago, no. Para un producto que envía transcripciones de terceros, eso importa: avisa al cliente y recomienda clave de pago para uso profesional. Las cuotas gratuitas cambian y varían por región; consúltalas en AI Studio.

**Dos modelos de operación:**

|  | Clave propia del cliente (BYO) | Tu API central con créditos |
| --- | --- | --- |
| Costo para ti | Cero | Variable, sin tope si hay abuso |
| Infraestructura | Ninguna | Servidor proxy, medición, pagos de créditos, antiabuso |
| Riesgo | El cliente debe crear una clave (fricción) | Tu factura de Google, protección de tu clave, más obligaciones de privacidad |
| Seguridad | La clave queda en su PC | Tu clave nunca debe ir en el ejecutable |

**Recomendación:** BYO. Tu prioridad es no asumir costos ilimitados, y BYO los elimina. **Nunca incluyas una clave tuya en el ejecutable:** se extrae en minutos. Para más adelante, créditos con un proxy pequeño solo si hay demanda comprobada.

**Mejoras de robustez:** lista de modelos actualizable desde un archivo remoto (o descubrimiento con `models.list`), precios en un archivo de datos, y guardar la clave en el Administrador de credenciales de Windows en vez de `.env` en texto plano.

## 6. Licencias y legalidad

Sepáralo en tres capas: **(A)** legalidad del software, **(B)** de la distribución, **(C)** del contenido que procesan los clientes.

### A y B: licencias de las piezas

Las filas marcadas con \* no las verifiqué esta semana: son conocimiento general y hay que confirmarlas en el repositorio oficial antes de lanzar.

| Pieza | Licencia | Uso comercial / redistribución |
| --- | --- | --- |
| Python\* | PSF | Sí; conservar aviso |
| CustomTkinter\* | MIT | Sí; conservar aviso |
| Faster-Whisper\* y CTranslate2\* | MIT | Sí; conservar aviso |
| Pesos de Whisper\* | MIT (revisar la ficha de cada modelo) | Sí |
| PyTorch | No se usa en el proyecto | Instalador más pequeño |
| yt-dlp\* | Unlicense (dominio público) | La licencia lo permite; el riesgo no es la licencia sino YouTube (capa C) |
| OpenCV\* | Apache 2.0; las ruedas de `opencv-python` incluyen FFmpeg bajo LGPL | Sí; conservar avisos de terceros |
| NumPy, Pillow, requests, python-dotenv\* | BSD / HPND / Apache | Sí |
| Poppins\* y Phosphor\* | OFL 1.1 / MIT | Sí; conservar licencias |
| YuNet (opencv\_zoo)\* | MIT | Sí |
| PyInstaller\* | GPL con excepción de bootloader | Permite empaquetar software comercial |
| **FFmpeg** | LGPL 2.1+ por defecto; **GPL si se compila con `--enable-gpl`** | Ver abajo |
| Gemini API | Términos de Google | Ver sección 5 |

**FFmpeg (comprobado en tu equipo):** tu `ffmpeg -version` muestra `--enable-gpl --enable-version3` con libx264 y libx265, es decir, una compilación GPL v3. La página legal de FFmpeg dice que, para cumplir la LGPL, conviene compilar sin `--enable-gpl` ni `--enable-nonfree`, usar enlace dinámico, distribuir el código fuente exacto y mencionar FFmpeg en el «Acerca de». Opciones:

1. **No empaquetar FFmpeg:** que la app lo descargue en el primer arranque desde su fuente oficial. Reduce tu carga, pero consúltalo con un abogado. **\[Verificar\]**
2. **Empaquetar una compilación LGPL sin x264**, con codificadores por hardware y un codificador por CPU permitido. Cumples el checklist, pero la calidad por CPU puede bajar. **\[Por probar\]**
3. **Empaquetar la compilación GPL** cumpliendo la GPL para ese binario (texto de la licencia y oferta de código fuente). Ejecutarlo como programa aparte no obliga a abrir el código de tu app, según la lectura habitual, pero **\[Verificar\]** con un abogado.

Además, la página de FFmpeg advierte de patentes en códecs como H.264 para productos comerciales: **\[Verificar\]**.

### C: contenido, YouTube y derechos de autor

- Las condiciones de YouTube prohíben descargar contenido salvo con un botón o función autorizada por YouTube. Esa prohibición aplica al usuario y, en la práctica, al producto que facilita esa descarga. **\[Comprobado\]** en varias fuentes; **\[Verificar\]** el texto vigente de las condiciones.
- Las entrevistas, programas y transmisiones pertenecen a sus creadores. Procesarlos y publicar clips sin permiso puede generar reclamos o bajadas. Un producto que lo promueve expone al desarrollador.
- **\[Recomendación\]** de posicionamiento: «convierte TUS vídeos largos en clips». Es el uso más defendible y también el más fácil de vender (podcasters, streamers, cursos, iglesias, negocios). Aceptar archivos locales como entrada principal. Si ofreces URL, hazlo como opción avanzada, con aviso y sin promocionarla.
- La responsabilidad del desarrollador frente al uso del cliente depende de la legislación aplicable (en RD, la ley de derecho de autor) y de lo que prometas en tu marketing. **\[Verificar con abogado dominicano.\]**

### Textos que debe incluir el programa

1. Contrato de licencia de usuario (EULA) con descargo de responsabilidad y cláusula de «el usuario declara tener derechos sobre el contenido».
2. Política de privacidad: qué se envía a Gemini (transcripciones), que tú no guardas datos, y la advertencia del nivel gratuito.
3. Pantalla «Acerca de» con avisos y licencias de terceros (FFmpeg, OpenCV, Whisper, etc.).
4. Política de reembolso y soporte.
5. Retirar la marca «AlofokeShowClips» y cualquier nombre de terceros de los valores por defecto y del nombre del producto. **\[Verificar\]** el nombre del producto (marcas registradas).

## 7. Pago único, suscripción o híbrido

|  | Pago único | Suscripción | Híbrido (licencia + Pro opcional) |
| --- | --- | --- | --- |
| Infraestructura | Casi ninguna | Facturación recurrente y verificación periódica | Moderada |
| Gasto recurrente tuyo | Soporte y mantenimiento sin ingreso continuo | Soporte con ingreso continuo | Mixto |
| Riesgo | Ingresos irregulares; costos de mantener yt-dlp, Gemini y FFmpeg | Cancelaciones; hay que justificar el pago mensual | Complejidad de dos productos |
| Ventaja | Sencillo, lo que el cliente prefiere en software de escritorio | Ingreso predecible | Lo mejor de ambos, si hay valor Pro real |
| Fricción para el cliente | Baja | Media-alta | Media |

**Por qué la suscripción pura no encaja hoy:** el cliente ya paga a Google con su clave y el procesamiento es local. No hay servicio continuo tuyo que justificar una cuota mensual. Un cliente que ve cobros mensuales por una app local tiende a cancelar.

**Recomendación \[mía\]: pago único con actualizaciones de 12 meses** (modelo «licencia perpetua + actualizaciones por año»):

- La licencia funciona siempre, incluso sin internet, con la última versión a la que tenga derecho.
- Después de 12 meses, puede renovar las actualizaciones con un descuento. No es una suscripción: si no renueva, su programa sigue funcionando.
- Es honesto con la realidad técnica: el producto depende de piezas que cambian (yt-dlp, modelos de Gemini, FFmpeg) y mantenerlo cuesta tiempo.
- **Más adelante:** un plan Pro con créditos de Gemini, solo si hay demanda comprobada.

**Cobros (hechos verificados esta semana, confirmar tarifas vigentes):**

- Lemon Squeezy lista a la República Dominicana entre sus países de pago, con cobro de 5 % + 0,50 USD por venta y pagos por PayPal con tarifa de pago internacional (3 %, tope 30 USD) y umbral mínimo de 50 USD. Anunció una migración a Stripe Managed Payments en 2026: **\[Verificar\]** el estado actual.
- Gumroad: 10 % + 0,50 USD; lista a RD; claves de licencia verificables por API.
- Polar: 4 % + 0,40 USD; RD está en su lista de pagos vía Stripe Connect. Stripe directo no está abierto a todos en RD.
- Estas plataformas actúan como vendedor registrado: gestionan los impuestos de venta al cliente final por ti. Tus obligaciones fiscales en RD (DGII, RNC) requieren un contador. **\[Verificar\]**

**Aritmética ilustrativa a 49 USD, con las tarifas anteriores:** Lemon Squeezy deja ≈ 46 antes del retiro (≈ 44,6 tras 3 % de PayPal). Gumroad ≈ 43,6 antes del retiro. Para llegar a 1000 USD al mes harían falta ≈ 22 ventas. El precio de 49 es una hipótesis: **no verifiqué precios de competidores**. Valídalo con 5-10 usuarios reales antes de decidir.

## 8. Arquitectura recomendada

- **Instalador:** PyInstaller en modo carpeta (no un solo exe) + Inno Setup. Incluir el runtime de Visual C++.
- **Qué va instalado:** Python embebido, CustomTkinter, OpenCV, NumPy, CTranslate2, Pillow, el modelo de caras YuNet (≈ 230 KB, con hash fijo), fuentes e iconos.
- **Qué se descarga bajo demanda:** modelo de Whisper elegido (tiny/base/small/medium, de decenas de MB a ≈ 1,5 GB), FFmpeg (si eliges no empaquetarlo), paquete GPU opcional (las librerías CUDA pesan cerca de 1 GB: no incluirlas por defecto).
- **Tamaño final:** estimación de 300–450 MB sin modelos. **\[Por probar\]**: mídelo en el primer empaquetado.
- **Datos del usuario** en `%APPDATA%\ShowUrbanoClips`: configuración, biblioteca (con copia de seguridad), logs rotativos, caché con límite de tamaño y limpieza.
- **Actualizaciones:** un archivo de versión en GitHub Releases o tu web; la app avisa y descarga el instalador nuevo. Actualizar yt-dlp de forma independiente si lo conservas.
- **Antivirus y firma:** los ejecutables de PyInstaller generan falsos positivos con frecuencia. Mitigaciones: modo carpeta, firma de código (el costo y los requisitos para solicitantes de RD hay que verificar), enviar el instalador a Microsoft y a los antivirus principales. **\[Verificar\]**
- **Desinstalación:** quita el programa; pregunta si borrar datos de usuario.
- **Servidor propio:** ninguno al inicio. Plataforma de cobro + GitHub para versiones.

## 9. Sistema de licencias y anti-crack

**Verdad incómoda:** una aplicación Python empaquetada se puede crackear. La protección sirve contra la copia casual (compartir la clave con un amigo), no contra alguien decidido. No gastes en DRM complejo.

**Propuesta proporcionada \[Recomendación\]:**

1. **Clave de activación** generada por la plataforma de cobro (Lemon Squeezy, Gumroad y Polar ofrecen claves de licencia con verificación por API).
2. **Activación online una vez:** la app consulta la API de la plataforma, registra el equipo (huella = hash del `MachineGuid` de Windows) y limita a 2 equipos. Desactivar un equipo para pasarlo a otro.
3. **Archivo de licencia firmado** (firma Ed25519): tu clave pública va en la app; la privada solo la tienes tú. Si el usuario edita el archivo, la firma falla.
4. **Modo offline:** la licencia local vale 30 días sin conexión; se renueva sola al conectarse. Siempre se respeta el derecho a las versiones compradas.
5. **Modo de prueba:** 3 clips diarios y marca de agua del producto. Los crackers quitan esto, pero no reciben actualizaciones.
6. **Ofuscación opcional:** compilar el módulo de licencias con Nuitka. Útil solo como estorbo adicional, no como defensa real.
7. **Nunca:** incluir secretos en el ejecutable (claves de API propias), ni validar solo con un `if` visible.

**Comparación de esquemas:**

| Esquema | Infraestructura | Fricción | Veredicto |
| --- | --- | --- | --- |
| Clave + activación por plataforma de cobro | Ninguna propia | Baja | **Recomendado** |
| Licencia por cuenta de usuario | Servidor y base de datos | Media | Innecesario al inicio |
| Licencia atada a un equipo sin servidor | Ninguna | Alta si cambia de PC | Complementa la anterior |
| Verificación online periódica estricta | Requiere conexión | Alta | Solo con gracia offline |

**Qué sí es difícil de crackear:** lo que vive en tu servidor (actualizaciones, descargas con clave, créditos). El valor real de tu producto frente a una copia pirata son las actualizaciones, porque el producto necesita ponerse al día cuando cambian YouTube o Gemini.

## 10. Plan de pruebas antes del lanzamiento

| Perfil | Qué probar |
| --- | --- |
| Gama baja (CPU antigua, 8 GB, sin GPU) | Whisper `base`, tiempo total, memoria, calor, estabilidad (es tu equipo actual) |
| Gama media (i5/Ryzen 5, 16 GB) | Tiempos de referencia, calidad con Whisper `small` |
| NVIDIA | NVENC, rendimiento con GPU en Whisper (paquete opcional) |
| Intel con Quick Sync | QSV, controladores distintos |
| Solo CPU / AMD | Reintento en CPU, calidad de libx264 o alternativa LGPL |

**Qué medir por equipo:** tiempo de instalación y de procesar un vídeo de 30 min, pico de RAM, tamaño de caché, tasa de clips «usables» según el tester, errores de API (429/404), recuperación tras cerrar la app a mitad, y facilidad de instalación sin ayuda.

**Criterios concretos para decir «listo para vender» (propuestos, ajústalos):**

- 20 testers externos instalan sin ayuda en ≥ 90 % de los casos.
- ≥ 95 % de los vídeos de 30–60 min se completan sin cierre inesperado en los 5 perfiles.
- Pico de RAM < 2,5 GB para 1 h de vídeo.
- Tiempo total ≤ 1× la duración del vídeo en gama media.
- ≥ 70 % de los clips calificados «utilizables» por los testers.
- Cero pérdida de datos tras 10 cierres forzados.
- Instalador sin detección por antivirus principales, o con falsos positivos ya reportados y resueltos.
- EULA, privacidad y avisos de terceros listos; activación y modo offline verificados.

## 11. Riesgos principales

| Riesgo | Impacto | Mitigación |
| --- | --- | --- |
| Condiciones de YouTube / reclamos de autor por el uso de vídeos de terceros | Alto | Entrada local primero, posicionamiento «tus vídeos», EULA, asesoría legal |
| Licencia GPL de FFmpeg | Alto | Elegir opción 1 o 2 de la sección 6 y revisarla con un abogado |
| Cambios externos (yt-dlp, Gemini, modelos retirados) | Medio-alto | Actualizaciones, lista de modelos remota, año de actualizaciones incluido |
| Privacidad del nivel gratuito de Gemini | Medio | Aviso claro, recomendar clave de pago |
| Antivirus y falsos positivos | Medio | Modo carpeta, firma, envío a antivirus |
| Soporte de un solo desarrollador | Medio | Logs exportables, guía de instalación, FAQ, límite de equipos soportados |
| Pérdida de datos de la biblioteca | Medio | Copia de seguridad y validación (hallazgo 1) |
| Piratería | Bajo-medio | Medidas proporcionadas de la sección 9; valor en actualizaciones |
| Cobros y fiscalidad desde RD | Medio | Plataforma intermediaria + contador |

## 12. Hoja de ruta priorizada

Dificultad: B = baja, M = media, A = alta. Prioridad: P1 antes de cualquier beta, P2 antes de vender, P3 después.

| # | Tarea | Prior. | Dif. | Depende de | Beneficio | Riesgo |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Decisión de entrada (archivo local primero) y posicionamiento «tus vídeos» | P1 | B | — | Reduce el riesgo legal | Bajo |
| 2 | Consulta legal: FFmpeg, YouTube, marca, EULA | P1 | M | 1 | Evita bloqueos al lanzar | Bajo |
| 3 | `MODO_GENERADOR` (pausar publicación) | P1 | M | — | Producto enfocado | Medio |
| 4 | Rutas a AppData | P1 | M | — | Permite instalar | Medio |
| 5 | Copia de seguridad y validación de la biblioteca | P1 | B | 4 | Evita pérdida de datos | Bajo |
| 6 | Transcripción por trozos | P1 | M | — | Soporta vídeos largos | Medio |
| 7 | Logs a archivo + exportar diagnóstico | P1 | B | 4 | Soporte viable | Bajo |
| 8 | Valores por defecto neutros, sin marcas de terceros | P1 | B | — | Evita problemas legales | Bajo |
| 9 | Dependencias fijadas + pruebas básicas | P2 | M | — | Estabilidad | Bajo |
| 10 | Primer arranque guiado (clave, modelo, FFmpeg) | P2 | M | 4 | Instalación sin ayuda | Medio |
| 11 | Lista de modelos y precios de Gemini actualizables | P2 | B | — | Menos roturas | Bajo |
| 12 | FFmpeg: opción elegida en la sección 6 | P2 | M | 2 | Cumplimiento | Medio |
| 13 | Instalador (PyInstaller + Inno Setup) | P2 | M | 4, 12 | Distribución | Medio |
| 14 | Licencias (clave + firma + offline + 2 equipos) | P2 | M | cuenta de cobro | Monetizar | Medio |
| 15 | Cuenta en plataforma de cobro y pruebas de pago desde RD | P2 | B | — | Poder cobrar | Medio |
| 16 | Actualizaciones automáticas | P2 | M | 13 | Mantener el producto vivo | Medio |
| 17 | Modo de prueba limitado | P2 | B | 14 | Conversión | Bajo |
| 18 | Beta cerrada con 20 testers y métricas | P2 | M | 13 | Validar | Bajo |
| 19 | Firma de código | P3 | M | 13 | Menos avisos de Windows | Medio |
| 20 | Paquete GPU opcional | P3 | A | 13 | Velocidad en NVIDIA | Alto |
| 21 | Plan Pro con créditos y proxy | P3 | A | demanda | Ingreso recurrente | Alto |
| 22 | Publicación (código pausado) como módulo extra | P3 | M | 3 | Valor adicional | Medio |

**Para el directo de 24 horas (Alofoke):** se piensa aparte. Requiere transcripción por trozos (tarea 6) y un modo de procesamiento por bloques mientras el directo sigue en curso. Además aplica la sección 6 con más fuerza.

## Fuentes consultadas

- Documentación y páginas de precios de Lemon Squeezy (países de pago, retiros), Gumroad (tarifas, claves), Polar (países y pagos), Freemius.
- Página legal de FFmpeg (ffmpeg.org/legal.html) y texto de licencia de FFmpeg.
- Términos de YouTube según varias fuentes secundarias.
- Condiciones del nivel gratuito de Gemini según documentación y análisis de terceros.
- Tus logs y el código del proyecto de este chat.

## Límites de este análisis

- No es asesoría legal ni fiscal. Todo lo marcado **\[Verificar\]** necesita confirmación de un abogado, un contador o el documento vigente del proveedor.
- No probé el instalador, la firma de código, el comportamiento en otros equipos ni una publicación real en redes.
- Los costos de Gemini son estimaciones; mide tu consumo real con `gasto.json`.
- No investigué precios de competidores: valida el precio con usuarios reales.
