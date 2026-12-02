/* ============================================================================
 * ThunderClips · Sistema de Idioma de Interfaz (ES / EN)
 * Traduce de forma instantánea y reversible toda la UI estática y dinámica.
 * ============================================================================ */
(function () {
  'use strict';

  const STORAGE_KEY = 'tc_ui_lang';

  // Diccionario principal Español -> English (claves normalizadas sin espacios extra)
  const DICT = {
    // ── Splash & Generales ──
    'Iniciando...': 'Starting...',
    'Acceder directamente': 'Open directly',
    'Cargando biblioteca, clips y hardware...': 'Loading library, clips, and hardware...',
    'Detectando capacidad de hardware': 'Detecting hardware capabilities',
    'ThunderClips': 'ThunderClips',
    'AI Viral Clip Studio': 'AI Viral Clip Studio',

    // ── Sidebar / Navegación izquierda ──
    'Clipeador de Vídeos': 'Video Clipper',
    'Editor de Clips Manual': 'Manual Clip Editor',
    'Directos en Vivo': 'Live Streams',
    'EN VIVO': 'LIVE',
    'Clips Generados': 'Generated Clips',
    'Cola de Subida': 'Upload Queue',
    'Almacenamiento y Copia': 'Storage & Backup',
    'Configuración': 'Settings',
    'Cuota Diaria': 'Daily Quota',
    'Actualizar app': 'Update app',
    'NUEVA': 'NEW',
    'Idioma': 'Language',
    'Apoyar en Ko-fi': 'Support on Ko-fi',
    'Invítame un café · xavi6709': 'Buy me a coffee · xavi6709',
    'Feedback / Bugs': 'Feedback / Bugs',
    'Ayúdanos a mejorar': 'Help us improve',
    'Feedback, Bugs y Contacto': 'Feedback, Bugs & Contact',
    '¿Encontraste un fallo o tienes una idea? Reporta directo en GitHub o escribe a xaviercuevas071@gmail.com.':
      'Found a bug or have an idea? Report on GitHub Issues or email xaviercuevas071@gmail.com.',
    'Enviar Feedback / Reportar Bug': 'Send Feedback / Report Bug',
    'Feedback y Reporte de Bugs': 'Feedback & Bug Report',
    'Tu reporte ayuda a mejorar ThunderClips para todos': 'Your report helps improve ThunderClips for everyone',
    'Bug / Error': 'Bug / Error',
    'Sugerencia / Idea': 'Feature / Idea',
    'Pregunta': 'Question',
    'Resumen corto:': 'Short summary:',
    '¿Qué ocurrió o qué mejorarías?': 'What happened or what would you improve?',
    'Solo se incluye la versión (v0.4.6) y el texto que escribas. Nunca se envían tus API keys ni vídeos.':
      'Only the version (v0.4.6) and your text are included. Your API keys and videos are never shared.',
    'Enviar por Correo': 'Send via Email',
    'Abrir en GitHub': 'Open on GitHub',
    'Copiar': 'Copy',
    'Listo para crear': 'Ready to create',
    'Cerrar / Minimizar': 'Close / Minimize',
    'Ver novedades': "What's new",
    'Más tarde': 'Later',
    'Actualizar ahora': 'Update now',

    // ── Tab 1: Clipeador de Vídeos ──
    'Clipeador de Vídeos y Archivos': 'Video & File Clipper',
    'Ingresa un vídeo local o enlace web para recortar los mejores momentos en formato 9:16.':
      'Drop a local video or paste a link to clip the best moments into 9:16 vertical format.',
    'Clips generados hoy': 'Clips created today',
    'Clips favoritos': 'Favorite clips',
    'Vídeos procesados': 'Videos processed',
    'Plan Gratis': 'Free Plan',
    'Google AI · $0.00 / Sin tarjeta': 'Google AI · $0.00 / No card',
    'Activa tu API Key gratis de Google Gemini para mejores clips':
      'Activate your free Google Gemini API Key for better clips',
    'Sin tu clave de Google, la app usa análisis básico local. Conseguirla en Google AI Studio es gratis y toma 30 segundos.':
      'Without your Google key, the app uses basic local analysis. Getting one in Google AI Studio is free and takes 30 seconds.',
    'Configurar Key Gratis': 'Set Up Free Key',
    'Clipeador IA requiere tu API Key gratuita de Google Gemini':
      'AI Clipper requires your free Google Gemini API Key',
    'Configurar API Key Gratis': 'Set Up Free API Key',
    'Usar Editor Manual Gratis': 'Use Free Manual Editor',
    'Slots Fijos de Trabajo (Vídeos y Archivos)': 'Fixed Work Slots (Videos & Files)',
    'Módulos persistentes según tu plan. Puedes cargar 1, 2 o los 3 simultáneamente sin repetir enlaces.':
      'Persistent modules based on your hardware plan. Load 1, 2, or 3 simultaneously without repeating links.',
    'Plan': 'Plan',
    'CÓMPUTO:': 'COMPUTE:',
    '(1 Vídeo = 2 CP · 1 Directo = 1 CP)': '(1 Video = 2 CP · 1 Stream = 1 CP)',
    'Vídeos': 'Videos',
    'Directos': 'Streams',
    'Equilibrado': 'Balanced',
    'Más Directos': 'More Streams',
    'Más Vídeos': 'More Videos',
    'Iniciar Secuencia': 'Start Sequence',
    'En espera': 'Waiting',
    'Introduce un vídeo para comenzar': 'Add a video to begin',
    'Preparando': 'Preparing',
    'Transcribiendo': 'Transcribing',
    'Analizando': 'Analyzing',
    'Editando': 'Editing',
    'Completado': 'Completed',
    'Concurrencia: 1 vídeo a la vez + 1 directo': 'Concurrency: 1 video at a time + 1 stream',
    'Pausar Cola': 'Pause Queue',
    'Reanudar Cola': 'Resume Queue',
    '+ Añadir Lote': '+ Add Batch',
    'Limpiar': 'Clear',
    'No hay vídeos en cola de espera. Puedes añadir varios enlaces para que se procesen uno tras otro sin congelar tu PC.':
      'No videos in queue. You can add multiple links to process one after another without freezing your PC.',
    'Últimos Clips Creados': 'Latest Created Clips',
    'Ver todos': 'View all',
    'Aún no has generado clips hoy. Inicia un nuevo proyecto arriba.':
      'No clips generated today yet. Start a new video above.',
    'Archivo Local': 'Local File',
    'Pegar URL': 'Paste URL',
    'Analizar y Clipear': 'Analyze & Clip',
    'Configurar': 'Configure',
    'Detener': 'Stop',
    'Quitar': 'Remove',
    'Bloqueado': 'Locked',
    'Listo': 'Ready',
    'Procesando...': 'Processing...',
    'Subir Archivo': 'Upload File',
    'Elegir vídeo local': 'Choose local video',

    // ── Tab 2: Editor Manual ──
    'Historial de Proyectos': 'Project History',
    'Gestiona tus directos y sesiones de clips. Abre un proyecto existente o crea uno nuevo al instante.':
      'Manage your streams and clip sessions. Open an existing project or create a new one instantly.',
    'Crear Nuevo Proyecto': 'Create New Project',
    'Menú': 'Menu',
    'Proyectos': 'Projects',
    'Inicio': 'Home',
    'Guardado': 'Saved',
    'Guardar': 'Save',
    '-- Vídeo del Proyecto --': '-- Project Video --',
    'Local': 'Local',
    'URL': 'URL',
    'Directo DVR': 'Live DVR',
    'Clips': 'Clips',
    'IA': 'AI',
    'Render Todos': 'Render All',
    'Aún no hay clips creados': 'No clips created yet',
    'Cancelar render': 'Cancel render',
    'Selecciona una opción para configurar': 'Select an option to configure',
    'Activo': 'Active',
    'Volver': 'Back',
    'Encuadre 9:16': '9:16 Framing',
    'Blur Fondo': 'Blur Background',
    'IA Enfoque': 'AI Focus',
    '9:16 Hablante Activo': '9:16 Active Speaker',
    'Posición X del Encuadre:': 'Frame X Position:',
    'Presets Gamer (Cámara y Juego):': 'Gamer Presets (Camera & Game):',
    'Cam Derecha': 'Right Cam',
    'Cam Izquierda': 'Left Cam',
    'Centrado': 'Centered',
    'Solo Juego (Sin Cam)': 'Game Only (No Cam)',
    'La IA detectará automáticamente a los participantes y conmutará el plano hacia quien esté hablando en cada momento.':
      'AI will automatically detect speakers and switch the frame to whoever is talking.',
    '9:16 con seguimiento dinámico del hablante activo: la IA genera los keyframes de recorte en el renderizado.':
      '9:16 with dynamic active speaker tracking: AI generates crop keyframes during rendering.',
    'Zoom del Plano:': 'Frame Zoom:',
    'Plantilla de Estilo:': 'Style Template:',
    'Hormozi Viral (Amarillo / Blanco)': 'Hormozi Viral (Yellow / White)',
    'MrBeast (Amarillo / Cian con Borde)': 'MrBeast (Yellow / Cyan Outline)',
    'Cyberpunk Neón (Cian / Magenta)': 'Cyberpunk Neon (Cyan / Magenta)',
    'Clean Minimalista (Blanco Elegante)': 'Clean Minimalist (Sleek White)',
    'Impact Bold (Negrita Clásica)': 'Impact Bold (Classic Bold)',
    'Tamaño de Letra:': 'Font Size:',
    'Normal (13px)': 'Normal (13px)',
    'Grande (16px)': 'Large (16px)',
    'Extra Grande (19px)': 'Extra Large (19px)',
    'Posición Vertical:': 'Vertical Position:',
    'Inferior (Reels/TikTok)': 'Bottom (Reels/TikTok)',
    'Centro': 'Center',
    'Superior': 'Top',
    'Color de Palabra Resaltada:': 'Highlighted Word Color:',
    'Efecto Karaoke (Palabra por palabra dinámico)': 'Karaoke Effect (Dynamic word-by-word)',
    'Transcribir / Editar Subtítulos del Clip': 'Transcribe / Edit Clip Subtitles',
    'Filtro de Color / LUT Viral:': 'Color Filter / Viral LUT:',
    'Color Original (Estándar)': 'Original Color (Standard)',
    'Vívido & Saturado (Para Redes)': 'Vivid & Saturated (Social)',
    'Cinemático Teal & Orange': 'Cinematic Teal & Orange',
    'Alto Contraste Punch': 'High Contrast Punch',
    'Calidad de Exportación:': 'Export Quality:',
    'Full HD 1080p · 60 FPS (Máxima Calidad)': 'Full HD 1080p · 60 FPS (Max Quality)',
    'Full HD 1080p · 30 FPS (Rápido)': 'Full HD 1080p · 30 FPS (Fast)',
    'HD 720p (Ultra Ligero)': 'HD 720p (Ultra Light)',
    'Iniciar IA': 'Start AI',
    'Contenido:': 'Content:',
    'General / Variado': 'General / Mixed',
    'General / Viral': 'General / Viral',
    'Gaming / Stream': 'Gaming / Stream',
    'Gaming / Gameplay / Stream': 'Gaming / Gameplay / Stream',
    'Gaming / Stream / Gameplay': 'Gaming / Stream / Gameplay',
    'Charla / Podcast': 'Talk / Podcast',
    'Podcast / Debate / Entrevista': 'Podcast / Debate / Interview',
    'Podcast / Debate / Careo': 'Podcast / Debate / Panel',
    'Video-Reacción': 'Reaction Video',
    'Deportes / Fútbol / Clímax': 'Sports / Football / Highlights',
    'Deportes / Fútbol / UFC': 'Sports / Football / UFC',
    'Reacciones': 'Reactions',
    'IRL / Vlogs / Calle': 'IRL / Vlogs / Street',
    'Educativo / Tutorial / Docu': 'Educational / Tutorial / Doc',
    'Educativo / Docu / Tutorial': 'Educational / Doc / Tutorial',
    'Música / Freestyle / Show': 'Music / Freestyle / Show',
    'Reality / Salseo / Debate': 'Reality / Drama / Debate',
    'Sensibilidad:': 'Sensitivity:',
    'Alta (Más clips)': 'High (More clips)',
    'Equilibrada': 'Balanced',
    'Solo Clímax': 'Highlights Only',
    'Detector de Momentos Virales': 'Viral Moments Detector',
    'Vídeo Original · Marcado de Encuadres': 'Original Video · Frame Marking',
    'Canal · Plataforma': 'Channel · Platform',
    'Sync Visor': 'Sync Preview',
    'Fin & Guardar': 'Finish & Save',
    'Sin vídeo cargado en el visor': 'No video loaded in preview',
    'Abre un vídeo local, pega una URL o graba un directo en vivo con margen DVR CapCut (30–60 min).':
      'Open a local video, paste a URL, or record a live stream with a 30–60 min DVR buffer.',
    'CÁMARA (Superior 9:16)': 'CAMERA (Top 9:16)',
    'CONTENIDO PRINCIPAL (Inferior 9:16)': 'MAIN CONTENT (Bottom 9:16)',
    'Enfoque Inteligente Activo · Seguimiento Dinámico con IA':
      'Smart Focus Active · Dynamic AI Tracking',
    'Vídeo 16:9 Completo · Relleno Blur Translúcido':
      'Full 16:9 Video · Translucent Blur Fill',
    'Ampliar': 'Expand',
    'ZONA SUPERIOR UI (NO TAPAR)': 'TOP UI ZONE (DO NOT COVER)',
    'DESCRIPCIÓN / BOTONES REELS-TIKTOK': 'DESCRIPTION / REELS-TIKTOK BUTTONS',
    'Escenas': 'Scenes',
    'Silencios': 'Silences',
    'Dividir [S]': 'Split [S]',
    'Punto A [I]': 'Point A [I]',
    'Punto B [O]': 'Point B [O]',
    'Añadir Clip [K]': 'Add Clip [K]',
    'Inicio:': 'Start:',
    'Fin:': 'End:',
    'Configurar Clip': 'Clip Settings',
    'Subtítulos': 'Subtitles',
    'Renderizar 9:16': 'Render 9:16',
    'Atajos:': 'Shortcuts:',
    'Corte 1s [A➔B]': '1s Fast Cut [A➔B]',
    'Renderizar 9:16 [A➔B]': 'Render 9:16 [A➔B]',

    // ── Tab 3: Directos en Vivo ──
    'Graba en bloques continuos (5–15 min) y analiza con IA en paralelo sin cortar la captura entre tramos.':
      'Records in continuous chunks (5–15 min) and analyzes with AI in parallel without interrupting capture.',
    'Inactivo': 'Idle',
    'Estado de transmisión': 'Stream status',
    'Bloques procesados': 'Processed chunks',
    'Clips en caliente': 'Live clips',
    'Tiempo de emisión': 'Stream uptime',
    'Matriz de Directos en Vivo': 'Live Streams Matrix',
    'Volver a la Matriz': 'Back to Matrix',
    'Transmisión Finalizada con Éxito': 'Stream Finished Successfully',
    'Se han analizado todos los fragmentos del directo.': 'All stream segments have been analyzed.',
    'Ver Clips del Directo': 'View Stream Clips',
    'Nuevo Directo': 'New Live Stream',
    'Últimos Clips de Directos en Vivo': 'Latest Live Stream Clips',
    'Momentos y cortes virales extraídos exclusivamente de transmisiones de YouTube, Twitch, Kick y TikTok.':
      'Viral moments extracted from YouTube, Twitch, Kick, and TikTok live streams.',
    'Ver Colección Completa': 'View Full Collection',
    'Aún no hay clips generados de directos': 'No live stream clips generated yet',
    'Inicia la captura de un directo arriba para comenzar a extraer momentos virales automáticamente.':
      'Start capturing a live stream above to automatically extract viral moments.',
    'Encuadres Inteligentes 9:16 Aplicados por la IA': 'Smart 9:16 AI Framing Modes',
    'Auto-Adaptativo Dinámico': 'Dynamic Auto-Adaptive',
    'Detecta dinámicamente quién tiene la palabra o planos de impacto y conmuta suavemente el encuadre vertical.':
      'Dynamically detects who is speaking or impact shots and smoothly switches vertical framing.',
    'Seguimiento Facial & Voz': 'Face & Voice Tracking',
    'Enfoque centrado continuo sobre el presentador con paneo suave para mantener al orador siempre en el centro 9:16.':
      'Continuous centered focus on the speaker with smooth panning to keep them centered in 9:16.',
    'Pantalla Dividida (Reacción)': 'Split Screen (Reaction)',
    'Vídeo o gameplay analizado en la mitad superior y la reacción gestual del creador en la mitad inferior.':
      'Gameplay or video in the top half and the creator reaction in the bottom half.',
    'Doble Plano / Split 50-50': 'Dual Shot / 50-50 Split',
    'Divide la toma en dos mitades simétricas para capturar simultáneamente las reacciones de ambos oradores.':
      'Splits the frame into two symmetrical halves to capture both speakers simultaneously.',

    // ── Tab 4: Biblioteca / Clips Generados ──
    'Biblioteca de Vídeos': 'Video Library',
    'Selecciona un vídeo para entrar a su colección de clips generados.':
      'Select a video to browse its generated clips collection.',
    'Actualizar': 'Refresh',
    'Todos los vídeos': 'All videos',
    'Más recientes': 'Most recent',
    'Todos los Canales': 'All Channels',
    'Volver a todos los vídeos': 'Back to all videos',
    'VÍDEO PROCESADO': 'PROCESSED VIDEO',
    'Título del Vídeo': 'Video Title',
    'Canal': 'Channel',
    'Fecha': 'Date',
    'Generar Más Clips': 'Generate More Clips',
    'Abrir Carpeta de Clips': 'Open Clips Folder',
    'Ver Fuente Original': 'View Original Source',
    'Buscando momentos virales frescos sin repetir...': 'Finding fresh viral moments without duplicates...',
    'Ver Ranuras': 'View Slots',
    'Orden cronológico': 'Chronological order',
    'Mayor viralidad (Score)': 'Highest virality (Score)',
    'Más largos primero': 'Longest first',
    'Más cortos primero': 'Shortest first',
    'Seleccionar varios clips': 'Select multiple clips',
    'Marcar todos como favoritos': 'Mark all as favorites',
    'Abrir carpeta en el Explorador': 'Open folder in Explorer',
    'Aplica acciones masivas con un solo clic': 'Apply bulk actions in one click',
    'Seleccionar Todos': 'Select All',
    'Favoritos': 'Favorites',
    'Copiar Rutas': 'Copy Paths',
    'Eliminar': 'Delete',
    'Cancelar': 'Cancel',
    'Todos': 'All',

    // ── Tab 5: Almacenamiento y Copia ──
    'Almacenamiento y Copia de Seguridad': 'Storage & Backup',
    'Monitoreo del margen de disco físico, depuración transparente organizada por vídeo y respaldo en Google Drive Online.':
      'Physical disk monitoring, transparent per-video cleanup, and Google Drive Online backup.',
    'Actualizar Estado': 'Refresh Status',
    'Visualización gráfica de la capacidad total del disco, margen de espacio libre y consumo de ThunderClips.':
      'Visual breakdown of total disk capacity, free space, and ThunderClips usage.',
    'Ocupación global del disco duro': 'Overall disk usage',
    'Capacidad Total': 'Total Capacity',
    'Sistema y Otros': 'System & Others',
    'Margen Libre': 'Free Space',
    'Identifica rápidamente qué tipo de contenido ocupa más espacio':
      'Quickly identify what type of content uses the most space',
    'Depuración de Archivos Organizada y Limpieza Segura': 'Organized File Cleanup & Safe Purge',
    'Identifica y elimina de forma 100% segura vídeos crudos de varios GB y cachés WAV sin tocar ninguno de tus clips preferidos.':
      'Safely find and remove multi-GB raw videos and WAV caches without touching any of your saved clips.',
    'Vídeos Crudos / Fuentes': 'Raw Videos / Sources',
    'Calculando...': 'Calculating...',
    'Eliminar Solo Vídeos Crudos': 'Delete Raw Videos Only',
    'Temporales y Caché': 'Temp & Cache Files',
    'Pistas de audio WAV para transcripción de Whisper, fragmentos incompletos y cachés de prueba descartables.':
      'WAV audio tracks for Whisper transcription, incomplete chunks, and disposable cache files.',
    'Purgar Todos los Temporales': 'Purge All Temp Files',
    'Clips 9:16 Generados': 'Generated 9:16 Clips',
    'Ver en Biblioteca': 'View in Library',
    'Borrar Publicados': 'Delete Published',
    'Todo por Proyectos': 'All by Project',
    'Solo Vídeos Crudos (GB)': 'Raw Videos Only (GB)',
    'Solo Clips Guardados (9:16)': 'Saved Clips Only (9:16)',
    'Solo Temporales y Caché': 'Temp & Cache Only',
    'Seleccionar todo visible': 'Select all visible',
    'Marcar Fuentes Pesadas': 'Select Large Sources',
    'Marcar Temporales': 'Select Temp Files',
    'Marcar Clips Publicados': 'Select Published Clips',
    'Proteger Favoritos': 'Protect Favorites',
    'Eliminar Seleccionados...': 'Delete Selected...',
    'Cargando proyectos de vídeo y desglosando archivos en workspace...':
      'Loading video projects and scanning workspace files...',
    'Copia de Seguridad en Google Drive Online (Nube Directa)':
      'Google Drive Online Backup (Direct Cloud)',
    'Respaldo directo en tu cuenta de Google Drive en la nube. Sin necesidad de tener instalado el cliente de escritorio en tu PC.':
      'Direct backup to your Google Drive cloud account. No desktop client required.',
    'Sin conectar': 'Not connected',
    'Conexión directa con Google Cloud API': 'Direct Google Cloud API connection',
    'Inicia sesión en tu cuenta de Google para respaldar y sincronizar tus clips y biblioteca en tu Google Drive online.':
      'Sign in to your Google account to back up and sync your clips and library to Google Drive.',
    'Conectar con Google Drive Online': 'Connect Google Drive Online',
    'Incluir archivos de vídeo MP4 en la nube': 'Include MP4 video files in cloud backup',
    'Hacer copia de seguridad en la nube ahora': 'Back up to cloud now',
    'Restaurar copia desde Google Drive Online': 'Restore backup from Google Drive Online',

    // ── Tab 6: Configuración ──
    'Personaliza el idioma, tu clave de IA Gemini, modelo de Whisper y estilos de subtítulos.':
      'Customize interface language, your Gemini AI key, Whisper model, and subtitle styles.',
    'Repetir Tutorial Interactivo': 'Replay Interactive Tutorial',
    'Guardar Cambios': 'Save Changes',
    'Idioma de la Interfaz': 'Interface Language',
    'Cambia el idioma de los menús y botones de ThunderClips al instante.':
      'Switch ThunderClips menus and buttons language instantly.',
    'Actualizaciones de ThunderClips': 'ThunderClips Updates',
    'Actualiza en 1 clic sin borrar tu sesión, clips, biblioteca ni clave de Gemini.':
      'Update in 1 click without losing your clips, library, or Gemini API key.',
    'Nueva versión disponible': 'New version available',
    'Lista para instalar de forma segura.': 'Ready to install safely.',
    'Buscar Actualizaciones': 'Check for Updates',
    'Actualizar Motor de Descarga (yt-dlp)': 'Update Download Engine (yt-dlp)',
    'Conteo de Clips & Límite Diario de Producción': 'Clip Counter & Daily Production Limit',
    'Control inteligente de cuota cada 24 horas para balancear el ritmo de trabajo de tu PC y APIs.':
      'Smart 24-hour quota control to balance your PC workload and API usage.',
    'Dentro del límite': 'Within limit',
    'Clips generados hoy (ciclo 24h)': 'Clips created today (24h cycle)',
    'Histórico total en biblioteca': 'All-time clips in library',
    'Reinicio del ciclo de 24 horas': '24-hour cycle reset',
    'Seleccionar límite diario:': 'Select daily limit:',
    'Ilimitado': 'Unlimited',
    'Pausar cola automáticamente al completar el límite':
      'Automatically pause queue when limit is reached',
    'El contador se restablece estrictamente al reiniciar el ciclo de 24 horas (sin reinicio manual).':
      'Counter resets strictly at the end of the 24-hour cycle (no manual reset).',
    'Motor de Inteligencia Artificial (Google Gemini)': 'AI Engine (Google Gemini)',
    'Facturación NO necesaria · 100% Gratuito ($0.00 / Sin tarjeta)':
      'NO Billing Required · 100% Free ($0.00 / No credit card)',
    'Plan Oficial Recomendado': 'Official Recommended Plan',
    '$0.00 Costo real': '$0.00 Real cost',
    '1,500 solicitudes gratis / día': '1,500 free requests / day',
    'Sin tarjeta bancaria': 'No credit card',
    'Whisper local 100% gratis': '100% free local Whisper',
    '¿Cuándo es necesaria la facturación de IA?': 'When is AI billing actually needed?',
    'Solo en casos excepcionales de escala masiva o empresarial:':
      'Only for massive or enterprise-scale usage:',
    'Para el 99.9% de los creadores y podcasts, el plan gratis es más que suficiente.':
      'For 99.9% of creators and podcasts, the free tier is more than enough.',
    'API Key de Google Gemini': 'Google Gemini API Key',
    'Obtener clave gratis': 'Get free key',
    'Tu clave se almacena de forma 100% privada y local en tu ordenador.':
      'Your key is stored 100% privately and locally on your computer.',
    'Modelo de Inteligencia Artificial Optimizado': 'Optimized AI Model',
    'Mejor Agudeza Viral': 'Best Viral Accuracy',
    'Análisis semántico de momentos virales, ganchos y jerga urbana (2-3s de respuesta · 1,500 análisis gratis al día con respaldo automático).':
      'Semantic analysis of viral moments, hooks, and slang (2-3s response · 1,500 free analyses/day with automatic fallback).',
    'Modalidad de tu Clave de Gemini': 'Your Gemini Key Mode',
    'Plan Gratuito de Google AI': 'Google AI Free Tier',
    'Recomendado · $0.00': 'Recommended · $0.00',
    '1,500 análisis al día incluidos gratis. Sin tarjeta bancaria, sin facturas y sin riesgo de cobro.':
      '1,500 free analyses per day included. No card, no invoices, and zero risk of charges.',
    'Cuenta de Pago por Uso (Google Cloud)': 'Pay-as-you-go Account (Google Cloud)',
    'Solo si tienes tarjeta': 'Only if you added a card',
    'Solo si vinculaste facturación bancaria en GCP y quieres fijar un tope diario de gasto en dólares.':
      'Only if you linked billing in GCP and want to set a daily USD spending cap.',
    'Tope Máximo Diario en USD (Protección de Tarjeta)': 'Max Daily Cap in USD (Card Protection)',
    '$3.00 (Estándar)': '$3.00 (Standard)',
    'Frena automáticamente el análisis si se alcanza este importe estimado para proteger tu saldo.':
      'Automatically pauses AI analysis if this estimated amount is reached.',
    'Transcripción de Audio Local (Faster-Whisper)': 'Local Audio Transcription (Faster-Whisper)',
    'Ejecución 100% Offline int8': '100% Offline int8 Execution',
    'Modelo Whisper Local': 'Local Whisper Model',
    'Ultra rápido, para pruebas en PCs de bajos recursos.': 'Ultra fast, for testing on low-spec PCs.',
    'Rápido y fluido con buena precisión.': 'Fast and smooth with solid accuracy.',
    'Recomendado': 'Recommended',
    'Equilibrio perfecto entre velocidad y ortografía.': 'Best balance between speed and accuracy.',
    'Máxima fidelidad acústica en jergas y ruidos.': 'Highest acoustic accuracy in slang and noise.',
    'Idioma predeterminado (Audio, Subtítulos e IA)': 'Default Language (Audio, Subtitles & AI)',
    'Español (Transcribe y titula en español con jergas)': 'Spanish (Transcribes and titles in Spanish)',
    'Inglés / English (Streams y vídeos en inglés sin mezclar jergas)': 'English (English videos & streams)',
    'Automático (Detecta Español o Inglés en cada vídeo/directo)': 'Auto (Detects Spanish or English per video/stream)',
    'También puedes cambiar el idioma de forma individual en cada Vídeo o Directo antes o durante el análisis.':
      'You can also override the language individually per Video or Live Stream.',
    'Vocabulario y Palabras Clave Personalizadas': 'Custom Vocabulary & Keywords',
    'Nombres propios específicos o jergas adicionales que quieres reforzar manualmente.':
      'Specific names or custom terms you want Whisper & Gemini to recognize.',
    'Mega Diccionario de Jergas (ES / EN · 700+ Modismos)': 'Urban & Streaming Slang Dictionary (ES / EN · 700+ Terms)',
    'Whisper y Gemini adaptan el audio a los modismos activos (RD, PR, Colombia, México, Argentina, España, USA, UK, etc.).':
      'Whisper and Gemini adapt audio recognition to active regional slang (US, UK, LatAm, Spain, etc.).',
    'Calidad de Descarga (antes de empezar):': 'Download Quality (before starting):',
    'Calidad / Resolución:': 'Quality / Resolution:',
    'Original / Máxima (4K)': 'Original / Max (4K)',
    'Full HD 1080p (Recomendado)': 'Full HD 1080p (Recommended)',
    'HD 720p (Descarga más rápida)': 'HD 720p (Faster download)',
    '480p Ligera (Menos peso)': '480p Light (Smaller file)',
    'Traer vídeo desde un enlace': 'Import video from a link',
    'Empezar': 'Start',
    'Pegar': 'Paste',
    'Nombre del Proyecto:': 'Project Name:',
    'Carpeta de Almacenamiento:': 'Storage Folder:',
    'Por Defecto': 'Default',
    'Fuente del Vídeo (Archivo Local o Enlace URL):': 'Video Source (Local File or URL):',
    'Iniciar Tour Guiado (14 pasos)': 'Start Guided Tour (14 steps)',
    'Explorar & Modificar Glosario': 'Browse & Edit Glossary',
    'Archivo cookies.txt para YouTube (Opcional)': 'YouTube cookies.txt File (Optional)',
    'Opcional': 'Optional',
    'Seleccionar .txt': 'Select .txt',
    'Estilo Visual de Clips 9:16': '9:16 Clips Visual Style',
    'Plantilla de Subtítulos Animados (Opus Style)': 'Animated Subtitle Template (Opus Style)',
    'Karaoke Dinámico': 'Dynamic Karaoke',
    'Amarillo neón + blanco, salto palabra a palabra y emojis de impacto.':
      'Neon yellow + white, word-by-word pop and impact emojis.',
    'Minimalista Blanco': 'Minimalist White',
    'Limpio': 'Clean',
    'Elegancia pura y limpia': 'Pure clean elegance',
    'Blanco puro con sombra sutil y lectura pausada sin saturación.':
      'Pure white with subtle shadow for clean, effortless reading.',
    'Urbano Neón': 'Urban Neon',
    'Cian eléctrico y acento morado para podcasts callejeros y directos.':
      'Electric cyan and violet accents for podcasts and live streams.',
    'Emojis Automáticos Contextuales': 'Automatic Contextual Emojis',
    'Detecta palabras clave (dinero, fuego, locura, risas) e inserta iconos contextuales en el subtítulo animado.':
      'Detects keywords (money, fire, hype, laughs) and inserts contextual icons into subtitles.',
    'Split-Screen Inteligente': 'Smart Split-Screen',
    'Encuadra verticalmente a 2 personas cuando ambas están conversando.':
      'Vertically frames 2 people when both are speaking.',
    'Gancho Título en Pantalla': 'On-Screen Hook Title',
    'Muestra el titular de impacto en los primeros 3 segundos del clip.':
      'Displays an attention-grabbing headline during the first 3 seconds of the clip.',
    'Texto de Marca de Agua': 'Watermark Text',
    'Aparecerá sutilmente en la esquina superior del clip.':
      'Appears subtly in the top corner of the clip.',
    'Centro Legal y Cumplimiento Normativo': 'Legal Center & Compliance',
    'Consentimiento Aceptado': 'Consent Accepted',
    'Consultar Términos, Cookies, Privacidad y Licencias': 'View Terms, Cookies, Privacy & License',
    'Diagnóstico de Motores y Servicios': 'Engines & Services Diagnostics',
    'Ver Logs': 'View Logs',
    'Reverificar': 'Recheck',
    'Motor Local CPU int8': 'Local CPU int8 Engine',
    'Conectado (Google AI)': 'Connected (Google AI)',
    'Sincronización local': 'Local sync',
    'Logs del Sistema y Telemetría': 'System Logs & Telemetry',
    'Copiar Log': 'Copy Log',
    'Telemetría en tiempo real: capturas de directos, Whisper, Gemini IA, renderizado 9:16 y distribución.':
      'Real-time telemetry: live captures, Whisper, Gemini AI, 9:16 rendering, and distribution.',

    // ── Modales comunes (Editor, Legal, Gemini, Cierre, Tutorial, Lote, etc.) ──
    'Editar': 'Edit',
    'Descripción y gancho': 'Description & Hook',
    'Título / Gancho Principal:': 'Title / Main Hook:',
    'Descripción del Clip (Redes y Hashtags):': 'Clip Description (Social & Hashtags):',
    'Guardar Gancho': 'Save Hook',
    'Editar Clip': 'Edit Clip',
    'Editar Gancho': 'Edit Hook',
    'Carpeta': 'Folder',
    'Copiar Gancho': 'Copy Hook',
    'Clip Actual': 'Current Clip',
    'ESTUDIO 9:16': '9:16 STUDIO',
    'SUBTÍTULOS': 'SUBTITLES',
    'PANTALLA': 'SCREEN',
    'Recorte': 'Trim',
    'Gancho': 'Hook',
    'Sonido': 'Audio',
    'Encuadre': 'Framing',
    'Redes': 'Social',
    'Calidad': 'Quality',
    'Aplicar': 'Apply',
    'Fijar Inicio': 'Set Start',
    'Fijar Fin': 'Set End',
    'Recortar y Guardar Clip': 'Trim & Save Clip',
    'Volumen del Clip:': 'Clip Volume:',
    'Silenciar': 'Mute',
    'Protección Anti-Content ID:': 'Anti-Content ID Protection:',
    'Activar': 'Enable',
    'Título Gancho en Pantalla:': 'On-Screen Hook Title:',
    'Visible': 'Visible',
    'Posición del Gancho:': 'Hook Position:',
    'Arriba': 'Top',
    'Abajo': 'Bottom',
    'Tamaño de Fuente:': 'Font Size:',
    'Color del Gancho:': 'Hook Color:',
    'Plantilla y Color de Subtítulos:': 'Subtitle Template & Color:',
    'Color Resaltado Karaoke:': 'Karaoke Highlight Color:',
    'Palabras por Golpe:': 'Words per Pop:',
    'Guardando Clip': 'Saving Clip',
    'Ajustando encuadre y subtítulos...': 'Adjusting framing and subtitles...',
    'Cancelar guardado': 'Cancel save',
    '¿Eliminar clip definitivamente?': 'Permanently delete clip?',
    'Esta acción no se puede deshacer': 'This action cannot be undone',
    '¿Deseas eliminar este clip de forma permanente? El archivo de vídeo y sus datos serán removidos.':
      'Are you sure you want to permanently delete this clip? The video file and its data will be removed.',
    'Conservar': 'Keep',
    'Guardar Perfil Personalizado': 'Save Custom Preset',
    'Guardar Perfil': 'Save Preset',
    'Guardar Preset': 'Save Preset',
    'Perfil de Ajustes:': 'Settings Profile:',
    'ThunderClips Recomendado (Por defecto · Score 7.5)': 'ThunderClips Recommended (Default · Score 7.5)',
    'ThunderClips Recomendado (Por defecto)': 'ThunderClips Recommended (Default)',
    'Élite Multimodal · Máxima Calidad (Score 7.8)': 'Multimodal Elite · Max Quality (Score 7.8)',
    'Máxima Viralidad (Score 8.0 · Top)': 'Max Virality (Score 8.0 · Top)',
    'Producción Masiva (Muchos clips · Score 6.0)': 'Bulk Production (More clips · Score 6.0)',
    'Reality / Live 24/7 (Ventana 15m)': 'Reality / Live 24/7 (15m Window)',
    'Idioma global': 'Global language',
    'Español': 'Spanish',
    'Español (ES)': 'Spanish (ES)',
    'Inglés': 'English',
    'Inglés (EN)': 'English (EN)',
    'Enfoque, Idioma y Criterio IA para este Vídeo': 'AI Focus, Language & Criteria for this Video',
    'Interpretación Semántica': 'Semantic Analysis',
    'Tipo de Contenido e Idioma IA:': 'Content Type & AI Language:',
    'Conecta tu API Key Gratis de Google Gemini': 'Connect Your Free Google Gemini API Key',
    'Paso rápido (30 seg) · 100% gratis sin tarjeta de crédito':
      'Quick setup (30 sec) · 100% free, no credit card needed',
    '1. Términos de Uso': '1. Terms of Use',
    '2. IA y Derechos de Autor': '2. AI & Copyright',
    '3. YouTube y Meta': '3. YouTube & Meta',
    '4. Privacidad y Cookies': '4. Privacy & Cookies',
    '5. Licencia Open Source': '5. Open Source License',
    'Aceptar y Continuar': 'Accept & Continue',
    'Entendido': 'Got it',
    'Cerrar': 'Close',
    'Salir': 'Exit',
    'Recargar': 'Reload',
    'Nuevo Proyecto de Clips': 'New Clips Project',
    'Crea una sesión de trabajo para tus cortes virales': 'Create a workspace session for your viral clips',
    'Crear Proyecto': 'Create Project',
    'Eliminar Proyecto': 'Delete Project',
    'Acción permanente y definitiva': 'Permanent and irreversible action',
    '¿Estás seguro de que deseas eliminar este proyecto y todos sus clips?':
      'Are you sure you want to delete this project and all its clips?',
    'Editor de Subtítulos del Clip': 'Clip Subtitle Editor',
    'Sincronizados en vivo con la vista previa 9:16 y el renderizado final':
      'Live-synced with 9:16 preview and final render',
    'Transcribir Audio con IA (Whisper)': 'Transcribe Audio with AI (Whisper)',
    'Añadir Línea Manual': 'Add Manual Line',
    'Guardar y Aplicar Subtítulos': 'Save & Apply Subtitles',
    'Renderizar': 'Render',
    'Ajustar': 'Fit',
    'Clip Principal': 'Main Clip',
    'Superposiciones': 'Overlays',
    'Herramienta': 'Tool',
    'Recorte fino (Inicio / Fin):': 'Fine Trim (Start / End):',
    'Velocidad del clip:': 'Clip Speed:',
    '0.5x Lento': '0.5x Slow',
    '0.75x Cámara Lenta': '0.75x Slow Motion',
    '1.5x Dinámico': '1.5x Dynamic',
    '2.0x Turbo': '2.0x Turbo',
    'Posición:': 'Position:',
    'Tamaño:': 'Size:',
    'Pequeño': 'Small',
    'Normal': 'Normal',
    'Grande': 'Large',
    'Destino:': 'Target:',
    'Estándar (30fps)': 'Standard (30fps)',
    'Espejo': 'Mirror',
    'Viñeta': 'Vignette',
    'Activar Subtítulos:': 'Enable Subtitles:',
    'Estilo:': 'Style:',
    'Palabras:': 'Words:',
    'Texto': 'Text',
    'Superposición': 'Overlay',
    'Elemento': 'Element',
    'Curva': 'Curve',
    'Iniciar Grabación DVR': 'Start DVR Recording',
    '¿Cerrar Editor y Salir?': 'Close Editor and Exit?',
    'Proyecto Activo': 'Active Project',
    'Tienes un proyecto en edición. Todos tus clips, encuadres y marcas se guardarán automáticamente antes de salir.':
      'You have an active project open. All your clips, framing, and markers will be auto-saved before exiting.',
    'Guardado Automático:': 'Auto-Save:',
    'SEGURO': 'SAFE',
    'Continuar Editando': 'Continue Editing',
    'Guardar y Salir': 'Save & Exit',
    'Añadir Múltiples Enlaces en Lote': 'Add Multiple Links in Batch',
    'Añadir a la Cola': 'Add to Queue',
    '¿Quieres un recorrido rápido por la app?': 'Want a quick tour of the app?',
    'En 30 segundos te mostramos dónde pegar tu vídeo, el Editor Manual gratis y cómo ajustar tu API Key de Gemini.':
      'In 30 seconds we will show you where to drop your video, the free Manual Editor, and how to set up your Gemini API Key.',
    'Quizás luego': 'Maybe later',
    'Iniciar Tour Guiado (9 pasos)': 'Start Guided Tour (9 steps)',
    'Clipeador IA': 'AI Clipper',
    'Saltar': 'Skip',
    'Anterior': 'Previous',
    'Siguiente': 'Next',
    'Logs Internos de ThunderClips': 'ThunderClips Internal Logs',
    'Cargando logs...': 'Loading logs...',
    'Nueva Versión Disponible': 'New Version Available',
    'ThunderClips se renueva constantemente': 'ThunderClips is constantly improving',
    'Versión actual': 'Current version',
    'Nueva versión': 'New version',
    'Novedades y Mejoras:': "What's New & Improvements:",
    'Descargando instalador...': 'Downloading installer...',
    '¿Cerrar ThunderClips?': 'Close ThunderClips?',
    'Minimizar a la bandeja': 'Minimize to tray',
    'Cerrar completamente': 'Quit completely',
    'Editar propiedades': 'Edit properties',
    'Duplicar clip': 'Duplicate clip',
    'Dividir en playhead': 'Split at playhead',
    'Copiar clip': 'Copy clip',
    'Pegar clip': 'Paste clip',
    'Eliminar clip': 'Delete clip',
    'Deshacer': 'Undo',
    'Rehacer': 'Redo',
    'Cortar': 'Cut',
    'Seleccionar todo': 'Select all',
  };

  // Patrones dinámicos con números / contadores
  const PATTERNS = [
    [/^(\d+)\s*\/\s*(\d+)\s+hoy$/i, '$1 / $2 today'],
    [/^(\d+)\s+clips?\s+restantes$/i, '$1 clips left'],
    [/^(\d+)\s+clips?\s+de\s+directos$/i, '$1 live clips'],
    [/^Versión\s+([\d.]+.*)$/i, 'Version $1'],
    [/^Paso\s+(\d+)\s+de\s+(\d+)$/i, 'Step $1 of $2'],
    [/^1\s+proyecto$/i, '1 project'],
    [/^(\d+)\s+proyectos$/i, '$1 projects'],
    [/^(\d+)\s+de\s+(\d+)$/i, '$1 of $2'],
    [/^(\d+)\s+elementos?\s+seleccionados?\s*\(([^)]+)\)$/i, '$1 items selected ($2)'],
    [/^Plan\s+Equilibrado\s*·\s*(\d+)\s+Slots?\s+Fijos?$/i, 'Balanced Plan · $1 Fixed Slots'],
    [/^Plan\s+Equilibrado\s*·\s*(\d+)\s+Directos?$/i, 'Balanced Plan · $1 Streams'],
    [/^Plan\s+Básico\s*·\s*(\d+)\s+Slots?\s+Fijos?$/i, 'Basic Plan · $1 Fixed Slots'],
    [/^Plan\s+Ultra\s*·\s*(\d+)\s+Slots?\s+Fijos?$/i, 'Ultra Plan · $1 Fixed Slots'],
    [/^slots?\s+listos?\s+para\s+procesar$/i, 'slots ready to process'],
    [/^Progreso de la cuota diaria:\s*(.*)$/i, 'Daily quota progress: $1'],
    [/^Actualización disponible:\s*(.*)$/i, 'Update available: $1'],
    [/^SLOT\s+(\d+)\s*·\s*BLOQUEADO$/i, 'SLOT $1 · LOCKED'],
    [/^SLOT\s+(\d+)\s*·\s*LISTO$/i, 'SLOT $1 · READY'],
    [/^SLOT\s+(\d+)\s*·\s*OCUPADO$/i, 'SLOT $1 · BUSY'],
    [/^DIRECTO\s+#?(\d+)$/i, 'STREAM #$1'],
    [/^VÍDEO\s+#?(\d+)$/i, 'VIDEO #$1'],
    [/^Copiado al portapapeles$/i, 'Copied to clipboard'],
    [/^Configuración guardada.*$/i, 'Settings saved'],
  ];

  // Placeholders y tooltips comunes
  const ATTR_DICT = {
    'Ej: freestyle, podcast, gaming, streaming, esports': 'e.g. freestyle, podcast, gaming, streaming, esports',
    'Ej: @MiCanalDeClips (dejar vacío para ninguna)': 'e.g. @MyClipChannel (leave empty for none)',
    'Sin archivo (descarga estándar sin sesión)': 'No file (standard download without session)',
    'Instrucción opcional: Ej. Prioriza persecuciones de GTA 6, confesiones o bromas rápidas...':
      'Optional instruction: e.g. Focus on funny moments, big reactions, or key highlights...',
    'Buscar vídeo o canal...': 'Search video or channel...',
    'Buscar clip...': 'Search clip...',
    'Pega enlace de YouTube, Twitch, Kick o TikTok...': 'Paste YouTube, Twitch, Kick, or TikTok link...',
    'Pega aquí un enlace de YouTube, Twitch, Kick o vídeo...': 'Paste a YouTube, Twitch, Kick, or video link here...',
    'ThunderClips (Haz clic o pulsa Ctrl+B para alternar)': 'ThunderClips (Click or press Ctrl+B to toggle)',
    'Minimizar barra lateral (Ctrl+B)': 'Collapse sidebar (Ctrl+B)',
    'Ver cuota, límite diario y detalles en Configuración': 'View daily quota and details in Settings',
    'Ver versión y actualizaciones': 'View version and updates',
    'Cerrar o Minimizar en segundo plano': 'Close or Minimize to background',
    'Mostrar/ocultar clave': 'Show/hide key',
    'Ajustar plan de rendimiento': 'Adjust performance plan',
    'Iniciar procesamiento en orden secuencial': 'Start sequential processing',
    'Volver a ver el recorrido guiado paso a paso': 'Replay step-by-step guided tour',
    'Saltar tutorial': 'Skip tutorial',
    'Deshacer último cambio en clips (Ctrl+Z)': 'Undo last clip edit (Ctrl+Z)',
    'Rehacer cambio en clips (Ctrl+Y)': 'Redo clip edit (Ctrl+Y)',
    'Guardar cambios del proyecto actual (Ctrl+S)': 'Save current project (Ctrl+S)',
    'Clic para saltar al Punto A': 'Click to jump to Point A',
    'Repetir en bucle el rango [A ➔ B]': 'Loop playback on [A ➔ B] range',
    'Silenciar / Activar audio del visor': 'Mute / Unmute player audio',
    'Volumen del visor': 'Player volume',
    'Enlace VOD o Directo (Twitch, Kick, YouTube, TikTok)...': 'VOD or Live link (Twitch, Kick, YouTube, TikTok)...',
    'Pega aquí https://...': 'Paste https://... here',
    'Enviar feedback o reportar un error': 'Send feedback or report a bug',
    'Ej: Al exportar subtítulos en 720p...': 'e.g. Exporting subtitles at 720p...',
    'Describe los pasos, qué esperabas que pasara o tu sugerencia...': 'Describe the steps, what you expected, or your suggestion...',
  };

  let currentLang = 'es';
  const origNodeText = new WeakMap();
  const origAttrs = new WeakMap();
  let observer = null;
  let rafPending = false;
  let isApplying = false;

  function translateString(raw, dictExtra) {
    if (!raw || typeof raw !== 'string') return raw;
    const trimmed = raw.trim();
    if (!trimmed) return raw;

    let hit = DICT[trimmed] || (dictExtra && dictExtra[trimmed]);
    if (!hit) {
      for (let i = 0; i < PATTERNS.length; i++) {
        const [re, rep] = PATTERNS[i];
        if (re.test(trimmed)) {
          hit = trimmed.replace(re, rep);
          break;
        }
      }
    }
    if (!hit) return raw;

    // Preservar espacios iniciales/finales exactos del nodo
    const lead = raw.match(/^\s*/)[0];
    const trail = raw.match(/\s*$/)[0];
    return lead + hit + trail;
  }

  function shouldSkipElement(el) {
    if (!el) return true;
    const tag = el.tagName;
    if (!tag) return false;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'CODE' || tag === 'PRE' || tag === 'NOSCRIPT') return true;
    if (el.id === 'terminal-body' || el.id === 'modal-logs-app-body') return true;
    if (el.hasAttribute && el.hasAttribute('data-no-i18n')) return true;
    return false;
  }

  function applyAttrs(el, lang) {
    if (!el || el.nodeType !== 1 || shouldSkipElement(el)) return;
    let saved = origAttrs.get(el);
    const attrs = ['placeholder', 'title', 'aria-label'];
    for (let i = 0; i < attrs.length; i++) {
      const a = attrs[i];
      if (!el.hasAttribute(a)) continue;
      const cur = el.getAttribute(a);
      if (!saved) {
        saved = {};
        origAttrs.set(el, saved);
      }
      if (lang === 'en') {
        if (!(a in saved)) saved[a] = cur;
        const tr = translateString(saved[a], ATTR_DICT);
        if (tr !== cur) el.setAttribute(a, tr);
      } else if (a in saved) {
        if (saved[a] !== cur) el.setAttribute(a, saved[a]);
      }
    }
  }

  function applyToTree(root, lang) {
    if (!root) return;
    isApplying = true;
    try {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, null);
      let node = walker.currentNode;
      while (node) {
        if (node.nodeType === 1) {
          applyAttrs(node, lang);
        } else if (node.nodeType === 3) {
          const parent = node.parentElement;
          if (parent && !shouldSkipElement(parent)) {
            const val = node.nodeValue;
            if (val && val.trim().length >= 2) {
              if (lang === 'en') {
                if (!origNodeText.has(node)) {
                  origNodeText.set(node, val);
                }
                const src = origNodeText.get(node);
                const tr = translateString(src);
                if (tr !== val) node.nodeValue = tr;
              } else if (origNodeText.has(node)) {
                const orig = origNodeText.get(node);
                if (orig !== val) node.nodeValue = orig;
              }
            }
          }
        }
        node = walker.nextNode();
      }
    } finally {
      isApplying = false;
    }
  }

  function syncLangButtons(lang) {
    document.querySelectorAll('[data-ui-lang]').forEach(function (btn) {
      btn.classList.toggle('active', btn.getAttribute('data-ui-lang') === lang);
    });
    if (document.documentElement) {
      document.documentElement.lang = lang;
    }
  }

  function ensureObserver() {
    if (observer || !window.MutationObserver || !document.body) return;
    observer = new MutationObserver(function () {
      if (isApplying || currentLang !== 'en') return;
      if (rafPending) return;
      rafPending = true;
      window.requestAnimationFrame(function () {
        rafPending = false;
        if (currentLang === 'en' && document.body) {
          applyToTree(document.body, 'en');
        }
      });
    });
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
    });
  }

  function setLang(lang) {
    const target = lang === 'en' ? 'en' : 'es';
    currentLang = target;
    try {
      localStorage.setItem(STORAGE_KEY, target);
    } catch (_) {}
    syncLangButtons(target);
    if (document.body) {
      applyToTree(document.body, target);
      if (target === 'en') ensureObserver();
    }
    return target;
  }

  function getLang() {
    return currentLang;
  }

  function init() {
    let saved = 'es';
    try {
      const v = localStorage.getItem(STORAGE_KEY);
      if (v === 'en' || v === 'es') saved = v;
    } catch (_) {}
    setLang(saved);
  }

  window.TC_I18N = {
    getLang: getLang,
    setLang: setLang,
    translateText: function (txt) {
      return currentLang === 'en' ? translateString(txt) : txt;
    },
    applyToTree: applyToTree,
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
