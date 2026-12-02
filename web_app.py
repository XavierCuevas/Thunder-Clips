"""ThunderClips · AI Clip Studio (Lanzador con Aceleración por Hardware / Edge WebView2)
Conecta la interfaz moderna estilo Discord con el motor Python en segundo plano.
"""
from __future__ import annotations

import ctypes
import multiprocessing
import sys

# ── Guardia ultrarrápida de instancia única ANTES de cargar librerías pesadas ──
_SINGLE_INSTANCE_MUTEX = None


def _asegurar_instancia_unica() -> None:
    """Impide abrir ThunderClips más de una vez (modo normal o administrador)."""
    global _SINGLE_INSTANCE_MUTEX
    if _SINGLE_INSTANCE_MUTEX is not None:
        return
    if not sys.platform.startswith("win"):
        return
    try:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE

        ERROR_ALREADY_EXISTS = 183
        # Local\ se comparte entre procesos normales y elevados en la misma sesión de usuario
        h_mutex = kernel32.CreateMutexW(None, False, "Local\\ThunderClips_SingleInstance_Mutex_v1")
        err = ctypes.get_last_error()
        if err == ERROR_ALREADY_EXISTS or not h_mutex:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            import time as _time
            hwnd = 0
            for _ in range(8):
                hwnd = user32.FindWindowW(None, "ThunderClips · AI Clip Studio")
                if hwnd:
                    break
                _time.sleep(0.2)
            if hwnd:
                user32.ShowWindow(hwnd, 5)   # SW_SHOW (restaura si estaba oculto en bandeja)
                user32.ShowWindow(hwnd, 9)   # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
            sys.exit(0)
        _SINGLE_INSTANCE_MUTEX = h_mutex
    except SystemExit:
        raise
    except Exception:
        pass


if __name__ == "__main__":
    multiprocessing.freeze_support()
    _asegurar_instancia_unica()

import atexit
import http.server
import json
import logging
import mimetypes
import os
import queue
import re
import shutil
import socketserver
import subprocess
import threading
import time
from pathlib import Path

import webview

# Asegurar certificados SSL válidos en Windows Sandbox / PyInstaller ANTES de inicializar Supabase / red
try:
    import certifi as _certifi
    _ca_path = _certifi.where()
    if _ca_path:
        os.environ.setdefault("SSL_CERT_FILE", _ca_path)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", _ca_path)
except Exception:
    pass

from config import Config
from gasto import GASTO
from library import Biblioteca
from main import Controller, ColaHandler
import publisher
from security import LICENSE_MANAGER, OPEN_SOURCE_MODE, AUTH_MANAGER, require_license

# Asegurar tipos MIME correctos en Windows para fuentes y estilos web
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/ttf", ".ttf")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

log = logging.getLogger("zt.web")
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Evitar que librerías externas (ffmpeg-python, yt-dlp, node/deno) abran ventanas CMD en Windows
if sys.platform.startswith("win") and _NOWIN:
    _ORIG_SUBPROCESS_POPEN = subprocess.Popen
    _CLI_NO_WIN = ("ffmpeg", "ffprobe", "yt-dlp", "nvidia-smi", "curl", "node", "deno", "python")

    class _NoWindowPopen(_ORIG_SUBPROCESS_POPEN):
        def __init__(self, args, *p_args, **kwargs):
            if "creationflags" not in kwargs or kwargs["creationflags"] == 0:
                exe_name = ""
                if isinstance(args, (list, tuple)) and args:
                    exe_name = Path(str(args[0])).stem.lower()
                elif isinstance(args, str):
                    exe_name = args.strip().split()[0].strip('"').lower()
                if any(cli in exe_name for cli in _CLI_NO_WIN):
                    kwargs["creationflags"] = _NOWIN
            super().__init__(args, *p_args, **kwargs)

    subprocess.Popen = _NoWindowPopen
if getattr(sys, "frozen", False):
    BASE_DIR = Path(getattr(sys, "_MEIPASS", sys.executable)).resolve().parent
    if not (BASE_DIR / "web").exists():
        BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
ASSETS_DIR = BASE_DIR / "assets"
BASE_DIR_STR = str(BASE_DIR).replace("\\", "/").rstrip("/")

EVENTOS_QUEUE: queue.Queue | None = None
_BRIDGE_API_INSTANCE = None

# ── FILTROS DE SEGURIDAD Y CONTROL DE CONCURRENCIA DE HARDWARE / FFMPEG ──
_RENDER_MUTEX = threading.Lock()
_PROCESOS_FFMPEG_ACTIVOS: set[subprocess.Popen] = set()

_LOG_DIR: Path | None = None


def configurar_log_en_disco(carpeta: Path) -> None:
    """Log persistente con rotación (5 x 5 MB) + salida en tiempo real por terminal: registra TODO lo que ocurre en la app."""
    global _LOG_DIR
    try:
        from logging.handlers import RotatingFileHandler
        carpeta.mkdir(parents=True, exist_ok=True)
        _LOG_DIR = carpeta
        fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s")

        fh = RotatingFileHandler(carpeta / "thunderclips.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)

        sh = logging.StreamHandler(sys.stdout)
        sh.setLevel(logging.DEBUG)
        sh.setFormatter(fmt)

        for logger_name in ("zt", "tc", "pywebview"):
            lg = logging.getLogger(logger_name)
            lg.setLevel(logging.DEBUG)
            if not any(isinstance(h, RotatingFileHandler) for h in lg.handlers):
                lg.addHandler(fh)
            if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in lg.handlers):
                lg.addHandler(sh)

        raiz = logging.getLogger("zt")

        def _hook(tipo, valor, tb):
            raiz.error("[EXCEPCION NO CAPTURADA]", exc_info=(tipo, valor, tb))
        sys.excepthook = _hook

        def _hook_hilo(args):
            raiz.error("[EXCEPCION EN HILO %s]", getattr(args.thread, "name", "?"),
                       exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        threading.excepthook = _hook_hilo
        raiz.info("=== Inicio de sesión · Log integral activo (DEBUG) en %s ===", carpeta / "thunderclips.log")
    except Exception as e:  # el log nunca debe impedir arrancar
        print("No se pudo configurar el log en disco:", e)


_CANCELAR_RENDER = threading.Event()
_RENDER_STATE_LOCK = threading.Lock()
_RENDER_ACTIVE_TOKENS: set[threading.Event] = set()


class _RenderStopProxy:
    """Proxy ligero compatible con `editor.renderizar(pipeline=...)` para abortar en caliente."""
    def __init__(self, stop_ev: threading.Event):
        self.stop = stop_ev
        self._proc_lock = threading.Lock()
        self.pausado = False
        self.subproceso_actual = None


def _ejecutar_popen_cancelable(cmd: list[str], cancel_ev: threading.Event | None = None, timeout: float = 1800.0) -> tuple[int, str]:
    """Ejecuta un subproceso FFmpeg rastreado en `_PROCESOS_FFMPEG_ACTIVOS`, matándolo al instante si `cancel_ev` se activa."""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=_NOWIN)
    _PROCESOS_FFMPEG_ACTIVOS.add(proc)
    err_chunks: list[bytes] = []

    def _drain():
        try:
            if proc.stderr is not None:
                err_chunks.append(proc.stderr.read())
        except Exception:
            pass

    t_d = threading.Thread(target=_drain, daemon=True)
    t_d.start()
    t0 = time.monotonic()
    try:
        while proc.poll() is None:
            if (cancel_ev is not None and cancel_ev.is_set()) or (time.monotonic() - t0 > timeout):
                try:
                    proc.terminate()
                    proc.kill()
                except Exception:
                    pass
                break
            time.sleep(0.15)
        t_d.join(timeout=2.0)
        rc = proc.returncode if proc.returncode is not None else -1
        return rc, b"".join(err_chunks).decode("utf-8", errors="replace")
    finally:
        _PROCESOS_FFMPEG_ACTIVOS.discard(proc)


def limpiar_procesos_ffmpeg():
    """Mata cualquier proceso de FFmpeg huérfano para evitar fugas de memoria o saturar CPU/GPU."""
    for p in list(_PROCESOS_FFMPEG_ACTIVOS):
        try:
            if p.poll() is None:
                p.terminate()
                p.kill()
        except Exception:
            pass
    _PROCESOS_FFMPEG_ACTIVOS.clear()

atexit.register(limpiar_procesos_ffmpeg)

PRESETS_EXPORTACION = {
    "tiktok": {"fps": 60, "crf": "18", "nombre": "TikTok 1080x1920 60fps"},
    "reels": {"fps": 30, "crf": "20", "nombre": "Instagram Reels 1080x1920 30fps"},
    "shorts": {"fps": 30, "crf": "20", "nombre": "YouTube Shorts 1080x1920 30fps"},
}


def _compactar_silencios_mp4(mp4: Path, noise_db: int = -32, min_dur: float = 1.2, cancel_ev: threading.Event | None = None) -> bool:
    """Detecta pausas largas (>= min_dur) en un MP4 ya renderizado y elimina los huecos manteniendo A/V y subtítulos quemados en sync."""
    mp4 = Path(mp4)
    if not mp4.is_file() or not tiene_pista_audio(mp4):
        return False
    try:
        pr = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp4), "-af", f"silencedetect=noise={noise_db}dB:d={min_dur:.2f}", "-f", "null", "-"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace", timeout=90, creationflags=_NOWIN
        )
        silencios = []
        s_ini = None
        for ln in (pr.stderr or "").splitlines():
            m0 = re.search(r"silence_start:\s*([0-9.]+)", ln)
            if m0:
                s_ini = float(m0.group(1))
            m1 = re.search(r"silence_end:\s*([0-9.]+)", ln)
            if m1 and s_ini is not None:
                s_fin = float(m1.group(1))
                if (s_fin - s_ini) >= min_dur:
                    silencios.append((max(0.0, s_ini + 0.15), max(0.0, s_fin - 0.15)))
                s_ini = None
        if not silencios:
            return False

        dur_probe = BridgeAPI._duracion_video(mp4)
        if dur_probe <= 2.0:
            return False
        activos = []
        cursor = 0.0
        for si, sf in silencios:
            if sf <= si:
                continue
            if si - cursor >= 0.35:
                activos.append((cursor, si))
            cursor = max(cursor, sf)
        if dur_probe - cursor >= 0.35:
            activos.append((cursor, dur_probe))
        if len(activos) < 1 or len(activos) > 18:
            return False
        if len(activos) == 1 and (dur_probe - (activos[0][1] - activos[0][0])) < 0.8:
            return False

        partes_fc = []
        cat_in = ""
        for idx_s, (a0, a1) in enumerate(activos):
            partes_fc.append(f"[0:v]trim=start={a0:.3f}:end={a1:.3f},setpts=PTS-STARTPTS[vs{idx_s}]")
            partes_fc.append(f"[0:a]atrim=start={a0:.3f}:end={a1:.3f},asetpts=PTS-STARTPTS[as{idx_s}]")
            cat_in += f"[vs{idx_s}][as{idx_s}]"
        partes_fc.append(f"{cat_in}concat=n={len(activos)}:v=1:a=1[vc][ac]")

        tmp_cut = mp4.with_name(f"{mp4.stem}_nosil_tmp.mp4")
        cmd = [
            "ffmpeg", "-v", "error", "-y", "-i", str(mp4),
            "-filter_complex", ";".join(partes_fc),
            "-map", "[vc]", "-map", "[ac]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp_cut)
        ]
        rc_s, _ = _ejecutar_popen_cancelable(cmd, cancel_ev=cancel_ev, timeout=300)
        if rc_s == 0 and (cancel_ev is None or not cancel_ev.is_set()) and tmp_cut.exists() and tmp_cut.stat().st_size > 0:
            os.replace(tmp_cut, mp4)
            return True
        tmp_cut.unlink(missing_ok=True)
        return False
    except Exception as e:
        log.warning("Compactado de silencios omitido: %s", e)
        return False


def aplicar_efectos_inspector(mp4: Path, dur: float, zoom: int = 100, barra: bool = False,
                              boost: bool = False, preset: str = "", velocidad: float = 1.0,
                              filtro_color: str = "", calidad: str = "",
                              espejo: bool = False, vineta: bool = False,
                              cancel_ev: threading.Event | None = None) -> bool:
    """Post-proceso de los elementos del inspector sobre un MP4 9:16 ya renderizado:
    zoom punch-in, barra de progreso viral, refuerzo de audio, velocidad (0.5x-2.0x), LUT, espejo, viñeta, calidad/fps."""
    try:
        zoom = int(zoom or 100)
    except (TypeError, ValueError):
        zoom = 100
    zoom = max(100, min(150, zoom))
    try:
        vel = float(velocidad or 1.0)
    except (TypeError, ValueError):
        vel = 1.0
    vel = vel if (0.50 <= vel <= 2.00 and abs(vel - 1.0) >= 0.03) else 1.0
    lut_key = str(filtro_color or "original").strip().lower()
    LUT_FILTERS = {
        "vibrant": "eq=saturation=1.22:contrast=1.06",
        "vibrante": "eq=saturation=1.22:contrast=1.06",
        "cinematic": "eq=contrast=1.12:brightness=-0.02:saturation=1.10",
        "contrast": "eq=contrast=1.20:saturation=1.08",
        "contraste": "eq=contrast=1.20:saturation=1.08",
        "warm": "eq=saturation=1.14:gamma_r=1.06:gamma_b=0.94",
        "calido": "eq=saturation=1.14:gamma_r=1.06:gamma_b=0.94",
        "cool": "eq=saturation=1.08:gamma_b=1.08:gamma_r=0.95",
        "frio": "eq=saturation=1.08:gamma_b=1.08:gamma_r=0.95",
        "bw": "hue=s=0,eq=contrast=1.15",
    }
    lut_expr = LUT_FILTERS.get(lut_key, "")
    pr = PRESETS_EXPORTACION.get(str(preset or "").lower())
    cal_key = str(calidad or "").strip().lower()
    CALIDAD_MAP = {
        "1080p60": {"fps": 60, "scale": "", "crf": "19"},
        "1080p30": {"fps": 30, "scale": "", "crf": "20"},
        "720p": {"fps": 30, "scale": "scale=720:1280:flags=lanczos,setsar=1", "crf": "22"},
    }
    cal_cfg = CALIDAD_MAP.get(cal_key)
    usar_espejo = bool(espejo)
    usar_vineta = bool(vineta)
    if zoom == 100 and not barra and not boost and not pr and vel == 1.0 and not lut_expr and not cal_cfg and not usar_espejo and not usar_vineta:
        return False
    mp4 = Path(mp4)
    tmp = mp4.with_name(f"{mp4.stem}_fx_tmp.mp4")
    dur_efectiva = max(1.0, float(dur) / vel)
    v_steps = []
    if zoom > 100:
        z = zoom / 100.0
        v_steps.append(f"crop=w=trunc(iw/{z}/2)*2:h=trunc(ih/{z}/2)*2:x=(iw-ow)/2:y=(ih-oh)/2,scale=1080:1920:flags=lanczos,setsar=1")
    if usar_espejo:
        v_steps.append("hflip")
    if lut_expr:
        v_steps.append(lut_expr)
    if usar_vineta:
        v_steps.append("vignette=angle=PI/4")
    if vel != 1.0:
        v_steps.append(f"setpts=PTS/{vel:.3f}")
    if cal_cfg and cal_cfg["scale"]:
        v_steps.append(cal_cfg["scale"])
    cadena = "[0:v]" + (",".join(v_steps) if v_steps else "null")
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(mp4)]
    out_w = 720 if (cal_cfg and cal_cfg["scale"]) else 1080
    if barra:
        cmd += ["-f", "lavfi", "-i", f"color=c=0xff3b5c:s={out_w}x14:r=30:d={dur_efectiva:.2f}"]
        fc = f"{cadena}[b];[b][1:v]overlay=x='-w+W*t/{dur_efectiva:.3f}':y=H-h:shortest=1[v]"
    else:
        fc = f"{cadena}[v]"
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "0:a?"]
    crf_val = pr["crf"] if pr else (cal_cfg["crf"] if cal_cfg else "20")
    fps_val = pr["fps"] if pr else (cal_cfg["fps"] if cal_cfg else None)
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", crf_val, "-pix_fmt", "yuv420p"]
    if fps_val:
        cmd += ["-r", str(fps_val)]
    a_steps = []
    if vel != 1.0:
        a_steps.append(f"atempo={vel:.3f}")
    if boost:
        a_steps.append("volume=1.4,alimiter=limit=0.95")
    if a_steps:
        cmd += ["-af", ",".join(a_steps), "-c:a", "aac", "-b:a", "160k"]
    else:
        cmd += ["-c:a", "copy"]
    cmd += ["-movflags", "+faststart", str(tmp)]
    try:
        rc_fx, err = _ejecutar_popen_cancelable(cmd, cancel_ev=cancel_ev, timeout=1800)
        if rc_fx != 0 or (cancel_ev is not None and cancel_ev.is_set()) or not tmp.exists() or tmp.stat().st_size == 0:
            if cancel_ev is None or not cancel_ev.is_set():
                log.warning("Efectos del inspector fallaron (se conserva el original): %s", (err or "")[-300:])
            tmp.unlink(missing_ok=True)
            return False
        os.replace(tmp, mp4)
        return True
    except Exception as e:
        log.warning("Efectos del inspector fallaron: %s", e)
        tmp.unlink(missing_ok=True)
        return False


def _aplicar_superposiciones_mp4(mp4: Path, dur: float, superposiciones: list, cancel_ev: threading.Event | None = None) -> bool:
    """Superpone textos personalizados o imágenes PNG/JPG sobre el MP4 9:16 ya renderizado."""
    items = [s for s in (superposiciones or []) if isinstance(s, dict)]
    if not items or not Path(mp4).is_file():
        return False
    mp4 = Path(mp4)
    tmp = mp4.with_name(f"{mp4.stem}_ovl_tmp.mp4")
    inputs = ["-i", str(mp4)]
    n_inputs = 1
    img_inputs: list[tuple[int, dict]] = []
    video_inputs: list[tuple[int, dict]] = []
    text_items: list[dict] = []

    def _opacidad(it: dict) -> float:
        try:
            v = float(it.get("opacidad", 100))
        except (TypeError, ValueError):
            return 1.0
        return max(0.05, min(1.0, (v / 100.0) if v > 1.0 else v))

    for it in items[:8]:
        tipo = str(it.get("tipo") or "texto").lower()
        ruta_ov = str(it.get("ruta") or "").strip()
        if tipo in ("imagen", "video") and ruta_ov and Path(ruta_ov).is_file():
            if tipo == "video":
                inputs += ["-stream_loop", "-1", "-i", ruta_ov]
                video_inputs.append((n_inputs, it))
            else:
                inputs += ["-i", ruta_ov]
                img_inputs.append((n_inputs, it))
            n_inputs += 1
        elif tipo != "video":
            txt_raw = str(it.get("texto") or "").strip()
            if txt_raw:
                text_items.append(it)
    if not img_inputs and not video_inputs and not text_items:
        return False

    fc_steps: list[str] = []
    cur_v = "0:v"
    for idx_i, (inp_idx, it) in enumerate(img_inputs):
        escala_pct = max(10, min(90, int(float(it.get("escala", 28) or 28))))
        w_ov = max(80, int(1080 * escala_pct / 100.0) // 2 * 2)
        xp = max(5.0, min(95.0, float(it.get("x_pct", 50) or 50))) / 100.0
        yp = max(5.0, min(95.0, float(it.get("y_pct", 35) or 35))) / 100.0
        t0 = max(0.0, float(it.get("inicio", 0.0) or 0.0))
        t1 = min(float(dur), float(it.get("fin", dur) or dur))
        if t1 <= t0:
            t0, t1 = 0.0, float(dur)
        op = _opacidad(it)
        ov_pad = f"ovimg{idx_i}"
        out_pad = f"vimg{idx_i}"
        fc_steps.append(
            f"[{inp_idx}:v]scale={w_ov}:-1:flags=lanczos,format=rgba,colorchannelmixer=aa={op:.3f}[{ov_pad}]"
        )
        fc_steps.append(
            f"[{cur_v}][{ov_pad}]overlay=x=max(0\\,min(W-w\\,{xp:.3f}*W-w/2)):y=max(0\\,min(H-h\\,{yp:.3f}*H-h/2)):enable='between(t\\,{t0:.2f}\\,{t1:.2f})'[{out_pad}]"
        )
        cur_v = out_pad

    for idx_v, (inp_idx, it) in enumerate(video_inputs):
        escala_pct = max(10, min(90, int(float(it.get("escala", 40) or 40))))
        w_ov = max(80, int(1080 * escala_pct / 100.0) // 2 * 2)
        xp = max(5.0, min(95.0, float(it.get("x_pct", 50) or 50))) / 100.0
        yp = max(5.0, min(95.0, float(it.get("y_pct", 35) or 35))) / 100.0
        t0 = max(0.0, float(it.get("inicio", 0.0) or 0.0))
        t1 = min(float(dur), float(it.get("fin", dur) or dur))
        if t1 <= t0:
            t0, t1 = 0.0, float(dur)
        op = _opacidad(it)
        ov_pad = f"ovvid{idx_v}"
        out_pad = f"vvvid{idx_v}"
        fc_steps.append(
            f"[{inp_idx}:v]trim=duration={max(0.1, t1 - t0):.2f},setpts=PTS-STARTPTS,"
            f"scale={w_ov}:-1:flags=lanczos,format=rgba,colorchannelmixer=aa={op:.3f}[{ov_pad}]"
        )
        fc_steps.append(
            f"[{cur_v}][{ov_pad}]overlay=x=max(0\\,min(W-w\\,{xp:.3f}*W-w/2)):y=max(0\\,min(H-h\\,{yp:.3f}*H-h/2)):enable='between(t\\,{t0:.2f}\\,{t1:.2f})'[{out_pad}]"
        )
        cur_v = out_pad

    for idx_t, it in enumerate(text_items):
        txt = str(it.get("texto") or "").replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%").strip()
        if not txt:
            continue
        xp = max(5.0, min(95.0, float(it.get("x_pct", 50) or 50))) / 100.0
        yp = max(5.0, min(95.0, float(it.get("y_pct", 35) or 35))) / 100.0
        tam = max(24, min(110, int(float(it.get("tamano", 46) or 46))))
        col_hex = str(it.get("color") or "#ffffff").strip().lstrip("#")
        if not re.match(r"^[0-9a-fA-F]{6}$", col_hex):
            col_hex = "ffffff"
        t0 = max(0.0, float(it.get("inicio", 0.0) or 0.0))
        t1 = min(float(dur), float(it.get("fin", dur) or dur))
        if t1 <= t0:
            t0, t1 = 0.0, float(dur)
        out_pad = f"vtxt{idx_t}"
        op_txt = _opacidad(it)
        # Estilos avanzados del panel de texto (mismo estado que usa el preview del modal).
        preset = str(it.get("preset") or "").strip()
        fuente = str(it.get("fuente") or "").strip().lower()
        font_opt = ""
        if fuente in ("impact", "arial", "georgia", "verdana"):
            font_opt = f"fontname={fuente.capitalize()}:"
        elif fuente == "pill":
            preset = "pill"
        bold = it.get("negrita", True) is not False
        align = str(it.get("alineacion") or "center").strip().lower()
        if preset == "pill":
            box_on, box_alpha, box_border = 1, 0.90, 12
        elif preset == "minimal":
            box_on, box_alpha, box_border = 0, 0.0, 8
        else:
            box_alpha = float(it.get("fondo_opacidad", 0.72) if it.get("fondo_opacidad") is not None else (0.72 if it.get("fondo") else 0.0))
            box_alpha = max(0.0, min(1.0, box_alpha))
            box_on = 1 if box_alpha > 0 else 0
            box_border = 8 + max(0, min(24, int(float(it.get("fondo_radio", 8) or 8))))
        borde_w = max(0, min(8, int(float(it.get("borde_ancho", 3 if bold else 0) or (3 if bold else 0)))))
        if preset == "neon":
            borde_w = max(borde_w, 3)
        borde_col = str(it.get("borde_color") or "#000000").strip().lstrip("#")
        if not re.match(r"^[0-9a-fA-F]{6}$", borde_col):
            borde_col = "000000"
        if align == "left":
            x_expr = "20"
        elif align == "right":
            x_expr = "w-text_w-20"
        else:
            x_expr = f"max(20\\,min(w-text_w-20\\,{xp:.3f}*w-text_w/2))"
        box_opt = f"box={box_on}:boxcolor=black@{box_alpha:.2f}:boxborderw={box_border}:" if box_on else ""
        fc_steps.append(
            f"[{cur_v}]drawtext=text='{txt}':{font_opt}fontsize={tam}:fontcolor=0x{col_hex}:alpha={op_txt:.3f}:"
            f"borderw={borde_w}:bordercolor=0x{borde_col}@0.9:{box_opt}"
            f"x={x_expr}:y=max(20\\,min(h-text_h-20\\,{yp:.3f}*h-text_h/2)):"
            f"enable='between(t\\,{t0:.2f}\\,{t1:.2f})'[{out_pad}]"
        )
        cur_v = out_pad

    if not fc_steps:
        return False
    cmd = [
        "ffmpeg", "-v", "error", "-y", *inputs,
        "-filter_complex", ";".join(fc_steps),
        "-map", f"[{cur_v}]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart", str(tmp)
    ]
    rc_ov, err = _ejecutar_popen_cancelable(cmd, cancel_ev=cancel_ev, timeout=900)
    if rc_ov == 0 and (cancel_ev is None or not cancel_ev.is_set()) and tmp.exists() and tmp.stat().st_size > 0:
        os.replace(tmp, mp4)
        return True
    log.warning("Superposiciones omitidas o canceladas: %s", (err or "")[-220:])
    tmp.unlink(missing_ok=True)
    return False


def _mezclar_audio_externo_mp4(mp4: Path, ruta_audio: str, volumen: float = 100.0,
                               inicio: float = 0.0, fin: float | None = None,
                               cancel_ev: threading.Event | None = None) -> bool:
    """Mezcla música/efectos desde la PC con el audio original ya renderizado."""
    mp4 = Path(mp4)
    p_audio = Path(str(ruta_audio or "").strip())
    if not mp4.is_file() or not p_audio.is_file():
        return False
    try:
        vol = max(0.0, min(200.0, float(volumen))) / 100.0
        t0 = max(0.0, float(inicio or 0.0))
    except (TypeError, ValueError):
        vol, t0 = 1.0, 0.0
    dur = float(BridgeAPI._duracion_video(mp4) or 0.0)
    try:
        t1 = min(dur, float(fin)) if fin is not None else dur
    except (TypeError, ValueError):
        t1 = dur
    if t1 <= t0:
        t0, t1 = 0.0, dur
    largo = max(0.1, t1 - t0)
    retardo = int(round(t0 * 1000))
    tmp = mp4.with_name(f"{mp4.stem}_audio_ext_tmp.mp4")
    filtro = (
        f"[1:a]atrim=start=0:end={largo:.2f},asetpts=PTS-STARTPTS,volume={vol:.3f},"
        f"adelay={retardo}|{retardo}[ext];"
        f"[0:a]asetpts=PTS-STARTPTS[orig];"
        f"[orig][ext]amix=inputs=2:duration=first:dropout_transition=0,alimiter=limit=0.95[a]"
    )
    cmd = [
        "ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-i", str(p_audio),
        "-filter_complex", filtro,
        "-map", "0:v", "-map", "[a]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", str(tmp),
    ]
    rc, err = _ejecutar_popen_cancelable(cmd, cancel_ev=cancel_ev, timeout=900)
    if rc == 0 and (cancel_ev is None or not cancel_ev.is_set()) and tmp.exists() and tmp.stat().st_size > 0:
        os.replace(tmp, mp4)
        return True
    log.warning("Mezcla de audio externo omitida o cancelada: %s", (err or "")[-220:])
    tmp.unlink(missing_ok=True)
    return False


def _unir_clips_finales_mp4(mp4_base: Path, extras: list, video_src: Path, cfg, cancel_ev: threading.Event | None = None, transicion: dict | None = None) -> bool:
    """Concatena uno o más clips adicionales del proyecto/biblioteca al final del clip renderizado.

    ``transicion`` usa el mismo estado que el modal: {tipo, duracion}. Las uniones
    aplican fundido, disolución, deslizamiento o zoom en la salida exportada.
    """
    specs = [e for e in (extras or []) if isinstance(e, dict)]
    if not specs or not Path(mp4_base).is_file():
        return False
    mp4_base = Path(mp4_base)
    partes: list[Path] = [mp4_base]
    temps_generados: list[Path] = []
    try:
        from analyzer import Clip as _ClipCls
        import editor as _ed
        for idx, sp in enumerate(specs[:4]):
            if cancel_ev is not None and cancel_ev.is_set():
                return False
            ruta_ya = Path(str(sp.get("ruta") or ""))
            if ruta_ya.is_file() and ruta_ya.stat().st_size > 512:
                partes.append(ruta_ya)
                continue
            v_ext = Path(str(sp.get("video_path") or video_src))
            if not v_ext.is_file():
                continue
            s_ext = max(0.0, float(sp.get("start", 0.0) or 0.0))
            e_ext = max(s_ext + 1.0, float(sp.get("end", s_ext + 5.0) or (s_ext + 5.0)))
            dur_v_ext = BridgeAPI._duracion_video(v_ext)
            if dur_v_ext > 1.0:
                e_ext = min(e_ext, dur_v_ext)
            if e_ext - s_ext < 0.8:
                continue
            c_ext = _ClipCls(
                start=s_ext, end=e_ext, score=9.0,
                title=str(sp.get("titulo") or f"Clip Unido {idx + 1}"),
                hook="", id=f"{mp4_base.stem}_u{idx}",
                modo_encuadre=str(sp.get("modo_encuadre") or "manual_crop"),
                crop_x_percent=float(sp.get("crop_x_percent", 0.5) or 0.5),
                subtitulos_activo=False,
            )
            setattr(c_ext, "mostrar_titulo_pantalla", False)
            out_tmp_dir = mp4_base.parent / f"_join_{mp4_base.stem}_{idx}"
            out_tmp_dir.mkdir(parents=True, exist_ok=True)
            p_ren = _ed.renderizar(
                video=v_ext, clip=c_ext, transcript={"segments": []},
                out_dir=out_tmp_dir, cfg=cfg, modo_encuadre=c_ext.modo_encuadre,
                pipeline=_RenderStopProxy(cancel_ev) if cancel_ev else None,
                proc_callback=lambda p: _PROCESOS_FFMPEG_ACTIVOS.add(p),
            )
            partes.append(p_ren)
            temps_generados.append(p_ren)
        if len(partes) < 2:
            return False

        tmp_join = mp4_base.with_name(f"{mp4_base.stem}_joined_tmp.mp4")
        in_args: list[str] = []
        fc_segs: list[str] = []
        cat_labels = ""
        trans_tipo = str((transicion or {}).get("tipo") or "ninguna").strip().lower()
        try:
            trans_dur = max(0.2, min(1.0, float((transicion or {}).get("duracion", 0.4) or 0.4)))
        except (TypeError, ValueError):
            trans_dur = 0.4
        xfade_map = {"disolver": "fade", "deslizar": "slideleft", "zoom_suave": "zoom"}
        usar_xfade = trans_tipo in xfade_map and len(partes) > 1
        dur_parts: list[float] = []
        for idx_p, p_seg in enumerate(partes):
            in_args += ["-i", str(p_seg)]
            dur_seg = max(1.0, float(BridgeAPI._duracion_video(p_seg) or 3.0))
            dur_parts.append(dur_seg)
            vf = f"scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,trim=duration={dur_seg:.2f},setpts=PTS-STARTPTS"
            af = "aformat=sample_rates=44100:channel_layouts=stereo,atrim=duration={:.2f},asetpts=PTS-STARTPTS".format(dur_seg)
            if trans_tipo == "fundido":
                vf += f",fade=t=in:st=0:d={trans_dur:.2f},fade=t=out:st={max(0.0, dur_seg - trans_dur):.2f}:d={trans_dur:.2f}"
                af += f",afade=t=in:st=0:d={trans_dur:.2f},afade=t=out:st={max(0.0, dur_seg - trans_dur):.2f}:d={trans_dur:.2f}"
            fc_segs.append(f"[{idx_p}:v]{vf}[jv{idx_p}]")
            if tiene_pista_audio(p_seg):
                fc_segs.append(f"[{idx_p}:a]{af}[ja{idx_p}]")
            else:
                fc_segs.append(f"aevalsrc=0:channel_layout=stereo:sample_rate=44100:duration={dur_seg:.2f},{af.split(',', 1)[1]}[ja{idx_p}]")
            cat_labels += f"[jv{idx_p}][ja{idx_p}]"
        if usar_xfade and all(d > trans_dur + 0.25 for d in dur_parts):
            cur_v, cur_a = "jv0", "ja0"
            acc = dur_parts[0]
            for idx_x in range(1, len(partes)):
                off = max(0.0, acc - trans_dur)
                vpad, apad = f"xfv{idx_x}", f"xfa{idx_x}"
                fc_segs.append(f"[{cur_v}][jv{idx_x}]xfade=transition={xfade_map[trans_tipo]}:duration={trans_dur:.2f}:offset={off:.2f}[{vpad}]")
                fc_segs.append(f"[{cur_a}][ja{idx_x}]acrossfade=d={trans_dur:.2f}:c1=tri:c2=tri[{apad}]")
                cur_v, cur_a = vpad, apad
                acc += dur_parts[idx_x] - trans_dur
            fc_segs.append(f"[{cur_v}]format=yuv420p[vout]")
            fc_segs.append(f"[{cur_a}]anull[aout]")
        else:
            fc_segs.append(f"{cat_labels}concat=n={len(partes)}:v=1:a=1[vout][aout]")
        cmd_j = [
            "ffmpeg", "-v", "error", "-y", *in_args,
            "-filter_complex", ";".join(fc_segs),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp_join)
        ]
        rc_j, err_j = _ejecutar_popen_cancelable(cmd_j, cancel_ev=cancel_ev, timeout=1800)
        if rc_j == 0 and (cancel_ev is None or not cancel_ev.is_set()) and tmp_join.exists() and tmp_join.stat().st_size > 0:
            os.replace(tmp_join, mp4_base)
            return True
        log.warning("Unión de clips falló o fue cancelada: %s", (err_j or "")[-220:])
        tmp_join.unlink(missing_ok=True)
        return False
    finally:
        for tp in temps_generados:
            try:
                shutil.rmtree(tp.parent, ignore_errors=True)
            except Exception:
                pass


def generar_portada(mp4: Path, destino: Path, dur: float) -> bool:
    """Extrae el fotograma más nítido de 5 puntos del clip (evita negros/borrosos) como portada JPG."""
    try:
        import cv2
        mejor, mejor_score = None, -1.0
        tmpdir = Path(destino).parent
        for i, frac in enumerate((0.15, 0.3, 0.5, 0.7, 0.85)):
            tmp = tmpdir / f"_cover_try_{i}.jpg"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, dur * frac):.2f}", "-i", str(mp4),
                            "-frames:v", "1", "-q:v", "2", str(tmp)], capture_output=True, timeout=30, creationflags=_NOWIN)
            if not tmp.exists() or tmp.stat().st_size == 0:
                continue
            img = cv2.imread(str(tmp))
            if img is None:
                tmp.unlink(missing_ok=True)
                continue
            gris = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            if float(gris.mean()) < 14.0:  # casi negro
                tmp.unlink(missing_ok=True)
                continue
            score = float(cv2.Laplacian(gris, cv2.CV_64F).var())
            if score > mejor_score:
                if mejor is not None:
                    mejor.unlink(missing_ok=True)
                mejor, mejor_score = tmp, score
            else:
                tmp.unlink(missing_ok=True)
        if mejor is None:
            return False
        os.replace(mejor, destino)
        return Path(destino).exists()
    except Exception as e:
        log.warning("No se pudo generar portada: %s", e)
        return False

_NOMBRES_RESERVADOS_WIN = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def sanitizar_nombre_fichero(nombre: str) -> str:
    r"""Elimina caracteres ilegales en Windows: \ / : * ? " < > | y evita errores de ruta."""
    limpio = re.sub(r'[\\/*?:"<>|]', "_", str(nombre or "")).strip()
    limpio = re.sub(r'[\r\n\t]+', " ", limpio).strip()
    limpio = limpio[:120].rstrip(". ")  # Windows rechaza nombres que terminan en punto o espacio
    if not limpio or limpio.split(".")[0].upper() in _NOMBRES_RESERVADOS_WIN:
        limpio = f"_{limpio}" if limpio else "clip"
    return limpio

def tiene_pista_audio(video_path: Path) -> bool:
    """Verifica si el vídeo contiene stream de audio antes de extraer PCM o procesar Whisper."""
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_type",
            "-of", "default=nw=1:nk=1",
            str(video_path)
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5, creationflags=_NOWIN)
        return "audio" in (res.stdout or "").lower()
    except Exception:
        return True

def verificar_espacio_disco(directorio: Path, min_mb: int = 1200) -> tuple[bool, str]:
    """Protección de hardware: evita llenar el disco C: de Windows a 0 bytes."""
    try:
        total, used, free = shutil.disk_usage(directorio)
        free_mb = free / (1024 * 1024)
        if free_mb < min_mb:
            return False, f"Espacio en disco insuficiente ({free_mb:.0f} MB disponibles). Libera espacio en tu disco (mínimo {min_mb} MB) para exportar de forma segura."
        return True, f"{free_mb:.0f} MB libres"
    except Exception as e:
        log.warning("No se pudo comprobar espacio en disco: %s", e)
        return True, "OK"



def formatear_evento(ev) -> dict:
    """Serializa de forma segura eventos de Python para el consumidor HTTP frontend."""
    if not ev or not isinstance(ev, (tuple, list)):
        return {"tipo": "noop"}
    tipo = ev[0]
    if tipo == "log":
        nivel = ev[1] if len(ev) > 1 else "INFO"
        msg = ev[2] if len(ev) > 2 else ""
        return {
            "tipo": "log",
            "hora": time.strftime("%H:%M:%S"),
            "nivel": nivel,
            "modulo": "zt",
            "msg": str(msg),
        }
    elif tipo == "progress":
        pct = ev[1] if len(ev) > 1 else 0.0
        texto = ev[2] if len(ev) > 2 else ""
        slot_id = ev[3] if len(ev) > 3 else 1
        vid = ev[4] if len(ev) > 4 else ""
        etapas_indices = {"1": 0, "2": 1, "3": 2, "4": 3, "5": 4}
        paso = 0
        if texto and len(texto) > 1 and texto[0] in etapas_indices:
            paso = etapas_indices[texto[0]]
        elif texto == "Completado":
            paso = 4
        logging.getLogger("tc.eventos").debug("[PROGRESO SLOT #%s] %.1f%% | vid=%s | %s", slot_id, float(pct or 0) * 100.0, vid, texto)
        return {
            "tipo": "progress",
            "pct": pct,
            "texto": str(texto),
            "paso": paso,
            "slot_id": slot_id,
            "vid": vid,
        }
    elif tipo == "slot_done":
        slot_id = ev[1] if len(ev) > 1 else 1
        exito = ev[2] if len(ev) > 2 else True
        motivo = ev[3] if len(ev) > 3 else ""
        logging.getLogger("tc.eventos").info("[SLOT FINALIZADO] Slot #%s | exito=%s | motivo=%s", slot_id, exito, motivo)
        return {"tipo": "slot_done", "slot_id": slot_id, "exito": exito, "motivo": str(motivo or "")}
    elif tipo == "slot_pausado":
        slot_id = ev[1] if len(ev) > 1 else 1
        pausado = ev[2] if len(ev) > 2 else False
        logging.getLogger("tc.eventos").info("[SLOT PAUSA] Slot #%s | pausado=%s", slot_id, pausado)
        return {"tipo": "slot_pausado", "slot_id": slot_id, "pausado": pausado}
    elif tipo == "alerta_video_limite":
        logging.getLogger("tc.eventos").warning("[ALERTA LIMITE VIDEO] %s", ev[1] if len(ev) > 1 else {})
        return {"tipo": "alerta_video_limite", "datos": ev[1] if len(ev) > 1 else {}}
    elif tipo == "alerta_minimo_clips":
        logging.getLogger("tc.eventos").warning("[ALERTA MINIMO CLIPS] %s", ev[1] if len(ev) > 1 else {})
        return {"tipo": "alerta_minimo_clips", "datos": ev[1] if len(ev) > 1 else {}}
    elif tipo == "alerta_cuota":
        logging.getLogger("tc.eventos").warning("[ALERTA CUOTA] %s", ev[1] if len(ev) > 1 else {})
        return {"tipo": "alerta_cuota", "datos": ev[1] if len(ev) > 1 else {}}
    elif tipo == "error":
        msg = ev[1] if len(ev) > 1 else "Error"
        slot_id = ev[2] if len(ev) > 2 else None
        logging.getLogger("tc.eventos").error("[ERROR PIPELINE] Slot #%s: %s", slot_id, msg)
        return {"tipo": "error", "msg": str(msg), "slot_id": slot_id}
    elif tipo == "cola_videos":
        items = ev[1].get("items", []) if len(ev) > 1 and isinstance(ev[1], dict) else []
        logging.getLogger("tc.eventos").debug("[COLA VIDEOS] %d items en cola", len(items))
        return {"tipo": "cola_videos", "items": items}
    elif tipo == "stats":
        datos = ev[1] if len(ev) > 1 else {}
        return {"tipo": "stats", "datos": datos}
    elif tipo == "gasto":
        g = ev[1] if len(ev) > 1 else {}
        return {"tipo": "gasto", "hoy": g.get("hoy", 0.0), "limite": g.get("limite", 3.0)}
    elif tipo == "biblioteca":
        logging.getLogger("tc.eventos").debug("[EVENTO BIBLIOTECA] Refrescando biblioteca en UI")
        return {"tipo": "biblioteca"}
    elif tipo == "done":
        slot_id = ev[1] if len(ev) > 1 else 1
        exito = ev[2] if len(ev) > 2 else True
        logging.getLogger("tc.eventos").info("[PIPELINE DONE] Slot #%s | exito=%s", slot_id, exito)
        return {"tipo": "done", "slot_id": slot_id, "exito": exito}
    elif tipo == "subtitulos_manual_listos":
        datos_s = ev[1] if len(ev) > 1 and isinstance(ev[1], dict) else {}
        logging.getLogger("tc.eventos").info(
            "[SUBTITULOS MANUAL LISTOS] ruta=%s | lineas=%d | completo=%s",
            datos_s.get("ruta", ""), len(datos_s.get("lineas") or []), datos_s.get("completo")
        )
        return {"tipo": "subtitulos_manual_listos", "datos": datos_s}
    return {"tipo": str(tipo)}


def normalizar_ruta_web(ruta_str: str) -> str:
    """Convierte una ruta de archivo local en una ruta web servida por el servidor local sin bloqueo síncrono de I/O."""
    if not ruta_str:
        return ""
    if ruta_str.startswith("http://") or ruta_str.startswith("https://") or ruta_str.startswith("data:"):
        return ruta_str

    s = str(ruta_str).replace("\\", "/")
    if s.lower().startswith(BASE_DIR_STR.lower()):
        rel = s[len(BASE_DIR_STR):].lstrip("/")
        return "/" + rel
    if s.startswith("/"):
        return s
    return "/" + s.lstrip("/")


def sanear_biblioteca(videos: list[dict]) -> list[dict]:
    """Prepara las entradas de la biblioteca para ser consumidas fluidamente por WebView2."""
    # Mapa de metadatos conocidos por ID base para enriquecer álbumes manuales con mismo vídeo
    meta_por_id = {}
    for v in videos:
        vid_raw = str(v.get("id") or "")
        stem = vid_raw[7:] if vid_raw.startswith("manual_") else vid_raw
        tit = str(v.get("titulo") or "").strip()
        if stem and tit and tit != stem and tit != vid_raw:
            meta_por_id[stem] = {
                "titulo": tit,
                "canal": v.get("canal") or "",
                "avatar": v.get("avatar") or "",
                "miniatura": v.get("miniatura") or "",
                "duracion": v.get("duracion") or 0,
            }

    res = []
    for v in videos:
        vd = dict(v)
        vid_raw = str(vd.get("id") or "")
        stem = vid_raw[7:] if vid_raw.startswith("manual_") else vid_raw
        es_manual = vid_raw.startswith("manual_") or vd.get("origen") == "manual"
        if es_manual:
            vd["origen"] = "manual"

        # Si el título quedó con el ID crudo (ej. Xpg2ic8wLRo), restaurar el título real del vídeo
        tit_actual = str(vd.get("titulo") or "").strip()
        if stem and (not tit_actual or tit_actual == stem or tit_actual == vid_raw):
            if stem in meta_por_id:
                vd["titulo"] = meta_por_id[stem]["titulo"]
                if not vd.get("canal") or vd.get("canal") in ("Editor manual", "Editor Manual", "Local"):
                    vd["canal"] = meta_por_id[stem]["canal"]
                if not vd.get("avatar"):
                    vd["avatar"] = meta_por_id[stem]["avatar"]
                if not vd.get("miniatura"):
                    vd["miniatura"] = meta_por_id[stem]["miniatura"]
                if not vd.get("duracion"):
                    vd["duracion"] = meta_por_id[stem]["duracion"]
            elif re.fullmatch(r"[A-Za-z0-9_-]{11}", stem):
                try:
                    import downloader
                    fb = downloader._extraer_fallback_web(f"https://www.youtube.com/watch?v={stem}")
                    if isinstance(fb, dict) and fb.get("titulo"):
                        vd["titulo"] = fb["titulo"]
                        if not vd.get("canal") or vd.get("canal") in ("Editor manual", "Editor Manual", "Local"):
                            vd["canal"] = fb.get("canal") or vd.get("canal")
                        if not vd.get("avatar"):
                            vd["avatar"] = fb.get("avatar") or ""
                except Exception:
                    pass

        canal_limpio = str(vd.get("canal") or "").strip()
        if canal_limpio and not vd.get("avatar") and canal_limpio.lower() not in ("editor manual", "local", "archivo local"):
            vd["avatar"] = f"https://unavatar.io/youtube/{canal_limpio.lstrip('@').strip()}"

        vd_mini_raw = str(vd.get("miniatura") or "").strip()
        vd_mini_resuelta = ""
        if vd_mini_raw:
            if vd_mini_raw.startswith(("http://", "https://", "data:")):
                vd_mini_resuelta = vd_mini_raw
            else:
                p_chk = Path(vd_mini_raw) if Path(vd_mini_raw).is_absolute() else (BASE_DIR / vd_mini_raw.lstrip("/\\"))
                if p_chk.is_file() and p_chk.stat().st_size > 100:
                    vd_mini_resuelta = normalizar_ruta_web(str(p_chk)) + f"?v={int(p_chk.stat().st_mtime)}"
        if not vd_mini_resuelta and stem:
            cand_v_th = BASE_DIR / "workspace" / "biblioteca" / "miniaturas" / f"v_{stem}.jpg"
            if cand_v_th.is_file() and cand_v_th.stat().st_size > 100:
                vd_mini_resuelta = normalizar_ruta_web(str(cand_v_th)) + f"?v={int(cand_v_th.stat().st_mtime)}"
        clips = []
        proys_clips = []
        primera_mini_clip = ""
        for c in vd.get("clips", []):
            cd = dict(c)
            cm_raw = str(cd.get("miniatura") or "").strip()
            cm_resuelta = ""
            if cm_raw:
                if cm_raw.startswith(("http://", "https://", "data:")):
                    cm_resuelta = cm_raw
                else:
                    pm_chk = Path(cm_raw) if Path(cm_raw).is_absolute() else (BASE_DIR / cm_raw.lstrip("/\\"))
                    if pm_chk.is_file() and pm_chk.stat().st_size > 100:
                        cm_resuelta = normalizar_ruta_web(str(pm_chk)) + f"?v={int(pm_chk.stat().st_mtime)}"
            cd["miniatura"] = cm_resuelta or normalizar_ruta_web(cm_raw)
            if not primera_mini_clip and cm_resuelta:
                primera_mini_clip = cm_resuelta
            cd["ruta_web"] = normalizar_ruta_web(cd.get("ruta", ""))
            if es_manual and not cd.get("origen"):
                cd["origen"] = "manual"
            if cd.get("proyecto_nombre") and cd["proyecto_nombre"] not in proys_clips:
                proys_clips.append(cd["proyecto_nombre"])
            clips.append(cd)
        if not vd_mini_resuelta:
            if primera_mini_clip:
                vd_mini_resuelta = primera_mini_clip
            elif re.fullmatch(r"[A-Za-z0-9_-]{11}", stem):
                vd_mini_resuelta = f"https://i.ytimg.com/vi/{stem}/hqdefault.jpg"
        vd["miniatura"] = vd_mini_resuelta or normalizar_ruta_web(vd_mini_raw)
        if es_manual and not vd.get("proyecto") and proys_clips:
            vd["proyecto"] = " · ".join(proys_clips)
        vd["clips"] = clips
        res.append(vd)
    return res


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Servidor HTTP multihilo: cada petición (CSS, JS, iconos, clips) se despacha en paralelo sin bloquear."""
    daemon_threads = True
    allow_reuse_address = True


class RangeMediaHandler(http.server.SimpleHTTPRequestHandler):
    """Servidor HTTP interno con soporte HTTP 206 Partial Content para streaming de vídeo, miniaturas y fuentes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def translate_path(self, path):
        # Mapear /web/assets/... a BASE_DIR / assets/... para que el icono del splash y logos carguen sin 404
        if path.startswith("/web/assets/"):
            path = path.replace("/web/assets/", "/assets/", 1)
        return super().translate_path(path)

    def send_response(self, code, message=None):
        self._last_response_status = int(code or 200)
        return super().send_response(code, message)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        status = getattr(self, "_last_response_status", 200)
        lower_path = self.path.split("?", 1)[0].lower()
        if status >= 400 or lower_path.startswith("/workspace/") or lower_path.startswith("/api/") or lower_path.endswith((".html", ".css", ".js")):
            # Nunca cachear 404, medios dinámicos ni HTML/CSS/JS del frontend para que las actualizaciones apliquen al instante
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        elif lower_path.endswith((".woff2", ".ttf", ".png", ".ico", ".jpg", ".jpeg", ".svg")):
            self.send_header("Cache-Control", "public, max-age=86400")
        else:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_GET(self):
        if self.path == "/api/poll":
            events = []
            if EVENTOS_QUEUE:
                try:
                    # Esperar hasta 0.8s si la cola está vacía para 0% uso de CPU
                    ev = EVENTOS_QUEUE.get(timeout=0.8)
                    events.append(formatear_evento(ev))
                    while len(events) < 200 and not EVENTOS_QUEUE.empty():
                        try:
                            events.append(formatear_evento(EVENTOS_QUEUE.get_nowait()))
                        except queue.Empty:
                            break
                except queue.Empty:
                    pass

            data = json.dumps(events, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return

        if self.path in ("/api/licencia/estado", "/api/auth/estado"):
            data = json.dumps(LICENSE_MANAGER.get_info(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if self.path == "/api/init":
            if _BRIDGE_API_INSTANCE is not None:
                payload = _BRIDGE_API_INSTANCE.get_init_data()
            else:
                payload = {"bloqueado": True, "licencia": LICENSE_MANAGER.get_info(), "error": "bridge_not_ready"}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache, no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        path = None
        from_query = False
        if self.path.startswith("/api/stream_media?"):
            from urllib.parse import urlparse, parse_qs, unquote
            query = parse_qs(urlparse(self.path).query)
            target = query.get("path", [None])[0]
            if target:
                clean_target = unquote(target)
                if os.path.isfile(clean_target):
                    path = clean_target
                    from_query = True
        if not path:
            path = self.translate_path(self.path)

        range_header = self.headers.get("Range")
        # Las peticiones sin Range (p. ej. <img> de un overlay) deben servir el
        # archivo resuelto, no la URL /api/stream_media, que daría 404.
        if not range_header:
            if from_query and os.path.isfile(path):
                try:
                    size = os.path.getsize(path)
                    self.send_response(200)
                    self.send_header("Content-Type", self.guess_type(path))
                    self.send_header("Content-Length", str(size))
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    with open(path, "rb") as f:
                        while True:
                            bloque = f.read(262144)
                            if not bloque:
                                break
                            self.wfile.write(bloque)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                return
            return super().do_GET()
        if not os.path.isfile(path):
            return super().do_GET()

        size = os.path.getsize(path)
        MAX_RANGE_CHUNK = 8 * 1024 * 1024  # 8 MB por petición abierta para 0 picos de RAM al hacer scrubbing
        try:
            val = range_header.split("=", 1)[1].split(",")[0].strip()
            start_str, end_str = val.split("-", 1)
            start = int(start_str) if start_str else 0
            start = max(0, min(start, max(0, size - 1)))
            if end_str:
                end = min(int(end_str), size - 1)
            else:
                end = min(start + MAX_RANGE_CHUNK - 1, size - 1)
            if end < start:
                end = start
            length = max(0, end - start + 1)
        except Exception:
            return super().do_GET()

        try:
            self.send_response(206)
            self.send_header("Content-Type", self.guess_type(path))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                restante = length
                while restante > 0:
                    bloque = f.read(min(262144, restante))
                    if not bloque:
                        break
                    self.wfile.write(bloque)
                    restante -= len(bloque)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            body_raw = self.rfile.read(length) if length > 0 else b"{}"
            req = json.loads(body_raw.decode("utf-8")) if body_raw else {}
        except Exception as e:
            req = {}

        def _responder(payload: dict, codigo: int = 200):
            res_bytes = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(res_bytes)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("X-XSS-Protection", "1; mode=block")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.end_headers()
            self.wfile.write(res_bytes)

        if self.path == "/api/licencia/activar":
            try:
                clave = req.get("clave", "")
                ok, msg = LICENSE_MANAGER.activar(clave)
                return _responder({"ok": ok, "mensaje": msg, "licencia": LICENSE_MANAGER.get_info()})
            except Exception as e:
                return _responder({"ok": False, "mensaje": str(e)}, 400)

        # ── ENDPOINTS DE AUTENTICACIÓN Y GESTIÓN DE CUENTAS SUPABASE ──
        if self.path == "/api/auth/login":
            correo = req.get("correo", "")
            password = req.get("password", "")
            ok, msg, sesion = AUTH_MANAGER.iniciar_sesion(correo, password)
            return _responder({"ok": ok, "mensaje": msg, "sesion": sesion, "licencia": LICENSE_MANAGER.get_info()})

        if self.path == "/api/auth/registro":
            nombre = req.get("nombre", "")
            correo = req.get("correo", "")
            password = req.get("password", "")
            license_key = req.get("license_key", "")
            codigo_verificacion = req.get("codigo_verificacion", "")
            ok, msg, sesion = AUTH_MANAGER.registrar_usuario(nombre, correo, password, license_key, codigo_verificacion)
            return _responder({"ok": ok, "mensaje": msg, "sesion": sesion, "licencia": LICENSE_MANAGER.get_info()})

        if self.path == "/api/auth/solicitar_codigo_verificacion":
            correo = req.get("correo", "")
            ok, msg = AUTH_MANAGER.solicitar_codigo_verificacion_email(correo)
            smtp_off = "envío automático por correo no está configurado" in str(msg).lower()
            return _responder({"ok": ok, "mensaje": msg, "smtp_no_configurado": smtp_off})

        if self.path == "/api/auth/solicitar_codigo":
            correo = req.get("correo", "")
            ok, msg = AUTH_MANAGER.solicitar_codigo_recuperacion(correo)
            smtp_off = "envío automático por correo no está configurado" in str(msg).lower()
            return _responder({"ok": ok, "mensaje": msg, "smtp_no_configurado": smtp_off})

        if self.path == "/api/auth/cambiar_password":
            correo = req.get("correo", "")
            codigo = req.get("codigo", "")
            nueva_password = req.get("nueva_password", "")
            ok, msg = AUTH_MANAGER.cambiar_password_con_codigo(correo, codigo, nueva_password)
            return _responder({"ok": ok, "mensaje": msg})

        if self.path == "/api/auth/desvincular_equipo":
            correo = req.get("correo", "")
            password = req.get("password", "")
            ok, msg = AUTH_MANAGER.desactivar_equipo_actual(correo, password)
            return _responder({"ok": ok, "mensaje": msg, "licencia": LICENSE_MANAGER.get_info()})

        if self.path == "/api/auth/logout":
            AUTH_MANAGER.cerrar_sesion()
            return _responder({"ok": True, "mensaje": "Sesión cerrada.", "licencia": LICENSE_MANAGER.get_info()})

        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):
        pass  # Silenciar logs para no saturar la terminal con peticiones de frames


def _resumir_valor_log(val, max_len: int = 220) -> str:
    """Resume argumentos o respuestas para imprimir todo en el log sin volcar megabytes de base64."""
    try:
        if isinstance(val, dict):
            partes = []
            for k, v in val.items():
                if k in ("miniatura_base64", "subtitulos_video"):
                    partes.append(f"{k}=<len:{len(str(v))}>")
                elif isinstance(v, list):
                    partes.append(f"{k}=<list:{len(v)}>")
                else:
                    s_v = str(v)
                    partes.append(f"{k}={s_v[:80] + '…' if len(s_v) > 80 else s_v!r}")
            return "{" + ", ".join(partes[:14]) + ("…" if len(partes) > 14 else "") + "}"
        if isinstance(val, list):
            return f"<list len={len(val)}>"
        s = repr(val)
        return s[:max_len] + "…" if len(s) > max_len else s
    except Exception:
        return "<unrepr>"


class BridgeAPI:
    """API expuesta al frontend JavaScript dentro de la ventana."""

    _RPC_POLLING_SILENCIOSO = {
        "estado_descarga_manual",
        "estado_render_manual",
        "estado_dvr_manual",
        "comprobar_actualizacion_app",
        "get_estado_stream_vivo",
        "get_estados_todos_streams",
        "estado_espera_lacasa",
        "estado_sync_lacasa_drive",
        "estado_buffer_lacasa",
        "descartar_slot_stream",
        "registrar_log_ui",
    }

    def __init__(self, ctrl: Controller, window_getter):
        self._ctrl = ctrl
        self._get_window = window_getter
        self._lacasa_wait_lock = threading.Lock()
        self._lacasa_wait_stop = None
        self._lacasa_wait_thread = None
        self._lacasa_wait_opts = {}
        self._lacasa_wait_state = {
            "activo": False,
            "url": "",
            "mensaje": "",
            "ultimo_check": 0,
            "proximo_check_s": 0,
        }
        self._lacasa_drive_sync_lock = threading.Lock()
        self._lacasa_drive_sync_state = {
            "activo": False,
            "ok": None,
            "subidos": 0,
            "eliminados": 0,
            "procesados": 0,
            "total": 0,
            "clip_actual": "",
            "clip_pct": 0,
            "mensaje": "",
            "error": "",
        }
        self._lacasa_auto_drive_stop = threading.Event()
        self._lacasa_auto_drive_next_retry = 0.0
        if hasattr(ctrl, "iniciar") and getattr(ctrl, "bib", None) is not None:
            if not OPEN_SOURCE_MODE:
                threading.Thread(target=self._bucle_auto_sync_lacasa_drive, daemon=True, name="lacasa-auto-drive").start()
            def _limpiar_dvr_init():
                try:
                    import manual_live_dvr
                    manual_live_dvr.limpiar_dvr_antiguos(Path(ctrl.cfg.work_dir), max_edad_horas=24.0)
                except Exception:
                    pass
            threading.Thread(target=_limpiar_dvr_init, daemon=True, name="dvr-cleanup").start()

    @staticmethod
    def _error_si_update_obligatorio() -> dict | None:
        """Bloquea cualquier procesamiento en backend si existe una actualización obligatoria pendiente."""
        try:
            import updater
            if updater.es_actualizacion_obligatoria_pendiente(solo_cache=True):
                return {
                    "ok": False,
                    "actualizacion_obligatoria": True,
                    "error": "Actualización obligatoria pendiente. Actualiza ThunderClips o sal de la aplicación.",
                }
        except Exception:
            pass
        return None

    @staticmethod
    def _cargar_perfiles_admin_cfg(extra_dir: Path | None = None) -> dict:
        """Lee tools/admin_perfiles.json si existe para aplicar permisos asignados desde abrir_panel_admin.bat."""
        candidatos = [
            Path(__file__).resolve().parent / "tools" / "admin_perfiles.json",
            Path.cwd() / "tools" / "admin_perfiles.json",
        ]
        if extra_dir:
            candidatos.insert(0, Path(extra_dir) / "admin_perfiles.json")
        for p in candidatos:
            try:
                if p.is_file():
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
        return {}

    @staticmethod
    def _resolver_permisos_perfil(
        rol_override: str | None = None,
        correo_override: str | None = None,
        extra_dir: Path | None = None,
    ) -> dict:
        """Resuelve el rol efectivo y permisos de la app sin afectar a usuarios estándar."""
        auth_info = {}
        lic_info = {}
        try:
            auth_info = AUTH_MANAGER.get_info() or {}
        except Exception:
            pass
        try:
            lic_info = LICENSE_MANAGER.get_info() or {}
        except Exception:
            pass

        if rol_override is not None:
            rol = str(rol_override or "user").strip().lower()
            correo = str(correo_override or "").strip().lower()
        elif auth_info.get("autenticado"):
            rol = str(auth_info.get("rol") or "user").strip().lower()
            correo = str(auth_info.get("correo") or "").strip().lower()
        elif lic_info.get("activated") and "xavier" in str(lic_info.get("user") or "").lower():
            rol = "dueno"
            correo = ""
        else:
            rol = "user"
            correo = ""

        if rol not in ("dueno", "admin", "user", "guest"):
            rol = "user"

        cfg_perfiles = BridgeAPI._cargar_perfiles_admin_cfg(extra_dir)
        por_correo = cfg_perfiles.get("por_correo") if isinstance(cfg_perfiles, dict) else {}
        ov = dict((por_correo or {}).get(correo) or {}) if correo else {}

        if rol == "dueno":
            return {
                "rol": "dueno",
                "correo": correo,
                "es_dueno": True,
                "es_admin": True,
                "ver_logs_app": True,
                "subir_drive_web": True,
            }
        if rol == "admin":
            return {
                "rol": "admin",
                "correo": correo,
                "es_dueno": False,
                "es_admin": True,
                "ver_logs_app": bool(ov.get("ver_logs_app", True)),
                "subir_drive_web": bool(ov.get("subir_drive_web", False)),
            }
        return {
            "rol": rol,
            "correo": correo,
            "es_dueno": False,
            "es_admin": False,
            "ver_logs_app": bool(ov.get("ver_logs_app", False)),
            "subir_drive_web": False,
        }

    def registrar_log_ui(self, nivel: str, mensaje: str, detalle: str = "") -> bool:
        """Recibe logs, advertencias y errores del frontend JS y los imprime en disco y consola."""
        nv = str(nivel or "INFO").upper()
        txt = f"[UI-JS] {mensaje}" + (f" | {detalle}" if detalle else "")
        lg_ui = logging.getLogger("zt.ui")
        if nv in ("ERROR", "CRITICAL"):
            lg_ui.error(txt)
        elif nv in ("WARN", "WARNING"):
            lg_ui.warning(txt)
        else:
            lg_ui.info(txt)
        return True

    def frontend_listo(self) -> bool:
        """Confirmación enviada por JavaScript de que el frontend cargó y renderizó."""
        log.info("[UI-JS] Frontend inicializado y listo.")
        return True

    def get_init_data(self) -> dict:
        """Carga inicial rápida de estadísticas, biblioteca, configuración y servicios."""
        if not LICENSE_MANAGER.is_valid():
            up_info_blk = {}
            app_ver_blk = "0.4.6"
            try:
                from updater import comprobar_actualizacion, APP_VERSION
                app_ver_blk = APP_VERSION
                up_info_blk = comprobar_actualizacion(forzar=True)
            except Exception:
                pass
            return {
                "bloqueado": True,
                "licencia": LICENSE_MANAGER.get_info(),
                "perfil_app": {"rol": "guest", "es_dueno": False, "es_admin": False, "ver_logs_app": False, "subir_drive_web": False},
                "version": app_ver_blk,
                "actualizacion": up_info_blk,
                "stats": {"generados": 0, "favoritos": 0, "videos": 0, "gasto": 0.0, "limite": 0.0, "plan_gemini": "sin_activar"},
                "biblioteca": {"videos": []},
                "config": {},
                "servicios": {"ffmpeg": False, "whisper": False, "gemini": False, "discord": False, "drive": False},
            }

        try:
            cfg = self._ctrl.cfg
            stats = dict(self._ctrl.stats)
            gasto = GASTO.estado()
            stats["gasto"] = gasto.get("hoy", 0.0)
            stats["limite"] = gasto.get("limite", 3.0)
            stats["plan_gemini"] = getattr(cfg, "plan_gemini", "gratis")

            videos_raw = self._ctrl.bib.videos_con_clips()
            stats["videos"] = len(videos_raw)

            from diccionarios import obtener_info_paises

            paises_activos = getattr(cfg, "paises_jergas", None)

            # Configuración legible para los inputs
            cfg_dict = {
                "gemini_api_key": cfg.gemini_api_key,
                "gemini_model": cfg.gemini_model,
                "plan_gemini": getattr(cfg, "plan_gemini", "gratis"),
                "presupuesto_usd": cfg.presupuesto_usd,
                "whisper_model": cfg.whisper_model,
                "idioma": getattr(cfg, "idioma", "es"),
                "yt_cookies_file": getattr(cfg, "yt_cookies_file", ""),
                "perfil_hardware": getattr(cfg, "perfil_hardware", "auto"),
                "slots_videos_activos": getattr(cfg, "slots_videos_activos", 0),
                "slots_streams_activos": getattr(cfg, "slots_streams_activos", 0),
                "limite_diario_clips": getattr(cfg, "limite_diario_clips", 500),
                "pausar_al_limite": getattr(cfg, "pausar_al_limite", True),
                "bloquear_subidas": getattr(cfg, "bloquear_subidas", False),
                "glosario": cfg.glosario,
                "paises_info": obtener_info_paises(paises_activos),
                "paises_jergas": paises_activos,
                "marca_agua": cfg.marca_agua,
                "split_screen": cfg.split_screen,
                "titulo_pantalla": cfg.titulo_pantalla,
                "discord_token": getattr(cfg, "discord_token", ""),
                "discord_channel": getattr(cfg, "discord_channel", ""),
                "pub_youtube": getattr(cfg, "pub_youtube", True),
                "pub_instagram": getattr(cfg, "pub_instagram", True),
                "pub_facebook": getattr(cfg, "pub_facebook", True),
                "legal_aceptado": getattr(cfg, "legal_aceptado", False),
                "modo_reality": getattr(cfg, "modo_reality", False),
                "lacasa_url": (
                    "https://youtu.be/Dxi1CRQMQZo"
                    if not getattr(cfg, "lacasa_url", "") or "@AlofokeRadioShow/live" in str(getattr(cfg, "lacasa_url", ""))
                    else getattr(cfg, "lacasa_url", "https://youtu.be/Dxi1CRQMQZo")
                ),
                "lacasa_split": getattr(cfg, "lacasa_split", True),
                "lacasa_titulares": getattr(cfg, "lacasa_titulares", True),
                "lacasa_subtitulos": getattr(cfg, "lacasa_subtitulos", True),
                "lacasa_dur_min": getattr(cfg, "lacasa_dur_min", 25),
                "lacasa_dur_max": getattr(cfg, "lacasa_dur_max", 65),
                "lacasa_sensibilidad": getattr(cfg, "lacasa_sensibilidad", "alta"),
                "lacasa_elenco": getattr(cfg, "lacasa_elenco", ""),
                "lacasa_jerga": getattr(cfg, "lacasa_jerga", ""),
                "lacasa_hashtags": getattr(cfg, "lacasa_hashtags", "#LaCasaDeAlofoke #PlanetaAlofoke #Alofoke #SantiagoMatias #RD #Viral"),
                "lacasa_drive_auto": bool(getattr(cfg, "lacasa_drive_auto", True)),
                "lacasa_drive_borrar_local": bool(getattr(cfg, "lacasa_drive_borrar_local", True)),
                "lacasa_chunk_mins": int(getattr(cfg, "lacasa_chunk_mins", 5)),
                "lacasa_calidad": getattr(cfg, "lacasa_calidad", "best"),
                "lacasa_max_clips_bloque": int(getattr(cfg, "lacasa_max_clips_bloque", 2)),
                "lacasa_max_clips_total": int(getattr(cfg, "lacasa_max_clips_total", 0)),
                "lacasa_framing_mode": getattr(cfg, "lacasa_framing_mode", "auto"),
                "lacasa_dia": getattr(cfg, "lacasa_dia", ""),
                "lacasa_criterio_extra": getattr(cfg, "lacasa_criterio_extra", ""),
                "lacasa_sub_plantilla": getattr(cfg, "lacasa_sub_plantilla", "hormozi"),
                "lacasa_sub_posicion": getattr(cfg, "lacasa_sub_posicion", "abajo"),
                "lacasa_anti_content_id": bool(getattr(cfg, "lacasa_anti_content_id", False)),
                "lacasa_auto_queue": bool(getattr(cfg, "lacasa_auto_queue", False)),
                "lacasa_idioma": getattr(cfg, "lacasa_idioma", "es"),
                "lacasa_marca_agua": getattr(cfg, "lacasa_marca_agua", ""),
                "lacasa_buffer_mins": int(getattr(cfg, "lacasa_buffer_mins", 30)),
                "lacasa_retener_buffer_crudo": bool(getattr(cfg, "lacasa_retener_buffer_crudo", True)),
            }

            from updater import comprobar_actualizacion, APP_VERSION
            up_info = comprobar_actualizacion(forzar=True)

            info_hw = {}
            try:
                from hardware import obtener_info_ram
                info_hw = obtener_info_ram()
            except Exception:
                pass

            # Si el perfil está en 'auto', resolver al recomendado por el hardware real
            perfil_actual = getattr(cfg, "perfil_hardware", "auto")
            if not perfil_actual or perfil_actual == "auto":
                perfil_actual = info_hw.get("perfil_recomendado") or "estandar_8gb"
                cfg.perfil_hardware = perfil_actual
                cfg_dict["perfil_hardware"] = perfil_actual

            sv_cfg = getattr(cfg, "slots_videos_activos", 0) or None
            ss_cfg = getattr(cfg, "slots_streams_activos", 0) or None
            estado_slots = self.configurar_slots_elasticos(sv_cfg, ss_cfg)
            if estado_slots and estado_slots.get("ok"):
                cfg.slots_videos_activos = int(estado_slots["slots_videos"])
                cfg.slots_streams_activos = int(estado_slots["slots_streams"])
                cfg_dict["slots_videos_activos"] = cfg.slots_videos_activos
                cfg_dict["slots_streams_activos"] = cfg.slots_streams_activos

            return {
                "stats": stats,
                "biblioteca": {"videos": sanear_biblioteca(videos_raw)},
                "cola_videos": self._ctrl.listar_cola_videos().get("items", []),
                "config": cfg_dict,
                "info_sistema": info_hw,
                "estado_slots": estado_slots,
                "open_source": OPEN_SOURCE_MODE,
                "licencia": LICENSE_MANAGER.get_info(),
                "perfil_app": self._resolver_permisos_perfil(extra_dir=Path(cfg.work_dir)),
                "version": APP_VERSION,
                "actualizacion": up_info,
                "servicios": {
                    "ffmpeg": True,
                    "whisper": True,
                    "gemini": bool(cfg.gemini_api_key),
                    "drive": bool(cfg.drive_dir and Path(cfg.drive_dir).exists()),
                },
            }
        except Exception as e:
            log.error("Error en get_init_data: %s", e, exc_info=True)
            return {
                "stats": {"generados": 0, "favoritos": 0, "videos": 0, "gasto": 0.0, "limite": 3.0, "plan_gemini": "gratis"},
                "biblioteca": {"videos": []},
                "config": {},
                "licencia": LICENSE_MANAGER.get_info(),
                "perfil_app": self._resolver_permisos_perfil(),
                "servicios": {"ffmpeg": True, "whisper": True, "gemini": False, "drive": False},
            }

    def seleccionar_archivo_local(self) -> str:
        """Abre el explorador de archivos nativo de Windows para elegir un vídeo."""
        tipos = ("Archivos de vídeo (*.mp4;*.mov;*.mkv;*.avi)", "Todos los archivos (*.*)")
        win = self._get_window()
        if not win:
            return ""
        resultado = win.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=tipos)
        if resultado and len(resultado) > 0:
            return resultado[0]
        return ""

    def seleccionar_archivo_cookies_yt(self) -> dict:
        """Permite al usuario seleccionar opcionalmente un archivo Netscape cookies.txt para descargas de YouTube."""
        tipos = ("Archivos de cookies (*.txt)", "Todos los archivos (*.*)")
        win = self._get_window()
        if not win:
            return {"ok": False, "path": ""}
        resultado = win.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=tipos)
        if not resultado:
            return {"ok": False, "path": ""}
        ruta = str(resultado[0]).strip()
        p = Path(ruta)
        if not p.is_file() or p.stat().st_size == 0:
            return {"ok": False, "error": "El archivo seleccionado está vacío o no es accesible."}
        self._ctrl.guardar_config({"YT_COOKIES_FILE": str(p)})
        return {"ok": True, "path": str(p), "nombre": p.name}

    def limpiar_archivo_cookies_yt(self) -> dict:
        """Elimina la ruta de cookies.txt opcional configurada por el usuario."""
        self._ctrl.guardar_config({"YT_COOKIES_FILE": ""})
        return {"ok": True}

    def seleccionar_imagen_overlay(self) -> dict:
        """Selector nativo de imagen PNG/JPG/WEBP para superposiciones del editor."""
        tipos = ("Imágenes (*.png;*.jpg;*.jpeg;*.webp)", "Todos los archivos (*.*)")
        win = self._get_window()
        if not win:
            return {"ok": False, "path": ""}
        resultado = win.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=tipos)
        if not resultado:
            return {"ok": False, "path": ""}
        p = Path(str(resultado[0]).strip())
        if not p.is_file() or p.stat().st_size == 0:
            return {"ok": False, "error": "Imagen inválida o vacía."}
        return {"ok": True, "path": str(p), "web_url": normalizar_ruta_web(str(p)), "nombre": p.name}

    def seleccionar_archivo_audio(self) -> dict:
        """Selector nativo de audio (música / efectos) para mezclar en el clip exportado."""
        tipos = ("Archivos de audio (*.mp3;*.wav;*.m4a;*.aac;*.ogg;*.flac)", "Todos los archivos (*.*)")
        win = self._get_window()
        if not win:
            return {"ok": False, "path": ""}
        resultado = win.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=tipos)
        if not resultado:
            return {"ok": False, "path": ""}
        p = Path(str(resultado[0]).strip())
        if not p.is_file() or p.stat().st_size == 0:
            return {"ok": False, "error": "Audio inválido o vacío."}
        return {"ok": True, "path": str(p), "web_url": normalizar_ruta_web(str(p)), "nombre": p.name}

    def obtener_estado_licencia(self) -> dict:
        """Devuelve el estado de licencia, HWID y permisos de perfil de la máquina."""
        info = dict(LICENSE_MANAGER.get_info())
        info["perfil_app"] = self._resolver_permisos_perfil()
        return info

    def auth_login(self, correo: str, password: str) -> dict:
        """Inicia sesión con correo y contraseña en Supabase."""
        ok, msg, sesion = AUTH_MANAGER.iniciar_sesion(correo, password)
        return {
            "ok": ok,
            "mensaje": msg,
            "sesion": sesion,
            "licencia": LICENSE_MANAGER.get_info(),
            "perfil_app": self._resolver_permisos_perfil(),
        }

    def auth_registro(self, nombre: str, correo: str, password: str, license_key: str = "", codigo_verificacion: str = "") -> dict:
        """Crea una nueva cuenta de usuario vinculada a Supabase."""
        ok, msg, sesion = AUTH_MANAGER.registrar_usuario(nombre, correo, password, license_key, codigo_verificacion)
        return {
            "ok": ok,
            "mensaje": msg,
            "sesion": sesion,
            "licencia": LICENSE_MANAGER.get_info(),
            "perfil_app": self._resolver_permisos_perfil(),
        }

    def auth_solicitar_codigo_verificacion(self, correo: str) -> dict:
        """Envía un código OTP de 6 dígitos al correo para verificar la cuenta antes de entrar."""
        ok, msg = AUTH_MANAGER.solicitar_codigo_verificacion_email(correo)
        smtp_off = "envío automático por correo no está configurado" in str(msg).lower()
        return {"ok": ok, "mensaje": msg, "smtp_no_configurado": smtp_off}

    def auth_solicitar_codigo(self, correo: str) -> dict:
        """Envía un código OTP de 6 dígitos al correo para recuperar contraseña."""
        ok, msg = AUTH_MANAGER.solicitar_codigo_recuperacion(correo)
        smtp_off = "envío automático por correo no está configurado" in str(msg).lower()
        return {"ok": ok, "mensaje": msg, "smtp_no_configurado": smtp_off}

    def auth_cambiar_password(self, correo: str, codigo: str, nueva_password: str) -> dict:
        """Valida el código de 6 dígitos y actualiza la contraseña."""
        ok, msg = AUTH_MANAGER.cambiar_password_con_codigo(correo, codigo, nueva_password)
        return {"ok": ok, "mensaje": msg}

    def auth_desvincular_equipo(self, correo: str, password: str) -> dict:
        """Libera el HWID de esta máquina para permitir usar la cuenta en otra PC."""
        ok, msg = AUTH_MANAGER.desactivar_equipo_actual(correo, password)
        return {"ok": ok, "mensaje": msg, "licencia": LICENSE_MANAGER.get_info()}

    def auth_logout(self) -> dict:
        """Cierra la sesión activa en este equipo."""
        AUTH_MANAGER.cerrar_sesion()
        return {
            "ok": True,
            "mensaje": "Sesión cerrada.",
            "licencia": LICENSE_MANAGER.get_info(),
            "perfil_app": self._resolver_permisos_perfil(),
        }

    def auth_obtener_estado(self) -> dict:
        """Comprueba el estado remoto en vivo (baneo, expiración, etc.)."""
        est = dict(AUTH_MANAGER.verificar_estado_actual() or {})
        est["perfil_app"] = self._resolver_permisos_perfil()
        return est

    def activar_licencia(self, clave: str) -> dict:
        """Aplica la llave de activación ingresada por el usuario."""
        ok, msg = LICENSE_MANAGER.activar(clave)
        return {"ok": ok, "mensaje": msg, "licencia": LICENSE_MANAGER.get_info()}

    def desactivar_licencia(self) -> dict:
        """Desactiva la licencia en este equipo para transferirla a otra PC."""
        ok, msg, token = LICENSE_MANAGER.desactivar()
        return {"ok": ok, "mensaje": msg, "token_desactivacion": token, "licencia": LICENSE_MANAGER.get_info()}

    def comprobar_actualizacion_app(self, forzar: bool = True) -> dict:
        """Comprueba si hay actualizaciones disponibles."""
        from updater import comprobar_actualizacion
        return comprobar_actualizacion(forzar=forzar)

    def descargar_actualizacion_app(self, url: str) -> dict:
        """Descarga e inicia la actualización del instalador de ThunderClips deteniendo tareas previas."""
        try:
            import live_stream_manager
            live_stream_manager.detener_todas_las_sesiones()
        except Exception:
            pass
        try:
            import manual_live_dvr
            manual_live_dvr.detener_todos_dvr_manuales()
        except Exception:
            pass
        try:
            if hasattr(self._ctrl, "detener"):
                self._ctrl.detener()
        except Exception:
            pass
        from updater import descargar_e_instalar
        ok, msg = descargar_e_instalar(url)
        return {"ok": ok, "mensaje": msg}

    def actualizar_motor_ytdlp(self) -> dict:
        """Actualiza el motor yt-dlp con pip al instante."""
        from updater import actualizar_ytdlp_local
        ok, msg = actualizar_ytdlp_local()
        return {"ok": ok, "mensaje": msg}

    def _validar_gemini_para_ia(self) -> tuple[bool, str]:
        """Exige una API Key de Gemini configurada antes de lanzar el Clipeador IA."""
        k = str(getattr(self._ctrl.cfg, "gemini_api_key", "") or "").strip()
        if not k:
            return (
                False,
                "Configura tu API Key gratuita de Google Gemini en Ajustes → Cerebro IA para usar el Clipeador IA. "
                "Mientras tanto, el Editor Manual sigue 100% desbloqueado.",
            )
        return True, ""

    @require_license
    def iniciar(self, url: str, opciones: dict = None) -> bool:
        """Inicia el procesamiento del vídeo (local o URL) con opciones personalizadas."""
        if self._error_si_update_obligatorio():
            return False
        ok_gem, msg_gem = self._validar_gemini_para_ia()
        if not ok_gem:
            if EVENTOS_QUEUE is not None:
                EVENTOS_QUEUE.put(("error", msg_gem))
            return False
        return self._ctrl.iniciar(url, opciones=opciones)

    @require_license
    def iniciar_lacasa(self, url: str, opciones: dict = None) -> bool:
        """Inicia el procesamiento de emisión de La Casa de Alofoke con presets de reality show."""
        if self._error_si_update_obligatorio():
            return False
        ok_gem, msg_gem = self._validar_gemini_para_ia()
        if not ok_gem:
            if EVENTOS_QUEUE is not None:
                EVENTOS_QUEUE.put(("error", msg_gem))
            return False
        cfg = self._ctrl.cfg
        opciones = dict(opciones or {})
        opciones["modo_reality"] = True
        opciones["modo_directo"] = "alofoke"
        opciones["permitir_gamer"] = False
        if opciones.get("framing_mode") in ("gamer", "streamer_pro"):
            opciones["framing_mode"] = "auto"
        if opciones.get("modo_encuadre") in ("gamer", "streamer_pro"):
            opciones["modo_encuadre"] = "auto"
        opciones.setdefault("split_screen", getattr(cfg, "lacasa_split", True))
        opciones.setdefault("titulo_pantalla", getattr(cfg, "lacasa_titulares", True))
        opciones.setdefault("subtitulos", getattr(cfg, "lacasa_subtitulos", True))
        opciones.setdefault("clip_min_s", getattr(cfg, "lacasa_dur_min", 25))
        opciones.setdefault("clip_max_s", getattr(cfg, "lacasa_dur_max", 65))
        elenco = str(opciones.get("lacasa_elenco") or getattr(cfg, "lacasa_elenco", "") or "").strip()
        jerga = str(opciones.get("lacasa_jerga") or getattr(cfg, "lacasa_jerga", "") or "").strip()
        sens = str(opciones.get("lacasa_sensibilidad") or getattr(cfg, "lacasa_sensibilidad", "alta") or "alta").strip().lower()
        criterio_extra = str(opciones.get("criterio_extra") or getattr(cfg, "lacasa_criterio_extra", "") or "").strip()
        opciones.setdefault("score_min", 6.2 if sens == "extrema" else (7.6 if sens == "moderada" else 6.8))
        opciones.setdefault("anti_content_id", bool(getattr(cfg, "lacasa_anti_content_id", False)))
        if elenco:
            base_crit = f"La Casa de Alofoke 24/7. Elenco/Habitantes clave: {elenco}"
            if criterio_extra:
                base_crit += f". Prioridad del día: {criterio_extra}"
            opciones.setdefault("criterio_ia", base_crit)
        elif criterio_extra:
            opciones.setdefault("criterio_ia", criterio_extra)
        if jerga:
            glos_base = str(getattr(cfg, "glosario", "") or "").strip()
            opciones.setdefault("glosario", f"{glos_base}, {jerga}".strip(", "))
        return self._ctrl.iniciar(url, opciones=opciones)

    def _ruta_presets(self) -> Path:
        """Devuelve la ruta escribible para presets.json dentro de work_dir del usuario."""
        try:
            work_dir = Path(self._ctrl.cfg.work_dir)
            if work_dir:
                return work_dir / "presets.json"
        except Exception:
            pass
        return BASE_DIR / "workspace" / "presets.json"

    def get_presets(self) -> dict:
        """Carga los presets guardados de configuración."""
        try:
            p_file = self._ruta_presets()
            legacy_file = BASE_DIR / "workspace" / "presets.json"
            if not p_file.exists() and legacy_file.exists() and legacy_file != p_file:
                try:
                    p_file.parent.mkdir(parents=True, exist_ok=True)
                    p_file.write_text(legacy_file.read_text(encoding="utf-8"), encoding="utf-8")
                except Exception:
                    p_file = legacy_file
            if p_file.exists():
                return {"ok": True, "presets": json.loads(p_file.read_text(encoding="utf-8"))}
        except Exception as e:
            log.warning("No se pudieron cargar presets: %s", e)
        return {"ok": True, "presets": {}}

    def guardar_preset(self, nombre: str, valores: dict) -> dict:
        """Guarda un preset de configuración personalizado."""
        try:
            p_file = self._ruta_presets()
            p_file.parent.mkdir(parents=True, exist_ok=True)
            presets = {}
            if p_file.exists():
                try:
                    presets = json.loads(p_file.read_text(encoding="utf-8"))
                except Exception:
                    presets = {}
            presets[nombre] = valores
            p_file.write_text(json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"ok": True, "presets": presets}
        except Exception as e:
            log.error("Error al guardar preset: %s", e)
            return {"ok": False, "error": str(e)}

    def eliminar_preset(self, nombre: str) -> dict:
        """Elimina un preset guardado."""
        try:
            p_file = self._ruta_presets()
            if p_file.exists():
                presets = json.loads(p_file.read_text(encoding="utf-8"))
                if nombre in presets:
                    del presets[nombre]
                    p_file.write_text(json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")
                return {"ok": True, "presets": presets}
        except Exception as e:
            log.error("Error al eliminar preset: %s", e)
        return {"ok": False}

    @require_license
    def generar_mas_clips(self, video_id: str, slot_id=None) -> dict:
        """Genera clips adicionales para un vídeo ya existente, con exclusión estricta de clips previos."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        ok_gem, msg_gem = self._validar_gemini_para_ia()
        if not ok_gem:
            return {"ok": False, "error": msg_gem, "requiere_gemini": True}
        try:
            # Buscar el vídeo en la biblioteca
            video = None
            for v in self._ctrl.bib.videos_con_clips():
                if v.get("id") == video_id:
                    video = v
                    break
            if not video:
                d = self._ctrl.bib._leer()
                if video_id in d.get("videos", {}):
                    video = d["videos"][video_id]

            if not video:
                return {"ok": False, "error": "No se encontró el vídeo en la biblioteca"}

            url = video.get("url")
            if not url:
                return {"ok": False, "error": "El vídeo no tiene una URL o ruta registrada"}

            # Limpiar checkpoint de análisis antiguo para explorar nuevas variantes reales con Visión + Juez IA
            cp_file = Path(self._ctrl.cfg.work_dir) / "cache" / str(video_id) / "analisis_checkpoint.json"
            if cp_file.is_file():
                try:
                    cp_file.unlink()
                    log.info("Checkpoint previo limpiado en generar_mas_clips para re-exploración visual: %s", cp_file)
                except Exception as ex_cp:
                    log.warning("No se pudo limpiar checkpoint %s: %s", cp_file, ex_cp)

            ok = self._ctrl.iniciar(url, mas_clips=True, slot_id=slot_id or 1)
            if not ok:
                return {"ok": False, "error": "Ya hay una tarea de análisis en segundo plano"}
            return {"ok": True}
        except Exception as e:
            log.error("Error en generar_mas_clips para %s: %s", video_id, e, exc_info=True)
            return {"ok": False, "error": str(e)}

    @require_license
    def reanalizar_video_con_vision(self, video_id: str, opciones: dict = None, slot_id=None) -> dict:
        """Limpia el checkpoint de análisis antiguo de un vídeo en biblioteca y lo re-analiza con Visión + Juez multimodal."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        ok_gem, msg_gem = self._validar_gemini_para_ia()
        if not ok_gem:
            return {"ok": False, "error": msg_gem, "requiere_gemini": True}
        try:
            video = None
            for v in self._ctrl.bib.videos_con_clips():
                if v.get("id") == video_id:
                    video = v
                    break
            if not video:
                d = self._ctrl.bib._leer()
                video = d.get("videos", {}).get(video_id)
            if not video:
                return {"ok": False, "error": "No se encontró el vídeo en la biblioteca"}
            url = video.get("url")
            if not url:
                return {"ok": False, "error": "El vídeo no tiene una URL o ruta registrada"}

            cp_file = Path(self._ctrl.cfg.work_dir) / "cache" / str(video_id) / "analisis_checkpoint.json"
            if cp_file.is_file():
                try:
                    cp_file.unlink()
                    log.info("Checkpoint previo eliminado para re-análisis con Visión IA: %s", cp_file)
                except Exception as ex_cp:
                    log.warning("No se pudo borrar checkpoint %s: %s", cp_file, ex_cp)

            ok = self._ctrl.iniciar(url, mas_clips=False, opciones=opciones or {}, slot_id=slot_id or 1)
            if not ok:
                return {"ok": False, "error": "Ya hay una tarea de análisis en segundo plano"}
            return {"ok": True}
        except Exception as e:
            log.error("Error en reanalizar_video_con_vision para %s: %s", video_id, e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def verificar_info_url(self, url: str) -> dict:
        """Verifica metadatos de la URL y si es una transmisión en vivo activa."""
        try:
            from downloader import info_video
            info = info_video(url)
            return {"ok": True, "info": info}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def obtener_info_video(self, url: str) -> dict:
        """Obtiene titulo, canal, duracion y miniatura para la cola y vistas previas."""
        try:
            from downloader import info_video
            info = info_video(url)
            mini = info.get("miniatura") or ""
            if mini and not str(mini).startswith("http"):
                mini = normalizar_ruta_web(mini)
            return {
                "ok": True,
                "title": info.get("titulo") or "Video de YouTube",
                "titulo": info.get("titulo") or "Video de YouTube",
                "channel": info.get("canal") or "YouTube",
                "canal": info.get("canal") or "YouTube",
                "duration": info.get("duracion_str") or "--:--",
                "duracion": info.get("duracion_str") or "--:--",
                "thumbnail": mini or "/assets/icon.png",
                "miniatura": mini or "/assets/icon.png"
            }
        except Exception as e:
            log.warning("obtener_info_video fallo para %s: %s", url, e)
            return {"ok": False, "error": str(e)}

    # ══════════════════════════════════════════════════════════════════
    # MÓDULO DE EDICIÓN MANUAL DE CLIPS Y ENCUADRE 9:16 EN VIVO
    # ══════════════════════════════════════════════════════════════════
    _PROYECTOS_LOCK = threading.Lock()

    def _ruta_proyectos_manuales(self) -> Path:
        p = Path(self._ctrl.cfg.work_dir) / "proyectos_manuales.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _obtener_meta_video_manual(self, video_path: Path, resolver_remoto: bool = True) -> dict:
        """Obtiene metadatos reales (título, canal, avatar, miniatura, url) para un archivo de vídeo manual."""
        stem = video_path.stem
        res = {
            "id": stem,
            "titulo": "",
            "canal": "",
            "avatar": "",
            "miniatura": "",
            "duracion": 0,
            "url": "",
        }
        # 1. Leer archivo sidecar .meta.json si existe
        meta_file = video_path.with_suffix(".meta.json")
        if meta_file.is_file():
            try:
                m = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(m, dict):
                    for k in ("titulo", "canal", "avatar", "miniatura", "duracion", "url"):
                        if m.get(k):
                            res[k] = m[k]
            except Exception:
                pass

        # 2. Consultar biblioteca existente (tanto ID directo como manual_ID)
        try:
            bib_vids = self._ctrl.bib._leer().get("videos", {})
            for cand_id in (stem, f"manual_{stem}", f"manual_{sanitizar_nombre_fichero(stem)}"[:80]):
                v = bib_vids.get(cand_id)
                if isinstance(v, dict):
                    t_bib = str(v.get("titulo") or "").strip()
                    if t_bib and t_bib != stem and not res["titulo"]:
                        res["titulo"] = t_bib
                    c_bib = str(v.get("canal") or "").strip()
                    if c_bib and c_bib.lower() not in ("editor manual", "local", "archivo local") and not res["canal"]:
                        res["canal"] = c_bib
                    if v.get("avatar") and not res["avatar"]:
                        res["avatar"] = v["avatar"]
                    if v.get("miniatura") and not res["miniatura"]:
                        res["miniatura"] = v["miniatura"]
                    if v.get("duracion") and not res["duracion"]:
                        res["duracion"] = v["duracion"]
                    if v.get("url") and not res["url"]:
                        res["url"] = v["url"]
        except Exception:
            pass

        # 3. Si el stem es un ID de YouTube de 11 caracteres en carpeta de descarga y falta el título real, resolver vía oEmbed rápido
        if resolver_remoto and (not res["titulo"] or res["titulo"] == stem) and re.fullmatch(r"[A-Za-z0-9_-]{11}", stem) and (video_path.parent.name == stem or "youtube" in str(video_path).lower()):
            try:
                import downloader
                yt_url = f"https://www.youtube.com/watch?v={stem}"
                fb = downloader._extraer_fallback_web(yt_url)
                if isinstance(fb, dict) and fb.get("titulo"):
                    res["titulo"] = fb.get("titulo") or res["titulo"]
                    res["canal"] = fb.get("canal") or res["canal"]
                    res["avatar"] = fb.get("avatar") or res["avatar"]
                    res["miniatura"] = fb.get("miniatura") or res["miniatura"]
                    res["url"] = res["url"] or yt_url
                    try:
                        meta_file.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass
            except Exception:
                pass

        # 4. Completar avatar automático si tenemos canal pero no avatar
        if res["canal"] and not res["avatar"] and res["canal"].lower() not in ("editor manual", "local", "archivo local"):
            c_clean = res["canal"].lstrip("@").strip()
            res["avatar"] = f"https://unavatar.io/youtube/{c_clean}"

        # 5. Comprobar miniatura local en biblioteca si no hay miniatura
        try:
            thumb_local = self._ctrl.bib.thumbs / f"v_{stem}.jpg"
            if thumb_local.is_file():
                res["miniatura"] = str(thumb_local)
            elif re.fullmatch(r"[A-Za-z0-9_-]{11}", stem) and not res["miniatura"]:
                res["miniatura"] = f"https://i.ytimg.com/vi/{stem}/hqdefault.jpg"
        except Exception:
            pass

        if not res["titulo"]:
            res["titulo"] = stem
        if not res["canal"]:
            res["canal"] = "Local"
        return res

    def get_carpeta_por_defecto_proyectos(self) -> dict:
        """Devuelve la carpeta por defecto de almacenamiento de proyectos y clips."""
        wdir = Path(self._ctrl.cfg.work_dir)
        p = wdir / "clips"
        p.mkdir(parents=True, exist_ok=True)
        return {
            "ok": True,
            "carpeta_clips": str(p.resolve()),
            "carpeta_workspace": str(wdir.resolve())
        }

    def _leer_proyectos_manuales_unlocked(self) -> list[dict]:
        p = self._ruta_proyectos_manuales()
        archivos_intento = [p, p.with_suffix(".json.bak")]
        for arch in archivos_intento:
            if not arch.exists():
                continue
            try:
                raw = arch.read_text(encoding="utf-8").strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    # Recuperar objeto JSON válido aunque hubiera bytes extra al final por escritura previa interrumpida
                    data, _ = json.JSONDecoder().raw_decode(raw)
                projs = data.get("proyectos", [])
                if isinstance(projs, list):
                    return projs
            except Exception as e:
                log.error("Error al leer %s: %s", arch.name, e)
        return []

    def _escribir_proyectos_manuales_unlocked(self, proyectos: list[dict]) -> None:
        p = self._ruta_proyectos_manuales()
        limpios = []
        for pr in proyectos:
            if not isinstance(pr, dict):
                continue
            copia = dict(pr)
            # Evitar guardar el array masivo subtitulos_video dentro de proyectos_manuales.json (ya vive en workspace/cache/manual_subs)
            copia.pop("subtitulos_video", None)
            limpios.append(copia)
        payload = json.dumps({"proyectos": limpios}, ensure_ascii=False, indent=2)
        tmp = p.with_suffix(".json.tmp")
        bak = p.with_suffix(".json.bak")
        tmp.write_text(payload, encoding="utf-8")
        if p.exists():
            try:
                import shutil
                shutil.copy2(p, bak)
            except Exception:
                pass
        os.replace(tmp, p)

    def get_proyectos_manuales(self) -> list[dict]:
        """Devuelve la lista de proyectos manuales guardados con sus clips y configuraciones."""
        with self._PROYECTOS_LOCK:
            proyectos = self._leer_proyectos_manuales_unlocked()
        # Enriquecer metadatos de vídeo (título, canal, avatar, miniatura) si faltan
        for pr in proyectos:
            v_ruta = pr.get("video_ruta")
            if v_ruta and Path(v_ruta).exists():
                meta = self._obtener_meta_video_manual(Path(v_ruta), resolver_remoto=True)
                if not pr.get("video_titulo") or pr.get("video_titulo") == Path(v_ruta).stem:
                    pr["video_titulo"] = meta["titulo"]
                if not pr.get("video_canal") or pr.get("video_canal") in ("Local / VOD", "Local", "Editor manual"):
                    pr["video_canal"] = meta["canal"]
                if not pr.get("video_avatar") and meta.get("avatar"):
                    pr["video_avatar"] = meta["avatar"]
                if not pr.get("video_miniatura") and meta.get("miniatura"):
                    pr["video_miniatura"] = normalizar_ruta_web(meta["miniatura"])
        return proyectos

    @require_license
    def guardar_proyecto_manual(self, proyecto_o_json) -> dict:
        """Guarda o actualiza un proyecto manual de clips en disco de forma atómica y thread-safe."""
        import uuid
        import time
        if not proyecto_o_json:
            return {"ok": False, "error": "Datos de proyecto inválidos"}

        if isinstance(proyecto_o_json, str):
            try:
                proyecto = json.loads(proyecto_o_json)
            except Exception as e:
                return {"ok": False, "error": f"JSON inválido: {e}"}
        elif isinstance(proyecto_o_json, dict):
            proyecto = dict(proyecto_o_json)
        else:
            return {"ok": False, "error": "Formato de proyecto desconocido"}

        proyecto.pop("subtitulos_video", None)
        proj_id = proyecto.get("id") or f"proj_{uuid.uuid4().hex[:8]}"
        proyecto["id"] = proj_id
        proyecto["updated_at"] = int(time.time())

        v_ruta = proyecto.get("video_ruta")
        if v_ruta and Path(v_ruta).exists():
            meta = self._obtener_meta_video_manual(Path(v_ruta), resolver_remoto=False)
            if not proyecto.get("video_titulo") or proyecto.get("video_titulo") == Path(v_ruta).stem:
                proyecto["video_titulo"] = meta["titulo"]
            if not proyecto.get("video_canal") or proyecto.get("video_canal") in ("Local / VOD", "Local", "Editor manual"):
                proyecto["video_canal"] = meta["canal"]
            if not proyecto.get("video_avatar") and meta.get("avatar"):
                proyecto["video_avatar"] = meta["avatar"]
            if not proyecto.get("video_miniatura") and meta.get("miniatura"):
                proyecto["video_miniatura"] = normalizar_ruta_web(meta["miniatura"])

        with self._PROYECTOS_LOCK:
            proyectos = self._leer_proyectos_manuales_unlocked()
            found = False
            for idx, item in enumerate(proyectos):
                if item.get("id") == proj_id:
                    proyectos[idx] = proyecto
                    found = True
                    break
            if not found:
                proyectos.append(proyecto)

            try:
                self._escribir_proyectos_manuales_unlocked(proyectos)
                return {"ok": True, "proyecto": proyecto}
            except Exception as e:
                log.error("Error al guardar proyecto manual: %s", e)
                return {"ok": False, "error": str(e)}

    def eliminar_proyecto_manual(self, proyecto_id: str) -> dict:
        """Elimina un proyecto manual guardado permanentemente."""
        with self._PROYECTOS_LOCK:
            proyectos = self._leer_proyectos_manuales_unlocked()
            nuevos = [x for x in proyectos if x.get("id") != proyecto_id]
            try:
                self._escribir_proyectos_manuales_unlocked(nuevos)
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": str(e)}

    def get_videos_para_editor(self) -> list[dict]:
        """Devuelve la lista de vídeos disponibles en la biblioteca y workspace para el editor manual."""
        videos = []
        try:
            # 1. Videos registrados en biblioteca
            for v in self._ctrl.bib.videos_con_clips():
                vid_path = v.get("ruta_video") or v.get("path")
                if vid_path and Path(vid_path).exists():
                    p = Path(vid_path)
                    videos.append({
                        "id": v.get("id"),
                        "titulo": v.get("titulo") or p.stem,
                        "canal": v.get("canal") or "Local",
                        "avatar": v.get("avatar") or "",
                        "ruta": str(p.resolve()),
                        "duracion": v.get("duracion", 0),
                        "duracion_str": v.get("duracion_str", "--:--"),
                        "miniatura": normalizar_ruta_web(v.get("miniatura", "")),
                    })

            # 2. Videos descargados en workspace/ (excluyendo subcarpetas de clips ya renderizados)
            ws = Path(self._ctrl.cfg.work_dir)
            if ws.exists():
                carpetas_excluidas = {"clips", "clips_manuales", "clips_test_reales", "biblioteca", "logs", "manual_dvr"}
                for ext in ("*.mp4", "*.mkv", "*.mov", "*.webm"):
                    for p in ws.rglob(ext):
                        try:
                            partes_rel = {pt.lower() for pt in p.relative_to(ws).parts[:-1]}
                        except Exception:
                            partes_rel = set()
                        if partes_rel & carpetas_excluidas or p.stem.endswith("_fx_tmp") or p.stem.endswith("_trim_tmp"):
                            continue
                        str_p = str(p.resolve())
                        if not any(x["ruta"] == str_p for x in videos):
                            meta = self._obtener_meta_video_manual(p, resolver_remoto=True)
                            canal_lbl = meta["canal"] if meta["canal"] and meta["canal"] != "Local" else "Descargado"
                            videos.append({
                                "id": p.stem,
                                "titulo": meta["titulo"] or p.stem,
                                "canal": meta["canal"] or "Local",
                                "avatar": meta["avatar"] or "",
                                "ruta": str_p,
                                "duracion": meta["duracion"] or 0,
                                "duracion_str": canal_lbl,
                                "miniatura": normalizar_ruta_web(meta["miniatura"] or ""),
                            })
        except Exception as e:
            log.error("Error al listar vídeos para editor manual: %s", e)
        return videos

    _pretranscribiendo_videos: set = set()
    _pretranscribiendo_lock = threading.Lock()

    @staticmethod
    def _agrupar_palabras_en_lineas(palabras: list[dict], base_offset: float = 0.0) -> list[dict]:
        """Agrupa palabras con timestamps exactos de Whisper en líneas virales de 2 a 3 palabras (cortando en pausas o puntuación)."""
        limpias = []
        for w in palabras or []:
            txt_w = str(w.get("w", "")).strip()
            if not txt_w:
                continue
            s_w = float(w.get("s", 0.0)) - base_offset
            e_w = float(w.get("e", s_w + 0.25)) - base_offset
            if e_w < 0:
                continue
            s_w = max(0.0, s_w)
            e_w = max(s_w + 0.08, e_w)
            limpias.append({"w": txt_w, "s": round(s_w, 2), "e": round(e_w, 2)})

        lineas = []
        bloque = []
        for w in limpias:
            if bloque:
                pausa = w["s"] - bloque[-1]["e"]
                largo_chars = sum(len(x["w"]) for x in bloque) + len(w["w"])
                fin_frase = bloque[-1]["w"].endswith((".", "?", "!", "…", ",", ";", ":"))
                if len(bloque) >= 3 or pausa > 0.45 or largo_chars > 20 or (len(bloque) >= 2 and fin_frase):
                    lineas.append({
                        "start": bloque[0]["s"],
                        "end": bloque[-1]["e"],
                        "texto": " ".join(x["w"] for x in bloque),
                        "words": list(bloque),
                    })
                    bloque = []
            bloque.append(w)
        if bloque:
            lineas.append({
                "start": bloque[0]["s"],
                "end": bloque[-1]["e"],
                "texto": " ".join(x["w"] for x in bloque),
                "words": list(bloque),
            })
        return lineas

    def _ruta_cache_subtitulos_manual(self, video_path: Path) -> Path:
        wdir = Path(self._ctrl.cfg.work_dir) if (self._ctrl and getattr(self._ctrl, "cfg", None)) else (BASE_DIR / "workspace")
        cdir = wdir / "cache" / "manual_subs"
        cdir.mkdir(parents=True, exist_ok=True)
        try:
            sz = video_path.stat().st_size
        except OSError:
            sz = 0
        stem_safe = re.sub(r"[^A-Za-z0-9_-]", "_", video_path.stem)[:48]
        return cdir / f"{stem_safe}_{sz}.json"

    def _obtener_cache_subtitulos_video(self, video_path: Path) -> list[dict] | None:
        """Devuelve las líneas de subtítulos del vídeo si ya están en caché (manual_subs o cache de pipeline)."""
        try:
            c_manual = self._ruta_cache_subtitulos_manual(video_path)
            if c_manual.is_file():
                d = json.loads(c_manual.read_text(encoding="utf-8"))
                if isinstance(d.get("lineas"), list) and d["lineas"]:
                    return d["lineas"]
            wdir = Path(self._ctrl.cfg.work_dir)
            vid_id = video_path.stem
            # Buscar también si .meta.json tiene id real de YouTube/Twitch
            cand_ids = [vid_id]
            meta_f = video_path.with_suffix(".meta.json")
            if meta_f.is_file():
                try:
                    m_id = json.loads(meta_f.read_text(encoding="utf-8")).get("id")
                    if m_id and m_id not in cand_ids:
                        cand_ids.append(str(m_id))
                except Exception:
                    pass
            for cid in cand_ids:
                c_pipe = wdir / "cache" / cid / "transcript.json"
                if c_pipe.is_file():
                    tr = json.loads(c_pipe.read_text(encoding="utf-8"))
                    pals = [w for seg in tr.get("segments", []) for w in seg.get("words", [])]
                    if pals:
                        lineas = self._agrupar_palabras_en_lineas(pals, base_offset=0.0)
                        c_manual.write_text(json.dumps({"lineas": lineas, "completo": True}, ensure_ascii=False), encoding="utf-8")
                        return lineas
        except Exception:
            pass
        return None

    def _guardar_tramo_en_cache_manual(self, video_path: Path, nuevas_abs: list[dict], completo: bool = False) -> None:
        """Fusiona un tramo de subtítulos absolutos en el archivo caché sin duplicar palabras/líneas."""
        if not nuevas_abs:
            return
        try:
            c_manual = self._ruta_cache_subtitulos_manual(video_path)
            existentes = []
            prev_completo = False
            if c_manual.is_file():
                try:
                    d = json.loads(c_manual.read_text(encoding="utf-8"))
                    existentes = d.get("lineas") or []
                    prev_completo = bool(d.get("completo"))
                except Exception:
                    existentes = []
            ini_n = min(float(l.get("start", 0.0)) for l in nuevas_abs)
            fin_n = max(float(l.get("end", 0.0)) for l in nuevas_abs)
            filtradas = [l for l in existentes if float(l.get("end", 0.0)) < ini_n - 0.1 or float(l.get("start", 0.0)) > fin_n + 0.1]
            combinadas = sorted(filtradas + nuevas_abs, key=lambda l: float(l.get("start", 0.0)))
            c_manual.write_text(
                json.dumps({"lineas": combinadas, "completo": prev_completo or completo}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _iniciar_pretranscripcion_video_bg(self, video_path: Path, duracion: float) -> None:
        """Pre-transcribe ÚNICAMENTE el tramo inicial (0..45s) si Whisper está libre, evitando saturar CPU ni bloquear al usuario."""
        clave = str(video_path.resolve())
        with self._pretranscribiendo_lock:
            if clave in self._pretranscribiendo_videos:
                return
            self._pretranscribiendo_videos.add(clave)

        def _worker():
            import tempfile
            import transcriber
            try:
                if not tiene_pista_audio(video_path):
                    return
                if transcriber._whisper_lock.locked():
                    # No competir contra el pipeline automático o una transcripción manual en curso
                    return
                dur_ini = min(max(1.0, float(duracion or 45.0)), 45.0)
                tmp_wav = None
                try:
                    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                        tmp_wav = Path(tf.name)
                    cmd = [
                        "ffmpeg", "-y", "-ss", "0.00", "-t", f"{dur_ini:.2f}",
                        "-i", str(video_path), "-vn", "-ar", "16000", "-ac", "1",
                        "-c:a", "pcm_s16le", str(tmp_wav)
                    ]
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, creationflags=_NOWIN)
                    if transcriber._whisper_lock.locked():
                        return
                    res_tr = transcriber.transcribir(tmp_wav, self._ctrl.cfg, stop=threading.Event(), guardar_json=False)
                    pals = [
                        {
                            "w": str(w.get("w", "")).strip(),
                            "s": round(float(w.get("s", 0.0)), 2),
                            "e": round(float(w.get("e", 0.0)), 2),
                        }
                        for seg in res_tr.get("segments", [])
                        for w in seg.get("words", [])
                        if str(w.get("w", "")).strip()
                    ]
                    lineas_ini = self._agrupar_palabras_en_lineas(pals, base_offset=0.0)
                    if lineas_ini:
                        es_completo = float(duracion or 45.0) <= 45.5
                        self._guardar_tramo_en_cache_manual(video_path, lineas_ini, completo=es_completo)
                        if self._ctrl and getattr(self._ctrl, "q", None):
                            self._ctrl.q.put(("subtitulos_manual_listos", {
                                "ruta": clave,
                                "lineas": lineas_ini,
                                "completo": es_completo,
                            }))
                finally:
                    if tmp_wav is not None:
                        try:
                            tmp_wav.unlink(missing_ok=True)
                        except Exception:
                            pass
            except Exception as e_bg:
                log.debug("Pre-transcripcion inicial omitida: %s", e_bg)
            finally:
                with self._pretranscribiendo_lock:
                    self._pretranscribiendo_videos.discard(clave)

        threading.Thread(target=_worker, daemon=True, name="pretranscribe-manual").start()

    @require_license
    def cargar_video_editor(self, ruta_o_id: str) -> dict:
        """Carga y analiza un vídeo local para el editor manual, devolviendo su URL de streaming con HTTP 206 y subtítulos pre-cargados."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        import urllib.parse
        from pathlib import Path
        try:
            p = Path(str(ruta_o_id or ""))
            if not p.is_file():
                # Buscar en biblioteca por ID
                for v in self._ctrl.bib.videos_con_clips():
                    if v.get("id") == ruta_o_id:
                        posible = v.get("ruta_video") or v.get("path")
                        if posible and Path(posible).exists():
                            p = Path(posible)
                            break

            if not p.is_file():
                return {"ok": False, "error": f"No se encontró el archivo de vídeo: {ruta_o_id}"}

            import ffmpeg
            probe = ffmpeg.probe(str(p))
            video_stream = next((s for s in probe["streams"] if s["codec_type"] == "video"), None)
            if not video_stream:
                return {"ok": False, "error": "El archivo no contiene una pista de vídeo válida."}

            width = int(video_stream.get("width", 1920))
            height = int(video_stream.get("height", 1080))
            dur_raw = probe.get("format", {}).get("duration", 0.0) or video_stream.get("duration", 0.0)
            duration = float(dur_raw)

            # URL con soporte de streaming Range HTTP 206
            encoded_path = urllib.parse.quote(str(p.resolve()))
            stream_url = f"/api/stream_media?path={encoded_path}"

            # Cargar subtítulos desde caché instantáneamente o lanzar pre-transcripción automática al cargar el vídeo
            subs_cache = self._obtener_cache_subtitulos_video(p)
            if not subs_cache and duration > 0:
                self._iniciar_pretranscripcion_video_bg(p, duration)

            meta = self._obtener_meta_video_manual(p, resolver_remoto=True)

            return {
                "ok": True,
                "ruta": str(p.resolve()),
                "nombre": p.stem,
                "video_titulo": meta["titulo"] or p.stem,
                "video_canal": meta["canal"] or "Local",
                "video_avatar": meta["avatar"] or "",
                "video_miniatura": normalizar_ruta_web(meta["miniatura"] or ""),
                "video_url": meta["url"] or "",
                "width": width,
                "height": height,
                "duracion": duration,
                "duracion_str": f"{int(duration//60):02d}:{int(duration%60):02d}",
                "stream_url": stream_url,
                "subtitulos_video": subs_cache or [],
            }
        except Exception as e:
            log.error("Error al cargar vídeo en editor manual: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    @require_license
    def analizar_encuadre_ia_manual(self, datos: dict) -> dict:
        """Calcula keyframes reales de 'Hablante Activo (IA)' / cajas de '2 Podcast'
        para que el editor manual pueda mostrarlos en la preview y reutilizarlos al renderizar.
        """
        try:
            ruta = str(datos.get("video_path") or "").strip()
            if not ruta or not Path(ruta).exists():
                return {"ok": False, "error": "No se encontró el vídeo del clip."}
            start = float(datos.get("start") or 0.0)
            end = float(datos.get("end") or 0.0)
            if end - start < 0.5:
                return {"ok": False, "error": "El clip es demasiado corto para analizar el encuadre."}

            import editor

            class _ClipAnalisis:
                pass

            c = _ClipAnalisis()
            c.id = str(datos.get("clip_id") or "ia_manual")[:40]
            c.start = start
            c.end = end
            c.duration = end - start
            cache_dir = (Path(self._ctrl.cfg.work_dir) / "cache") if getattr(self._ctrl, "cfg", None) else None
            resultado = editor.analizar_encuadre_ia_manual(Path(ruta), c, cache_dir=cache_dir)
            return {"ok": True, **resultado}
        except Exception as e:
            log.warning("No se pudo analizar el encuadre IA manual: %s", e)
            return {"ok": False, "error": str(e)}

    @require_license
    def renderizar_clip_manual(self, datos: dict) -> dict:
        """Renderiza un clip manual con recorte visual, subtítulos IA Whisper y encuadre (Con protección anti-colisión y filtros de disco)."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        # 1. Protección contra colisión y crossover de procesos concurrentes
        if not _RENDER_MUTEX.acquire(blocking=False):
            return {
                "ok": False,
                "error": "Ya hay otra exportación o renderizado en curso en el sistema. Espera a que termine para evitar saturar la CPU/GPU o dañar archivos."
            }
        cancel_ev = threading.Event()
        with _RENDER_STATE_LOCK:
            _CANCELAR_RENDER.clear()
            _RENDER_ACTIVE_TOKENS.add(cancel_ev)

        tmp_audio_path = None
        rendered_path = None
        try:
            from analyzer import Clip
            import editor
            import transcriber
            import uuid
            import tempfile
            import math
            if not isinstance(datos, dict):
                return {"ok": False, "error": "Datos de exportación inválidos."}
            video_path = Path(str(datos.get("video_path") or ""))
            if not video_path.is_file():
                return {"ok": False, "error": "El archivo de vídeo no existe en el disco o fue movido/borrado de su ubicación."}

            cfg = self._ctrl.cfg
            out_dir = Path(cfg.work_dir) / "clips_manuales"
            out_dir.mkdir(parents=True, exist_ok=True)

            # 2. Filtro de seguridad de hardware: verificar espacio libre en disco (mínimo 1.2 GB)
            ok_disco, msg_disco = verificar_espacio_disco(out_dir, min_mb=1200)
            if not ok_disco:
                return {"ok": False, "error": msg_disco}

            try:
                start = float(datos.get("start", 0.0))
                end = float(datos.get("end", 0.0))
            except (TypeError, ValueError):
                return {"ok": False, "error": "Tiempos de inicio/fin inválidos."}
            if not (math.isfinite(start) and math.isfinite(end)):
                return {"ok": False, "error": "Tiempos de inicio/fin inválidos."}
            start = max(0.0, start)
            dur_src = self._duracion_video(video_path)
            if dur_src > 0:
                if start >= dur_src:
                    return {"ok": False, "error": "El inicio del clip está fuera de la duración del vídeo."}
                end = min(end, dur_src)
            dur = end - start
            if dur < 1.0:
                return {"ok": False, "error": "La duración del clip debe ser de al menos 1 segundo."}

            clip_id = re.sub(r'[^A-Za-z0-9_-]', '', str(datos.get("clip_id") or ''))[:40] or f"clip_manual_{uuid.uuid4().hex[:6]}"
            # 3. Sanitización de caracteres prohibidos en Windows (\ / : * ? " < > |)
            titulo_raw = datos.get("titulo") or f"Clip {clip_id}"
            titulo = sanitizar_nombre_fichero(titulo_raw)
            hook_txt = re.sub(r'[\r\n\t]+', ' ', str(datos.get("hook") or titulo_raw)).strip()[:120] or titulo

            modo_encuadre = datos.get("modo_encuadre") or "manual_crop"
            crop_x_percent = float(datos.get("crop_x_percent", 0.5))
            subtitulos_activo = bool(datos.get("subtitulos_activo", True))
            estilo_sub = str(datos.get("estilo_subtitulos") or "hormozi").lower()
            estilo_sub = {"clasico": "clean", "clásico": "clean", "limpio": "clean",
                          "impact": "beast", "impacto": "beast"}.get(estilo_sub, estilo_sub)
            corregir_ia = bool(datos.get("corregir_ia", False))
            color = datos.get("color", "#6366f1")

            # ── MODO CORTE RÁPIDO LOSSLESS (Estilo LosslessCut: < 1 seg, sin re-codificación, 100% calidad) ──
            if bool(datos.get("lossless", False)):
                limpio_titulo = "".join(c for c in titulo if c.isalnum() or c in (" ", "-", "_")).strip().replace(" ", "_")
                if not limpio_titulo:
                    limpio_titulo = "clip"
                salida_lossless = out_dir / f"{clip_id}_{limpio_titulo}_fast.mp4"
                cmd_lossless = [
                    "ffmpeg", "-y",
                    "-ss", f"{start:.3f}",
                    "-t", f"{dur:.3f}",
                    "-i", str(video_path),
                    "-c", "copy",
                    "-avoid_negative_ts", "make_zero",
                    "-movflags", "+faststart",
                    str(salida_lossless)
                ]
                rc_l, err_l = _ejecutar_popen_cancelable(cmd_lossless, cancel_ev=cancel_ev, timeout=1800)
                if cancel_ev.is_set():
                    salida_lossless.unlink(missing_ok=True)
                    return {"ok": False, "cancelado": True, "error": "Corte cancelado."}
                if rc_l != 0 or not salida_lossless.exists() or salida_lossless.stat().st_size == 0:
                    salida_lossless.unlink(missing_ok=True)
                    return {"ok": False, "error": f"FFmpeg no pudo cortar el clip: {(err_l or '')[-300:]}"}

                self._registrar_clip_manual(
                    video_path, clip_id, f"{titulo} (Rápido)", start, end, salida_lossless, hook_txt, "recto",
                    proyecto_nombre=str(datos.get("proyecto_nombre") or ""),
                    video_titulo=str(datos.get("video_titulo") or video_path.stem),
                    canal=str(datos.get("canal") or "Editor Manual"),
                    es_lacasa=bool(datos.get("es_lacasa", False)),
                    dia=str(datos.get("dia") or ""),
                    category=str(datos.get("category") or "general"),
                )
                web_url = normalizar_ruta_web(str(salida_lossless))
                return {
                    "ok": True,
                    "clip_id": clip_id,
                    "ruta": str(salida_lossless),
                    "web_url": web_url,
                    "titulo": f"{titulo} (Rápido)",
                    "duracion": dur,
                    "modo": "lossless",
                }

            palabras = []
            transcript_dict = {"segments": []}

            # 4a. Si el usuario editó o transcribió subtítulos previamente en el editor manual, usarlos directo
            lineas_custom = datos.get("subtitulos_lineas")
            if subtitulos_activo and isinstance(lineas_custom, list) and len(lineas_custom) > 0:
                for ln in lineas_custom:
                    if not isinstance(ln, dict):
                        continue
                    txt_ln = str(ln.get("texto") or "").strip()
                    if not txt_ln:
                        continue
                    s_rel = max(0.0, float(ln.get("start", 0.0)))
                    e_rel = max(s_rel + 0.25, float(ln.get("end", s_rel + 1.8)))
                    ws_ln = ln.get("words")
                    toks = txt_ln.split()
                    if isinstance(ws_ln, list) and len(ws_ln) == len(toks):
                        for idx_w, tok in enumerate(toks):
                            w_item = ws_ln[idx_w] if isinstance(ws_ln[idx_w], dict) else {}
                            ws_s = max(0.0, float(w_item.get("s", s_rel)))
                            ws_e = max(ws_s + 0.08, float(w_item.get("e", e_rel)))
                            palabras.append({
                                "w": tok,
                                "s": round(start + ws_s, 2),
                                "e": round(start + ws_e, 2),
                            })
                    else:
                        paso_w = (e_rel - s_rel) / max(1, len(toks))
                        for idx_w, tok in enumerate(toks):
                            palabras.append({
                                "w": tok,
                                "s": round(start + s_rel + idx_w * paso_w, 2),
                                "e": round(start + s_rel + (idx_w + 1) * paso_w, 2),
                            })
                if palabras:
                    transcript_dict = {"segments": [{"words": palabras}]}

            # 4a-bis. Si el clip no traía líneas pero el vídeo ya tiene subtítulos pre-cargados en caché, extraer de ahí en 0ms
            if subtitulos_activo and not palabras:
                subs_video = self._obtener_cache_subtitulos_video(video_path)
                if subs_video:
                    for ln in subs_video:
                        for w in ln.get("words", []):
                            ws_abs = float(w.get("s", 0.0))
                            we_abs = float(w.get("e", ws_abs + 0.2))
                            if we_abs >= start - 0.05 and ws_abs <= end + 0.05:
                                palabras.append({
                                    "w": str(w.get("w", "")).strip(),
                                    "s": round(max(start, ws_abs), 2),
                                    "e": round(min(end, max(start + 0.08, we_abs)), 2),
                                })
                    if palabras:
                        transcript_dict = {"segments": [{"words": palabras}]}

            # 4b. Transcripción rápida Whisper con verificación previa de stream de audio (si no había subtítulos editados)
            audio_disponible = tiene_pista_audio(video_path)
            if subtitulos_activo and not palabras and audio_disponible:
                try:
                    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_audio:
                        tmp_audio_path = Path(tmp_audio.name)

                    cmd_audio = [
                        "ffmpeg", "-y", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}",
                        "-i", str(video_path), "-vn", "-ar", "16000", "-ac", "1",
                        "-c:a", "pcm_s16le", str(tmp_audio_path)
                    ]
                    _ejecutar_popen_cancelable(cmd_audio, cancel_ev=cancel_ev, timeout=600)
                    if cancel_ev.is_set():
                        return {"ok": False, "cancelado": True, "error": "Render cancelado."}

                    res_tr = transcriber.transcribir(tmp_audio_path, cfg, stop=cancel_ev, guardar_json=False)
                    if cancel_ev.is_set():
                        return {"ok": False, "cancelado": True, "error": "Render cancelado."}

                    for seg in res_tr.get("segments", []):
                        for w in seg.get("words", []):
                            w_adj = dict(w)
                            w_adj["s"] = round(w_adj.get("s", 0.0) + start, 2)
                            w_adj["e"] = round(w_adj.get("e", 0.0) + start, 2)
                            palabras.append(w_adj)
                    transcript_dict = {"segments": [{"words": palabras}]}
                except Exception as ex_tr:
                    log.warning("Transcripción rápida falló en clip manual: %s. Continuando sin subtítulos.", ex_tr)

            # 5. Instanciar objeto Clip con modo y crop_x_percent
            clip = Clip(
                start=start,
                end=end,
                score=10.0,
                title=titulo,
                hook=hook_txt,
                id=clip_id,
                modo_encuadre=modo_encuadre,
                crop_x_percent=crop_x_percent,
                color=color,
                subtitulos_activo=(subtitulos_activo and (audio_disponible or bool(palabras))),
                palabras=palabras if palabras else None,
            )
            setattr(clip, "plantilla_subtitulos", estilo_sub)
            setattr(clip, "subtitulos_activo", (subtitulos_activo and (audio_disponible or bool(palabras))))
            if datos.get("color_subtitulos"):
                setattr(clip, "color_subtitulos", str(datos.get("color_subtitulos")))
            # Corrección ortográfica / jergas con Gemini IA si el usuario la activó en el editor manual
            if (
                subtitulos_activo
                and bool(datos.get("corregir_ia", False))
                and not (isinstance(lineas_custom, list) and len(lineas_custom) > 0)
                and bool(getattr(cfg, "gemini_api_key", ""))
                and len(palabras) >= 3
                and not cancel_ev.is_set()
            ):
                try:
                    import correccion as _corr_man
                    _corr_man.corregir_clip(video_path, clip, transcript_dict, cfg, out_dir)
                except Exception as _ex_corr:
                    log.debug("Corrección IA opcional omitida en clip manual: %s", _ex_corr)
            pos_raw = str(datos.get("posicion_subtitulos") or "bottom").lower()
            pos_map = {"bottom": "abajo", "abajo": "abajo", "center": "centro", "centro": "centro", "top": "arriba", "arriba": "arriba"}
            if isinstance(datos.get("sub_bottom_pct"), (int, float)):
                y_rel = max(0.08, min(0.92, 1.0 - (float(datos["sub_bottom_pct"]) / 100.0)))
                if isinstance(datos.get("sub_left_pct"), (int, float)):
                    x_rel = max(0.12, min(0.88, float(datos["sub_left_pct"]) / 100.0))
                    setattr(clip, "posicion_subtitulos", {"x": round(x_rel, 3), "y": round(y_rel, 3)})
                else:
                    setattr(clip, "posicion_subtitulos", round(y_rel, 3))
            elif "," in pos_raw:
                setattr(clip, "posicion_subtitulos", pos_raw)
            else:
                setattr(clip, "posicion_subtitulos", pos_map.get(pos_raw, "abajo"))
            tam_raw = datos.get("tamano_subtitulos")
            tam_map = {"normal": 62, "pequeno": 54, "grande": 75, "xl": 90}
            if isinstance(tam_raw, (int, float)) and int(tam_raw) > 20:
                setattr(clip, "tamano_subtitulos", int(tam_raw))
            elif str(tam_raw or "").lower() in tam_map:
                setattr(clip, "tamano_subtitulos", tam_map[str(tam_raw).lower()])
            if datos.get("palabras_por_linea"):
                try:
                    setattr(clip, "palabras_por_linea", int(datos["palabras_por_linea"]))
                except Exception:
                    pass
            # Apariencia de subtítulos en tiempo real (editor de 6 herramientas)
            if datos.get("sub_fuente"):
                setattr(clip, "sub_fuente", str(datos["sub_fuente"]).strip()[:80])
            if isinstance(datos.get("sub_tamano_px"), (int, float)) and int(datos["sub_tamano_px"]) > 0:
                # El slider usa px CSS del preview; ASS trabaja a 1080x1920 (~2.2x)
                setattr(clip, "tamano_subtitulos", max(30, min(140, int(round(float(datos["sub_tamano_px"]) * 2.1)))))
            resalte = datos.get("sub_resaltado")
            if isinstance(resalte, str) and resalte.strip():
                setattr(clip, "color_subtitulos", resalte.strip())
            borde_sub = datos.get("sub_borde")
            if isinstance(borde_sub, bool):
                setattr(clip, "sub_borde", 8 if borde_sub else 0)
            elif isinstance(borde_sub, (int, float)):
                setattr(clip, "sub_borde", int(max(0, min(16, int(borde_sub)))))
            if isinstance(datos.get("sub_sombra"), (int, float)):
                setattr(clip, "sub_sombra", int(max(0, min(10, int(datos["sub_sombra"])))))
            if datos.get("sub_fondo"):
                setattr(clip, "sub_fondo", bool(datos["sub_fondo"]))
            if datos.get("gamer_cam"):
                setattr(clip, "gamer_cam", datos["gamer_cam"])
            if datos.get("gamer_game"):
                setattr(clip, "gamer_game", datos["gamer_game"])
            # Metadatos de encuadre IA (hablante activo / 2 podcast) heredados del editor manual.
            if isinstance(datos.get("encuadre_ia"), dict):
                setattr(clip, "encuadre_ia", datos["encuadre_ia"])
            # Si la preview aún no terminó de analizar (o el proyecto venía de una versión anterior),
            # recalcular aquí para que el exportado siga al hablante igual que la preview.
            if modo_encuadre in ("charla", "auto", "split_2"):
                ia_actual = getattr(clip, "encuadre_ia", None)
                kfs = ia_actual.get("keyframes") if isinstance(ia_actual, dict) else None
                cajas = ia_actual.get("cajas") if isinstance(ia_actual, dict) else None
                if not (isinstance(kfs, list) and len(kfs) >= 2) or not (isinstance(cajas, list) and len(cajas) >= 2) or bool(isinstance(ia_actual, dict) and ia_actual.get("analizando")):
                    try:
                        cache_dir_r = (Path(cfg.work_dir) / "cache") if getattr(cfg, "work_dir", None) else None
                        ia_calc = editor.analizar_encuadre_ia_manual(video_path, clip, cache_dir=cache_dir_r)
                        ia_calc["modo"] = modo_encuadre
                        setattr(clip, "encuadre_ia", ia_calc)
                        log.info("Clip %s: encuadre IA recalculado antes de renderizar (%s)", clip_id, modo_encuadre)
                    except Exception as ex_ia:
                        log.warning("Clip %s: no se pudo recalcular el encuadre IA (%s)", clip_id, ex_ia)
            if datos.get("duracion_hud"):
                setattr(clip, "duracion_hud", datos["duracion_hud"])
            if "mostrar_titulo_pantalla" in datos:
                setattr(clip, "mostrar_titulo_pantalla", bool(datos.get("mostrar_titulo_pantalla")))
            elif not str(datos.get("hook") or "").strip():
                setattr(clip, "mostrar_titulo_pantalla", False)
            if isinstance(datos.get("hud_top_pct"), (int, float)):
                hy = max(0.05, min(0.88, float(datos["hud_top_pct"]) / 100.0))
                if isinstance(datos.get("hud_left_pct"), (int, float)):
                    hx = max(0.12, min(0.88, float(datos["hud_left_pct"]) / 100.0))
                    setattr(clip, "posicion_titulo", {"x": round(hx, 3), "y": round(hy, 3)})
                else:
                    setattr(clip, "posicion_titulo", round(hy, 3))
            elif datos.get("posicion_titulo"):
                setattr(clip, "posicion_titulo", datos["posicion_titulo"])
            if datos.get("tamano_titulo"):
                tam_t_map = {"pequeno": 42, "normal": 56, "grande": 70, "xl": 84}
                t_val = datos["tamano_titulo"]
                if isinstance(t_val, (int, float)) and int(t_val) >= 24:
                    setattr(clip, "tamano_titulo", int(t_val))
                elif str(t_val).lower() in tam_t_map:
                    setattr(clip, "tamano_titulo", tam_t_map[str(t_val).lower()])
            if datos.get("color_titulo"):
                setattr(clip, "color_titulo", str(datos["color_titulo"]))
            if "anti_content_id" in datos:
                setattr(clip, "anti_content_id", bool(datos.get("anti_content_id")))
            if "volumen_audio" in datos:
                setattr(clip, "volumen_audio", datos.get("volumen_audio", 100))
            if "silenciar_audio" in datos:
                setattr(clip, "silenciar_audio", bool(datos.get("silenciar_audio")))

            # 6. Renderizar clip
            if cancel_ev.is_set():
                return {"ok": False, "cancelado": True, "error": "Render cancelado."}
            rendered_path = editor.renderizar(
                video=video_path,
                clip=clip,
                transcript=transcript_dict,
                out_dir=out_dir,
                cfg=cfg,
                modo_encuadre=modo_encuadre,
                pipeline=_RenderStopProxy(cancel_ev),
                proc_callback=lambda p: _PROCESOS_FFMPEG_ACTIVOS.add(p),
            )
            if cancel_ev.is_set():
                Path(rendered_path).unlink(missing_ok=True)
                return {"ok": False, "cancelado": True, "error": "Render cancelado."}

            # 6b. Compactar silencios si está activado + elementos del inspector (zoom, espejo, viñeta, barra, boost, LUT, calidad)
            if bool(datos.get("skip_silence", False)) and audio_disponible:
                if _compactar_silencios_mp4(rendered_path, cancel_ev=cancel_ev):
                    dur = self._duracion_video(rendered_path) or dur

            if cancel_ev.is_set():
                Path(rendered_path).unlink(missing_ok=True)
                return {"ok": False, "cancelado": True, "error": "Render cancelado."}

            fx_aplicados = aplicar_efectos_inspector(
                rendered_path, dur, zoom=datos.get("zoom", 100), barra=datos.get("barra_progreso", True) is not False,
                boost=(datos.get("boost_audio", True) is not False) and audio_disponible, preset=datos.get("preset", ""),
                velocidad=datos.get("velocidad", 1.0), filtro_color=datos.get("filtro_color", "original"),
                calidad=datos.get("calidad", ""), espejo=bool(datos.get("espejo", False)),
                vineta=bool(datos.get("vineta", False)), cancel_ev=cancel_ev)

            if cancel_ev.is_set():
                Path(rendered_path).unlink(missing_ok=True)
                return {"ok": False, "cancelado": True, "error": "Render cancelado."}

            # 6c. Superposiciones (textos/stickers o imágenes PNG/JPG) + Unión de clips adicionales (+)
            if isinstance(datos.get("superposiciones"), list) and datos["superposiciones"]:
                if _aplicar_superposiciones_mp4(rendered_path, dur, datos["superposiciones"], cancel_ev=cancel_ev):
                    fx_aplicados = True
                if cancel_ev.is_set():
                    Path(rendered_path).unlink(missing_ok=True)
                    return {"ok": False, "cancelado": True, "error": "Render cancelado."}

            if isinstance(datos.get("clips_unidos"), list) and datos["clips_unidos"]:
                if _unir_clips_finales_mp4(rendered_path, datos["clips_unidos"], video_path, cfg, cancel_ev=cancel_ev, transicion=datos.get("transicion")):
                    dur = self._duracion_video(rendered_path) or dur
                    fx_aplicados = True
                if cancel_ev.is_set():
                    Path(rendered_path).unlink(missing_ok=True)
                    return {"ok": False, "cancelado": True, "error": "Render cancelado."}

            audio_ext = datos.get("audio_externo")
            if isinstance(audio_ext, dict) and audio_ext.get("ruta"):
                if _mezclar_audio_externo_mp4(
                    rendered_path,
                    str(audio_ext.get("ruta")),
                    volumen=float(audio_ext.get("volumen", 100) or 100),
                    inicio=float(audio_ext.get("inicio", 0) or 0),
                    fin=audio_ext.get("fin"),
                    cancel_ev=cancel_ev,
                ):
                    fx_aplicados = True

            if cancel_ev.is_set():
                Path(rendered_path).unlink(missing_ok=True)
                return {"ok": False, "cancelado": True, "error": "Render cancelado."}

            # 7. Registrar en biblioteca
            self._registrar_clip_manual(
                video_path, clip.id, clip.title, clip.start, clip.end, rendered_path, clip.hook, modo_encuadre,
                proyecto_nombre=str(datos.get("proyecto_nombre") or ""),
                video_titulo=str(datos.get("video_titulo") or video_path.stem),
                canal=str(datos.get("canal") or "Editor Manual"),
                es_lacasa=bool(datos.get("es_lacasa", False)),
                dia=str(datos.get("dia") or ""),
                category=str(datos.get("category") or "general"),
            )

            portada = Path(rendered_path).with_name(f"{clip.id}_cover.jpg")
            if not generar_portada(Path(rendered_path), portada, dur):
                portada = None

            web_url = normalizar_ruta_web(str(rendered_path))

            return {
                "ok": True,
                "clip_id": clip.id,
                "ruta": str(rendered_path),
                "web_url": web_url,
                "titulo": clip.title,
                "duracion": dur,
                "efectos_aplicados": bool(fx_aplicados),
                "portada": str(portada) if portada else "",
            }
        except Exception as e:
            if rendered_path is not None and cancel_ev.is_set():
                try:
                    Path(rendered_path).unlink(missing_ok=True)
                except Exception:
                    pass
            if cancel_ev.is_set():
                log.info("Render manual cancelado por el usuario.")
                return {"ok": False, "cancelado": True, "error": "Render cancelado."}
            log.error("Error al renderizar clip manual: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}
        finally:
            if tmp_audio_path is not None:
                try:
                    Path(tmp_audio_path).unlink(missing_ok=True)
                except Exception:
                    pass
            with _RENDER_STATE_LOCK:
                _RENDER_ACTIVE_TOKENS.discard(cancel_ev)
            _RENDER_MUTEX.release()

    @staticmethod
    def _duracion_video(p: Path) -> float:
        """Duración en segundos vía ffprobe (0.0 si no se puede leer)."""
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(p)],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=15, creationflags=_NOWIN)
            v = float((r.stdout or "0").strip() or 0)
            return v if v == v and v != float("inf") else 0.0
        except Exception:
            return 0.0

    def _registrar_clip_manual(self, video_path: Path, clip_id: str, titulo: str, start: float, end: float,
                               ruta: Path, hook: str, modo: str,
                               proyecto_nombre: str = "", video_titulo: str = "", canal: str = "",
                               es_lacasa: bool = False, dia: str = "", category: str = "general") -> None:
        """Registra un clip manual en la biblioteca con el esquema real (agregar / guardar_video + miniatura)."""
        import time as _t
        bib = self._ctrl.bib
        vid = f"manual_{sanitizar_nombre_fichero(video_path.stem)}"[:80]
        meta = self._obtener_meta_video_manual(video_path, resolver_remoto=True)
        es_lc = bool(es_lacasa)
        dia_eff = str(dia or "").strip() or ("Día 1" if es_lc else "")

        v_titulo = (video_titulo if (video_titulo and video_titulo != video_path.stem) else "") or meta["titulo"] or video_path.stem
        v_canal = (canal if (canal and canal.lower() not in ("editor manual", "local", "local / vod")) else "") or meta["canal"] or "Editor Manual"
        v_avatar = meta.get("avatar") or ""
        if not v_avatar and v_canal and v_canal.lower() not in ("editor manual", "local"):
            v_avatar = f"https://unavatar.io/youtube/{v_canal.lstrip('@').strip()}"

        # Generar o copiar miniatura para el vídeo padre si no existe
        mini_padre = bib.thumbs / f"{vid}.jpg"
        thumb_src_local = bib.thumbs / f"v_{video_path.stem}.jpg"
        if not mini_padre.exists():
            if thumb_src_local.exists():
                try:
                    import shutil
                    shutil.copy2(thumb_src_local, mini_padre)
                except Exception:
                    pass
            elif video_path.exists():
                try:
                    import editor as _ed
                    _ed.miniatura(video_path, mini_padre, max(5.0, float(start)))
                except Exception:
                    pass

        miniatura_video_final = str(mini_padre) if mini_padre.exists() else (meta.get("miniatura") or "")

        existente = bib._leer().get("videos", {}).get(vid, {})
        proy_previo = str(existente.get("proyecto") or "").strip()
        proy_nuevo = str(proyecto_nombre or "").strip()
        if proy_previo and proy_nuevo and proy_nuevo not in proy_previo and proy_previo != "Proyecto Manual":
            proy_combinado = f"{proy_previo} · {proy_nuevo}"
        else:
            proy_combinado = proy_nuevo or proy_previo or "Proyecto Manual"

        bib.guardar_video({
            "id": vid,
            "url": meta.get("url") or existente.get("url") or "",
            "titulo": v_titulo,
            "canal": v_canal,
            "avatar": v_avatar or existente.get("avatar") or "",
            "duracion": int(meta.get("duracion") or existente.get("duracion") or 0),
            "miniatura": miniatura_video_final or existente.get("miniatura") or "",
            "creado": existente.get("creado") or _t.strftime("%Y-%m-%d %H:%M"),
            "carpeta": str(Path(ruta).parent),
            "pendiente_info": False,
            "plataforma": "local",
            "proyecto": proy_combinado,
            "origen": "manual",
            "es_lacasa": es_lc or bool(existente.get("es_lacasa", False)),
            "modo_reality": es_lc or bool(existente.get("modo_reality", False)),
            "dia": dia_eff or str(existente.get("dia") or ""),
        })
        mini = bib.thumbs / f"{clip_id}.jpg"
        try:
            import editor as _ed
            ok_mini = _ed.miniatura(Path(ruta), mini)
        except Exception:
            ok_mini = False
        bib.agregar({
            "id": clip_id, "video_id": vid, "inicio": round(start), "titulo": titulo, "titulo_pantalla": hook,
            "descripcion": f"Clip manual extraído de {v_titulo}", "hashtags": [], "score": 9.5, "duracion": round(end - start, 1), "fuente": "",
            "category": str(category or "general"), "dia": dia_eff, "modo_encuadre": modo, "hook": hook, "texto": "",
            "creado": _t.strftime("%Y-%m-%d %H:%M"), "ruta": str(ruta), "ruta_drive": "",
            "miniatura": str(mini) if ok_mini else "", "url_remota": "", "estado": "pendiente",
            "ruta_fuente": str(video_path), "inicio_exacto": float(start),
            "es_lacasa": es_lc, "modo_reality": es_lc,
            "origen": "manual", "proyecto_nombre": proy_nuevo or proy_combinado, "video_titulo": v_titulo, "canal": v_canal, "avatar": v_avatar})
        try:
            self._ctrl.q.put(("biblioteca",))
        except Exception:
            pass

    @require_license
    def obtener_recomendaciones_ia(self, datos: dict) -> dict:
        """Analiza acústicamente y heurísticamente el vídeo para sugerir momentos y clips virales con IA."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        import audio_energy
        try:
            video_path = Path(str((datos or {}).get("video_path") or ""))
            if not video_path.is_file():
                return {"ok": False, "error": "Ruta de vídeo inexistente o no cargada."}

            duracion = float(datos.get("duracion", 0.0)) or self._duracion_video(video_path)
            sensibilidad = float(datos.get("sensibilidad", 6.5))
            tipo_contenido = str(datos.get("tipo", "general") or "general").lower()

            # 1. Picos de energía acústica si el vídeo tiene audio
            picos = []
            if tiene_pista_audio(video_path):
                picos = audio_energy.analizar_picos_energia(video_path, duracion_total=duracion, umbral_spike_db=sensibilidad) or []

            # 2. Señales visuales / cambios de escena cuando faltan picos sonoros o el nicho es visual/de acción
            necesita_visual = len(picos) < 3 or tipo_contenido in ("gaming", "deportes", "futbol", "reaccion", "irl", "musica")
            candidatos_vis = []
            if necesita_visual and duracion > 15.0:
                try:
                    cortes = audio_energy.detectar_cortes_ventana(video_path, 0.0, min(duracion, 1800.0)) or []
                    for c_t in cortes:
                        candidatos_vis.append({
                            "pico_seg": float(c_t),
                            "delta_db": 7.4,
                            "tipo": "corte_escena",
                            "razon_vis": f"Cambio de escena clave en {int(c_t // 60):02d}:{int(c_t % 60):02d}",
                        })
                except Exception:
                    pass
                if len(candidatos_vis) + len(picos) < 4:
                    try:
                        import vision_analyzer
                        t_fin_scan = min(duracion, 900.0)
                        frames = vision_analyzer.extraer_frames_rango(video_path, 0.0, t_fin_scan, paso_s=3.0, ancho=320)
                        scores_vis = vision_analyzer.calcular_actividad_visual(frames)
                        for idx_v, act_v in enumerate(scores_vis):
                            if act_v >= 16.0:
                                t_v = float(frames[idx_v][0]) if idx_v < len(frames) else idx_v * 3.0
                                candidatos_vis.append({
                                    "pico_seg": t_v,
                                    "delta_db": min(14.0, 6.8 + act_v / 6.0),
                                    "tipo": "accion_visual",
                                    "razon_vis": f"Pico de acción visual ({act_v:.0f}% cambio) en {int(t_v // 60):02d}:{int(t_v % 60):02d}",
                                })
                    except Exception:
                        pass

            # Filtrar solapamientos: priorizar los picos sonoros y visuales más intensos con separación mínima de 22s
            todos_candidatos = list(picos) + candidatos_vis
            picos_ordenados = sorted(todos_candidatos, key=lambda x: float(x.get("delta_db", 0.0)), reverse=True)
            seleccionados = []
            for p in picos_ordenados:
                pico_t = float(p.get("pico_seg", p.get("start", 0.0)))
                if duracion > 35.0 and pico_t < 3.0:
                    continue
                if all(abs(pico_t - float(s.get("pico_seg", s.get("start", 0.0)))) >= 22.0 for s in seleccionados):
                    seleccionados.append(p)
                if len(seleccionados) >= 10:
                    break
            seleccionados.sort(key=lambda x: float(x.get("pico_seg", x.get("start", 0.0))))

            etiquetas_por_modo = {
                "gaming": ("Jugada Clave", "Reacción en Vivo", "Momento Clutch", "Pico de Tensión"),
                "podcast": ("Declaración Fuerte", "Debate Intenso", "Reacción en Mesa", "Frase Viral"),
                "futbol": ("Grito de Gol / Clímax", "Jugada Peligrosa", "Polémica / Reacción", "Euforia Total"),
                "deportes": ("Grito de Gol / Clímax", "Jugada Peligrosa", "Polémica / Reacción", "Euforia Total"),
                "reaccion": ("Estallido de Risa", "Reacción Inesperada", "Momento Épico", "Sorpresa en Vivo"),
                "irl": ("Momento en Calle", "Giro Espontáneo", "Reacción Real", "Situación Viral"),
                "educativo": ("Dato Clave", "Demostración Rápida", "Conclusión Fuerte", "Mito Desmontado"),
                "musica": ("Drop / Punchline", "Improvisación Top", "Ovación en Vivo", "Momento Musical"),
                "general": ("Momento Viral", "Clímax de Energía", "Reacción Destacada", "Pico de Retención"),
            }
            nombres_base = etiquetas_por_modo.get(tipo_contenido, etiquetas_por_modo["general"])

            recomendaciones = []
            if seleccionados:
                for idx, p in enumerate(seleccionados):
                    pico_t = float(p.get("pico_seg", p.get("start", 5.0)))
                    st = max(0.0, pico_t - 6.0)
                    en = min(duracion if duracion > 0 else st + 28.0, st + 28.0)
                    if duracion > 0 and en - st < 12.0:
                        st = max(0.0, en - 20.0)

                    delta_db = float(p.get("delta_db", 8.0))
                    score = min(9.8, max(7.8, 7.6 + (delta_db / 9.5)))
                    etiqueta = nombres_base[idx % len(nombres_base)]
                    min_p, seg_p = int(pico_t // 60), int(pico_t % 60)
                    desc_rec = p.get("razon_vis") or f"Pico +{delta_db:.1f} dB en {min_p:02d}:{seg_p:02d} · Contexto + reacción completa"

                    recomendaciones.append({
                        "id": f"rec_{idx + 1}_{int(st)}",
                        "titulo": f"{etiqueta} #{idx + 1}",
                        "start": round(st, 1),
                        "end": round(en, 1),
                        "duracion": round(en - st, 1),
                        "score": round(score, 1),
                        "tipo": p.get("tipo", "pico_sonoro"),
                        "descripcion": desc_rec,
                    })
            else:
                # Si el audio no tiene picos o es muy suave, generar segmentos heurísticos por ritmo
                step = 60.0
                curr = 15.0
                idx = 1
                limite = duracion if duracion > 0 else 600.0
                while curr + 30.0 <= limite and idx <= 6:
                    recomendaciones.append({
                        "id": f"rec_{idx}_{int(curr)}",
                        "titulo": f"Segmento Clave #{idx}",
                        "start": round(curr, 1),
                        "end": round(curr + 30.0, 1),
                        "duracion": 30.0,
                        "score": round(8.0 + (idx % 3) * 0.5, 1),
                        "tipo": "segmento_ia",
                        "descripcion": "Segmento recomendado por ritmo y estructura de contenido"
                    })
                    curr += step
                    idx += 1

            return {
                "ok": True,
                "total": len(recomendaciones),
                "recomendaciones": recomendaciones
            }
        except Exception as e:
            log.error("Error al obtener recomendaciones de IA: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    @require_license
    def transcribir_clip_manual(self, datos: dict) -> dict:
        """Transcribe con Whisper el tramo [start, end] del vídeo manual (o extrae al instante de la caché pre-cargada)."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        import tempfile
        import transcriber
        tmp_wav = None
        try:
            video_path = Path(str((datos or {}).get("video_path") or ""))
            if not video_path.is_file():
                return {"ok": False, "error": "Vídeo no encontrado en disco."}
            if not tiene_pista_audio(video_path):
                return {"ok": False, "error": "El vídeo no contiene pista de audio."}
            start = max(0.0, float((datos or {}).get("start", 0.0)))
            end = float((datos or {}).get("end", start + 15.0))
            dur = max(1.0, min(180.0, end - start))
            modo_absoluto = bool((datos or {}).get("absoluto", False))
            offset_base = 0.0 if modo_absoluto else start

            # 1. Si el vídeo ya tiene subtítulos pre-cargados en caché que cubren este tramo, responder en 0ms
            subs_cache = self._obtener_cache_subtitulos_video(video_path)
            if subs_cache:
                pals_rango = [
                    w for ln in subs_cache for w in ln.get("words", [])
                    if float(w.get("e", 0.0)) >= start - 0.05 and float(w.get("s", 0.0)) <= start + dur + 0.05
                ]
                if pals_rango:
                    lineas_cache = self._agrupar_palabras_en_lineas(pals_rango, base_offset=offset_base)
                    return {"ok": True, "lineas": lineas_cache, "total": len(lineas_cache), "desde_cache": True}

            # 2. Extraer WAV del tramo y transcribir con Whisper
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tmp_wav = Path(tf.name)
            cmd = [
                "ffmpeg", "-y", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}",
                "-i", str(video_path), "-vn", "-ar", "16000", "-ac", "1",
                "-c:a", "pcm_s16le", str(tmp_wav)
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, creationflags=_NOWIN)
            if not tmp_wav.is_file() or tmp_wav.stat().st_size < 100:
                return {"ok": False, "error": "No se pudo extraer audio del tramo seleccionado."}
            import copy as _cp_tr
            cfg_tr = _cp_tr.copy(self._ctrl.cfg)
            idioma_ov = str((datos or {}).get("idioma") or "").strip().lower()
            if idioma_ov in ("es", "en", "auto"):
                cfg_tr.idioma = idioma_ov
            res_tr = transcriber.transcribir(tmp_wav, cfg_tr, stop=threading.Event(), guardar_json=False)
            pals_abs = []
            for seg in res_tr.get("segments", []):
                for w in seg.get("words", []):
                    txt_w = str(w.get("w", "")).strip()
                    if txt_w:
                        pals_abs.append({
                            "w": txt_w,
                            "s": round(float(w.get("s", 0.0)) + start, 2),
                            "e": round(float(w.get("e", 0.0)) + start, 2),
                        })
            if pals_abs:
                lineas_abs_cache = self._agrupar_palabras_en_lineas(pals_abs, base_offset=0.0)
                self._guardar_tramo_en_cache_manual(video_path, lineas_abs_cache, completo=False)
            lineas = self._agrupar_palabras_en_lineas(pals_abs, base_offset=offset_base)
            return {"ok": True, "lineas": lineas, "total": len(lineas)}
        except Exception as e:
            log.error("Error al transcribir clip manual: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}
        finally:
            if tmp_wav is not None:
                try:
                    tmp_wav.unlink(missing_ok=True)
                except Exception:
                    pass

    @require_license
    def detectar_silencios_video(self, datos: dict) -> dict:
        """Detecta silencios y pausas en el rango de tiempo seleccionado usando silencedetect de FFmpeg (Zero-lag)."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        import subprocess
        import re
        try:
            video_path = Path(str((datos or {}).get("video_path") or ""))
            if not video_path.is_file():
                return {"ok": False, "error": "Vídeo no encontrado."}

            if not tiene_pista_audio(video_path):
                return {
                    "ok": True,
                    "total_silencios": 0,
                    "silencios": [],
                    "tiempo_ahorrado": 0,
                    "sin_audio": True,
                    "mensaje": "El vídeo no tiene pista de audio."
                }

            import math
            try:
                start = max(0.0, float(datos.get("start", 0.0)))
                end = float(datos.get("end", 0.0))
                noise_db = int(float(datos.get("noise_db", -30)))
                min_dur = float(datos.get("min_dur", 0.7))
            except (TypeError, ValueError):
                return {"ok": False, "error": "Parámetros de silencio inválidos."}
            if not (math.isfinite(start) and math.isfinite(end) and math.isfinite(min_dur)):
                return {"ok": False, "error": "Parámetros de silencio fuera de rango."}
            noise_db = max(-80, min(-5, noise_db))
            min_dur = max(0.1, min(10.0, min_dur))
            dur = max(1.0, end - start) if end > start else 30.0

            cmd = [
                "ffmpeg", "-y",
                "-ss", f"{start:.3f}",
                "-t", f"{dur:.3f}",
                "-i", str(video_path),
                "-af", f"silencedetect=noise={noise_db}dB:d={min_dur}",
                "-f", "null", "-"
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace", creationflags=_NOWIN)
            stderr_out = res.stderr or ""

            silencios = []
            cur_start = None
            for line in stderr_out.splitlines():
                m_start = re.search(r"silence_start:\s*([0-9.]+)", line)
                if m_start:
                    cur_start = float(m_start.group(1))
                m_end = re.search(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)", line)
                if m_end:
                    s_end = float(m_end.group(1))
                    s_dur = float(m_end.group(2))
                    s_start = cur_start if cur_start is not None else max(0.0, s_end - s_dur)
                    silencios.append({
                        "start": round(start + s_start, 2),
                        "end": round(start + s_end, 2),
                        "duracion": round(s_dur, 2)
                    })
                    cur_start = None

            return {
                "ok": True,
                "total_silencios": len(silencios),
                "silencios": silencios,
                "tiempo_ahorrado": round(sum(s["duracion"] for s in silencios), 2)
            }
        except Exception as e:
            log.error("Error al detectar silencios: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def detectar_escenas_video(self, datos: dict) -> dict:
        """Detecta cortes de escena / cambios de cámara usando FFmpeg (sin coste de API)."""
        try:
            datos = datos or {}
            video_path_str = datos.get("video_path") or self._manual_video_path
            if not video_path_str or not Path(video_path_str).exists():
                return {"ok": False, "error": "Vídeo no encontrado."}
            umbral = float(datos.get("umbral", 0.35))
            from audio_energy import detectar_cortes_escena
            cortes = detectar_cortes_escena(Path(video_path_str), umbral=umbral)
            return {"ok": True, "total": len(cortes), "cortes": cortes}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def exportar_subtitulos_srt(self, datos: dict) -> dict:
        """Genera un archivo .srt estándar a partir de subtítulos o transcripción de un clip."""
        try:
            datos = datos or {}
            lineas = datos.get("lineas") or []
            titulo = sanitizar_nombre_fichero(datos.get("titulo") or "subtitulos")

            def _fmt_srt(seg: float) -> str:
                seg = max(0.0, float(seg))
                h = int(seg // 3600)
                m = int((seg % 3600) // 60)
                s = int(seg % 60)
                ms = int(round((seg - int(seg)) * 1000))
                if ms >= 1000:
                    s += 1
                    ms -= 1000
                return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

            if not lineas and datos.get("clip_id"):
                ent = self._entrada_clip(str(datos["clip_id"]))
                if ent and ent.get("palabras"):
                    palabras = ent["palabras"]
                    for i in range(0, len(palabras), 4):
                        grp = palabras[i:i + 4]
                        txt = " ".join(str(w.get("w", "")).strip() for w in grp if w.get("w"))
                        if txt:
                            lineas.append({
                                "start": float(grp[0].get("s", 0.0)),
                                "end": float(grp[-1].get("e", grp[0].get("s", 0.0) + 1.0)),
                                "text": txt,
                            })

            if not lineas:
                return {"ok": False, "error": "No hay subtítulos disponibles para exportar. Transcribe el clip primero."}

            bloques = []
            for idx, ln in enumerate(lineas, 1):
                st = float(ln.get("start", ln.get("s", 0.0)))
                en = float(ln.get("end", ln.get("e", st + 1.5)))
                txt = str(ln.get("text", ln.get("texto", ""))).strip()
                if not txt:
                    continue
                if en <= st:
                    en = st + 0.8
                bloques.append(f"{idx}\n{_fmt_srt(st)} --> {_fmt_srt(en)}\n{txt}\n")

            if not bloques:
                return {"ok": False, "error": "Los subtítulos están vacíos."}

            srt_text = "\n".join(bloques)
            out_dir = Path(self._ctrl.cfg.work_dir) / "clips" / "srt"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / f"{titulo}.srt"
            out_path.write_text(srt_text, encoding="utf-8")
            return {"ok": True, "srt": srt_text, "ruta": str(out_path), "lineas": len(bloques)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ───────────────────────── Puentes que la interfaz necesita (clips, cola, cuota, hardware) ─────────────────────────
    _EDIT_META = ("titulo", "descripcion", "hashtags")
    _EDIT_RENDER = ("modo_encuadre", "titulo_pantalla", "mostrar_titulo_pantalla", "posicion_titulo", "tamano_titulo",
                    "color_titulo", "duracion_hud", "posicion_subtitulos", "tamano_subtitulos", "plantilla_subtitulos",
                    "color_subtitulos", "palabras_por_linea", "anti_content_id", "volumen_audio", "silenciar_audio",
                    "zoom", "velocidad", "filtro_color", "barra_progreso", "boost_audio", "texto")
    _cancelar_edicion: set = set()

    def _entrada_clip(self, clip_id: str):
        return next((e for e in self._ctrl.bib.listar() if e.get("id") == clip_id), None)

    def _fuente_de_clip(self, entrada: dict) -> Path | None:
        """Localiza el vídeo original del clip (fuente manual guardada o caché del pipeline)."""
        cands = []
        if entrada.get("ruta_fuente"):
            cands.append(Path(entrada["ruta_fuente"]))
        vid = str(entrada.get("video_id") or "")
        if vid:
            base = Path(self._ctrl.cfg.work_dir) / "cache" / vid
            cands += [base / f"{vid}.mp4", base / "video.mp4"]
            if base.is_dir():
                cands += sorted(base.glob("*.mp4"))
        return next((c for c in cands if c.is_file()), None)

    def guardar_estado_clip(self, clip_id: str, estado: str) -> dict:
        if not self._entrada_clip(str(clip_id)):
            return {"ok": False, "error": "Clip no encontrado."}
        if estado not in ("pendiente", "aprobado", "rechazado", "favorito", "normal", "publicado", "en_cola"):
            return {"ok": False, "error": f"Estado no válido: {estado}"}
        self._ctrl.bib.actualizar(str(clip_id), estado=estado)
        return {"ok": True}

    def guardar_feedback_clip(self, clip_id: str, feedback: dict) -> dict:
        if not isinstance(feedback, dict) or not self._entrada_clip(str(clip_id)):
            return {"ok": False, "error": "Clip o feedback inválido."}
        limpio = {
            "buenas": [str(x)[:80] for x in (feedback.get("buenas") or [])][:30],
            "malas": [str(x)[:80] for x in (feedback.get("malas") or [])][:30],
            "nota": str(feedback.get("nota") or "")[:2000],
            "fecha": str(feedback.get("fecha") or ""),
        }
        self._ctrl.bib.actualizar(str(clip_id), feedback=limpio)
        return {"ok": True}

    def cancelar_guardado_clip(self, clip_id: str) -> dict:
        self._cancelar_edicion.add(str(clip_id))
        return {"ok": True}

    def guardar_edicion_clip(self, clip_id: str, datos: dict) -> dict:
        """Mini-editor: guarda metadatos y, si cambió algo visual/sonoro, re-renderiza el clip desde el original."""
        clip_id = str(clip_id or "")
        if not isinstance(datos, dict):
            return {"ok": False, "error": "Datos de edición inválidos."}
        entrada = self._entrada_clip(clip_id)
        if not entrada:
            return {"ok": False, "error": "Clip no encontrado en la biblioteca."}
        bib = self._ctrl.bib
        self._cancelar_edicion.discard(clip_id)

        meta = {k: datos[k] for k in self._EDIT_META if k in datos}
        if "titulo" in meta:
            meta["titulo"] = str(meta["titulo"]).strip()[:200] or entrada.get("titulo", "")
        if "descripcion" in meta:
            meta["descripcion"] = str(meta["descripcion"])[:3000]
        extra = {k: datos[k] for k in self._EDIT_RENDER if k in datos}
        cambios_render = {k: v for k, v in extra.items() if entrada.get(k) != v and not (k == "texto" and not str(v).strip())}
        palabras_nuevas = [
            {"w": str(w.get("w", "")), "s": float(w.get("s", 0)), "e": float(w.get("e", 0))}
            for w in (datos.get("words") or []) if isinstance(w, dict) and str(w.get("w", "")).strip()
        ]
        if palabras_nuevas:
            cambios_render["words"] = True

        if not cambios_render:
            bib.actualizar(clip_id, **meta, **extra)
            return {"ok": True, "re_renderizado": False, "actualizado": {k: v for k, v in {**entrada, **meta, **extra}.items() if k in ("ruta", "miniatura")}}

        fuente = self._fuente_de_clip(entrada)
        if fuente is None:
            bib.actualizar(clip_id, **meta, **extra)
            return {"ok": False, "error": "No se encontró el vídeo original para re-renderizar (¿se limpió la caché?). Los textos sí se guardaron."}
        if not _RENDER_MUTEX.acquire(blocking=False):
            return {"ok": False, "error": "Hay otra exportación en curso. Espera a que termine."}
        try:
            from analyzer import Clip
            import editor
            ok_disco, msg_disco = verificar_espacio_disco(Path(self._ctrl.cfg.work_dir), min_mb=1200)
            if not ok_disco:
                return {"ok": False, "error": msg_disco}
            inicio = float(entrada.get("inicio_exacto", entrada.get("inicio", 0)))
            dur = max(1.0, float(entrada.get("duracion", 0) or 0))
            clip = Clip(start=inicio, end=inicio + dur, score=float(entrada.get("score", 10) or 10),
                        title=meta.get("titulo") or entrada.get("titulo", ""), hook=entrada.get("hook", ""), id=clip_id,
                        modo_encuadre=extra.get("modo_encuadre") or entrada.get("modo_encuadre", "auto"),
                        palabras=palabras_nuevas or None)
            clip.titulo_pantalla = str(extra.get("titulo_pantalla", entrada.get("titulo_pantalla", "")) or "")
            for k in ("mostrar_titulo_pantalla", "posicion_titulo", "tamano_titulo", "color_titulo", "duracion_hud",
                      "posicion_subtitulos", "tamano_subtitulos", "plantilla_subtitulos", "color_subtitulos",
                      "palabras_por_linea", "anti_content_id", "volumen_audio", "silenciar_audio"):
                v = extra.get(k, entrada.get(k))
                if v is not None:
                    setattr(clip, k, v)
            ruta_old = Path(entrada.get("ruta") or "")
            out_dir = ruta_old.parent if ruta_old.parent.is_dir() else Path(self._ctrl.cfg.work_dir) / "clips_manuales"
            transcript = {"segments": []}
            nuevo = editor.renderizar(video=fuente, clip=clip, transcript=transcript, out_dir=out_dir, cfg=self._ctrl.cfg,
                                      modo_encuadre=clip.modo_encuadre)
            if clip_id in self._cancelar_edicion:
                return {"ok": False, "error": "Guardado cancelado."}
            aplicar_efectos_inspector(
                Path(nuevo), dur,
                zoom=extra.get("zoom", entrada.get("zoom", 100)),
                barra=bool(extra.get("barra_progreso", entrada.get("barra_progreso", False))),
                boost=bool(extra.get("boost_audio", entrada.get("boost_audio", False))),
                velocidad=extra.get("velocidad", entrada.get("velocidad", 1.0)),
                filtro_color=extra.get("filtro_color", entrada.get("filtro_color", "original")),
            )
            mini = bib.thumbs / f"{clip_id}.jpg"
            try:
                ok_mini = editor.miniatura(Path(nuevo), mini)
            except Exception:
                ok_mini = False
            campos = {**meta, **extra, "ruta": str(nuevo)}
            if ok_mini:
                campos["miniatura"] = str(mini)
            bib.actualizar(clip_id, **campos)
            return {"ok": True, "re_renderizado": True,
                    "actualizado": {"ruta": str(nuevo), "miniatura": str(mini) if ok_mini else entrada.get("miniatura", "")}}
        except Exception as e:
            log.error("Error al re-renderizar clip %s: %s", clip_id, e, exc_info=True)
            return {"ok": False, "error": str(e)}
        finally:
            _RENDER_MUTEX.release()

    def recortar_clip_transcripcion(self, clip_id: str, nuevo_ini: float, nuevo_fin: float) -> dict:
        """Recorta un clip ya renderizado a [nuevo_ini, nuevo_fin] (segundos absolutos del vídeo original)."""
        import math
        entrada = self._entrada_clip(str(clip_id or ""))
        if not entrada:
            return {"ok": False, "error": "Clip no encontrado."}
        try:
            ini, fin = float(nuevo_ini), float(nuevo_fin)
        except (TypeError, ValueError):
            return {"ok": False, "error": "Tiempos inválidos."}
        if not (math.isfinite(ini) and math.isfinite(fin)) or fin - ini < 1.0:
            return {"ok": False, "error": "El recorte debe durar al menos 1 segundo."}
        ruta = Path(entrada.get("ruta") or "")
        if not ruta.is_file():
            return {"ok": False, "error": "El archivo del clip ya no existe en disco."}
        inicio_clip = float(entrada.get("inicio_exacto", entrada.get("inicio", 0)))
        dur_clip = float(entrada.get("duracion", 0) or 0)
        rel = max(0.0, ini - inicio_clip)
        dur_n = min(fin - ini, max(0.0, dur_clip - rel)) if dur_clip > 0 else fin - ini
        if dur_n < 1.0:
            return {"ok": False, "error": "El rango queda fuera de la duración del clip."}
        if not _RENDER_MUTEX.acquire(blocking=False):
            return {"ok": False, "error": "Hay otra exportación en curso. Espera a que termine."}
        try:
            import editor
            tmp = ruta.with_name(f"{ruta.stem}_trim_tmp.mp4")
            if not editor.recortar_clip_video(ruta, tmp, rel, dur_n):
                tmp.unlink(missing_ok=True)
                return {"ok": False, "error": "FFmpeg no pudo recortar el clip."}
            os.replace(tmp, ruta)
            nuevo_inicio = inicio_clip + rel
            self._ctrl.bib.actualizar(str(clip_id), inicio=round(nuevo_inicio), inicio_exacto=nuevo_inicio, duracion=round(dur_n, 1))
            try:
                editor.miniatura(ruta, self._ctrl.bib.thumbs / f"{clip_id}.jpg")
            except Exception:
                pass
            return {"ok": True, "inicio": round(nuevo_inicio), "duracion": round(dur_n, 1)}
        except Exception as e:
            log.error("Error al recortar clip: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}
        finally:
            _RENDER_MUTEX.release()

    # ── Cola de vídeos (delegan en el Controller) ──
    def agregar_video_cola(self, url: str, opciones: dict = None, mas_clips: bool = False, forzar: bool = False) -> dict:
        return self._ctrl.agregar_video_cola(url, opciones, bool(mas_clips), bool(forzar))

    def pausar_cola_videos(self, pausar: bool) -> dict:
        return self._ctrl.pausar_cola_videos(bool(pausar))

    def quitar_video_cola(self, vid: str) -> dict:
        return {"ok": bool(self._ctrl.quitar_video_cola(str(vid)))}

    def limpiar_cola_videos(self) -> dict:
        return {"ok": bool(self._ctrl.limpiar_cola_videos())}

    # ── Cuota diaria, modo pruebas ──
    def set_limite_diario_clips(self, limite: int, pausar: bool = True) -> dict:
        try:
            lim = max(0, int(limite))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Límite inválido."}
        self._ctrl.guardar_config({"LIMITE_DIARIO_CLIPS": str(lim), "PAUSAR_AL_LIMITE": "true" if pausar else "false"})
        return {"ok": True, "limite": lim, "pausar": bool(pausar)}

    def reiniciar_cuota_hoy(self) -> dict:
        return self._ctrl.reiniciar_stats_hoy()

    def toggle_modo_pruebas_subida(self, activo: bool) -> dict:
        self._ctrl.guardar_config({"BLOQUEAR_SUBIDAS": "true" if activo else "false"})
        return {"ok": True, "bloqueado": bool(activo)}

    # ── Hardware y capacidad ──
    def obtener_info_sistema(self) -> dict:
        try:
            from hardware import obtener_info_ram
            return {"ok": True, "info": obtener_info_ram()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def aplicar_perfil_capacidad(self, perfil_id: str) -> dict:
        from hardware import PERFILES_CAPACIDAD
        from config import actualizar_env_multiple
        perfil = PERFILES_CAPACIDAD.get(str(perfil_id))
        if not perfil:
            return {"ok": False, "error": f"Perfil desconocido: {perfil_id}"}
        self._ctrl.cfg.perfil_hardware = str(perfil_id)
        for k in ("max_hilos_ffmpeg", "whisper_model", "whisper_compute", "whisper_beam_size", "liberar_memoria_whisper"):
            if k in perfil and hasattr(self._ctrl.cfg, k):
                try:
                    setattr(self._ctrl.cfg, k, perfil[k])
                except Exception:
                    pass
        try:
            actualizar_env_multiple({
                "PERFIL_HARDWARE": str(perfil_id),
                "WHISPER_MODEL": str(perfil.get("whisper_model", "base")),
                "WHISPER_BEAM_SIZE": str(perfil.get("whisper_beam_size", 1)),
                "LIBERAR_MEMORIA_WHISPER": "true" if perfil.get("liberar_memoria_whisper") else "false",
                "MAX_HILOS_FFMPEG": str(perfil.get("max_hilos_ffmpeg", 0)),
            })
        except Exception:
            pass
        return {"ok": True, "perfil": perfil}

    def configurar_slots_elasticos(self, slots_videos=None, slots_streams=None) -> dict:
        from hardware import calcular_slots_elasticos, obtener_info_ram
        from config import actualizar_env_multiple
        try:
            perfil = getattr(self._ctrl.cfg, "perfil_hardware", None)
            if not perfil or perfil == "auto":
                try:
                    perfil = obtener_info_ram().get("perfil_recomendado") or "estandar_8gb"
                except Exception:
                    perfil = "estandar_8gb"
            res = calcular_slots_elasticos(perfil, slots_videos, slots_streams)
            if slots_videos is not None or slots_streams is not None:
                self._ctrl.cfg.slots_videos_activos = int(res["slots_videos"])
                self._ctrl.cfg.slots_streams_activos = int(res["slots_streams"])
                try:
                    actualizar_env_multiple({
                        "SLOTS_VIDEOS_ACTIVOS": str(res["slots_videos"]),
                        "SLOTS_STREAMS_ACTIVOS": str(res["slots_streams"]),
                    })
                except Exception:
                    pass
            return {"ok": True, **res}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ── Directos: alias que la interfaz busca primero ──
    def verificar_directo_en_vivo(self, url: str) -> dict:
        return self.verificar_stream_vivo(url)

    def detener_directo_en_vivo(self, url: str = "", slot_id=None) -> dict:
        return self.detener_stream_vivo(url, slot_id=slot_id)

    def get_estados_todos_streams(self) -> list:
        try:
            import live_stream_manager
            estados = live_stream_manager.estados_todos_los_streams()
            if estados:
                return estados
            st = self.get_estado_stream_vivo()
            return [st] if st and (st.get("activo") or st.get("finalizado")) else []
        except Exception:
            return []

    def descartar_slot_stream(self, slot_id=None) -> dict:
        try:
            import live_stream_manager
            return live_stream_manager.descartar_sesion_slot(slot_id)
        except Exception:
            return {"ok": False}

    # ── Descarga de una URL para el editor manual (sin pasar por el pipeline de IA) ──
    _descargas_manual: dict = {}
    _descarga_manual_lock = threading.Lock()

    @require_license
    def iniciar_descarga_manual(self, url: str, calidad: str = "1080p") -> dict:
        """Descarga un vídeo (YouTube/Twitch/Kick/…) en la calidad elegida a descargas manuales para editarlo a mano."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        import uuid
        u = str(url or "").strip().strip('"').strip("'")
        if not re.match(r"^https?://[^\s]+$", u, re.IGNORECASE):
            return {"ok": False, "error": "Pega un enlace válido que empiece por http:// o https://"}
        with self._descarga_manual_lock:
            if any(j["estado"] == "descargando" for j in self._descargas_manual.values()):
                return {"ok": False, "error": "Ya hay una descarga en curso. Espera a que termine o cancélala."}
            out_dir = Path(self._ctrl.cfg.work_dir) / "descargas_manual"
            ok_disco, msg = verificar_espacio_disco(Path(self._ctrl.cfg.work_dir), min_mb=1500)
            if not ok_disco:
                return {"ok": False, "error": msg}
            job_id = uuid.uuid4().hex[:8]
            stop = threading.Event()
            job = {"estado": "descargando", "pct": 0, "texto": "Preparando…", "ruta": "", "error": "", "stop": stop}
            self._descargas_manual[job_id] = job

        def tarea():
            try:
                import downloader
                try:
                    info = downloader.info_video(u) or {}
                except Exception:
                    info = {}
                if not info.get("en_vivo"):
                    try:
                        import live_stream_manager as _lsm
                        plat_u = _lsm.detectar_plataforma(u)
                        if plat_u in ("twitch", "kick", "youtube", "tiktok") and not _lsm.es_url_video_grabado(u):
                            info_live = _lsm.obtener_info_stream(u) or {}
                            if info_live.get("en_vivo"):
                                info = info_live
                    except Exception:
                        pass
                if info.get("en_vivo"):
                    job.update(
                        estado="en_vivo",
                        url=u,
                        texto="Directo en vivo detectado · Listo para grabar con DVR CapCut",
                        info_live={
                            "canal": info.get("canal") or "",
                            "titulo": info.get("titulo") or "",
                            "plataforma": info.get("plataforma") or "",
                        },
                    )
                    return

                def prog(pct, txt):
                    job["pct"], job["texto"] = int(pct), str(txt)
                cal_norm = str(calidad or "1080p").strip().lower()
                vid_id_dl = str(info.get("id") or "").strip() or downloader.obtener_id(u)
                out_dir.mkdir(parents=True, exist_ok=True)
                suf_cal = "" if cal_norm in ("1080p", "") else f"_{cal_norm}"
                ruta = out_dir / f"{vid_id_dl}{suf_cal}.mp4" if vid_id_dl else None
                if ruta and ruta.is_file() and ruta.stat().st_size > 100_000:
                    job["pct"], job["texto"] = 99, "Reutilizando descarga existente (0s)..."
                else:
                    pipe_cache = (Path(self._ctrl.cfg.work_dir) / "cache" / vid_id_dl / f"{vid_id_dl}.mp4") if (vid_id_dl and cal_norm in ("1080p", "")) else None
                    if pipe_cache and pipe_cache.is_file() and pipe_cache.stat().st_size > 100_000:
                        job["pct"], job["texto"] = 95, "Copiando desde caché local (sin re-descargar)..."
                        shutil.copy2(pipe_cache, ruta)
                    else:
                        dl_res = downloader.descargar_video(u, out_dir, stop, prog_cb=prog, calidad=cal_norm)
                        if ruta and Path(dl_res) != ruta and Path(dl_res).is_file():
                            try:
                                os.replace(str(dl_res), str(ruta))
                            except Exception:
                                ruta = Path(dl_res)
                        else:
                            ruta = Path(dl_res)
                if not Path(ruta).is_file() or Path(ruta).stat().st_size == 0:
                    raise RuntimeError("La descarga terminó pero el archivo está vacío.")
                tit_v = str(info.get("titulo") or info.get("title") or "")
                can_v = str(info.get("canal") or info.get("uploader") or "")
                ava_v = str(info.get("avatar") or (f"https://unavatar.io/youtube/{can_v.lstrip('@').strip()}" if can_v else ""))
                min_v = str(info.get("miniatura") or info.get("thumbnail") or "")
                dur_v = int(info.get("duracion") or info.get("duration") or 0)
                try:
                    Path(ruta).with_suffix(".meta.json").write_text(
                        json.dumps({
                            "id": Path(ruta).stem,
                            "url": u,
                            "titulo": tit_v,
                            "canal": can_v,
                            "avatar": ava_v,
                            "miniatura": min_v,
                            "duracion": dur_v,
                        }, ensure_ascii=False, indent=2),
                        encoding="utf-8"
                    )
                except Exception:
                    pass
                job.update(
                    estado="listo",
                    pct=100,
                    texto="Descarga completa",
                    ruta=str(ruta),
                    titulo=tit_v,
                    canal=can_v,
                    avatar=ava_v,
                    miniatura=min_v,
                    duracion=dur_v,
                    url=u,
                )
            except Exception as e:  # incluye Cancelado
                cancelado = stop.is_set() or e.__class__.__name__ == "Cancelado"
                job.update(estado="cancelado" if cancelado else "error",
                           error="" if cancelado else (str(e) or e.__class__.__name__)[:400],
                           texto="Cancelado" if cancelado else "Error")
                if not cancelado:
                    log.warning("Descarga manual falló: %s", e)
        threading.Thread(target=tarea, daemon=True, name=f"descarga_manual_{job_id}").start()
        return {"ok": True, "job_id": job_id}

    def estado_descarga_manual(self, job_id: str) -> dict:
        j = self._descargas_manual.get(str(job_id))
        if not j:
            return {"ok": False, "error": "Descarga desconocida."}
        return {"ok": True, **{k: v for k, v in j.items() if k != "stop"}}

    def cancelar_descarga_manual(self, job_id: str) -> dict:
        j = self._descargas_manual.get(str(job_id))
        if j:
            j["stop"].set()
        return {"ok": bool(j)}
    def cancelar_render_manual(self) -> dict:
        """Cancela la exportación manual en curso: marca tokens por trabajo, mata FFmpeg y libera el bloqueo."""
        activo = _RENDER_MUTEX.locked()
        with _RENDER_STATE_LOCK:
            _CANCELAR_RENDER.set()
            for ev in list(_RENDER_ACTIVE_TOKENS):
                ev.set()
        limpiar_procesos_ffmpeg()
        log.info("Cancelación de render manual solicitada (render activo: %s)", activo)
        return {"ok": True, "estaba_activo": activo}

    def estado_render_manual(self) -> dict:
        """Permite a la interfaz resincronizarse (p. ej. si perdió el estado)."""
        return {"ok": True, "en_curso": _RENDER_MUTEX.locked()}

    def obtener_log_reciente(self, lineas: int = 200) -> dict:
        """Últimas líneas del log persistente (para diagnosticar fallos tras reiniciar)."""
        try:
            arch = (_LOG_DIR or (Path(self._ctrl.cfg.work_dir) / "logs")) / "thunderclips.log"
            if not arch.is_file():
                return {"ok": True, "texto": "", "ruta": str(arch)}
            n = max(10, min(int(lineas), 2000))
            with open(arch, "r", encoding="utf-8", errors="replace") as f:
                texto = "".join(f.readlines()[-n:])
            return {"ok": True, "texto": texto, "ruta": str(arch)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def abrir_carpeta_logs(self) -> dict:
        try:
            d = _LOG_DIR or (Path(self._ctrl.cfg.work_dir) / "logs")
            d.mkdir(parents=True, exist_ok=True)
            os.startfile(str(d))  # noqa: S606 (Windows)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def obtener_portapapeles(self) -> str:
        """Lee el portapapeles nativo de Windows sin diálogos de permiso del navegador.
        Declara tipos ctypes de 64 bits (sin ellos el handle se trunca y la lectura falla siempre)."""
        if not sys.platform.startswith("win"):
            return ""
        try:
            import ctypes
            from ctypes import wintypes
            CF_UNICODETEXT = 13
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            user32.OpenClipboard.argtypes = [wintypes.HWND]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.GetClipboardData.argtypes = [wintypes.UINT]
            user32.GetClipboardData.restype = wintypes.HANDLE
            user32.CloseClipboard.restype = wintypes.BOOL
            kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
            kernel32.GlobalUnlock.restype = wintypes.BOOL
            abierto = False
            for _ in range(8):  # otro programa puede tenerlo abierto un instante
                if user32.OpenClipboard(None):
                    abierto = True
                    break
                time.sleep(0.03)
            if not abierto:
                return ""
            try:
                h_clip = user32.GetClipboardData(CF_UNICODETEXT)
                if not h_clip:
                    return ""
                p_text = kernel32.GlobalLock(h_clip)
                if not p_text:
                    return ""
                try:
                    return ctypes.wstring_at(p_text) or ""
                finally:
                    kernel32.GlobalUnlock(h_clip)
            finally:
                user32.CloseClipboard()
        except Exception as e:
            log.warning("Fallo al leer portapapeles nativo: %s", e)
            return ""
    def guardar_colas_slots(self, colas: dict) -> dict:
        """Guarda en disco las colas de todos los slots para que persistan al salir."""
        try:
            wdir = Path(self._ctrl.cfg.work_dir) if (self._ctrl and getattr(self._ctrl, "cfg", None)) else (BASE_DIR / "workspace")
            ruta = wdir / "colas_slots.json"
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_text(json.dumps(colas or {}, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"ok": True}
        except Exception as e:
            log.warning("Error al guardar colas de slots: %s", e)
            return {"ok": False, "error": str(e)}

    def cargar_colas_slots(self) -> dict:
        """Carga las colas de slots guardadas al iniciar la aplicacion."""
        try:
            wdir = Path(self._ctrl.cfg.work_dir) if (self._ctrl and getattr(self._ctrl, "cfg", None)) else (BASE_DIR / "workspace")
            ruta = wdir / "colas_slots.json"
            if ruta.exists():
                datos = json.loads(ruta.read_text(encoding="utf-8"))
                return {"ok": True, "colas": datos}
        except Exception as e:
            log.warning("Error al cargar colas de slots: %s", e)
        return {"ok": True, "colas": {}}

    # ──────────────────────────────────────────────────────────
    # MÓDULO DE DIRECTOS EN VIVO (YOUTUBE, TWITCH, KICK, TIKTOK)
    # ──────────────────────────────────────────────────────────

    def verificar_stream_vivo(self, url: str) -> dict:
        """Obtiene información del directo, canal, miniatura y estado de emisión."""
        try:
            import live_stream_manager
            info = live_stream_manager.obtener_info_stream(url)
            return info
        except Exception as e:
            log.error("Error al verificar directo en vivo %s: %s", url, e)
            return {"ok": False, "mensaje": str(e)}

    def iniciar_espera_lacasa(self, url: str, opciones: dict = None) -> dict:
        """Deja armada La Casa de Alofoke en espera automática y arranca apenas comience la emisión en vivo."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        ok_gem, msg_gem = self._validar_gemini_para_ia()
        if not ok_gem:
            return {"ok": False, "mensaje": msg_gem}
        u = str(url or "").strip() or "https://youtu.be/Dxi1CRQMQZo"
        opts = dict(opciones or {})
        opts["modo_reality"] = True
        opts["modo_directo"] = "alofoke"
        opts["permitir_gamer"] = False
        if opts.get("framing_mode") in ("gamer", "streamer_pro"):
            opts["framing_mode"] = "auto"
        self.detener_espera_lacasa()
        stop_ev = threading.Event()
        with self._lacasa_wait_lock:
            self._lacasa_wait_stop = stop_ev
            self._lacasa_wait_opts = dict(opts)
            self._lacasa_wait_state = {
                "activo": True,
                "url": u,
                "mensaje": "En espera programada · comprobará cada 40s hasta que comience el vivo",
                "ultimo_check": int(time.time()),
                "proximo_check_s": 40,
            }

        def _vigilar_auto_inicio():
            import live_stream_manager as _lsm
            intervalo_s = 40
            log.info("[LaCasaAutoStart] Espera armada para %s (polling cada %ds)", u, intervalo_s)
            while not stop_ev.is_set():
                try:
                    info = _lsm.obtener_info_stream(u)
                    if stop_ev.is_set():
                        break
                    if isinstance(info, dict) and info.get("en_vivo"):
                        # Elegir slot disponible sin pisar otros directos
                        try:
                            est_list = self.get_estados_todos_streams() or []
                        except Exception:
                            est_list = []
                        ocupados = {
                            int(s["slot_id"])
                            for s in est_list
                            if isinstance(s, dict) and s.get("activo") and s.get("slot_id") is not None
                        }
                        max_sl = max(1, int(getattr(self._ctrl.cfg, "slots_streams_activos", 1) or 1), 3)
                        slot_libre = next((idx for idx in range(1, max_sl + 1) if idx not in ocupados), None)
                        if slot_libre is None:
                            with self._lacasa_wait_lock:
                                self._lacasa_wait_state["mensaje"] = "Emisión EN VIVO detectada, esperando slot de Directo libre..."
                                self._lacasa_wait_state["proximo_check_s"] = 15
                        else:
                            lanzar_opts = dict(opts)
                            lanzar_opts["slot_id"] = slot_libre
                            res_st = self.iniciar_stream_vivo(u, lanzar_opts)
                            if isinstance(res_st, dict) and res_st.get("ok"):
                                with self._lacasa_wait_lock:
                                    self._lacasa_wait_state.update({
                                        "activo": False,
                                        "mensaje": f"Auto-iniciado en Directo #{slot_libre}",
                                        "proximo_check_s": 0,
                                    })
                                    self._lacasa_wait_stop = None
                                if EVENTOS_QUEUE is not None:
                                    EVENTOS_QUEUE.put(("toast", f"La Casa de Alofoke entró EN VIVO: iniciando captura 24/7 en Directo #{slot_libre}.", "success"))
                                    EVENTOS_QUEUE.put(("lacasa_autostart_iniciado", {"ok": True, "url": u, "slot_id": slot_libre}))
                                log.info("[LaCasaAutoStart] Emisión EN VIVO detectada -> auto-iniciada en slot %d", slot_libre)
                                return
                    else:
                        msg_wait = (info or {}).get("mensaje") or "Esperando inicio oficial de transmisión en vivo..."
                        with self._lacasa_wait_lock:
                            if self._lacasa_wait_state.get("activo"):
                                self._lacasa_wait_state["mensaje"] = str(msg_wait)[:140]
                                self._lacasa_wait_state["ultimo_check"] = int(time.time())
                except Exception as e_wait:
                    log.debug("[LaCasaAutoStart] Reintentará tras error temporal: %s", e_wait)

                wait_rem = intervalo_s
                while wait_rem > 0 and not stop_ev.is_set():
                    with self._lacasa_wait_lock:
                        if self._lacasa_wait_state.get("activo"):
                            self._lacasa_wait_state["proximo_check_s"] = wait_rem
                    stop_ev.wait(1.0)
                    wait_rem -= 1
            log.info("[LaCasaAutoStart] Vigilancia en espera detenida para %s", u)

        t = threading.Thread(target=_vigilar_auto_inicio, daemon=True, name="LaCasaAutoStart")
        with self._lacasa_wait_lock:
            self._lacasa_wait_thread = t
        t.start()
        return {"ok": True, "en_espera": True, "url": u, "mensaje": "Auto-inicio 24/7 armado: arrancará apenas empiece el vivo."}

    def detener_espera_lacasa(self) -> dict:
        """Cancela la vigilancia automática en espera de La Casa."""
        with self._lacasa_wait_lock:
            if self._lacasa_wait_stop is not None:
                self._lacasa_wait_stop.set()
            self._lacasa_wait_stop = None
            self._lacasa_wait_state.update({
                "activo": False,
                "mensaje": "",
                "proximo_check_s": 0,
            })
        return {"ok": True}

    def estado_espera_lacasa(self) -> dict:
        """Devuelve el estado actual de la espera automática de La Casa."""
        with self._lacasa_wait_lock:
            return dict(self._lacasa_wait_state)

    @require_license
    def iniciar_stream_vivo(self, url: str, opciones: dict = None) -> dict:
        """Inicia la grabación en caliente continua y el pipeline de análisis viral."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        try:
            import live_stream_manager
            opts = dict(opciones or {})
            es_lc_req = bool(opts.get("modo_reality") or opts.get("modo_directo") == "alofoke" or "lacasadealofoke" in str(url or "").lower())
            if es_lc_req:
                try:
                    import manual_live_dvr
                    s_pre = manual_live_dvr.obtener_sesion_dvr("lacasa_manual_30m")
                    if s_pre and s_pre.activo:
                        s_pre.detener_y_consolidar()
                except Exception:
                    pass
            res = live_stream_manager.iniciar_grabacion_en_vivo(
                url=url,
                opciones=opts,
                work_dir=Path(self._ctrl.cfg.work_dir),
                cfg=self._ctrl.cfg,
            )
            return res
        except Exception as e:
            log.error("Error al iniciar grabación en vivo: %s", e)
            return {"ok": False, "mensaje": str(e)}

    def detener_stream_vivo(self, url: str = "", slot_id=None) -> dict:
        """Detiene ordenadamente la captura del directo en vivo."""
        try:
            import live_stream_manager
            return live_stream_manager.detener_grabacion_en_vivo(url, slot_id=slot_id)
        except Exception as e:
            log.error("Error al detener directo en vivo: %s", e)
            return {"ok": False, "mensaje": str(e)}

    def pausar_stream_vivo(self, url: str = "", pausar: bool = True, slot_id=None) -> dict:
        """Pausa o reanuda el análisis IA de un directo en vivo sin cortar la sesión."""
        try:
            import live_stream_manager
            return live_stream_manager.pausar_grabacion_en_vivo(url, pausar=bool(pausar), slot_id=slot_id)
        except Exception as e:
            log.error("Error al pausar directo en vivo: %s", e)
            return {"ok": False, "mensaje": str(e)}

    def actualizar_opciones_stream_vivo(self, url: str = "", opciones: dict = None, slot_id=None) -> dict:
        """Actualiza opciones de encuadre, modo IA o auto-cola de un slot de directo activo."""
        try:
            import live_stream_manager
            return live_stream_manager.actualizar_opciones_stream_vivo(url, opciones or {}, slot_id=slot_id)
        except Exception as e:
            log.error("Error al actualizar opciones del directo en vivo: %s", e)
            return {"ok": False, "mensaje": str(e)}

    @require_license
    def clip_fuego_stream_vivo(self, url: str = "", slot_id=None, segundos: int = 60) -> dict:
        """Dispara la extracción inmediata de los últimos N segundos del directo en curso."""
        try:
            import live_stream_manager
            return live_stream_manager.disparar_clip_fuego_en_vivo(url, slot_id=slot_id, segundos=segundos)
        except Exception as e:
            log.error("Error al disparar Clip Fuego en directo: %s", e)
            return {"ok": False, "mensaje": str(e)}

    def get_estado_stream_vivo(self) -> dict:
        """Devuelve las métricas en tiempo real de la transmisión."""
        try:
            import live_stream_manager
            return live_stream_manager.estado_stream_en_vivo()
        except Exception as e:
            return {
                "activo": False,
                "finalizado": False,
                "tiempo_str": "00:00:00",
                "bloque_actual": 0,
                "bloques_procesados": 0,
                "clips_generados": 0,
                "resumen": {},
            }

    @staticmethod
    def _enriquecer_media_dvr(res: dict) -> dict:
        """Agrega URL HTTP 206 local y metadatos de reproductor a respuestas DVR de Recorte Manual."""
        if not isinstance(res, dict) or not res.get("ok") or not res.get("ruta"):
            return res
        import urllib.parse
        p = Path(res["ruta"])
        out = dict(res)
        if p.is_file():
            out["ruta"] = str(p.resolve())
            out["nombre"] = p.stem
            out["stream_url"] = f"/api/stream_media?path={urllib.parse.quote(out['ruta'])}&t={int(time.time() * 1000)}"
        return out

    @require_license
    def obtener_waveform_video(self, datos: dict) -> dict:
        """Extrae envolvente de audio normalizada para mostrar picos en el carrete estilo CapCut."""
        try:
            import manual_live_dvr
            if not isinstance(datos, dict):
                return {"ok": False, "peaks": []}
            vp = Path(str(datos.get("video_path") or ""))
            if not vp.is_file():
                return {"ok": False, "peaks": []}
            bins = int(datos.get("bins") or 240)
            cache_dir = Path(self._ctrl.cfg.work_dir) / "cache" / "manual_wave"
            peaks = manual_live_dvr.extraer_waveform(vp, cache_dir=cache_dir, num_bins=bins)
            return {"ok": True, "peaks": peaks}
        except Exception as e:
            log.debug("obtener_waveform_video omitido: %s", e)
            return {"ok": False, "peaks": []}

    @require_license
    def iniciar_dvr_manual(self, datos: dict) -> dict:
        """Inicia la grabación DVR continua de un directo dentro de un proyecto de Recorte Manual."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        try:
            import manual_live_dvr
            if not isinstance(datos, dict):
                return {"ok": False, "error": "Datos inválidos."}
            url = str(datos.get("url") or "").strip()
            proyecto_id = str(datos.get("proyecto_id") or "").strip()
            ventana_mins = int(datos.get("ventana_mins", 30) or 0)
            if not url:
                return {"ok": False, "error": "Ingresa una URL de directo válida."}
            ok_disco, msg = verificar_espacio_disco(Path(self._ctrl.cfg.work_dir), min_mb=1500)
            if not ok_disco:
                return {"ok": False, "error": msg}
            return manual_live_dvr.iniciar_dvr_manual(
                proyecto_id=proyecto_id,
                url=url,
                work_dir=Path(self._ctrl.cfg.work_dir),
                cfg=self._ctrl.cfg,
                ventana_mins=ventana_mins,
            )
        except Exception as e:
            log.error("Error al iniciar DVR manual: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def estado_dvr_manual(self, proyecto_id: str = "") -> dict:
        """Devuelve estado en tiempo real del DVR del proyecto manual."""
        try:
            import manual_live_dvr
            return manual_live_dvr.estado_dvr_manual(str(proyecto_id or ""))
        except Exception as e:
            return {"ok": False, "activo": False, "error": str(e)}

    @require_license
    def marcar_dvr_manual(self, datos: dict) -> dict:
        """Clava un marcador Hype con timestamp exacto en la sesión DVR activa."""
        try:
            import manual_live_dvr
            pid = str((datos or {}).get("proyecto_id") or "")
            etiqueta = str((datos or {}).get("etiqueta") or "")
            s = manual_live_dvr.obtener_sesion_dvr(pid)
            if not s or not s.activo:
                return {"ok": False, "error": "No hay una grabación DVR activa."}
            return s.marcar_momento(etiqueta=etiqueta)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @require_license
    def clip_rapido_dvr_manual(self, datos: dict) -> dict:
        """Compila el buffer DVR en <1s con margen amplio y devuelve rango A->B sin detener la grabación."""
        try:
            import manual_live_dvr
            d = datos if isinstance(datos, dict) else {}
            pid = str(d.get("proyecto_id") or "")
            dur_s = float(d.get("duracion_s", 120) or 120)
            s = manual_live_dvr.obtener_sesion_dvr(pid)
            if not s:
                return {"ok": False, "error": "No se encontró sesión DVR para este proyecto."}
            return self._enriquecer_media_dvr(s.clip_rapido_con_margen(duracion_s=dur_s))
        except Exception as e:
            log.error("Error en clip rápido DVR manual: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    @require_license
    def refrescar_visor_dvr_manual(self, datos: dict) -> dict:
        """Compila el buffer DVR acumulado hasta ahora para navegarlo en el timeline CapCut mientras sigue grabando."""
        try:
            import manual_live_dvr
            pid = str((datos or {}).get("proyecto_id") or "")
            s = manual_live_dvr.obtener_sesion_dvr(pid)
            if not s:
                return {"ok": False, "error": "No se encontró sesión DVR para este proyecto."}
            return self._enriquecer_media_dvr(s.compilar_buffer_mp4(ultimos_seg=None))
        except Exception as e:
            log.error("Error al refrescar visor DVR manual: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def _buscar_sesion_lacasa_activa(self):
        """Devuelve la LiveStreamSession activa de La Casa de Alofoke si está en marcha."""
        try:
            import live_stream_manager as _lsm
            with _lsm._SESION_LOCK:
                cands = list(_lsm._SESIONES_ACTIVAS.values()) + list(_lsm._SESIONES_POR_SLOT.values())
                if _lsm._SESION_ACTIVA:
                    cands.append(_lsm._SESION_ACTIVA)
                for s in cands:
                    if not s or not getattr(s, "activo", False):
                        continue
                    es_lc, _, _ = s._meta_lacasa_live()
                    if es_lc or getattr(s, "modo_reality", False) or getattr(s, "modo_directo", "") == "alofoke":
                        return s
        except Exception:
            pass
        return None

    def estado_buffer_lacasa(self) -> dict:
        """Devuelve cuánto material crudo de los últimos 30m hay grabado en La Casa (reutilizando Clipeo 24/7 o Pre-grabación)."""
        cfg = self._ctrl.cfg
        lim_def = int(getattr(cfg, "lacasa_buffer_mins", 30) or 30)
        s_live = self._buscar_sesion_lacasa_activa()
        if s_live is not None:
            st = s_live.estado_buffer_crudo()
            st["reutilizando_clipeo"] = True
            return st
        try:
            import manual_live_dvr
            s_dvr = manual_live_dvr.obtener_sesion_dvr("lacasa_manual_30m")
            if s_dvr is not None:
                st_d = s_dvr.get_estado()
                dur_b = float(st_d.get("buffer_duracion_s") or 0.0)
                return {
                    "ok": True,
                    "activo": bool(st_d.get("activo")),
                    "fuente": "pregrabacion",
                    "clipeo_activo": False,
                    "pregrabando": bool(st_d.get("activo")),
                    "grabado_s": dur_b,
                    "grabado_str": st_d.get("buffer_str") or "00:00:00",
                    "limite_mins": int(st_d.get("ventana_mins") or lim_def),
                    "peso_mb": float(st_d.get("peso_disco_mb") or 0.0),
                    "segmentos": int(st_d.get("segmentos") or 0),
                    "listo_editar": dur_b >= 5.0,
                    "marcadores": list(st_d.get("marcadores") or []),
                    "estado_conexion": st_d.get("estado_conexion") or "inactivo",
                    "ultimo_error": st_d.get("ultimo_error") or "",
                    "es_lacasa": True,
                    "dia": str(getattr(cfg, "lacasa_dia", "") or ""),
                }
        except Exception:
            pass
        return {
            "ok": True,
            "activo": False,
            "fuente": "ninguna",
            "clipeo_activo": False,
            "pregrabando": False,
            "grabado_s": 0.0,
            "grabado_str": "00:00:00",
            "limite_mins": lim_def,
            "peso_mb": 0.0,
            "segmentos": 0,
            "listo_editar": False,
            "marcadores": [],
            "es_lacasa": True,
            "dia": str(getattr(cfg, "lacasa_dia", "") or ""),
        }

    @require_license
    def iniciar_pregrabacion_lacasa(self, url: str = "", ventana_mins: int | None = None) -> dict:
        """Inicia la pre-grabación cruda (últimos 30m sin gastar Gemini) para editar manualmente en La Casa."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        s_live = self._buscar_sesion_lacasa_activa()
        if s_live is not None:
            return {
                "ok": True,
                "reutilizando_clipeo": True,
                "estado": s_live.estado_buffer_crudo(),
                "mensaje": "El Clipeo 24/7 ya está activo y reteniendo los últimos 30 minutos automáticamente.",
            }
        cfg = self._ctrl.cfg
        u = str(url or "").strip() or getattr(cfg, "lacasa_url", "https://youtu.be/Dxi1CRQMQZo")
        win_m = int(ventana_mins or getattr(cfg, "lacasa_buffer_mins", 30) or 30)
        res = self.iniciar_dvr_manual({
            "proyecto_id": "lacasa_manual_30m",
            "url": u,
            "ventana_mins": win_m,
        })
        if res.get("ok"):
            res["estado_buffer"] = self.estado_buffer_lacasa()
        return res

    def detener_pregrabacion_lacasa(self) -> dict:
        """Detiene la pre-grabación cruda de La Casa y consolida el MP4 grabado si hay material."""
        try:
            import manual_live_dvr
            s = manual_live_dvr.obtener_sesion_dvr("lacasa_manual_30m")
            if not s:
                return {"ok": True, "mensaje": "No había pre-grabación activa en La Casa."}
            res = self._enriquecer_media_dvr(s.detener_y_consolidar())
            return res
        except Exception as e:
            log.error("Error deteniendo pre-grabación La Casa: %s", e)
            return {"ok": False, "error": str(e)}

    @require_license
    def marcar_pin_lacasa(self, etiqueta: str = "") -> dict:
        """Clava un pin Hype temporal sobre el buffer activo de La Casa (Clipeo 24/7 o Pre-grabación)."""
        s_live = self._buscar_sesion_lacasa_activa()
        if s_live is not None:
            return s_live.marcar_pin_hype(etiqueta=etiqueta)
        try:
            import manual_live_dvr
            s_dvr = manual_live_dvr.obtener_sesion_dvr("lacasa_manual_30m")
            if s_dvr and s_dvr.activo:
                return s_dvr.marcar_momento(etiqueta=etiqueta)
        except Exception:
            pass
        return {
            "ok": False,
            "sin_grabacion": True,
            "error": "Activa primero Pre-grabación 30m o Clipeo 24/7 para poder marcar momentos.",
        }

    @require_license
    def preparar_editor_lacasa_30m(self, minutos: float | None = None) -> dict:
        """Compila la última media hora cruda de La Casa (de Clipeo 24/7 o Pre-grabación) para abrirla en el Editor Manual."""
        blk = self._error_si_update_obligatorio()
        if blk:
            return blk
        cfg = self._ctrl.cfg
        mins_req = float(minutos or getattr(cfg, "lacasa_buffer_mins", 30) or 30)
        s_live = self._buscar_sesion_lacasa_activa()
        if s_live is not None:
            res = s_live.compilar_ultimos_minutos(minutos=mins_req)
            if res.get("ok"):
                enr = self._enriquecer_media_dvr(res)
                enr["nombre"] = "La Casa · Últimos 30 min"
                return enr
            return res
        try:
            import manual_live_dvr
            s_dvr = manual_live_dvr.obtener_sesion_dvr("lacasa_manual_30m")
            if s_dvr is not None:
                st_d = s_dvr.get_estado()
                dur_b = float(st_d.get("buffer_duracion_s") or 0.0)
                if dur_b < 5.0:
                    return {
                        "ok": False,
                        "sin_grabacion": True,
                        "grabado_s": dur_b,
                        "error": f"Solo hay {dur_b:.0f}s grabados aún. Espera unos segundos más para editar.",
                    }
                res_d = s_dvr.compilar_buffer_mp4(ultimos_seg=mins_req * 60.0)
                if res_d.get("ok"):
                    enr = self._enriquecer_media_dvr(res_d)
                    enr["fuente"] = "pregrabacion"
                    enr["es_lacasa"] = True
                    enr["dia"] = str(getattr(cfg, "lacasa_dia", "") or "")
                    enr["nombre"] = "La Casa · Pre-grabación 30m"
                    return enr
                return res_d
        except Exception as e:
            return {"ok": False, "error": str(e)}
        return {
            "ok": False,
            "sin_grabacion": True,
            "grabado_s": 0.0,
            "error": "No hay grabación activa de La Casa. Activa primero 'Pre-grabar 30m' o inicia el Clipeo 24/7.",
        }

    @require_license
    def detener_dvr_manual(self, datos: dict) -> dict:
        """Detiene el DVR en vivo y consolida todo el buffer grabado como MP4 permanente del proyecto."""
        try:
            import manual_live_dvr
            pid = str((datos or {}).get("proyecto_id") or "")
            s = manual_live_dvr.obtener_sesion_dvr(pid)
            if not s:
                return {"ok": False, "error": "No hay ninguna sesión DVR abierta para este proyecto."}
            return self._enriquecer_media_dvr(s.detener_y_consolidar())
        except Exception as e:
            log.error("Error al detener DVR manual: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    @require_license
    def clip_fuego_live(self, url: str, duracion_s: int = 60) -> dict:
        """Dispara la captura inmediata de los últimos segundos del directo."""
        try:
            ok = self._ctrl.clip_fuego_directo(url, int(duracion_s))
            if not ok:
                return {"ok": False, "error": "Ya hay un proceso en ejecución"}
            return {"ok": True}
        except Exception as e:
            log.error("Error al disparar clip fuego: %s", e)
            return {"ok": False, "error": str(e)}

    def detener(self, slot_id: int | str | None = None) -> dict:
        """Corta la ejecución en segundo plano limpiamente (del slot indicado o de todos)."""
        self._ctrl.detener(slot_id=slot_id)
        return {"ok": True, "slot_id": slot_id}

    def pausar_pipeline_slot(self, slot_id: int | str = 1, pausar: bool = True) -> dict:
        """Pausa o reanuda un slot de vídeo congelando su estado exacto."""
        return self._ctrl.pausar(slot_id=slot_id, pausar=pausar)

    def get_biblioteca(self) -> dict:
        """Retorna la lista de vídeos y clips actualizada con rutas web relativas."""
        return {"videos": sanear_biblioteca(self._ctrl.bib.videos_con_clips())}

    def toggle_favorito(self, clip_id: str) -> bool:
        """Alterna el estado favorito de un clip."""
        for c in self._ctrl.bib.listar():
            if c.get("id") == clip_id:
                nuevo = "pendiente" if c.get("estado") == "favorito" else "favorito"
                self._ctrl.bib.actualizar(clip_id, estado=nuevo)
                if nuevo == "favorito":
                    self._ctrl.sumar_stat("favoritos")
                return True
        return False

    def mostrar_clip(self, ruta: str) -> None:
        """Abre el archivo con el reproductor por defecto del sistema."""
        self._ctrl.previsualizar(ruta)

    def mostrar_en_carpeta(self, ruta: str) -> None:
        """Abre el explorador de Windows resaltando el archivo o abriendo la carpeta."""
        self._ctrl.mostrar_en_carpeta(ruta)

    def abrir_carpeta_video(self, vid_id_o_ruta: str) -> bool:
        """Abre la carpeta de clips de un vídeo seleccionado."""
        try:
            p = Path(vid_id_o_ruta)
            if not p.exists():
                for v in self._ctrl.bib.videos_con_clips():
                    if v.get("id") == vid_id_o_ruta and v.get("carpeta"):
                        p = Path(v["carpeta"])
                        break
            if p.exists():
                if p.is_file():
                    p = p.parent
                if sys.platform.startswith("win"):
                    os.startfile(str(p))
                else:
                    self._ctrl.mostrar_en_carpeta(str(p))
                return True
        except Exception as e:
            log.warning("No se pudo abrir carpeta del vídeo: %s", e)
        return False

    def abrir_enlace_externo(self, url: str) -> None:
        """Abre una URL en el navegador por defecto del sistema."""
        if not url:
            return
        import webbrowser
        try:
            webbrowser.open(url)
        except Exception as e:
            log.warning("No se pudo abrir enlace externo: %s", e)

    def eliminar_clip(self, clip_id: str) -> bool:
        """Elimina un clip de la biblioteca."""
        try:
            self._ctrl.bib.quitar(clip_id)
            return True
        except Exception as e:
            log.error("Error al eliminar clip %s: %s", clip_id, e)
            return False

    def guardar_config(self, valores: dict) -> None:
        """Guarda la configuración en .env y actualiza la instancia interna."""
        mapa_lacasa = {
            "lacasa_url": "LACASA_URL",
            "lacasa_split": "LACASA_SPLIT",
            "lacasa_titulares": "LACASA_TITULARES",
            "lacasa_subtitulos": "LACASA_SUBTITULOS",
            "lacasa_dur_min": "LACASA_DUR_MIN",
            "lacasa_dur_max": "LACASA_DUR_MAX",
            "lacasa_sensibilidad": "LACASA_SENSIBILIDAD",
            "lacasa_elenco": "LACASA_ELENCO",
            "lacasa_jerga": "LACASA_JERGA",
            "lacasa_hashtags": "LACASA_HASHTAGS",
            "lacasa_drive_auto": "LACASA_DRIVE_AUTO",
            "lacasa_drive_borrar_local": "LACASA_DRIVE_BORRAR_LOCAL",
            "lacasa_chunk_mins": "LACASA_CHUNK_MINS",
            "lacasa_calidad": "LACASA_CALIDAD",
            "lacasa_max_clips_bloque": "LACASA_MAX_CLIPS_BLOQUE",
            "lacasa_max_clips_total": "LACASA_MAX_CLIPS_TOTAL",
            "lacasa_framing_mode": "LACASA_FRAMING_MODE",
            "lacasa_dia": "LACASA_DIA",
            "lacasa_criterio_extra": "LACASA_CRITERIO_EXTRA",
            "lacasa_sub_plantilla": "LACASA_SUB_PLANTILLA",
            "lacasa_sub_posicion": "LACASA_SUB_POSICION",
            "lacasa_anti_content_id": "LACASA_ANTI_CONTENT_ID",
            "lacasa_auto_queue": "LACASA_AUTO_QUEUE",
            "lacasa_idioma": "LACASA_IDIOMA",
            "lacasa_marca_agua": "LACASA_MARCA_AGUA",
            "lacasa_buffer_mins": "LACASA_BUFFER_MINS",
            "lacasa_retener_buffer_crudo": "LACASA_RETENER_BUFFER_CRUDO",
        }
        norm: dict[str, str] = {}
        for k, v in (valores or {}).items():
            clave = mapa_lacasa.get(str(k), str(k))
            norm[clave] = str("" if v is None else v)
        self._ctrl.guardar_config(norm)
        if norm.get("LACASA_DRIVE_AUTO", "").strip().lower() in ("1", "true", "yes", "si", "sí", "on"):
            self._lacasa_auto_drive_next_retry = 0.0

    def configurar_lacasa_drive_web(self, subir_auto: bool | None = None, borrar_local: bool | None = None) -> dict:
        """Guarda la mini-configuración exclusiva del Dueño para subida automática a Drive y borrado local."""
        permisos = self._resolver_permisos_perfil(extra_dir=Path(self._ctrl.cfg.work_dir))
        if not permisos.get("subir_drive_web"):
            return {"ok": False, "error": "Función exclusiva del Dueño (sin permiso asignado)."}
        pares: dict[str, str] = {}
        if subir_auto is not None:
            pares["LACASA_DRIVE_AUTO"] = "True" if bool(subir_auto) else "False"
        if borrar_local is not None:
            pares["LACASA_DRIVE_BORRAR_LOCAL"] = "True" if bool(borrar_local) else "False"
        if pares:
            self._ctrl.guardar_config(pares)
            if bool(subir_auto):
                self._lacasa_auto_drive_next_retry = 0.0
        cfg = self._ctrl.cfg
        return {
            "ok": True,
            "lacasa_drive_auto": bool(getattr(cfg, "lacasa_drive_auto", True)),
            "lacasa_drive_borrar_local": bool(getattr(cfg, "lacasa_drive_borrar_local", True)),
        }

    @staticmethod
    def _nombre_mp4_drive(c: dict) -> str:
        """Formatea el nombre del archivo en Drive como 'valoracion - titulo.mp4'."""
        import re
        score = float(c.get("score") or 0)
        titulo = str(c.get("titulo") or c.get("id") or "clip").strip()
        limpio = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", titulo)
        limpio = re.sub(r"\s+", " ", limpio).strip(" ._-")
        if not limpio:
            limpio = str(c.get("id") or "clip")
        limpio = limpio[:72].rstrip(" ._-")
        return f"{score:.1f} - {limpio}.mp4"

    def _recolectar_clips_lacasa_para_drive(self, min_edad_s: float = 0.0, excluir_ya_subidos: bool = False) -> list[dict]:
        """Recolecta y ordena de mayor a menor score solo los clips reales de La Casa de Alofoke."""
        salida: list[dict] = []
        vistos: set[str] = set()
        ahora = time.time()
        for vid in (self._ctrl.bib.videos_con_clips() or []):
            if not isinstance(vid, dict):
                continue
            if vid.get("modo_reality") is False or vid.get("es_lacasa") is False:
                continue
            url_v = str(vid.get("url") or "").lower()
            vid_es_lc = bool(
                vid.get("es_lacasa") is True
                or vid.get("modo_reality") is True
                or "lacasadealofoke" in url_v
            )
            for c in (vid.get("clips") or []):
                if not isinstance(c, dict):
                    continue
                if c.get("modo_reality") is False or c.get("es_lacasa") is False:
                    continue
                if excluir_ya_subidos and c.get("drive_web_subido"):
                    continue
                es_lc = vid_es_lc or (c.get("es_lacasa") is True) or (c.get("modo_reality") is True)
                ruta = Path(str(c.get("ruta") or ""))
                if not es_lc or not ruta.is_file():
                    continue
                try:
                    st_f = ruta.stat()
                    if st_f.st_size < 150_000:
                        continue
                    if min_edad_s > 0 and (ahora - st_f.st_mtime) < min_edad_s:
                        continue
                except OSError:
                    continue
                cid = str(c.get("id") or ruta.stem)
                if cid in vistos:
                    continue
                vistos.add(cid)
                salida.append({
                    "id": cid,
                    "ruta": ruta,
                    "score": float(c.get("score") or 0),
                    "titulo": str(c.get("titulo") or ""),
                    "gancho": str(c.get("gancho") or c.get("hook") or ""),
                    "descripcion": str(c.get("descripcion") or ""),
                    "hashtags": c.get("hashtags") or [],
                    "dia": str(c.get("dia") or "Día 1"),
                    "duracion": float(c.get("duracion") or 0),
                    "creado": str(c.get("creado") or ""),
                })
        salida.sort(key=lambda x: x["score"], reverse=True)
        return salida

    def _obtener_credenciales_drive_hub(self):
        """Resuelve credenciales OAuth para subir clips de La Casa a Google Drive."""
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        cfg = self._ctrl.cfg
        work_dir = Path(cfg.work_dir)
        hub_tok = work_dir / "drive_hub_token.json"
        if hub_tok.is_file():
            try:
                creds = Credentials.from_authorized_user_file(str(hub_tok), ["https://www.googleapis.com/auth/drive"])
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                    hub_tok.write_text(creds.to_json(), encoding="utf-8")
                if creds and creds.valid:
                    return creds
            except Exception as e:
                log.warning("Token drive_hub_token inválido: %s", e)

        try:
            import storage_manager
            creds = storage_manager.obtener_credenciales_drive_online()
            if creds and creds.valid:
                return creds
        except Exception:
            pass

        for sec_path in (work_dir / "client_secret.json", Path("client_secret.json")):
            if sec_path.is_file():
                from google_auth_oauthlib.flow import InstalledAppFlow
                flow = InstalledAppFlow.from_client_secrets_file(str(sec_path), ["https://www.googleapis.com/auth/drive"])
                creds = flow.run_local_server(port=0)
                hub_tok.parent.mkdir(parents=True, exist_ok=True)
                hub_tok.write_text(creds.to_json(), encoding="utf-8")
                return creds
        return None

    def estado_sync_lacasa_drive(self) -> dict:
        """Devuelve el estado de la sincronización de La Casa hacia Drive / Mini-TikTok Web."""
        with self._lacasa_drive_sync_lock:
            return dict(self._lacasa_drive_sync_state)

    def _intentar_auto_sync_lacasa_drive(self) -> bool:
        """Sube automáticamente clips nuevos de La Casa si el Dueño activó subida automática y tiene token Drive guardado."""
        try:
            if time.time() < getattr(self, "_lacasa_auto_drive_next_retry", 0.0):
                return False
            work_dir = Path(self._ctrl.cfg.work_dir)
            permisos = self._resolver_permisos_perfil(extra_dir=work_dir)
            if not permisos.get("subir_drive_web"):
                return False
            if not getattr(self._ctrl.cfg, "lacasa_drive_auto", True):
                return False
            if not (work_dir / "drive_hub_token.json").is_file():
                return False
            with self._lacasa_drive_sync_lock:
                if self._lacasa_drive_sync_state.get("activo"):
                    return False
            clips = self._recolectar_clips_lacasa_para_drive(min_edad_s=10.0, excluir_ya_subidos=True)
            if not clips:
                return False
            borrar_cfg = bool(getattr(self._ctrl.cfg, "lacasa_drive_borrar_local", True))
            res = self.subir_lacasa_drive_web(min_edad_s=10.0, borrar_local=borrar_cfg, desde_auto=True)
            if not res.get("ok"):
                self._lacasa_auto_drive_next_retry = time.time() + 120.0
                return False
            return True
        except Exception as e:
            log.debug("Auto-sync La Casa Drive omitido: %s", e)
            self._lacasa_auto_drive_next_retry = time.time() + 120.0
            return False

    def _bucle_auto_sync_lacasa_drive(self) -> None:
        """Vigila cada 20s si hay clips terminados de La Casa para subirlos automáticamente a Drive."""
        if self._lacasa_auto_drive_stop.wait(8.0):
            return
        while not self._lacasa_auto_drive_stop.is_set():
            self._intentar_auto_sync_lacasa_drive()
            if self._lacasa_auto_drive_stop.wait(20.0):
                break

    def subir_lacasa_drive_web(
        self,
        folder_id: str = "1-OTjxcnoPC-5bJw5WigLHrpE3rCu-hkZ",
        borrar_local: bool | None = None,
        min_edad_s: float = 0.0,
        desde_auto: bool = False,
    ) -> dict:
        """Sincroniza clips de La Casa hacia Google Drive para el Mini-TikTok Web y limpia los ya subidos del PC si está activo."""
        permisos = self._resolver_permisos_perfil(extra_dir=Path(self._ctrl.cfg.work_dir))
        if not permisos.get("subir_drive_web"):
            return {"ok": False, "error": "Función exclusiva del Dueño (sin permiso asignado)."}

        if borrar_local is None:
            borrar_local = bool(getattr(self._ctrl.cfg, "lacasa_drive_borrar_local", True))
        else:
            borrar_local = bool(borrar_local)

        with self._lacasa_drive_sync_lock:
            if self._lacasa_drive_sync_state.get("activo"):
                return {"ok": True, "en_curso": True, "mensaje": "Ya hay una sincronización hacia Drive en curso."}

        clips = self._recolectar_clips_lacasa_para_drive(min_edad_s=min_edad_s, excluir_ya_subidos=desde_auto)
        if not clips:
            return {"ok": False, "error": "Aún no hay clips generados de La Casa de Alofoke."}

        cfg = self._ctrl.cfg
        drive_dir = Path(cfg.drive_dir) if getattr(cfg, "drive_dir", "") else None
        tiene_local_drive = bool(drive_dir and drive_dir.exists())
        try:
            creds = self._obtener_credenciales_drive_hub()
        except Exception as e:
            creds = None
            log.warning("Error obteniendo credenciales Drive Hub: %s", e)

        if not creds and not tiene_local_drive:
            return {
                "ok": False,
                "error": "Vincula Google Drive en 'Almacenamiento y Copia' (o coloca client_secret.json en la raíz) para subir clips a la Web.",
            }

        folder_id = str(folder_id or "1-OTjxcnoPC-5bJw5WigLHrpE3rCu-hkZ").strip()
        with self._lacasa_drive_sync_lock:
            self._lacasa_drive_sync_state = {
                "activo": True,
                "ok": None,
                "subidos": 0,
                "eliminados": 0,
                "procesados": 0,
                "total": len(clips),
                "clip_actual": "",
                "clip_pct": 0,
                "mensaje": f"Preparando subida de {len(clips)} clips hacia Drive...",
                "error": "",
            }

        hub_tok_path = Path(cfg.work_dir) / "drive_hub_token.json"

        def _drive_token(force_refresh: bool = False) -> str:
            if not creds:
                return ""
            if force_refresh or not getattr(creds, "token", None) or getattr(creds, "expired", False):
                from google.auth.transport.requests import Request
                creds.refresh(Request())
                if hub_tok_path.is_file() and hasattr(creds, "to_json"):
                    try:
                        hub_tok_path.write_text(creds.to_json(), encoding="utf-8")
                    except OSError:
                        pass
            return str(creds.token or "")

        def _drive_req(method: str, url: str, **kwargs):
            import requests
            tok = _drive_token()
            hdrs = dict(kwargs.pop("headers", {}) or {})
            hdrs["Authorization"] = f"Bearer {tok}"
            req_timeout = kwargs.pop("timeout", 60)
            r = requests.request(method, url, headers=hdrs, timeout=req_timeout, **kwargs)
            if r.status_code == 401:
                hdrs["Authorization"] = f"Bearer {_drive_token(force_refresh=True)}"
                r = requests.request(method, url, headers=hdrs, timeout=req_timeout, **kwargs)
            return r

        def _drive_subir_resumable(ruta_mp4: Path, nombre_mp4: str, meta_dict: dict, idx_clip: int) -> str:
            import requests
            total_sz = int(ruta_mp4.stat().st_size)
            init_body = {
                "name": nombre_mp4,
                "parents": [folder_id],
                "description": json.dumps(meta_dict, ensure_ascii=False)[:1800],
            }
            r_init = _drive_req(
                "POST",
                "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id",
                headers={
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Type": "video/mp4",
                    "X-Upload-Content-Length": str(total_sz),
                },
                json=init_body,
            )
            if r_init.status_code not in (200, 201):
                raise RuntimeError(f"Drive rechazo inicio de subida ({r_init.status_code}): {r_init.text[:220]}")
            upload_uri = r_init.headers.get("Location")
            if not upload_uri:
                raise RuntimeError("Drive no devolvió URL de subida reanudable.")

            chunk_sz = 4 * 1024 * 1024
            offset = 0
            with open(ruta_mp4, "rb") as f_mp4:
                while offset < total_sz:
                    f_mp4.seek(offset)
                    bloque = f_mp4.read(chunk_sz)
                    if not bloque:
                        break
                    fin = offset + len(bloque) - 1
                    r_put = None
                    last_exc = None
                    for intento_put in range(1, 4):
                        try:
                            r_put = requests.put(
                                upload_uri,
                                headers={
                                    "Content-Type": "video/mp4",
                                    "Content-Length": str(len(bloque)),
                                    "Content-Range": f"bytes {offset}-{fin}/{total_sz}",
                                },
                                data=bloque,
                                timeout=180,
                            )
                            if r_put.status_code in (200, 201, 308):
                                break
                            if r_put.status_code in (500, 502, 503, 504) and intento_put < 3:
                                time.sleep(1.5 * intento_put)
                                continue
                            break
                        except requests.exceptions.RequestException as ex_put:
                            last_exc = ex_put
                            if intento_put < 3:
                                time.sleep(1.5 * intento_put)
                                continue
                            raise RuntimeError(f"Fallo de red subiendo {nombre_mp4}: {ex_put}") from ex_put
                    if r_put is None:
                        raise RuntimeError(f"Fallo subiendo {nombre_mp4}: {last_exc}")
                    offset = fin + 1
                    pct = min(100, int(offset * 100 / max(1, total_sz)))
                    with self._lacasa_drive_sync_lock:
                        self._lacasa_drive_sync_state["clip_actual"] = nombre_mp4
                        self._lacasa_drive_sync_state["clip_pct"] = pct
                        self._lacasa_drive_sync_state["procesados"] = idx_clip
                        self._lacasa_drive_sync_state["mensaje"] = f"Subiendo {idx_clip}/{len(clips)} · {nombre_mp4} ({pct}%)"
                    if r_put.status_code in (200, 201):
                        try:
                            return str((r_put.json() or {}).get("id") or "")
                        except Exception:
                            return ""
                    if r_put.status_code != 308:
                        raise RuntimeError(f"Error subiendo {nombre_mp4} ({r_put.status_code}): {str(getattr(r_put, 'text', ''))[:220]}")
            raise RuntimeError(f"Subida incompleta de {nombre_mp4} en Drive.")

        def _worker():
            subidos = 0
            eliminados = 0
            destinos: list[str] = []
            confirmados_nube: list[tuple[dict, str]] = []
            try:
                if tiene_local_drive and drive_dir:
                    import shutil
                    destino = drive_dir / "LaCasaClips"
                    destino.mkdir(parents=True, exist_ok=True)
                    indice_loc = []
                    nombres_loc: set[str] = set()
                    for c in clips:
                        nombre_mp4 = self._nombre_mp4_drive(c)
                        if nombre_mp4 in nombres_loc:
                            nombre_mp4 = nombre_mp4[:-4] + f" ({c['id'][-4:]}).mp4"
                        nombres_loc.add(nombre_mp4)
                        mp4_dst = destino / nombre_mp4
                        if not mp4_dst.exists() or mp4_dst.stat().st_size != c["ruta"].stat().st_size:
                            shutil.copy2(c["ruta"], mp4_dst)
                            if not creds:
                                subidos += 1
                        meta = {k: v for k, v in c.items() if k != "ruta"}
                        meta["nombre_archivo"] = nombre_mp4
                        (destino / f"{c['id']}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                        indice_loc.append(meta)
                    (destino / "clips_meta.json").write_text(json.dumps({"clips": indice_loc}, ensure_ascii=False, indent=2), encoding="utf-8")
                    destinos.append("Drive Local")

                if creds:
                    existentes: dict[str, str] = {}
                    page_tok = None
                    for _pag in range(15):
                        params_list = {
                            "q": f"'{folder_id}' in parents and trashed=false",
                            "fields": "nextPageToken, files(id, name)",
                            "pageSize": 200,
                        }
                        if page_tok:
                            params_list["pageToken"] = page_tok
                        r_list = _drive_req(
                            "GET",
                            "https://www.googleapis.com/drive/v3/files",
                            params=params_list,
                        )
                        if r_list.status_code != 200:
                            raise RuntimeError(f"No se pudo listar carpeta Drive ({r_list.status_code}): {r_list.text[:220]}")
                        payload_list = r_list.json() or {}
                        for f in (payload_list.get("files") or []):
                            if f.get("name") and f.get("id"):
                                existentes[f["name"]] = f["id"]
                        page_tok = payload_list.get("nextPageToken")
                        if not page_tok:
                            break
                    ids_existentes = set(existentes.values())

                    # Conservar metadatos de clips que ya estaban en Drive y fueron borrados del PC
                    indice_previo: dict[str, dict] = {}
                    if "clips_meta.json" in existentes:
                        try:
                            r_idx = _drive_req(
                                "GET",
                                f"https://www.googleapis.com/drive/v3/files/{existentes['clips_meta.json']}?alt=media",
                            )
                            if r_idx.status_code == 200:
                                parsed_idx = r_idx.json()
                                for old_m in (parsed_idx.get("clips") or []):
                                    if isinstance(old_m, dict):
                                        dfid = str(old_m.get("drive_file_id") or "")
                                        if dfid and dfid in ids_existentes:
                                            indice_previo[dfid] = old_m
                        except Exception:
                            pass

                    nombres_usados: set[str] = set()
                    for idx_c, c in enumerate(clips, start=1):
                        nombre_mp4 = self._nombre_mp4_drive(c)
                        if nombre_mp4 in nombres_usados:
                            nombre_mp4 = nombre_mp4[:-4] + f" ({c['id'][-4:]}).mp4"
                        nombres_usados.add(nombre_mp4)
                        legacy_mp4 = f"{c['id']}.mp4"
                        meta = {k: v for k, v in c.items() if k != "ruta"}
                        meta["nombre_archivo"] = nombre_mp4
                        with self._lacasa_drive_sync_lock:
                            self._lacasa_drive_sync_state["procesados"] = idx_c
                            self._lacasa_drive_sync_state["clip_actual"] = nombre_mp4
                            self._lacasa_drive_sync_state["clip_pct"] = 0
                            self._lacasa_drive_sync_state["mensaje"] = f"Subiendo {idx_c}/{len(clips)} · {nombre_mp4}..."

                        if nombre_mp4 in existentes:
                            meta["drive_file_id"] = existentes[nombre_mp4]
                        elif legacy_mp4 in existentes:
                            try:
                                _drive_req(
                                    "PATCH",
                                    f"https://www.googleapis.com/drive/v3/files/{existentes[legacy_mp4]}",
                                    json={"name": nombre_mp4},
                                )
                            except Exception:
                                pass
                            meta["drive_file_id"] = existentes[legacy_mp4]
                        else:
                            meta["drive_file_id"] = _drive_subir_resumable(Path(c["ruta"]), nombre_mp4, meta, idx_c)
                            subidos += 1
                            with self._lacasa_drive_sync_lock:
                                self._lacasa_drive_sync_state["subidos"] = subidos
                                self._lacasa_drive_sync_state["clip_pct"] = 100
                        if meta.get("drive_file_id"):
                            dfid_str = str(meta["drive_file_id"])
                            confirmados_nube.append((c, dfid_str))
                            indice_previo[dfid_str] = meta

                    indice = sorted(indice_previo.values(), key=lambda x: float(x.get("score") or 0), reverse=True)
                    payload_idx = json.dumps({"clips": indice}, ensure_ascii=False, indent=2).encode("utf-8")
                    if "clips_meta.json" in existentes:
                        r_meta = _drive_req(
                            "PATCH",
                            f"https://www.googleapis.com/upload/drive/v3/files/{existentes['clips_meta.json']}?uploadType=media",
                            headers={"Content-Type": "application/json; charset=utf-8"},
                            data=payload_idx,
                        )
                        if r_meta.status_code not in (200, 201):
                            raise RuntimeError(f"Error actualizando clips_meta.json ({r_meta.status_code})")
                    else:
                        r_meta_init = _drive_req(
                            "POST",
                            "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id",
                            headers={
                                "Content-Type": "application/json; charset=UTF-8",
                                "X-Upload-Content-Type": "application/json",
                                "X-Upload-Content-Length": str(len(payload_idx)),
                            },
                            json={"name": "clips_meta.json", "parents": [folder_id]},
                        )
                        if r_meta_init.status_code not in (200, 201) or not r_meta_init.headers.get("Location"):
                            raise RuntimeError(f"Error creando clips_meta.json ({r_meta_init.status_code})")
                        import requests
                        r_meta_put = requests.put(
                            r_meta_init.headers["Location"],
                            headers={"Content-Type": "application/json; charset=utf-8"},
                            data=payload_idx,
                            timeout=60,
                        )
                        if r_meta_put.status_code not in (200, 201):
                            raise RuntimeError(f"Error escribiendo clips_meta.json ({r_meta_put.status_code})")
                    destinos.append("Drive Nube")

                    # Borrar del PC únicamente los clips ya confirmados en Drive Nube si borrar_local está activo
                    if confirmados_nube:
                        if borrar_local:
                            for c_ok, _dfid_ok in confirmados_nube:
                                p_local = Path(c_ok["ruta"])
                                try:
                                    self._ctrl.bib.quitar(c_ok["id"])
                                except Exception:
                                    pass
                                try:
                                    p_local.unlink(missing_ok=True)
                                except OSError:
                                    pass
                                if not p_local.exists():
                                    eliminados += 1
                        else:
                            for c_ok, dfid_ok in confirmados_nube:
                                try:
                                    self._ctrl.bib.actualizar(c_ok["id"], drive_web_subido=True, drive_file_id=dfid_ok)
                                except Exception:
                                    pass

                msg_ok = f"{len(clips)} clips subidos a {' + '.join(destinos)} ({subidos} nuevos)."
                if eliminados:
                    msg_ok += f" ({eliminados} eliminados de tu PC)"
                with self._lacasa_drive_sync_lock:
                    self._lacasa_drive_sync_state = {
                        "activo": False,
                        "ok": True,
                        "subidos": subidos,
                        "eliminados": eliminados,
                        "procesados": len(clips),
                        "total": len(clips),
                        "clip_actual": "",
                        "clip_pct": 100,
                        "mensaje": msg_ok,
                        "error": "",
                    }
            except Exception as err:
                log.error("Error sincronizando La Casa a Drive Web: %s", err, exc_info=True)
                self._lacasa_auto_drive_next_retry = time.time() + 120.0
                with self._lacasa_drive_sync_lock:
                    self._lacasa_drive_sync_state = {
                        "activo": False,
                        "ok": False,
                        "subidos": subidos,
                        "eliminados": eliminados,
                        "procesados": 0,
                        "total": len(clips),
                        "clip_actual": "",
                        "clip_pct": 0,
                        "mensaje": "",
                        "error": str(err),
                    }

        t = threading.Thread(target=_worker, daemon=True, name="lacasa-drive-web")
        self._lacasa_drive_sync_thread = t
        t.start()
        return {
            "ok": True,
            "iniciado": True,
            "total": len(clips),
            "mensaje": f"Sincronizando {len(clips)} clips de La Casa con Drive Web...",
        }

    # ══════════════════════════════════════════════════════════════════
    # MÓDULO DE DISTRIBUCIÓN Y COLA DE SUBIDA
    # ══════════════════════════════════════════════════════════════════

    def get_cola(self) -> dict:
        """Retorna el estado de la cola de subida y el estado de conexión de YouTube y n8n."""
        try:
            cola_datos = self._ctrl.cola()
            cfg = self._ctrl.cfg
            if getattr(cfg, "modo_generador", True) or getattr(cfg, "bloquear_subidas", True):
                yt_conectado, n8n_conectado = False, False
            else:
                import publisher
                yt_conectado = publisher.check_youtube(cfg)
                n8n_conectado = publisher.check_n8n(cfg)

            for lista_clave in ("en_cola", "publicando", "recientes"):
                for e in cola_datos.get(lista_clave, []):
                    if e.get("miniatura"):
                        e["miniatura"] = normalizar_ruta_web(e["miniatura"])
                    if e.get("ruta"):
                        e["ruta_web"] = normalizar_ruta_web(e["ruta"])

            cola_datos["servicios"] = {
                "youtube": {
                    "conectado": yt_conectado is True,
                    "secret_existe": cfg.youtube_client_secret.exists(),
                    "token_existe": cfg.youtube_token.exists(),
                    "secret_path": str(cfg.youtube_client_secret),
                    "pub_youtube": cfg.pub_youtube,
                },
                "n8n": {
                    "conectado": n8n_conectado is True,
                    "url": cfg.n8n_webhook_url,
                    "pub_instagram": cfg.pub_instagram,
                    "pub_facebook": cfg.pub_facebook,
                },
            }
            cola_datos["plataformas"] = {
                "youtube": cfg.pub_youtube,
                "instagram": cfg.pub_instagram,
                "facebook": cfg.pub_facebook,
            }
            return {"ok": True, "datos": cola_datos}
        except Exception as e:
            log.error("Error al obtener cola: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def encolar_clip(self, clip_id: str, ahora: bool = False) -> dict:
        """Pone un clip en cola de subida o lo publica de inmediato."""
        try:
            self._ctrl.encolar(clip_id, ahora=ahora)
            if ahora:
                # Lanzar en segundo plano para no bloquear WebView2
                def _disparar():
                    time.sleep(0.5)
                    self._ctrl._procesar_cola()
                threading.Thread(target=_disparar, daemon=True, name="subir-ahora").start()
            return {"ok": True}
        except Exception as e:
            log.error("Error al encolar clip %s: %s", clip_id, e)
            return {"ok": False, "error": str(e)}

    def desencolar_clip(self, clip_id: str) -> dict:
        """Saca un clip de la cola de subida devolviéndolo a pendiente."""
        try:
            self._ctrl.desencolar(clip_id)
            return {"ok": True}
        except Exception as e:
            log.error("Error al desencolar clip %s: %s", clip_id, e)
            return {"ok": False, "error": str(e)}

    def mover_cola(self, clip_id: str, delta: int) -> dict:
        """Mueve un clip en la cola (-1 sube prioridad, +1 baja)."""
        try:
            self._ctrl.mover_cola(clip_id, int(delta))
            return {"ok": True}
        except Exception as e:
            log.error("Error al mover clip %s: %s", clip_id, e)
            return {"ok": False, "error": str(e)}

    def pausar_cola(self, pausar: bool) -> dict:
        """Pausa o reanuda la cola de subida automática."""
        try:
            self._ctrl.pausar_cola(bool(pausar))
            return {"ok": True}
        except Exception as e:
            log.error("Error al pausar cola: %s", e)
            return {"ok": False, "error": str(e)}

    def reacomodar_cola(self) -> dict:
        """Reacomoda los horarios de los clips en cola."""
        try:
            self._ctrl.reacomodar_cola()
            return {"ok": True}
        except Exception as e:
            log.error("Error al reacomodar cola: %s", e)
            return {"ok": False, "error": str(e)}

    def cancelar_cola(self) -> dict:
        """Cancela todos los clips en cola devolviéndolos a pendiente."""
        try:
            self._ctrl.cancelar_cola()
            return {"ok": True}
        except Exception as e:
            log.error("Error al cancelar cola: %s", e)
            return {"ok": False, "error": str(e)}

    def posponer_clip(self, clip_id: str, minutos: int = 30) -> dict:
        """Pospone un clip de la cola N minutos."""
        try:
            self._ctrl.posponer_clip(clip_id, int(minutos))
            return {"ok": True}
        except Exception as e:
            log.error("Error al posponer clip %s: %s", clip_id, e)
            return {"ok": False, "error": str(e)}

    def probar_discord(self) -> dict:
        """Prueba la conexión con el bot y canal de Discord enviando un mensaje de comprobación."""
        try:
            import discord_bot
            ok, msg = discord_bot.probar(self._ctrl.cfg)
            return {"ok": ok, "mensaje": msg}
        except Exception as e:
            return {"ok": False, "mensaje": f"Error al verificar Discord: {e}"}

    def republicar_parciales(self) -> dict:
        """Encola automáticamente todos los clips que salieron en YouTube pero fallaron en Instagram/Facebook."""
        try:
            n = self._ctrl.republicar_todos_parciales()
            return {"ok": True, "reencolados": n}
        except Exception as e:
            log.error("Error al republicar parciales: %s", e)
            return {"ok": False, "error": str(e)}

    def republicar_clip(self, clip_id: str) -> dict:
        """Encola un clip específico para completar las plataformas faltantes."""
        try:
            self._ctrl.republicar_destinos_pendientes(clip_id)
            return {"ok": True}
        except Exception as e:
            log.error("Error al republicar clip %s: %s", clip_id, e)
            return {"ok": False, "error": str(e)}

    def cambiar_intervalo_cola(self, minutos: int) -> dict:
        """Cambia el intervalo de publicación en minutos y reacomoda la cola."""
        try:
            m = max(5, int(minutos))
            self._ctrl.cfg.publicar_cada_min = m
            from dotenv import set_key
            from config import ENV_PATH
            set_key(str(ENV_PATH), "PUBLICAR_CADA_MIN", str(m), quote_mode="never")
            os.environ["PUBLICAR_CADA_MIN"] = str(m)
            self._ctrl.reacomodar_cola()
            return {"ok": True, "intervalo": m}
        except Exception as e:
            log.error("Error al cambiar intervalo de cola: %s", e)
            return {"ok": False, "error": str(e)}

    def toggle_plataforma(self, plataforma: str, activado: bool) -> dict:
        """Activa o desactiva una plataforma de publicación globalmente."""
        try:
            p = plataforma.lower().strip()
            env_key = f"PUB_{p.upper()}"
            if p in ("youtube", "instagram", "facebook"):
                setattr(self._ctrl.cfg, f"pub_{p}", bool(activado))
                from dotenv import set_key
                from config import ENV_PATH
                set_key(str(ENV_PATH), env_key, str(bool(activado)), quote_mode="never")
                os.environ[env_key] = str(bool(activado))
                log.info("Plataforma global %s %s", p, "activada" if activado else "desactivada")
                return {"ok": True, "plataforma": p, "activado": bool(activado)}
            return {"ok": False, "error": f"Plataforma desconocida: {plataforma}"}
        except Exception as e:
            log.error("Error al togglear plataforma %s: %s", plataforma, e)
            return {"ok": False, "error": str(e)}

    def autorizar_youtube(self) -> dict:
        """Inicia el flujo OAuth de YouTube abriendo el navegador en segundo plano."""
        try:
            cfg = self._ctrl.cfg
            if not cfg.youtube_client_secret.exists():
                return {"ok": False, "error": "No se encontró el archivo client_secret.json en la raíz"}

            def tarea():
                try:
                    log.info("Iniciando flujo de autorización de YouTube en el navegador...")
                    publisher.autorizar_youtube(cfg)
                    log.info("Autorización de YouTube completada exitosamente.")
                    self._ctrl.q.put(("biblioteca",))
                except Exception as ex:
                    log.error("Error durante autorización de YouTube: %s", ex)

            threading.Thread(target=tarea, daemon=True, name="yt-oauth").start()
            return {"ok": True, "mensaje": "Se ha abierto el navegador para iniciar sesión con Google."}
        except Exception as e:
            log.error("Error al iniciar autorización YouTube: %s", e)
            return {"ok": False, "error": str(e)}

    # ══════════════════════════════════════════════════════════════════
    # MÓDULO DE ALMACENAMIENTO Y BACKUP EN GOOGLE DRIVE
    # ══════════════════════════════════════════════════════════════════

    def get_storage_status(self, drive_dir: str = "") -> dict:
        """Obtiene el desglose de espacio en disco y el estado del backup de Google Drive."""
        try:
            import storage_manager
            cfg = self._ctrl.cfg
            target_drive = drive_dir.strip() if drive_dir and drive_dir.strip() else cfg.drive_dir
            if target_drive and target_drive != cfg.drive_dir:
                cfg.drive_dir = target_drive
                from dotenv import set_key
                from config import ENV_PATH
                set_key(str(ENV_PATH), "DRIVE_DIR", str(target_drive), quote_mode="never")
                os.environ["DRIVE_DIR"] = str(target_drive)
            return storage_manager.obtener_estado_almacenamiento(cfg.work_dir, cfg.drive_dir)
        except Exception as e:
            log.error("Error al obtener estado de almacenamiento: %s", e)
            return {"ok": False, "error": str(e)}

    def limpiar_almacenamiento(self, tipo: str) -> dict:
        """Ejecuta una acción de limpieza en workspace: 'temporales', 'videos_origen', 'clips_publicados', 'todo_desechable'."""
        try:
            import storage_manager
            cfg = self._ctrl.cfg
            res = storage_manager.limpiar_almacenamiento(cfg.work_dir, tipo)
            self._ctrl.q.put(("biblioteca",))
            return res
        except Exception as e:
            log.error("Error al limpiar almacenamiento: %s", e)
            return {"ok": False, "error": str(e)}

    def crear_backup_drive(self, incluir_videos: bool = False) -> dict:
        """Crea o actualiza la copia de seguridad. Si Google Drive Online está conectado, sube a la nube."""
        try:
            import storage_manager
            cfg = self._ctrl.cfg
            st_online = storage_manager.check_drive_online()
            if st_online.get("conectado"):
                return storage_manager.hacer_copia_seguridad_drive_online(cfg.work_dir, incluir_videos=bool(incluir_videos))
            return storage_manager.hacer_copia_seguridad_drive(cfg.work_dir, cfg.drive_dir, incluir_videos=bool(incluir_videos))
        except Exception as e:
            log.error("Error al crear copia en Drive: %s", e)
            return {"ok": False, "error": str(e)}

    def restaurar_backup_drive(self) -> dict:
        """Restaura la biblioteca y clips desde Google Drive (Online o local)."""
        try:
            import storage_manager
            cfg = self._ctrl.cfg
            st_online = storage_manager.check_drive_online()
            if st_online.get("conectado"):
                res = storage_manager.restaurar_copia_seguridad_drive_online(cfg.work_dir)
            else:
                res = storage_manager.restaurar_copia_seguridad_drive(cfg.work_dir, cfg.drive_dir)
            if res.get("ok"):
                self._ctrl.q.put(("biblioteca",))
            return res
        except Exception as e:
            log.error("Error al restaurar copia de Drive: %s", e)
            return {"ok": False, "error": str(e)}

    def seleccionar_carpeta_drive(self) -> dict:
        """Abre el selector nativo de Windows para elegir la carpeta local de Google Drive."""
        try:
            win = self._get_window()
            if not win:
                return {"ok": False, "error": "Ventana no disponible"}
            res = win.create_file_dialog(webview.FOLDER_DIALOG)
            if res and len(res) > 0:
                ruta = res[0]
                self._ctrl.cfg.drive_dir = str(ruta)
                from dotenv import set_key
                from config import ENV_PATH
                set_key(str(ENV_PATH), "DRIVE_DIR", str(ruta), quote_mode="never")
                os.environ["DRIVE_DIR"] = str(ruta)
                self._ctrl.verificar_servicios()
                return {"ok": True, "ruta": str(ruta)}
            return {"ok": False, "cancelado": True}
        except Exception as e:
            log.error("Error al seleccionar carpeta de Drive: %s", e)
            return {"ok": False, "error": str(e)}

    def detectar_google_drive(self) -> dict:
        """Detecta automáticamente si Google Drive está instalado en Windows."""
        try:
            import storage_manager
            res = storage_manager.detectar_google_drive()
            if res.get("encontrado") and res.get("ruta") and not self._ctrl.cfg.drive_dir:
                ruta = res["ruta"]
                self._ctrl.cfg.drive_dir = ruta
                from dotenv import set_key
                from config import ENV_PATH
                set_key(str(ENV_PATH), "DRIVE_DIR", str(ruta), quote_mode="never")
                os.environ["DRIVE_DIR"] = str(ruta)
                self._ctrl.verificar_servicios()
            return res
        except Exception as e:
            log.error("Error al detectar Google Drive: %s", e)
            return {"ok": False, "error": str(e)}

    def vincular_carpeta_drive(self, ruta: str) -> dict:
        """Vincula una ruta manual a Google Drive y la persiste."""
        try:
            ruta = (ruta or "").strip()
            if not ruta:
                return {"ok": False, "error": "Ruta vacía"}
            p = Path(ruta)
            if not p.exists():
                # Intentar crearla si no existe
                p.mkdir(parents=True, exist_ok=True)
            self._ctrl.cfg.drive_dir = str(p)
            from dotenv import set_key
            from config import ENV_PATH
            set_key(str(ENV_PATH), "DRIVE_DIR", str(p), quote_mode="never")
            os.environ["DRIVE_DIR"] = str(p)
            self._ctrl.verificar_servicios()
            return {"ok": True, "ruta": str(p)}
        except Exception as e:
            log.error("Error al vincular carpeta Drive: %s", e)
            return {"ok": False, "error": str(e)}

    def obtener_detalle_archivos(self) -> dict:
        """Devuelve el inventario desglosado de vídeos, temporales y clips para depuración transparente."""
        try:
            import storage_manager
            return storage_manager.obtener_detalle_archivos(self._ctrl.cfg.work_dir)
        except Exception as e:
            log.error("Error al obtener detalle de archivos: %s", e)
            return {"ok": False, "error": str(e)}

    def eliminar_archivos_especificos(self, lista_rutas: list) -> dict:
        """Elimina selectivamente los archivos indicados por el usuario."""
        try:
            import storage_manager
            res = storage_manager.eliminar_archivos_especificos(self._ctrl.cfg.work_dir, lista_rutas)
            self._ctrl.q.put(("biblioteca",))
            return res
        except Exception as e:
            log.error("Error al eliminar archivos específicos: %s", e)
            return {"ok": False, "error": str(e)}

    def obtener_archivos_por_video(self) -> dict:
        """Devuelve el inventario de workspace agrupado por vídeo/proyecto."""
        try:
            import storage_manager
            return storage_manager.obtener_archivos_agrupados_por_video(self._ctrl.cfg.work_dir)
        except Exception as e:
            log.error("Error al obtener archivos por video: %s", e)
            return {"ok": False, "error": str(e)}

    def check_drive_online(self) -> dict:
        """Consulta si Google Drive Online está conectado y sus datos de respaldo."""
        try:
            import storage_manager
            return storage_manager.check_drive_online()
        except Exception as e:
            log.error("Error al chequear Drive Online: %s", e)
            return {"conectado": False, "error": str(e)}

    def conectar_drive_online(self) -> dict:
        """Abre el navegador en segundo plano para iniciar sesión en Google Drive Online."""
        try:
            import storage_manager
            def _tarea():
                try:
                    storage_manager.autorizar_drive_online()
                    self._ctrl.q.put(("biblioteca",))
                except Exception as ex:
                    log.error("Error en OAuth Drive: %s", ex)
            threading.Thread(target=_tarea, daemon=True, name="drive-oauth").start()
            return {"ok": True, "mensaje": "Se ha abierto el navegador para conectar tu cuenta de Google Drive."}
        except Exception as e:
            log.error("Error al iniciar autorización de Google Drive: %s", e)
            return {"ok": False, "error": str(e)}

    def desconectar_drive_online(self) -> dict:
        """Desconecta la cuenta de Google Drive Online."""
        try:
            import storage_manager
            return storage_manager.desconectar_drive_online()
        except Exception as e:
            log.error("Error al desconectar Google Drive: %s", e)
            return {"ok": False, "error": str(e)}

    def minimizar_a_bandeja(self) -> dict:
        """Minimiza la ventana a la bandeja del sistema en segundo plano."""
        try:
            w = self._get_window()
            if w:
                w.hide()
                if _TRAY_ICON:
                    try:
                        _TRAY_ICON.notify("ThunderClips sigue funcionando en segundo plano mientras tus directos y clips se procesan.", "ThunderClips")
                    except Exception:
                        pass
            return {"ok": True}
        except Exception as e:
            log.warning("Fallo al minimizar a bandeja: %s", e)
            return {"ok": False, "error": str(e)}

    def salir_completamente(self) -> None:
        """Cierra la aplicación por completo deteniendo todos los procesos de forma limpia."""
        log.info("Cierre completo de la aplicación solicitado por el usuario.")
        try:
            import live_stream_manager
            import manual_live_dvr
            try:
                self._lacasa_auto_drive_stop.set()
            except Exception:
                pass
            try:
                if self._lacasa_wait_stop is not None:
                    self._lacasa_wait_stop.set()
            except Exception:
                pass
            try:
                live_stream_manager.detener_todas_las_sesiones()
            except Exception:
                pass
            try:
                manual_live_dvr.detener_todos_dvr_manuales()
            except Exception:
                pass
            try:
                self._ctrl.detener()
            except Exception:
                pass
            try:
                limpiar_procesos_ffmpeg()
            except Exception:
                pass
            global _TRAY_ICON
            if _TRAY_ICON:
                try:
                    _TRAY_ICON.stop()
                except Exception:
                    pass
            w = self._get_window()
            if w:
                try:
                    w.destroy()
                except Exception:
                    pass
        finally:
            os._exit(0)


_TRAY_ICON = None


def iniciar_system_tray(window, ctrl, base_dir):
    """Bandeja del sistema estilo Steam: minimiza al cerrar y permite salir con clic derecho."""
    global _TRAY_ICON
    try:
        import pystray
        from PIL import Image

        icon_path = Path(base_dir) / "assets" / "icon.png"
        if not icon_path.exists():
            icon_path = Path(__file__).parent / "assets" / "icon.png"

        try:
            img = Image.open(str(icon_path))
        except Exception:
            img = Image.new("RGBA", (64, 64), (124, 58, 237, 255))

        def on_abrir(icon=None, item=None):
            try:
                window.show()
                window.restore()
            except Exception as e:
                log.warning("Fallo al restaurar ventana desde tray: %s", e)

        def on_salir(icon=None, item=None):
            import live_stream_manager
            live_st = False
            try:
                st = live_stream_manager.estado_stream_en_vivo()
                live_st = bool(st.get("activo"))
            except Exception:
                pass
            try:
                import manual_live_dvr
                live_st = live_st or bool(manual_live_dvr.estado_dvr_manual().get("activo"))
            except Exception:
                pass

            trabajo_activo = live_st or bool(ctrl.hilo and ctrl.hilo.is_alive())
            if trabajo_activo:
                import ctypes
                # MB_YESNO (0x04) | MB_ICONWARNING (0x30) | MB_DEFBUTTON2 (0x100)
                res = ctypes.windll.user32.MessageBoxW(
                    0,
                    "Hay una transmisión en vivo o proceso de generación de clips ejecutándose en segundo plano.\n\n"
                    "¿Estás seguro de que deseas detener todos los procesos y salir de ThunderClips?",
                    "ThunderClips · Confirmar Salida",
                    0x04 | 0x30 | 0x100
                )
                if res != 6:  # 6 = IDYES
                    return

            log.info("Cerrando aplicación desde System Tray...")
            try:
                live_stream_manager.detener_grabacion_en_vivo()
            except Exception:
                pass
            try:
                ctrl.detener()
            except Exception:
                pass
            try:
                if _TRAY_ICON:
                    _TRAY_ICON.stop()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                pass
            os._exit(0)

        menu = pystray.Menu(
            pystray.MenuItem("Abrir ThunderClips", on_abrir, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salir de la aplicación", on_salir)
        )

        _TRAY_ICON = pystray.Icon("ThunderClips", img, "ThunderClips · AI Clip Studio", menu)
        t = threading.Thread(target=_TRAY_ICON.run, daemon=True, name="SystemTrayThread")
        t.start()
        log.info("System Tray (bandeja del sistema) iniciado con éxito.")
    except Exception as ex:
        log.warning("No se pudo iniciar System Tray: %s", ex)


def _instrumentar_bridge_api() -> None:
    """Envuelve todos los métodos públicos de BridgeAPI para registrar en el log cada acción, tiempo y error."""
    import functools
    if getattr(BridgeAPI, "_rpc_instrumentado", False):
        return
    BridgeAPI._rpc_instrumentado = True
    lg_rpc = logging.getLogger("zt.rpc")

    for nombre, attr in list(BridgeAPI.__dict__.items()):
        if nombre.startswith("_") or not callable(attr):
            continue
        if nombre in BridgeAPI._RPC_POLLING_SILENCIOSO:
            continue

        def _crear_wrapper(fn_orig, fn_name):
            @functools.wraps(fn_orig)
            def _wrapped(self, *args, **kwargs):
                args_str = ", ".join(_resumir_valor_log(a) for a in args)
                if kwargs:
                    args_str += (", " if args_str else "") + ", ".join(f"{k}={_resumir_valor_log(v)}" for k, v in kwargs.items())
                lg_rpc.info("[RPC ->] %s(%s)", fn_name, args_str)
                t0 = time.perf_counter()
                try:
                    res = fn_orig(self, *args, **kwargs)
                    dt = time.perf_counter() - t0
                    if isinstance(res, dict) and res.get("ok") is False:
                        lg_rpc.warning("[RPC FALLO <-] %s (%.2fs) -> %s", fn_name, dt, _resumir_valor_log(res))
                    else:
                        lg_rpc.info("[RPC OK <-] %s (%.2fs) -> %s", fn_name, dt, _resumir_valor_log(res))
                    return res
                except Exception as exc:
                    dt = time.perf_counter() - t0
                    lg_rpc.error("[RPC EXCEPCION !!] %s falló tras %.2fs: %s", fn_name, dt, exc, exc_info=True)
                    raise
            return _wrapped

        setattr(BridgeAPI, nombre, _crear_wrapper(attr, nombre))


_instrumentar_bridge_api()


def _buscar_msedgewebview2_en_disco() -> Path | None:
    """Devuelve la carpeta del binario real msedgewebview2.exe en disco (no confía solo en el registro)."""
    if not sys.platform.startswith("win"):
        return None
    bases = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft",
    ]
    for base in bases:
        for prod in ("EdgeWebView", "Edge"):
            app_dir = base / prod / "Application"
            if app_dir.exists():
                for exe in sorted(app_dir.glob("*/msedgewebview2.exe"), reverse=True):
                    if exe.is_file() and exe.stat().st_size > 100_000:
                        return exe.parent
    return None


def _webview2_registrado() -> bool:
    """Comprueba que msedgewebview2.exe exista realmente en disco (evita falsos positivos de registro)."""
    if not sys.platform.startswith("win"):
        return True
    return _buscar_msedgewebview2_en_disco() is not None


def _asegurar_webview2_runtime() -> bool:
    """Garantiza que exista WebView2 Chromium real en disco antes de abrir la ventana."""
    if not sys.platform.startswith("win"):
        return True
    es_sandbox = os.environ.get("USERNAME", "").strip().lower() == "wdagutilityaccount"
    if es_sandbox:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            "--no-sandbox --disable-gpu --disable-gpu-compositing --disable-gpu-sandbox"
        )
        log.info("Entorno Windows Sandbox detectado: aplicando flags WebView2 seguros (--no-sandbox --disable-gpu).")

    wv2_dir = _buscar_msedgewebview2_en_disco()
    if wv2_dir is not None:
        webview.settings["WEBVIEW2_RUNTIME_PATH"] = str(wv2_dir)
        log.info("Runtime WebView2 verificado en disco: %s", wv2_dir)
        return True

    # 1. Intentar bootstrapper oficial incluido en bin/
    for cand in (BASE_DIR / "bin" / "MicrosoftEdgeWebView2Setup.exe", BASE_DIR / "MicrosoftEdgeWebView2Setup.exe"):
        if cand.exists():
            log.warning("msedgewebview2.exe no encontrado en disco. Instalando desde %s...", cand)
            try:
                res = subprocess.run([str(cand), "/silent", "/install"], timeout=180)
                log.info("MicrosoftEdgeWebView2Setup.exe finalizó con código=%s", res.returncode)
                wv2_dir = _buscar_msedgewebview2_en_disco()
                if wv2_dir is not None:
                    webview.settings["WEBVIEW2_RUNTIME_PATH"] = str(wv2_dir)
                    log.info("Microsoft Edge WebView2 Runtime instalado correctamente en %s.", wv2_dir)
                    return True
            except Exception as ex_wv:
                log.error("Error instalando WebView2 Runtime: %s", ex_wv)

    # 2. Respaldo: descargar e instalar el instalador offline Standalone x64 oficial de Microsoft
    try:
        import tempfile
        import urllib.request
        standalone_exe = Path(tempfile.gettempdir()) / "TC_WebView2StandaloneX64.exe"
        log.warning("Descargando instalador oficial Standalone x64 de Microsoft Edge WebView2...")
        req = urllib.request.Request(
            "https://go.microsoft.com/fwlink/?linkid=2124701",
            headers={"User-Agent": "ThunderClips/0.3.2"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp, open(standalone_exe, "wb") as out_f:
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                out_f.write(chunk)
        res2 = subprocess.run([str(standalone_exe), "/silent", "/install"], timeout=240)
        log.info("WebView2 Standalone finalizó con código=%s", res2.returncode)
        try:
            standalone_exe.unlink()
        except Exception:
            pass
        wv2_dir = _buscar_msedgewebview2_en_disco()
        if wv2_dir is not None:
            webview.settings["WEBVIEW2_RUNTIME_PATH"] = str(wv2_dir)
            log.info("WebView2 Standalone instalado correctamente en %s.", wv2_dir)
            return True
    except Exception as ex_st:
        log.error("Fallo instalando WebView2 Standalone: %s", ex_st)

    try:
        ctypes.windll.user32.MessageBoxW(
            0,
            "No se pudo instalar Microsoft Edge WebView2 Runtime en este equipo.\n\n"
            "ThunderClips necesita WebView2 (msedgewebview2.exe) para mostrar su interfaz gráfica.\n"
            "Verifica tu conexión a internet o instala Microsoft Edge WebView2 Runtime manualmente.",
            "ThunderClips · Falta motor gráfico WebView2",
            0x00000010 | 0x00040000,
        )
    except Exception:
        pass
    return False


def main():
    _asegurar_instancia_unica()

    global EVENTOS_QUEUE
    q = queue.Queue()
    EVENTOS_QUEUE = q

    # Redirigir logs generales a la cola de eventos HTTP
    raiz = logging.getLogger("zt")
    raiz.setLevel(logging.DEBUG)
    raiz.addHandler(ColaHandler(q))

    ctrl = Controller(q)
    configurar_log_en_disco(Path(ctrl.cfg.work_dir) / "logs")

    if not _asegurar_webview2_runtime():
        sys.exit(1)
    window_holder = [None]
    api = BridgeAPI(ctrl, lambda: window_holder[0])
    global _BRIDGE_API_INSTANCE
    _BRIDGE_API_INSTANCE = api

    # Iniciar servidor HTTP multihilo interno con puerto fijo preferido (mantiene localStorage entre reinicios)
    try:
        server = ThreadedHTTPServer(("127.0.0.1", 18765), RangeMediaHandler)
    except OSError:
        server = ThreadedHTTPServer(("127.0.0.1", 0), RangeMediaHandler)
    server.daemon_threads = True
    port = server.server_address[1]
    t_http = threading.Thread(target=server.serve_forever, daemon=True)
    t_http.start()
    app_url = f"http://127.0.0.1:{port}/web/index.html"
    log.info("Servidor multimedia iniciado en %s", app_url)

    # Crear la ventana de Windows con Edge WebView2 (GPU acelerada)
    window = webview.create_window(
        title="ThunderClips · AI Clip Studio",
        url=app_url,
        js_api=api,
        width=1280,
        height=860,
        min_size=(820, 600),
        background_color="#080b11",
        maximized=True,
    )
    window_holder[0] = window

    # Confirmación de cierre al pulsar [X]: Salir o Dejar Minimizada (despacho asíncrono para evitar deadlocks)
    def on_closing():
        try:
            import updater as _up
            if _up.es_actualizacion_obligatoria_pendiente(solo_cache=True):
                if _up.esta_descargando_actualizacion():
                    return False
                log.info("Cierre directo en modo actualización obligatoria (Salir).")
                threading.Thread(target=api.salir_completamente, daemon=True, name="MandatoryExit").start()
                return False
        except Exception:
            pass
        log.info("Cierre interceptado: solicitando confirmación al usuario (Salir o Dejar Minimizada).")
        def _mostrar_modal_async():
            time.sleep(0.06)
            try:
                window.evaluate_js("if (window.mostrarModalConfirmacionCierre) { window.mostrarModalConfirmacionCierre(); }")
            except Exception as e:
                log.warning("Fallo al disparar modal de cierre en UI: %s", e)
        threading.Thread(target=_mostrar_modal_async, daemon=True, name="CloseDialogTrigger").start()
        return False

    window.events.closing += on_closing

    # Iniciar System Tray
    iniciar_system_tray(window, ctrl, BASE_DIR)

    # Centinela de Cuenta e Integridad de Licencia en Tiempo Real (Heartbeat cada 25 s)
    def _vigilancia_remota_cuentas():
        estuvo_activo = LICENSE_MANAGER.is_valid()
        while True:
            time.sleep(25)
            try:
                estado = AUTH_MANAGER.verificar_estado_actual(forzar=True)
                bloqueado_remoto = (
                    estado.get("baneado")
                    or estado.get("inactivo")
                    or estado.get("expirado")
                    or estado.get("hwid_invalido")
                    or estado.get("red_insegura")
                    or estado.get("sin_conexion")
                )
                es_valido_ahora = LICENSE_MANAGER.is_valid()

                if es_valido_ahora:
                    estuvo_activo = True

                if bloqueado_remoto or (estuvo_activo and not es_valido_ahora):
                    estuvo_activo = False
                    try:
                        ctrl.detener()
                    except Exception:
                        pass
                    try:
                        import live_stream_manager
                        live_stream_manager.detener_todas_las_sesiones()
                    except Exception:
                        pass
                    try:
                        import manual_live_dvr
                        manual_live_dvr.detener_todos_dvr_manuales()
                    except Exception:
                        pass
                    win = window_holder[0]
                    if win:
                        motivo = (
                            estado.get("motivo_bloqueo")
                            or estado.get("mensaje")
                            or "La licencia o sesión perdió validez. Vuelve a iniciar sesión."
                        )
                        win.evaluate_js(
                            f"if (window.notificarExpulsionCuenta) {{ window.notificarExpulsionCuenta({json.dumps(motivo)}); }}"
                        )
            except Exception as e:
                log.debug("Error en chequeo de cuentas en vivo: %s", e)
    # En edición Open Source se desactiva el centinela remoto de cuentas/licencias Supabase
    if not OPEN_SOURCE_MODE:
        threading.Thread(target=_vigilancia_remota_cuentas, daemon=True, name="AccountGuardHeartbeat").start()

    # Verificar renderer real de pywebview y enganchar diagnóstico WebView2
    try:
        import webview.platforms.winforms as _wf
        renderer_actual = getattr(_wf, "renderer", "desconocido")
        log.info("Renderer pywebview seleccionado: %s (is_chromium=%s)", renderer_actual, getattr(_wf, "is_chromium", "?"))
        if renderer_actual != "edgechromium":
            ctypes.windll.user32.MessageBoxW(
                0,
                f"No se pudo activar Edge Chromium (pywebview seleccionó '{renderer_actual}').\n\n"
                "Verifica la instalación de Microsoft Edge WebView2 Runtime.\n"
                f"Log: {Path(ctrl.cfg.work_dir) / 'logs' / 'thunderclips.log'}",
                "ThunderClips · Error de motor WebView2",
                0x00000010 | 0x00040000,
            )
            sys.exit(1)

        import webview.platforms.edgechromium as _ec
        _orig_on_ready = _ec.EdgeChrome.on_webview_ready

        def _hook_on_ready(self_ec, sender, args):
            if not args.IsSuccess:
                err_txt = str(args.InitializationException)
                log.error("CoreWebView2InitializationCompleted FALLO: %s", err_txt)
                try:
                    ctypes.windll.user32.MessageBoxW(
                        0,
                        "Edge WebView2 falló al inicializar en este entorno:\n\n" + err_txt[:800],
                        "ThunderClips · Error WebView2",
                        0x00000010 | 0x00040000,
                    )
                except Exception:
                    pass
            return _orig_on_ready(self_ec, sender, args)

        _ec.EdgeChrome.on_webview_ready = _hook_on_ready
    except SystemExit:
        raise
    except Exception as _ex_hook:
        log.warning("No se pudo enganchar diagnóstico WebView2: %s", _ex_hook)

    _ui_cargada = threading.Event()

    def _al_cargar_ui():
        _ui_cargada.set()
        log.info("[UI] Evento loaded de WebView2 disparado correctamente.")

    window.events.loaded += _al_cargar_ui

    def _watchdog_pantalla_negra():
        if not _ui_cargada.wait(20.0):
            log.warning("[WATCHDOG] WebView2 sigue inicializando tras 20 s; esperando carga completa...")
            if not _ui_cargada.wait(25.0):
                log.error("[WATCHDOG] WebView2 no disparó loaded en 45 s. URL=%s", app_url)
                try:
                    ctypes.windll.user32.MessageBoxW(
                        0,
                        "La interfaz tardó más de 45 s en cargar o WebView2 no pudo renderizar.\n\n"
                        f"URL: {app_url}\n"
                        f"Revisa el log: {Path(ctrl.cfg.work_dir) / 'logs' / 'thunderclips.log'}",
                        "ThunderClips · Diagnóstico de arranque",
                        0x00000030 | 0x00040000,
                    )
                except Exception:
                    pass

    threading.Thread(target=_watchdog_pantalla_negra, daemon=True, name="UIWatchdog").start()

    # Carpeta de datos WebView2 garantizada con permisos de escritura
    wv2_cache = Path(os.environ.get("LOCALAPPDATA", str(BASE_DIR))) / "ThunderClips" / "WebView2Cache"
    wv2_cache.mkdir(parents=True, exist_ok=True)

    # Iniciar la ventana con el motor Edge Chromium nativo
    webview.start(gui="edgechromium", debug=False, private_mode=False, storage_path=str(wv2_cache))


if __name__ == "__main__":
    main()
