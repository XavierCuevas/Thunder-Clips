"""Configuración central (se relee del entorno en cada Config()) + excepción de cancelación."""
from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from diccionarios import PAISES_POR_DEFECTO

if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent

# Detección automática de binarios embebidos (FFmpeg / FFprobe) para distribución comercial
_RUTAS_BIN = [
    BASE / "bin",
    BASE / "assets" / "bin",
    Path(os.environ.get("APPDATA", "")) / "ThunderClips" / "bin",
]
for _b in _RUTAS_BIN:
    if _b.exists():
        _b_str = str(_b)
        if _b_str not in os.environ.get("PATH", ""):
            os.environ["PATH"] = _b_str + os.pathsep + os.environ.get("PATH", "")

# Configuración persistente: en modo instalado/empaquetado guardar SIEMPRE en %APPDATA%\ThunderClips\.env
# para que la API Key de Gemini y ajustes sobrevivan actualizaciones y carpetas protegidas (Program Files).
_APP_DATA_DIR = Path(os.environ.get("APPDATA", str(BASE))) / "ThunderClips"
_APPDATA_ENV = _APP_DATA_DIR / ".env"
_BASE_ENV = BASE / ".env"
if getattr(sys, "frozen", False):
    try:
        _APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
        if not _APPDATA_ENV.exists() and _BASE_ENV.exists():
            import shutil as _shutil
            _shutil.copy2(_BASE_ENV, _APPDATA_ENV)
    except Exception:
        pass
    ENV_PATH = _APPDATA_ENV if _APPDATA_ENV.exists() or os.environ.get("APPDATA") else _BASE_ENV
else:
    ENV_PATH = _APPDATA_ENV if _APPDATA_ENV.exists() else _BASE_ENV

if ENV_PATH.exists():
    load_dotenv(ENV_PATH, override=False)
if _BASE_ENV.exists() and _BASE_ENV != ENV_PATH:
    load_dotenv(_BASE_ENV, override=False)


class Cancelado(Exception):
    """Se lanza cuando el usuario pulsa 'Detener' (el pipeline corta limpio)."""


def reintentar(fn, nombre: str, stop=None, esperas=(10, 30, 60), fatal=lambda e: False):
    """Ejecuta fn(); si falla, reintenta esperando 10, 30 y 60 s (backoff). `fatal(e)` evita reintentar
    errores permanentes (vídeo privado, clave inválida…). Respeta el botón Detener."""
    log = logging.getLogger("zt.reintentos")
    for i in range(len(esperas) + 1):
        try:
            return fn()
        except Cancelado:
            raise
        except Exception as e:
            if (stop is not None and stop.is_set()):
                raise Cancelado()
            if i == len(esperas) or fatal(e):
                raise
            msg = (str(e).splitlines() or [""])[0][:120]
            log.warning("%s falló (%s). Reintento %d/%d en %d s…", nombre, msg, i + 1, len(esperas), esperas[i])
            if stop is not None:
                if stop.wait(esperas[i]):
                    raise Cancelado()
            else:
                import time
                time.sleep(esperas[i])


def _e(*claves: str, defecto: str = "") -> str:
    """Primer valor no vacío entre varias variables (permite alias)."""
    for k in claves:
        v = os.getenv(k)
        if v not in (None, ""):
            return v
    return defecto


_ENV_LOCK = threading.Lock()


def actualizar_env_multiple(pares: dict) -> bool:
    """Actualiza una o varias claves en .env de forma atómica y thread-safe,
    evitando pérdidas de datos o colisiones [WinError 5] en Windows."""
    import gc
    import time
    if not pares:
        return True

    with _ENV_LOCK:
        for k, v in pares.items():
            os.environ[str(k)] = str(v)

        lineas = []
        if ENV_PATH.exists():
            tam = 0
            try:
                tam = ENV_PATH.stat().st_size
            except Exception:
                pass
            leido = False
            for enc in ("utf-8", "latin-1"):
                try:
                    with open(ENV_PATH, "r", encoding=enc) as f:
                        lineas = f.readlines()
                    leido = True
                    break
                except Exception:
                    continue
            # Protección crítica: si el archivo tenía contenido real (>20 B) y no se pudo leer, abortar antes de truncar
            if tam > 20 and (not leido or not any(l.strip() for l in lineas)):
                logging.getLogger("zt.config").error(
                    "Abortado guardado de .env para evitar pérdida de claves (tam=%d, lineas=%d)", tam, len(lineas)
                )
                return False

        claves_pendientes = {str(k): str(v) for k, v in pares.items()}
        nuevas_lineas = []
        for l in lineas:
            l_strip = l.strip()
            if l_strip.startswith("#") or "=" not in l:
                nuevas_lineas.append(l)
                continue
            partes = l.split("=", 1)
            k_existente = partes[0].strip()
            if k_existente in claves_pendientes:
                val = claves_pendientes.pop(k_existente)
                nuevas_lineas.append(f"{k_existente}={val}\n")
            else:
                nuevas_lineas.append(l)

        for k_rest, val_rest in claves_pendientes.items():
            nuevas_lineas.append(f"{k_rest}={val_rest}\n")

        tmp_env = ENV_PATH.with_name(ENV_PATH.name + ".tmp")
        for intento in range(6):
            try:
                ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp_env, "w", encoding="utf-8") as f:
                    f.writelines(nuevas_lineas)
                os.replace(tmp_env, ENV_PATH)
                return True
            except PermissionError:
                gc.collect()
                time.sleep(0.15 * (intento + 1))
            except Exception as e:
                logging.getLogger("zt.config").warning("Reintento guardando .env (%d/6): %s", intento + 1, e)
                gc.collect()
                time.sleep(0.15 * (intento + 1))
        try:
            if tmp_env.exists():
                tmp_env.unlink()
        except Exception:
            pass
        return False


def _num(clave: str, defecto: float, tipo=float):
    try:
        return tipo(_e(clave, defecto=str(defecto)))
    except ValueError:
        return tipo(defecto)


def _bool(clave: str, defecto: bool) -> bool:
    return _e(clave, defecto=str(defecto)).strip().lower() in ("1", "true", "yes", "si", "sí", "on")


def _ruta(v: str) -> Path:
    p = Path(v)
    return p if p.is_absolute() else BASE / p


# Bandera de producto comercial (desacopla funciones de publicación externa)
MODO_GENERADOR = True

# Vocabulario de arranque neutro para Whisper y Gemini (personalizable en Configuración)
GLOSARIO_BASE = "pa', to', e' verdad, o sea, claro, mira, entonces, tipo, bueno, increíble, exactamente, totalmente"


@dataclass
class Config:
    directorio_base: Path = field(default_factory=lambda: BASE)
    modo_generador: bool = field(default_factory=lambda: _bool("MODO_GENERADOR", True))
    modo_reality: bool = field(default_factory=lambda: _bool("MODO_REALITY", False))
    modo_yolo: bool = field(default_factory=lambda: _bool("MODO_YOLO", False))
    work_dir: Path = field(default_factory=lambda: _ruta(_e("ZT_WORK_DIR", defecto="workspace")))
    gemini_api_key: str = field(default_factory=lambda: _e("GEMINI_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _e("GEMINI_MODEL", defecto="gemini-3.8-flash"))
    discord_token: str = field(default_factory=lambda: _e("DISCORD_BOT_TOKEN"))
    discord_channel: str = field(default_factory=lambda: _e("DISCORD_CHANNEL_ID"))
    discord_max_mb: float = field(default_factory=lambda: _num("DISCORD_MAX_MB", 9.0))
    n8n_webhook_url: str = field(default_factory=lambda: _e("N8N_WEBHOOK_URL"))
    youtube_client_secret: Path = field(default_factory=lambda: _ruta(
        _e("YT_CLIENT_SECRET", "YOUTUBE_CLIENT_SECRETS_FILE", defecto="client_secret.json")))
    youtube_token: Path = field(default_factory=lambda: _ruta(_e("YT_TOKEN", defecto="token.json")))
    whisper_model: str = field(default_factory=lambda: _e("WHISPER_MODEL", defecto="base"))
    whisper_compute: str = field(default_factory=lambda: _e("WHISPER_COMPUTE", defecto="int8"))
    whisper_beam_size: int = field(default_factory=lambda: _num("WHISPER_BEAM_SIZE", 1, int))
    perfil_hardware: str = field(default_factory=lambda: _e("PERFIL_HARDWARE", defecto="auto"))
    slots_videos_activos: int = field(default_factory=lambda: _num("SLOTS_VIDEOS_ACTIVOS", 0, int))
    slots_streams_activos: int = field(default_factory=lambda: _num("SLOTS_STREAMS_ACTIVOS", 0, int))
    liberar_memoria_whisper: bool = field(default_factory=lambda: _bool("LIBERAR_MEMORIA_WHISPER", False))
    download_calidad: str = field(default_factory=lambda: _e("DOWNLOAD_CALIDAD", defecto="1080p"))
    yt_cookies_file: str = field(default_factory=lambda: _e("YT_COOKIES_FILE"))
    max_hilos_ffmpeg: int = field(default_factory=lambda: _num("MAX_HILOS_FFMPEG", 0, int))
    idioma: str = field(default_factory=lambda: _e("ZT_LANG", defecto="es"))
    paises_jergas: list[str] = field(default_factory=lambda: [
        x.strip().upper() for x in _e("PAISES_JERGAS", defecto=",".join(PAISES_POR_DEFECTO)).split(",") if x.strip()
    ])
    min_score: float = field(default_factory=lambda: _num("MIN_SCORE", 7.5))
    min_clips_garantizados: int = field(default_factory=lambda: _num("MIN_CLIPS_GARANTIZADOS", 1, int))
    max_clips: int = field(default_factory=lambda: _num("MAX_CLIPS", 6, int))
    clip_min_s: int = field(default_factory=lambda: _num("CLIP_MIN_S", 20, int))
    clip_max_s: int = field(default_factory=lambda: _num("CLIP_MAX_S", 75, int))
    contexto: str = field(default_factory=lambda: _e("CONTEXTO_VIDEO"))
    analisis_ventana_min: int = field(default_factory=lambda: _num("ANALISIS_VENTANA_MIN", 15, int))
    glosario: str = field(default_factory=lambda: _e("GLOSARIO", defecto=GLOSARIO_BASE))
    corregir_gemini: bool = field(default_factory=lambda: _bool("CORREGIR_CON_GEMINI", True))
    plan_gemini: str = field(default_factory=lambda: _e("GEMINI_PLAN", defecto="gratis"))
    presupuesto_usd: float = field(default_factory=lambda: _num("PRESUPUESTO_USD", 4.0))
    pub_youtube: bool = field(default_factory=lambda: _bool("PUB_YOUTUBE", True))
    pub_instagram: bool = field(default_factory=lambda: _bool("PUB_INSTAGRAM", False))
    pub_facebook: bool = field(default_factory=lambda: _bool("PUB_FACEBOOK", False))
    bloquear_subidas: bool = field(default_factory=lambda: _bool("BLOQUEAR_SUBIDAS", True))
    legal_aceptado: bool = field(default_factory=lambda: _bool("LEGAL_ACEPTADO", False))
    cola_pausada: bool = field(default_factory=lambda: _bool("COLA_PAUSADA", False))
    publicar_cada_min: int = field(default_factory=lambda: max(0, _num("PUBLICAR_CADA_MIN", 45, int)))
    meta_page_token: str = field(default_factory=lambda: _e("META_PAGE_TOKEN"))
    meta_page_id: str = field(default_factory=lambda: _e("META_PAGE_ID"))
    meta_ig_id: str = field(default_factory=lambda: _e("META_IG_ID"))
    meta_api_version: str = field(default_factory=lambda: _e("META_API_VERSION", defecto="v26.0"))
    meta_app_id: str = field(default_factory=lambda: _e("META_APP_ID"))
    meta_app_secret: str = field(default_factory=lambda: _e("META_APP_SECRET"))
    hashtags_fijos: str = field(default_factory=lambda: _e("HASHTAGS_FIJOS"))
    drive_dir: str = field(default_factory=lambda: _e("DRIVE_DIR"))  # carpeta sincronizada con Google Drive
    marca_opacidad: int = field(default_factory=lambda: max(0, min(100, _num("WATERMARK_OPACIDAD", 60, int))))
    titulo_pantalla: bool = field(default_factory=lambda: _bool("TITULO_PANTALLA", True))
    sub_tamano: int = field(default_factory=lambda: _num("SUB_TAMANO", 76, int))
    sub_palabras: int = field(default_factory=lambda: max(1, _num("SUB_PALABRAS", 3, int)))
    fundidos: bool = field(default_factory=lambda: _bool("FUNDIDOS", True))
    split_screen: bool = field(default_factory=lambda: _bool("SPLIT_SCREEN", True))
    marca_agua: str = field(default_factory=lambda: os.getenv("WATERMARK_TEXT", ""))  # "" = sin marca
    approval_timeout_s: float = field(default_factory=lambda: _num("TIMEOUT_APROBACION_HORAS", 2.0) * 3600)
    piloto_auto: bool = field(default_factory=lambda: _bool("PILOTO_AUTOMATICO", False))
    tramos_tiempo: list = field(default_factory=list)  # [(inicio_s, fin_s), ...] para procesar solo minutos específicos
    limpiar_temporales: bool = field(default_factory=lambda: _bool("LIMPIAR_TEMPORALES", True))
    limite_diario_clips: int = field(default_factory=lambda: _num("LIMITE_DIARIO_CLIPS", 250, int))
    pausar_al_limite: bool = field(default_factory=lambda: _bool("PAUSAR_AL_LIMITE", True))
    sub_plantilla: str = field(default_factory=lambda: _e("SUB_PLANTILLA", defecto="hormozi"))
    sub_emojis: bool = field(default_factory=lambda: _bool("SUB_EMOJIS", True))
    subtitulos_activo: bool = True
    anti_content_id: bool = field(default_factory=lambda: _bool("ANTI_CONTENT_ID", False))
    modo_encuadre: str = field(default_factory=lambda: _e("MODO_ENCUADRE", defecto="auto"))
    modo_directo: str = field(default_factory=lambda: _e("MODO_DIRECTO", defecto="general"))
    criterio_ia: str = field(default_factory=lambda: _e("CRITERIO_IA", defecto=""))
    # Presets dedicados 24/7 para "La Casa de Alofoke"
    lacasa_url: str = field(default_factory=lambda: _e("LACASA_URL", defecto="https://youtu.be/Dxi1CRQMQZo"))
    lacasa_split: bool = field(default_factory=lambda: _bool("LACASA_SPLIT", True))
    lacasa_titulares: bool = field(default_factory=lambda: _bool("LACASA_TITULARES", True))
    lacasa_subtitulos: bool = field(default_factory=lambda: _bool("LACASA_SUBTITULOS", True))
    lacasa_dur_min: int = field(default_factory=lambda: max(10, _num("LACASA_DUR_MIN", 25, int)))
    lacasa_dur_max: int = field(default_factory=lambda: max(20, _num("LACASA_DUR_MAX", 65, int)))
    lacasa_sensibilidad: str = field(default_factory=lambda: (_e("LACASA_SENSIBILIDAD", defecto="alta") or "alta").strip().lower())
    lacasa_elenco: str = field(default_factory=lambda: _e("LACASA_ELENCO", defecto="Santiago Matías (Alofoke/Foke), Monchy Cadena, Ronny Alca, Germán Gualey, Manuel Conet, Las Mellas (Las Mellas 3030), Edward Cruz, Alondra Carvajal (Londy), Nesi, Las Ocurrencias de Víctor, Héctor Poncelas, Ely La Bella, Placi (Plací), El Tal Bororo (@beloay), Jota (Producción)"))
    lacasa_jerga: str = field(default_factory=lambda: _e("LACASA_JERGA", defecto="Artículo 4, camarita, megafonía, tabla de rendimiento, desacato, cuidado, careo, boche, prendío"))
    lacasa_hashtags: str = field(default_factory=lambda: _e("LACASA_HASHTAGS", defecto="#LaCasaDeAlofoke #PlanetaAlofoke #Alofoke #SantiagoMatias #RD #Viral"))
    lacasa_drive_auto: bool = field(default_factory=lambda: _bool("LACASA_DRIVE_AUTO", True))
    lacasa_drive_borrar_local: bool = field(default_factory=lambda: _bool("LACASA_DRIVE_BORRAR_LOCAL", True))
    lacasa_chunk_mins: int = field(default_factory=lambda: max(2, min(20, _num("LACASA_CHUNK_MINS", 5, int))))
    lacasa_calidad: str = field(default_factory=lambda: (_e("LACASA_CALIDAD", defecto="best") or "best").strip())
    lacasa_max_clips_bloque: int = field(default_factory=lambda: max(1, min(6, _num("LACASA_MAX_CLIPS_BLOQUE", 2, int))))
    lacasa_max_clips_total: int = field(default_factory=lambda: max(0, _num("LACASA_MAX_CLIPS_TOTAL", 0, int)))
    lacasa_framing_mode: str = field(default_factory=lambda: (_e("LACASA_FRAMING_MODE", defecto="auto") or "auto").strip().lower())
    lacasa_dia: str = field(default_factory=lambda: _e("LACASA_DIA", defecto="").strip())
    lacasa_criterio_extra: str = field(default_factory=lambda: _e("LACASA_CRITERIO_EXTRA", defecto="").strip())
    lacasa_sub_plantilla: str = field(default_factory=lambda: (_e("LACASA_SUB_PLANTILLA", defecto="hormozi") or "hormozi").strip().lower())
    lacasa_sub_posicion: str = field(default_factory=lambda: (_e("LACASA_SUB_POSICION", defecto="abajo") or "abajo").strip().lower())
    lacasa_anti_content_id: bool = field(default_factory=lambda: _bool("LACASA_ANTI_CONTENT_ID", False))
    lacasa_auto_queue: bool = field(default_factory=lambda: _bool("LACASA_AUTO_QUEUE", False))
    lacasa_idioma: str = field(default_factory=lambda: (_e("LACASA_IDIOMA", defecto="es") or "es").strip().lower())
    lacasa_marca_agua: str = field(default_factory=lambda: _e("LACASA_MARCA_AGUA", defecto=""))
    lacasa_buffer_mins: int = field(default_factory=lambda: max(10, min(120, _num("LACASA_BUFFER_MINS", 30, int))))
    lacasa_retener_buffer_crudo: bool = field(default_factory=lambda: _bool("LACASA_RETENER_BUFFER_CRUDO", True))

    def __post_init__(self) -> None:
        m = str(self.gemini_model or "").strip().lower()
        if not m or m in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.5-pro"):
            self.gemini_model = "gemini-3.8-flash"
