"""Motor de Directos en Vivo: Ingesta en tiempo real con segmentación continua (HLS rolling chunks)

y extracción paralela de clips virales 9:16 para Twitch, Kick, YouTube Live y TikTok Live."""

from __future__ import annotations


import json
import logging
import os
import queue
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import ffmpeg
import yt_dlp

from analyzer import Clip
from config import Config
import editor
import transcriber

log = logging.getLogger("zt.live")

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _calidad_a_max_h(calidad: str) -> int:
    c = str(calidad or "best").strip().lower()
    if "480" in c:
        return 480
    if "720" in c:
        return 720
    return 1080


def _elegir_variante_m3u8(m3u8_text: str, base_url: str, calidad: str = "best") -> str:
    """Dada una playlist maestra HLS (#EXT-X-STREAM-INF), escoge la variante acorde a la calidad."""
    if not m3u8_text or "#EXT-X-STREAM-INF" not in m3u8_text:
        return ""
    max_h = _calidad_a_max_h(calidad)
    variantes: list[tuple[int, str]] = []
    lineas = m3u8_text.splitlines()
    for idx, ln in enumerate(lineas):
        if ln.startswith("#EXT-X-STREAM-INF:") and idx + 1 < len(lineas):
            nxt = ""
            for j in range(idx + 1, len(lineas)):
                cand = lineas[j].strip()
                if cand and not cand.startswith("#"):
                    nxt = urllib.parse.urljoin(base_url, cand)
                    break
            if not nxt:
                continue
            m_res = re.search(r"RESOLUTION=\d+x(\d+)", ln)
            h = int(m_res.group(1)) if m_res else 720
            variantes.append((h, nxt))
    if not variantes:
        return ""
    # Filtrar audio_only (h==0) si hay vídeo real
    con_video = [v for v in variantes if v[0] > 0]
    pool = con_video or variantes
    acotadas = [v for v in pool if v[0] <= max_h]
    if acotadas:
        acotadas.sort(key=lambda x: x[0], reverse=True)
        return acotadas[0][1]
    pool.sort(key=lambda x: x[0])
    return pool[0][1]


def _ytdlp_opts_live(format_spec: str | None = None, timeout: int = 10, player_clients: list[str] | None = None) -> dict:
    """Opciones yt-dlp optimizadas para directos (YouTube android/web devuelve HLS muxed con audio+vídeo reales)."""
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": timeout,
    }
    if player_clients is None:
        opts["extractor_args"] = {"youtube": {"player_client": ["android", "web"]}}
    elif player_clients:
        opts["extractor_args"] = {"youtube": {"player_client": player_clients}}
    if format_spec:
        opts["format"] = format_spec
    return opts


def _seleccionar_mejor_hls_de_info(inf: dict, calidad: str = "best") -> tuple[str, dict]:
    """Elige prioritariamente un stream HLS/HTTP muxed (vídeo+audio juntos) respetando la calidad objetivo."""
    if not isinstance(inf, dict):
        return "", {}
    max_h = _calidad_a_max_h(calidad)
    formats = list(inf.get("formats", []) or [])
    hdrs_base = dict(inf.get("http_headers") or {})

    # Ordenar formatos: primero los que caben en <= max_h (de mayor a menor altura), luego el resto
    def _sort_key(f: dict) -> tuple[int, int, int]:
        h = int(f.get("height") or 0)
        fits = 1 if (0 < h <= max_h) else (1 if h == 0 else 0)
        es_avc = 1 if str(f.get("vcodec") or "").startswith(("avc", "h264")) else 0
        return (fits, h if fits else -h, es_avc)

    candidatos = sorted(formats, key=_sort_key, reverse=True)

    # 1. Preferir formato HLS con video + audio muxed (evita streams video-only como itag 312)
    for f in candidatos:
        u_str = f.get("url", "") or ""
        if (".m3u8" in u_str or "manifest" in u_str) and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none"):
            return u_str, dict(f.get("http_headers") or hdrs_base)
    # 2. Cualquier stream directo muxed (ej. Kick / TikTok / progressive)
    for f in candidatos:
        u_str = f.get("url", "") or ""
        if u_str.startswith("http") and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none"):
            return u_str, dict(f.get("http_headers") or hdrs_base)
    # 3. URL directa ya resuelta en el root info
    cand = inf.get("url") or ""
    if cand.startswith("http"):
        return cand, hdrs_base
    # 4. Cualquier HLS o URL HTTP disponible
    for f in candidatos:
        u_str = f.get("url", "") or ""
        if u_str.startswith("http") and (".m3u8" in u_str or "manifest" in u_str or ".mpd" in u_str or ".flv" in u_str):
            return u_str, dict(f.get("http_headers") or hdrs_base)
    if formats and (formats[-1].get("url") or "").startswith("http"):
        return formats[-1]["url"], dict(formats[-1].get("http_headers") or hdrs_base)
    return "", hdrs_base


def _extract_ytdlp_stream_url(url: str, calidad: str = "best") -> tuple[str, dict]:
    """Extrae URL directa de transmisión con cascada multi-cliente vía API Python de yt-dlp."""
    url = limpiar_url_directo(url)
    max_h = _calidad_a_max_h(calidad)
    fmt_spec = (
        f"best[height<={max_h}][vcodec!=none][acodec!=none]/"
        f"best[vcodec!=none][acodec!=none]/bv*[height<={max_h}]+ba/best/b"
    )
    intentos = [
        (["android", "web"], fmt_spec),
        (["android", "web"], None),
        ([], fmt_spec),   # cliente yt-dlp por defecto (mweb/tv fallback)
        ([], None),
    ]
    for clients, fspec in intentos:
        try:
            with yt_dlp.YoutubeDL(_ytdlp_opts_live(format_spec=fspec, timeout=12, player_clients=clients)) as ydl:
                inf = ydl.extract_info(url, download=False)
                s_u, s_h = _seleccionar_mejor_hls_de_info(inf, calidad=calidad)
                if s_u and _es_stream_url_valida(s_u):
                    return s_u, s_h
        except Exception as ex:
            log.debug("yt-dlp live intento clients=%s fmt=%s falló para %s: %s", clients, bool(fspec), url, ex)
    return "", {}


class _LocalHLSRelay:
    """Relay HTTP/HLS local en Python (requests + certifi) para servir streams HTTPS a FFmpeg por localhost sin errores TLS/Sandbox."""

    def __init__(self, target_url: str, headers_dict: dict | None = None, on_bytes=None):
        import base64
        import http.server
        import socketserver
        import requests

        self._b64 = base64
        self._stop = False
        self._on_bytes = on_bytes
        sess = requests.Session()
        clean_hdrs = {
            str(k): str(v)
            for k, v in (headers_dict or {}).items()
            if v and str(k).lower() not in ("host", "content-length", "sec-fetch-mode")
        }
        if "User-Agent" not in clean_hdrs:
            clean_hdrs["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

        relay_ref = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if relay_ref._stop:
                    self.send_error(503)
                    return
                parsed = urllib.parse.urlparse(self.path)
                if not parsed.path.startswith("/proxy"):
                    self.send_error(404)
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                b64_u = (qs.get("u") or [""])[0]
                if not b64_u:
                    self.send_error(400)
                    return
                try:
                    pad = "=" * ((4 - len(b64_u) % 4) % 4)
                    remote_u = relay_ref._b64.urlsafe_b64decode((b64_u + pad).encode("ascii")).decode("utf-8")
                except Exception:
                    self.send_error(400)
                    return

                try:
                    ext_rem = os.path.splitext(urllib.parse.urlparse(remote_u).path)[1].lower()
                    es_seg_ext = ext_rem in (".ts", ".mp4", ".m4s", ".m4a", ".aac", ".key")
                    es_manifest_hint = (not es_seg_ext) and (ext_rem == ".m3u8" or ".m3u8" in remote_u.lower() or "manifest" in remote_u.lower())
                    if es_manifest_hint:
                        r = sess.get(remote_u, headers=clean_hdrs, timeout=15)
                        r.raise_for_status()
                        ct = r.headers.get("Content-Type", "application/vnd.apple.mpegurl")
                        txt = r.text
                        if "#EXTM3U" in txt:
                            rewritten = []
                            base_u = r.url

                            def _px_url(raw_u: str) -> str:
                                abs_u = urllib.parse.urljoin(base_u, raw_u)
                                enc = relay_ref._b64.urlsafe_b64encode(abs_u.encode("utf-8")).decode("ascii").rstrip("=")
                                ext_u = os.path.splitext(urllib.parse.urlparse(abs_u).path)[1].lower()
                                if ext_u in (".ts", ".mp4", ".m4s", ".m4a", ".aac", ".key", ".m3u8"):
                                    pass
                                elif ".m3u8" in abs_u.lower() or "manifest" in abs_u.lower():
                                    ext_u = ".m3u8"
                                else:
                                    ext_u = ".ts"
                                return f"http://127.0.0.1:{srv.server_address[1]}/proxy/seg{ext_u}?u={enc}"

                            for ln in txt.splitlines():
                                s_ln = ln.strip()
                                if not s_ln:
                                    rewritten.append(ln)
                                elif s_ln.startswith("#"):
                                    if 'URI="' in ln:
                                        ln = re.sub(r'URI="([^"]+)"', lambda m: f'URI="{_px_url(m.group(1))}"', ln)
                                    rewritten.append(ln)
                                else:
                                    rewritten.append(_px_url(s_ln))
                            payload = "\n".join(rewritten).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                            self.send_header("Content-Length", str(len(payload)))
                            self.end_headers()
                            self.wfile.write(payload)
                            if relay_ref._on_bytes and payload:
                                relay_ref._on_bytes(len(payload))
                            return
                        data_b = r.content
                        self.send_response(200)
                        self.send_header("Content-Type", ct)
                        self.send_header("Content-Length", str(len(data_b)))
                        self.end_headers()
                        self.wfile.write(data_b)
                        if relay_ref._on_bytes and data_b:
                            relay_ref._on_bytes(len(data_b))
                        return

                    with sess.get(remote_u, headers=clean_hdrs, stream=True, timeout=20) as r:
                        r.raise_for_status()
                        self.send_response(200)
                        self.send_header("Content-Type", r.headers.get("Content-Type", "application/octet-stream"))
                        if r.headers.get("Content-Length"):
                            self.send_header("Content-Length", r.headers["Content-Length"])
                        self.end_headers()
                        for chunk in r.iter_content(chunk_size=65536):
                            if relay_ref._stop:
                                break
                            if chunk:
                                self.wfile.write(chunk)
                                if relay_ref._on_bytes:
                                    relay_ref._on_bytes(len(chunk))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                except Exception as ex:
                    log.debug("Relay HLS error (%s): %s", remote_u[:80], ex)
                    try:
                        self.send_error(502)
                    except Exception:
                        pass

        class _RelaySrv(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        srv = _RelaySrv(("127.0.0.1", 0), _Handler)
        self._srv = srv
        self._sess = sess
        self._th = threading.Thread(target=srv.serve_forever, daemon=True, name="HLSRelay")
        self._th.start()
        enc0 = base64.urlsafe_b64encode(target_url.encode("utf-8")).decode("ascii").rstrip("=")
        ext_raw0 = os.path.splitext(urllib.parse.urlparse(target_url).path)[1].lower()
        if ext_raw0 in (".m3u8", ".mp4", ".flv", ".ts"):
            ext0 = ext_raw0
        elif ".m3u8" in target_url.lower() or "manifest" in target_url.lower():
            ext0 = ".m3u8"
        elif ".flv" in target_url.lower():
            ext0 = ".flv"
        else:
            ext0 = ".mp4"
        self.local_url = f"http://127.0.0.1:{srv.server_address[1]}/proxy/live{ext0}?u={enc0}"

    def stop(self) -> None:
        self._stop = True
        try:
            self._srv.shutdown()
            self._srv.server_close()
        except Exception:
            pass
        try:
            self._sess.close()
        except Exception:
            pass


def _http_get_text(url: str, headers: dict | None = None, timeout: int = 8) -> str:
    """GET HTTP/HTTPS con cascada requests + curl_cffi TLS Chrome para evitar 403/Cloudflare en Kick/Windows."""
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"}
    if headers:
        hdrs.update(headers)
    try:
        import requests
        r = requests.get(url, headers=hdrs, timeout=timeout)
        if r.status_code not in (403, 429, 503):
            r.raise_for_status()
            return r.text
    except Exception:
        pass
    try:
        from curl_cffi import requests as c_requests
        r_cf = c_requests.get(url, headers=hdrs, impersonate="chrome", timeout=timeout)
        if r_cf.status_code < 400:
            return r_cf.text
    except Exception:
        pass
    ctx = None
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _resolver_con_streamlink(url: str, calidad: str = "best") -> tuple[Any, str, dict]:
    """Combina Streamlink Python API para resolver y abrir streams HLS/HTTP sin cortes ni anuncios Twitch/Kick."""
    try:
        import streamlink
        sess = streamlink.Streamlink()
        sess.set_option("stream-segment-threads", 3)
        sess.set_option("hls-live-edge", 3)
        streams = sess.streams(limpiar_url_directo(url))
        if not streams:
            return None, "", {}
        c = str(calidad or "best").strip().lower()
        if "480" in c:
            orden = ["480p60", "480p", "480p30", "360p", "720p", "worst", "best"]
        elif "720" in c:
            orden = ["720p60", "720p", "720p30", "1080p", "480p", "best"]
        else:
            orden = ["1080p60", "1080p", "best", "720p60", "720p", "480p"]
        elegido = None
        for k in orden:
            if k in streams:
                elegido = streams[k]
                break
        if elegido is None:
            cand_keys = [k for k in streams.keys() if k not in ("audio_only", "worst")]
            if cand_keys:
                elegido = streams[cand_keys[0]]
            elif "best" in streams:
                elegido = streams["best"]
        if elegido is None:
            return None, "", {}
        s_url = str(getattr(elegido, "url", "") or "")
        hdrs = dict(getattr(sess, "http", None).headers) if getattr(sess, "http", None) else {}
        return elegido, s_url, hdrs
    except Exception as ex_sl:
        log.debug("Streamlink no pudo resolver %s: %s", url, ex_sl)
        return None, "", {}


def _tamano_archivo_fresco(p: Path) -> int:
    """Lee el tamaño real EOF en Windows NTFS evitando caché obsoleta de stat().st_size."""
    try:
        with open(p, "rb") as fp:
            fp.seek(0, os.SEEK_END)
            return int(fp.tell())
    except Exception:
        try:
            return int(p.stat().st_size)
        except Exception:
            return 0


def _http_get_bytes(url: str, headers: dict | None = None, timeout: int = 8) -> bytes:
    """GET binario usando certifi/requests para descargar miniaturas y avatares en Windows Sandbox."""
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"}
    if headers:
        hdrs.update(headers)
    try:
        import requests
        r = requests.get(url, headers=hdrs, timeout=timeout)
        r.raise_for_status()
        return r.content
    except Exception:
        ctx = None
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            ctx = ssl.create_default_context()
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read()


def _http_post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 8) -> dict:
    """POST JSON usando certifi/requests para APIs como Twitch GQL en Windows Sandbox."""
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Content-Type": "application/json",
    }
    if headers:
        hdrs.update(headers)
    try:
        import requests
        r = requests.post(url, json=payload, headers=hdrs, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception:
        ctx = None
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            ctx = ssl.create_default_context()
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))


def limpiar_url_directo(url: str) -> str:
    """Sanitiza una URL de directo eliminando logs pegados por accidente, espacios y caracteres de control."""
    if not url or not isinstance(url, str):
        return ""
    u = url.strip()
    # Si accidentalmente se pegaron o concatenaron logs (HH:MM:SS o [zt]) sin romper host:puerto (127.0.0.1:58803)
    u = re.split(r'\s+\d{1,2}:\d{2}(?::\d{2})?|\d{1,2}:\d{2}:\d{2}|\[zt\]|\[', u)[0].strip()

    # Buscar si viene una URL https?:// completa
    m = re.search(r"https?://[^\s\"'<>]+", u)
    if m:
        u = m.group(0)
    else:
        m_noh = re.search(r"[a-zA-Z0-9.\-]+\.[a-z]{2,}/[^\s\"'<>]+", u)
        if m_noh:
            u = "https://" + m_noh.group(0)

    # TikTok Live: preservar puntos en @usuario.nombre y conservar/normalizar /live (yt-dlp tiktok:live)
    m_tk = re.match(r"^(https?://(?:www\.|vm\.|vt\.)?tiktok\.com/@([a-zA-Z0-9_.\-]+))(?:/live)?(?:[/?#].*)?$", u, re.I)
    if m_tk and "/video/" not in u.lower():
        u = f"https://www.tiktok.com/@{m_tk.group(2)}/live"
    else:
        # Para Kick y Twitch, cortar estrictamente al final del username
        m_clean = re.match(r"^(https?://(?:www\.)?(?:kick\.com/|twitch\.tv/))([a-zA-Z0-9_\-]+)", u, re.I)
        if m_clean:
            u = f"{m_clean.group(1)}{m_clean.group(2)}"

    # Limpiar parámetros de rastreo (?si=..., ?feature=...) y normalizar canales YT -> /live
    if ("youtube.com" in u.lower() or "youtu.be" in u.lower()):
        if "?" in u:
            u = re.sub(r"([?&])(si|pp|feature)=[^&]*", "", u).rstrip("?&")
        m_yt_ch = re.match(r"^(https?://(?:www\.|m\.)?youtube\.com/(?:@[^/?#]+|c/[^/?#]+|channel/[^/?#]+))/?$", u, re.I)
        if m_yt_ch:
            u = m_yt_ch.group(1) + "/live"

    # Limpiar cualquier caracter de control invisible o no imprimible
    u = re.sub(r'[\x00-\x1f\x7f-\x9f]', '', u).strip()
    return u


def _es_stream_url_valida(u: str) -> bool:
    """Comprueba si una URL resuelta es utilizable para captura en vivo (HLS, DASH, FLV o progresivo HTTP)."""
    if not u or not isinstance(u, str):
        return False
    low = u.lower().strip()
    if not low.startswith(("http://", "https://")):
        return False
    return any(
        tok in low
        for tok in (".m3u8", "manifest", ".mpd", ".flv", ".ts", "googlevideo.com", "ttvnw.net", "playback.live-video.net", "tiktokcdn", "/live/", "playlist")
    )


def detectar_plataforma(url: str) -> str:
    """Identifica la plataforma de transmisión a partir de la URL."""
    u = limpiar_url_directo(url).lower()
    if "twitch.tv" in u:
        return "twitch"
    if "kick.com" in u:
        return "kick"
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "tiktok.com" in u:
        return "tiktok"
    return "desconocido"


def es_url_video_grabado(url: str) -> bool:
    """Detecta si la URL o ruta corresponde a un vídeo grabado (VOD/archivo) y no a un directo en caliente."""
    if not url or not isinstance(url, str):
        return False
    u = url.lower().strip()
    if any(u.endswith(ext) for ext in [".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m4v"]):
        return True
    if re.match(r"^[a-zA-Z]:[\\/]", u) or u.startswith(("\\", "/")):
        return True
    if "youtube.com/shorts/" in u:
        return True
    if "twitch.tv/videos/" in u:
        return True
    if "kick.com/video/" in u:
        return True
    if "tiktok.com/@" in u and "/video/" in u:
        return True
    return False


def componer_miniatura_directo_con_avatar(stream_thumb_path_or_url: str, avatar_url: str, out_path: Path, canal: str = "") -> str:
    """Superpone el logo/avatar del canal con marco circular y sombra en la esquina inferior derecha
    de la miniatura real del stream, garantizando el nuevo estándar visual de directos."""
    try:
        from PIL import Image, ImageDraw, ImageOps
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        bg = None
        # 1. Base Stream Image
        if stream_thumb_path_or_url:
            p_local = Path(str(stream_thumb_path_or_url).split("?")[0].lstrip("/"))
            if p_local.exists():
                try:
                    bg = Image.open(str(p_local)).convert("RGB")
                except Exception:
                    pass
            elif str(stream_thumb_path_or_url).startswith(("http://", "https://")):
                try:
                    import io
                    raw_b = _http_get_bytes(str(stream_thumb_path_or_url), timeout=8)
                    bg = Image.open(io.BytesIO(raw_b)).convert("RGB")
                except Exception:
                    pass

        if bg is None:
            bg = Image.new("RGB", (1280, 720), (22, 24, 28))
            d = ImageDraw.Draw(bg)
            txt = f"DIRECTO EN VIVO: {(canal.upper() if canal else 'STREAM')}"
            d.text((450, 340), txt, fill=(255, 255, 255))
        else:
            bg = ImageOps.fit(bg, (1280, 720), centering=(0.5, 0.5))

        # 2. Avatar / Logo del canal
        av = None
        if avatar_url and str(avatar_url).startswith(("http://", "https://")):
            try:
                import io
                raw_av = _http_get_bytes(str(avatar_url), timeout=8)
                av = Image.open(io.BytesIO(raw_av)).convert("RGBA")
            except Exception:
                pass
        elif avatar_url and Path(str(avatar_url).split("?")[0].lstrip("/")).exists():
            try:
                av = Image.open(str(Path(str(avatar_url).split("?")[0].lstrip("/")))).convert("RGBA")
            except Exception:
                pass

        size = (150, 150)
        if av is None:
            av = Image.new("RGBA", size, (220, 38, 38, 255))
            d = ImageDraw.Draw(av)
            letra = (canal[:1] if canal else "S").upper()
            d.text((60, 50), letra, fill=(255, 255, 255))
        else:
            av = ImageOps.fit(av, size, centering=(0.5, 0.5))

        # Recorte circular con anti-aliasing
        mask = Image.new("L", size, 0)
        m_draw = ImageDraw.Draw(mask)
        m_draw.ellipse((0, 0) + size, fill=255)
        av.putalpha(mask)

        # Marco circular blanco con sombra
        border_w = 5
        full_size = (size[0] + border_w * 2, size[1] + border_w * 2)
        border_img = Image.new("RGBA", full_size, (0, 0, 0, 0))
        b_draw = ImageDraw.Draw(border_img)
        b_draw.ellipse((0, 0, full_size[0] - 1, full_size[1] - 1), fill=(0, 0, 0, 160))
        b_draw.ellipse((border_w - 2, border_w - 2, full_size[0] - border_w + 1, full_size[1] - border_w + 1), fill=(255, 255, 255, 255))
        border_img.paste(av, (border_w, border_w), av)

        # Pegar en la esquina inferior derecha con margen
        pos = (bg.width - border_img.width - 24, bg.height - border_img.height - 24)
        bg.paste(border_img, pos, border_img)
        bg.save(str(out_path), "JPEG", quality=95)
        return str(out_path)
    except Exception as e_comp:
        log.warning("No se pudo componer miniatura con avatar: %s", e_comp)
        return stream_thumb_path_or_url


def _normalizar_dia_reality(raw: str) -> str:
    """Normaliza etiquetas como 'dia 1', 'Día 01', 'Day 2', 'Jornada 3' -> 'Día N'."""
    m = re.search(r'(?:d[ií]a|day|jornada)\s*[:#-]?\s*(\d+)', str(raw or ""), re.IGNORECASE)
    if m:
        return f"Día {int(m.group(1))}"
    return str(raw or "").strip()


def resolver_session_id_directo(work_dir: Path, url: str, plat: str, canal: str = "") -> str:
    """Busca si hoy (o en la madrugada de la misma jornada < 6 AM) ya existe un álbum de directo
    para este canal/URL para agrupar los clips en un único módulo organizado."""
    from library import Biblioteca
    bib = Biblioteca(work_dir)
    ahora = time.localtime()
    fecha_hoy = time.strftime("%Y-%m-%d", ahora)
    fecha_ayer = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)) if ahora.tm_hour < 6 else ""
    slug = re.sub(r"[^a-zA-Z0-9_]", "", (canal or (url.rstrip('/').split('/')[-1] if url else "streamer"))).lower()
    session_id_dia = f"live_{plat}_{slug}_{time.strftime('%Y%m%d', ahora)}"

    with bib._lock:
        d = bib._leer()
        fechas_validas = [f for f in (fecha_hoy, fecha_ayer) if f]
        for f_chk in fechas_validas:
            for vid, v in d.get("videos", {}).items():
                if v.get("es_directo"):
                    mismo_url = bool(url and v.get("url") == url)
                    mismo_canal = bool(canal and v.get("canal", "").lower() == canal.lower())
                    if mismo_url or mismo_canal:
                        creado = v.get("creado", "")
                        if creado.startswith(f_chk) and slug in vid.lower():
                            log.info("Directo existente detectado (%s). Reutilizando álbum: %s", canal or url, vid)
                            return vid
    return session_id_dia


def _generar_metadatos_contextuales(canal: str, plat: str, ini: float, fin: float, segms: list[dict], tipo_evento: str = "Momento Destacado", idioma: str = "es") -> tuple[str, str, str, str]:
    """Genera titular, gancho y descripción coherentes basados en frases reales completas de Whisper,
    sin dejar signos colgantes (,!) ni cortes a mitad de palabra."""
    es_en = str(idioma or "es").strip().lower().startswith("en")
    frases = [s["text"].strip() for s in segms if s.get("start", 0) >= (ini - 1.5) and s.get("end", 0) <= (fin + 1.5) and s.get("text", "").strip()]
    if frases:
        # Elegir frase con más contenido narrativo (descartando exclamaciones vacías o muy cortas)
        frase_clave = max(frases, key=lambda f: len(re.sub(r"[^a-zA-ZáéíóúÁÉÍÓÚñÑ0-9 ]", "", f)))
        frase_limpia = re.sub(r'^[¿¡"\'\s.,;:—\-]+|[?!¡"\'\s.,;:—\-]+$', '', frase_clave).strip()
        palabras = [p for p in frase_limpia.split() if p]
        conectores_colgantes = (
            {"and", "or", "the", "a", "an", "to", "of", "in", "on", "for", "with", "at", "by", "from", "is", "are", "was", "i", "my", "you", "it"}
            if es_en else
            {"y", "de", "a", "que", "la", "el", "los", "las", "en", "con", "por", "para", "un", "una", "voy", "me", "te", "se", "lo", "su"}
        )
        p_hud = []
        for w in palabras[:5]:
            w_cl = re.sub(r'^[,.;:!?¿¡"\']+|[,.;:!?¿¡"\']+$', '', w)
            if not w_cl:
                continue
            cand = " ".join(p_hud + [w_cl])
            if len(cand) > 28 and p_hud:
                break
            p_hud.append(w_cl)
        while len(p_hud) > 2 and p_hud[-1].lower() in conectores_colgantes:
            p_hud.pop()
        titular_corto = " ".join(p_hud).upper() if p_hud else (f"{canal.upper()} REACTION" if es_en else f"REACCIÓN DE {canal.upper()}")
        frase_breve = frase_limpia
        if len(frase_breve) > 54:
            cort = frase_breve[:54].rsplit(" ", 1)[0].strip()
            frase_breve = re.sub(r'[,.;:]+$', '', cort) if len(cort) >= 18 else frase_breve[:54]

        if es_en:
            titulo = f"{canal}: \"{frase_breve}\"" if len(frase_breve) > 8 else f"{canal} Live Reaction!"
            hook = frase_limpia if len(frase_limpia) > 6 else f"Watch what just happened live on {canal}'s stream!"
            titulo_pantalla = titular_corto if titular_corto else f"LIVE {canal.upper()}"
            descripcion = f"Live highlight from {canal}: \"{frase_limpia}\". Streaming live on {plat.capitalize()}."
        else:
            titulo = f"{canal}: \"{frase_breve}\"" if len(frase_breve) > 8 else f"¡Reacción de {canal} en directo!"
            hook = frase_limpia if len(frase_limpia) > 6 else f"¡Mira lo que pasó en vivo con {canal}!"
            titulo_pantalla = titular_corto if titular_corto else f"DIRECTO {canal.upper()}"
            descripcion = f"Momento en vivo de {canal}: \"{frase_limpia}\". Transmisión en directo por {plat.capitalize()}."
    else:
        if es_en:
            titulo = f"{canal} Live Highlight!"
            hook = f"Crazy live moment on {canal}'s stream!"
            titulo_pantalla = f"LIVE · {canal.upper()}"
            descripcion = f"Top reaction from {canal} during their {plat.capitalize()} livestream."
        else:
            titulo = f"¡Reacción de {canal} en vivo!"
            hook = f"¡Reacción en directo de {canal}!"
            titulo_pantalla = f"EN DIRECTO · {canal.upper()}"
            descripcion = f"Reacción destacada de {canal} durante su transmisión en vivo en {plat.capitalize()}."
    return titulo, hook, titulo_pantalla, descripcion


def _extraer_kick_canal(url: str, calidad: str = "best", capturar_preview: bool = True) -> dict:
    """Consulta API pública / respaldo HTML de Kick para obtener thumbnail, avatar, estado y HLS."""
    url = limpiar_url_directo(url)
    m = re.search(r"kick\.com/([a-zA-Z0-9_\-]+)", url, re.I)
    if not m:
        return {}
    slug = m.group(1).lower().strip()
    if slug in ("video", "categories", "clips", "search", "following"):
        return {}
    hdrs_kick = {
        "Referer": f"https://kick.com/{slug}",
        "Origin": "https://kick.com",
        "Accept": "application/json, text/plain, */*",
    }
    data = {}
    for ep in (f"https://kick.com/api/v2/channels/{slug}", f"https://kick.com/api/v1/channels/{slug}"):
        try:
            data = json.loads(_http_get_text(ep, headers=hdrs_kick, timeout=6))
            if isinstance(data, dict) and (data.get("user") or "livestream" in data):
                break
        except Exception:
            continue
    try:
        if not data:
            # Respaldo HTML si la API JSON fue bloqueada temporalmente
            try:
                html_og = _http_get_text(f"https://kick.com/{slug}", timeout=5)
                m_pb = re.search(r'https?:\\?/\\?/[^"\'\s<>]+\.m3u8[^"\'\s<>]*', html_og)
                m_og_t = re.search(r'<meta property="og:title" content="([^"]+)"', html_og)
                m_og_i = re.search(r'<meta property="og:image" content="([^"]+)"', html_og)
                if m_pb:
                    pb_clean = m_pb.group(0).replace("\\/", "/")
                    tit_h = m_og_t.group(1).replace(" - Watch Live on KICK", "").strip() if m_og_t else f"Transmisión de {slug} en Kick"
                    th_h = m_og_i.group(1) if m_og_i else ""
                    return {
                        "ok": True, "canal": slug.capitalize(), "titulo": tit_h,
                        "avatar": th_h, "miniatura": th_h or "/assets/icon.png",
                        "en_vivo": True, "stream_url": pb_clean, "http_headers": hdrs_kick,
                    }
            except Exception:
                pass
            return {}

        user = data.get("user") or {}
        profile_pic = user.get("profile_pic") or ""
        livestream = data.get("livestream")
        is_live = bool(livestream is not None and isinstance(livestream, dict))
        title = ""
        thumb = profile_pic
        if is_live:
            title = livestream.get("session_title") or ""
            ls_thumb = livestream.get("thumbnail")
            if isinstance(ls_thumb, dict) and ls_thumb.get("url"):
                thumb = ls_thumb.get("url")
        channel_name = user.get("username") or slug.capitalize()

        raw_playback = (livestream.get("playback_url") if isinstance(livestream, dict) else None) or data.get("playback_url") or ""
        if is_live and raw_playback.startswith("http") and (".m3u8" in raw_playback or "manifest" in raw_playback or "live-video.net" in raw_playback):
            playback_url = raw_playback
            try:
                m3u8_txt = _http_get_text(raw_playback, headers=hdrs_kick, timeout=5)
                elegida = _elegir_variante_m3u8(m3u8_txt, raw_playback, calidad=calidad)
                if elegida:
                    playback_url = elegida
            except Exception:
                pass
        elif is_live:
            _, sl_url, _ = _resolver_con_streamlink(url, calidad=calidad)
            if sl_url and _es_stream_url_valida(sl_url):
                playback_url = sl_url
            else:
                playback_url, _ = _extract_ytdlp_stream_url(url, calidad=calidad)
        else:
            playback_url = ""

        # Fallback a /videos para recuperar session_title y thumbnail real del último broadcast si está offline
        if not title or thumb == profile_pic:
            try:
                data_v = json.loads(_http_get_text(f"https://kick.com/api/v2/channels/{slug}/videos", timeout=5))
                if isinstance(data_v, list) and data_v:
                    v0 = data_v[0]
                    if not title and v0.get("session_title"):
                        title = v0["session_title"]
                    if (thumb == profile_pic or not thumb) and isinstance(v0.get("thumbnail"), dict):
                        thumb = v0["thumbnail"].get("src") or thumb
            except Exception as e_v:
                log.debug("No se pudo obtener /videos de Kick para %s: %s", slug, e_v)

        # Fallback ultra-resiliente por Open Graph (tags HTML) si la API v2 de Kick no devolvió título o thumbnail
        if not title or thumb == profile_pic:
            try:
                html_og = _http_get_text(f"https://kick.com/{slug}", timeout=4)
                m_og_t = re.search(r'<meta property="og:title" content="([^"]+)"', html_og)
                m_og_i = re.search(r'<meta property="og:image" content="([^"]+)"', html_og)
                if not title and m_og_t:
                    t_cand = m_og_t.group(1).replace(" - Watch Live on KICK", "").strip()
                    if t_cand:
                        title = t_cand
                if (not thumb or thumb == profile_pic) and m_og_i:
                    thumb = m_og_i.group(1)
            except Exception as e_og:
                log.debug("No se pudo obtener OG tags de Kick para %s: %s", slug, e_og)

        badge_web = ""
        if capturar_preview and playback_url:
            try:
                cache_dir = Path("workspace") / "cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                thumb_file = cache_dir / f"live_{slug}.jpg"
                badge_file = cache_dir / f"live_{slug}_badge.jpg"
                headers_str = "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36\r\nReferer: https://kick.com/\r\n"
                cmd = ["ffmpeg", "-y", "-headers", headers_str, "-ss", "00:00:01", "-i", playback_url, "-vframes", "1", "-q:v", "2", str(thumb_file)]
                res = subprocess.run(cmd, timeout=8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_NOWIN)
                src_thumb = str(thumb_file) if (thumb_file.exists() and thumb_file.stat().st_size > 3000) else profile_pic
                componer_miniatura_directo_con_avatar(src_thumb, profile_pic, badge_file, channel_name)
                if badge_file.exists() and badge_file.stat().st_size > 1000:
                    badge_web = f"/workspace/cache/{badge_file.name}?t={int(time.time())}"
            except Exception as ex_f:
                log.debug("No se pudo capturar/componer fotograma con avatar en Kick: %s", ex_f)
        elif thumb and thumb != profile_pic:
            badge_web = thumb

        if not badge_web and profile_pic:
            try:
                cache_dir = Path("workspace") / "cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                badge_file = cache_dir / f"live_{slug}_badge.jpg"
                componer_miniatura_directo_con_avatar(profile_pic, profile_pic, badge_file, channel_name)
                if badge_file.exists() and badge_file.stat().st_size > 1000:
                    badge_web = f"/workspace/cache/{badge_file.name}?t={int(time.time())}"
            except Exception as e_c:
                log.debug("No se pudo componer miniatura desde profile_pic en Kick: %s", e_c)

        return {
            "ok": True,
            "canal": channel_name,
            "titulo": title or (f"Transmisión de {channel_name} en Kick" if is_live else f"{channel_name} (Desconectado / Offline)"),
            "avatar": profile_pic,
            "miniatura": badge_web or profile_pic or "/assets/icon.png",
            "en_vivo": is_live,
            "stream_url": playback_url or "",
            "mensaje": "" if is_live else f"El canal {channel_name} está desconectado (offline).",
        }
    except Exception as e:
        log.warning("No se pudo consultar API de Kick para %s: %s", slug, e)
        return {}


def _extraer_twitch_canal(url: str, calidad: str = "best") -> dict:
    """Consulta GQL oficial de Twitch + Usher HLS para obtener estado, metadatos y stream_url en <1s."""
    import random
    url = limpiar_url_directo(url)
    m = re.search(r"twitch\.tv/([a-zA-Z0-9_\-]+)", url, re.I)
    if not m:
        return {}
    slug = m.group(1).lower().strip()
    if slug in ("videos", "directory", "downloads", "settings", "p", "team"):
        return {}
    try:
        d = _http_post_json(
            "https://gql.twitch.tv/gql",
            {"query": f'query {{ user(login: "{slug}") {{ displayName profileImageURL(width: 300) stream {{ id title viewersCount }} lastBroadcast {{ title }} }} }}'},
            headers={"Client-ID": "kimne78kx3ncx6brgo4mv6wki5h1ko"},
            timeout=5,
        )
        u = d.get("data", {}).get("user")
        if not u:
            return {}
        name = u.get("displayName") or slug.capitalize()
        avatar = u.get("profileImageURL") or ""
        stream = u.get("stream")
        is_live = stream is not None
        title = ""
        if stream and stream.get("title"):
            title = stream["title"]
        elif u.get("lastBroadcast") and u["lastBroadcast"].get("title"):
            title = u["lastBroadcast"]["title"]
        if not title or "Directo de" in title:
            try:
                html_og = _http_get_text(f"https://www.twitch.tv/{slug}", timeout=4)
                m_og_d = re.search(r'<meta property="og:description" content="([^"]+)"', html_og)
                if m_og_d:
                    d_cand = m_og_d.group(1).split("—")[0].strip()
                    if d_cand and len(d_cand) > 3:
                        title = d_cand
            except Exception:
                pass
        if not title:
            title = f"Directo de {name} en Twitch"

        stream_url = ""
        if is_live:
            try:
                tok_q = {
                    "operationName": "PlaybackAccessToken",
                    "variables": {"isLive": True, "login": slug, "isVod": False, "vodID": "", "playerType": "site"},
                    "extensions": {"persistedQuery": {"version": 1, "sha256Hash": "0828119ded1c13477966434e15800ff57ddacf13ba1911c129dc2200705b0712"}},
                }
                rt = _http_post_json(
                    "https://gql.twitch.tv/gql",
                    tok_q,
                    headers={"Client-ID": "kimne78kx3ncx6brgo4mv6wki5h1ko"},
                    timeout=5,
                )
                tok = (rt.get("data") or {}).get("streamPlaybackAccessToken") or {}
                if tok.get("value") and tok.get("signature"):
                    usher = (
                        f"https://usher.ttvnw.net/api/channel/hls/{slug}.m3u8"
                        f"?allow_source=true&allow_audio_only=false&fast_bread=true"
                        f"&p={random.randint(100000, 9999999)}"
                        f"&player_backend=mediaplayer&sig={urllib.parse.quote(tok['signature'])}"
                        f"&token={urllib.parse.quote(tok['value'])}"
                    )
                    master_txt = _http_get_text(usher, timeout=5)
                    stream_url = _elegir_variante_m3u8(master_txt, usher, calidad=calidad) or usher
            except Exception as ex_u:
                log.debug("Twitch Usher GQL fallback a Streamlink/yt-dlp para %s: %s", slug, ex_u)
            if not stream_url or not _es_stream_url_valida(stream_url):
                _, sl_url, _ = _resolver_con_streamlink(url, calidad=calidad)
                if sl_url and _es_stream_url_valida(sl_url):
                    stream_url = sl_url

        thumb = f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{slug}-1280x720.jpg"
        badge_web = avatar
        try:
            cache_dir = Path("workspace") / "cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            badge_file = cache_dir / f"live_twitch_{slug}_badge.jpg"
            componer_miniatura_directo_con_avatar(thumb, avatar, badge_file, name)
            if badge_file.exists() and badge_file.stat().st_size > 1000:
                badge_web = f"/workspace/cache/{badge_file.name}?t={int(time.time())}"
        except Exception as e_c:
            log.debug("No se pudo componer miniatura Twitch para %s: %s", slug, e_c)

        return {
            "ok": True,
            "canal": name,
            "titulo": title,
            "avatar": avatar,
            "miniatura": badge_web or avatar,
            "en_vivo": is_live,
            "espectadores": int((stream or {}).get("viewersCount") or 0),
            "stream_url": stream_url,
            "http_headers": {"Referer": "https://www.twitch.tv/", "Origin": "https://www.twitch.tv"},
        }
    except Exception as e:
        log.warning("No se pudo consultar GQL de Twitch para %s: %s", slug, e)
        return {}


def _extraer_youtube_live(url: str) -> dict:
    """Extrae metadatos preliminares reales de YouTube Live vía HTML."""
    if not any(k in url.lower() for k in ("youtube.com", "youtu.be")):
        return {}
    try:
        html = _http_get_text(url, timeout=5)
        m_title = re.search(r'<meta property="og:title" content="([^"]+)">', html)
        m_image = re.search(r'<meta property="og:image" content="([^"]+)">', html)
        m_channel = re.search(r'<link itemprop="name" content="([^"]+)">', html)
        title = m_title.group(1) if m_title else ""
        thumb = m_image.group(1) if m_image else ""
        canal = m_channel.group(1) if m_channel else "YouTube Live"
        es_vivo_html = bool(re.search(r'"isLive"\s*:\s*true', html))
        if title:
            avatar = f"https://unavatar.io/youtube/{urllib.parse.quote(canal)}"
            badge_web = thumb
            try:
                cache_dir = Path("workspace") / "cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                slug_c = re.sub(r"[^a-zA-Z0-9_]", "", canal).lower()[:20] or "yt"
                badge_file = cache_dir / f"live_yt_{slug_c}_badge.jpg"
                componer_miniatura_directo_con_avatar(thumb, avatar, badge_file, canal)
                if badge_file.exists() and badge_file.stat().st_size > 1000:
                    badge_web = f"/workspace/cache/{badge_file.name}?t={int(time.time())}"
            except Exception as e_c:
                log.debug("No se pudo componer miniatura YT para %s: %s", canal, e_c)
            return {
                "ok": True,
                "canal": canal,
                "titulo": title,
                "avatar": avatar,
                "miniatura": badge_web or thumb,
                "en_vivo": es_vivo_html,
            }
    except Exception as e:
        log.debug("No se pudo extraer og:tags de YT Live: %s", e)
    return {}


def _extraer_tiktok_canal(url: str, calidad: str = "best") -> dict:
    """Consulta API Live / Webcast de TikTok para obtener canal, estado real EN VIVO y URL HLS/FLV."""
    m = re.search(r"tiktok\.com/@([a-zA-Z0-9_.\-]+)", url, re.I)
    if not m:
        return {}
    raw_handle = m.group(1)
    slug = raw_handle.lower()
    channel_name = f"@{raw_handle}"
    title = f"Transmisión TikTok Live de {channel_name}"
    avatar = f"https://unavatar.io/tiktok/{slug}"
    thumb = ""
    en_vivo = False
    stream_url = ""
    hdrs_tk = {"Referer": f"https://www.tiktok.com/@{raw_handle}/live", "Origin": "https://www.tiktok.com"}

    try:
        api_u = f"https://www.tiktok.com/api-live/user/room/?aid=1988&uniqueId={urllib.parse.quote(raw_handle)}&sourceType=54"
        raw_json = _http_get_text(api_u, headers=hdrs_tk, timeout=6)
        payload = json.loads(raw_json)
        data = payload.get("data") or {}
        usr = data.get("user") or {}
        room = data.get("liveRoom") or {}
        if usr.get("nickname"):
            channel_name = usr["nickname"]
        avatar = usr.get("avatarLarger") or usr.get("avatarMedium") or avatar
        status = int(room.get("status") or 0)
        en_vivo = (status == 2)
        if room.get("title"):
            title = room["title"]
        cover = (room.get("cover") or {}).get("url_list") or []
        if cover:
            thumb = cover[0]
        if en_vivo:
            sdata_raw = ((room.get("streamData") or {}).get("pull_data") or {}).get("stream_data") or ""
            if sdata_raw:
                try:
                    sd = json.loads(sdata_raw)
                    q_order = ["sd1", "hd1", "origin"] if "480" in str(calidad) else (["hd1", "origin", "sd1"] if "720" in str(calidad) else ["origin", "uhd_60", "hd1", "sd1"])
                    d_map = sd.get("data") or {}
                    for qk in q_order + list(d_map.keys()):
                        main_obj = ((d_map.get(qk) or {}).get("main")) or {}
                        hls_u = main_obj.get("hls") or ""
                        flv_u = main_obj.get("flv") or ""
                        if hls_u.startswith("http"):
                            stream_url = hls_u
                            break
                        if flv_u.startswith("http") and not stream_url:
                            stream_url = flv_u
                except Exception:
                    pass
    except Exception as ex_tk:
        log.debug("TikTok API live falló para %s (%s); intentando HTML...", raw_handle, ex_tk)

    badge_web = thumb or avatar
    try:
        cache_dir = Path("workspace") / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        safe_s = re.sub(r"[^a-zA-Z0-9_]", "_", slug)[:24]
        badge_file = cache_dir / f"live_tiktok_{safe_s}_badge.jpg"
        componer_miniatura_directo_con_avatar(thumb or avatar, avatar, badge_file, channel_name)
        if badge_file.exists() and badge_file.stat().st_size > 1000:
            badge_web = f"/workspace/cache/{badge_file.name}?t={int(time.time())}"
    except Exception as e_c:
        log.debug("No se pudo componer miniatura TikTok para %s: %s", slug, e_c)

    return {
        "ok": True,
        "canal": channel_name,
        "titulo": title,
        "avatar": avatar,
        "miniatura": badge_web or avatar,
        "en_vivo": en_vivo,
        "stream_url": stream_url,
        "http_headers": hdrs_tk,
    }


def obtener_info_stream(url: str, calidad: str = "best", capturar_preview: bool = True) -> dict:
    """Extrae metadatos del directo en vivo: título, canal, avatar/miniatura y estado en directo."""
    url = limpiar_url_directo(url)
    if not url or not re.match(r"^https?://[^\s]+$", url, re.I):
        return {
            "ok": False,
            "plataforma": "desconocida",
            "url": url,
            "titulo": "Enlace inválido",
            "canal": "Canal Desconocido",
            "miniatura": "",
            "en_vivo": False,
            "mensaje": "Ingresa un enlace válido de directo (http:// o https://).",
        }

    # Validación temprana: si es claramente un vídeo grabado, rechazar de inmediato
    if es_url_video_grabado(url):
        return {
            "ok": False,
            "es_video_grabado": True,
            "url": url,
            "titulo": "Vídeo Grabado",
            "canal": "Vídeo VOD",
            "miniatura": "",
            "en_vivo": False,
            "mensaje": "Este enlace es un vídeo grabado, no una transmisión en directo. Por favor usa la pestaña 'Vídeos' para procesarlo.",
        }

    plat = detectar_plataforma(url)
    info_res = {
        "ok": False,
        "plataforma": plat,
        "url": url,
        "titulo": "Directo en Vivo",
        "canal": "Canal Desconocido",
        "avatar": "",
        "miniatura": "",
        "en_vivo": False,
        "espectadores": 0,
        "stream_url": "",
        "mensaje": "",
    }

    extractor_confirmo = False
    # Extractores dedicados por plataforma para garantizar título real, miniatura compuesta, avatar y stream_url
    if plat == "kick":
        kick_data = _extraer_kick_canal(url, calidad=calidad, capturar_preview=capturar_preview)
        if kick_data:
            info_res.update(kick_data)
            extractor_confirmo = True
        else:
            m = re.search(r"kick\.com/([a-zA-Z0-9_\-]+)", url, re.I)
            if m:
                info_res["canal"] = m.group(1).capitalize()
                info_res["titulo"] = f"Transmisión de {info_res['canal']} en Kick"
                info_res["avatar"] = f"https://avatar.vercel.sh/{info_res['canal']}.png"
                info_res["miniatura"] = info_res["avatar"]
    elif plat == "twitch":
        twitch_data = _extraer_twitch_canal(url, calidad=calidad)
        if twitch_data:
            info_res.update(twitch_data)
            extractor_confirmo = True
        else:
            m = re.search(r"twitch\.tv/([a-zA-Z0-9_\-]+)", url, re.I)
            if m:
                info_res["canal"] = m.group(1).capitalize()
                info_res["titulo"] = f"Directo de {info_res['canal']} en Twitch"
                info_res["avatar"] = f"https://avatar.vercel.sh/{info_res['canal']}.png"
                info_res["miniatura"] = info_res["avatar"]
    elif plat == "youtube":
        yt_data = _extraer_youtube_live(url)
        if yt_data:
            info_res.update(yt_data)
    elif plat == "tiktok":
        tiktok_data = _extraer_tiktok_canal(url, calidad=calidad)
        if tiktok_data:
            info_res.update(tiktok_data)
            if tiktok_data.get("stream_url"):
                extractor_confirmo = True
        else:
            m = re.search(r"tiktok\.com/@([a-zA-Z0-9_\-]+)", url, re.I)
            if m:
                info_res["canal"] = f"@{m.group(1)}"
                info_res["titulo"] = f"TikTok Live de {info_res['canal']}"
                info_res["avatar"] = f"https://avatar.vercel.sh/{m.group(1)}.png"

    # Solo retornar temprano si el extractor dedicadamente resolvió estado offline o stream_url listo
    if extractor_confirmo and info_res.get("canal") and info_res["canal"] != "Canal Desconocido":
        if not info_res.get("en_vivo"):
            info_res["stream_url"] = ""
            if not info_res.get("mensaje"):
                info_res["mensaje"] = f"El canal {info_res['canal']} está desconectado (offline)."
            info_res["ok"] = True
            return info_res
        elif info_res.get("stream_url"):
            info_res["ok"] = True
            return info_res

    en_vivo_confirmado_gql = bool(extractor_confirmo and info_res.get("en_vivo"))

    try:
        i = None
        last_ex = None
        for clients in (["android", "web"], []):
            try:
                opts = _ytdlp_opts_live(format_spec=None, timeout=10, player_clients=clients)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    i = ydl.extract_info(url, download=False)
                if i:
                    break
            except Exception as ex_c:
                last_ex = ex_c
        if not i:
            if en_vivo_confirmado_gql:
                _, sl_u, sl_h = _resolver_con_streamlink(url, calidad=calidad)
                info_res["ok"] = True
                info_res["en_vivo"] = True
                if sl_u:
                    info_res["stream_url"] = sl_u
                    info_res["http_headers"] = sl_h or info_res.get("http_headers", {})
                else:
                    info_res["mensaje"] = f"{info_res['canal']} está en vivo, pero aún no responde la señal de vídeo. Reintenta en unos segundos."
                return info_res
            if last_ex:
                raise last_ex
            info_res["mensaje"] = "No se pudo conectar con la transmisión."
            return info_res

        formats = i.get("formats", []) or []
        is_live_flag = bool(i.get("is_live") or i.get("live_status") == "is_live" or en_vivo_confirmado_gql)
        live_status = str(i.get("live_status") or "").lower()
        was_live_flag = bool(i.get("was_live") or live_status in ("was_live", "post_live"))
        duracion = i.get("duration") or 0

        if live_status == "is_upcoming":
            return {
                "ok": True,
                "programado": True,
                "es_video_grabado": False,
                "id": i.get("id") or info_res.get("id") or "",
                "url": url,
                "titulo": i.get("title") or info_res.get("titulo") or "Transmisión programada",
                "canal": i.get("uploader") or i.get("channel") or info_res.get("canal") or "YouTube Live",
                "miniatura": i.get("thumbnail") or info_res.get("miniatura") or "",
                "en_vivo": False,
                "duracion": 0,
                "mensaje": "Emisión programada (aún no comienza). Activa Producción para auto-iniciar apenas arranque el vivo.",
            }

        if not is_live_flag and (was_live_flag or live_status in ("not_live", "was_live", "post_live") or duracion > 0):
            return {
                "ok": False,
                "es_video_grabado": True,
                "url": url,
                "titulo": i.get("title") or "Vídeo Grabado",
                "canal": i.get("uploader") or i.get("channel") or "VOD",
                "miniatura": i.get("thumbnail") or "",
                "en_vivo": False,
                "duracion": duracion,
                "mensaje": "Este enlace corresponde a un directo que ya finalizó (VOD) o un vídeo grabado. Por favor usa la pestaña 'Vídeos' para procesarlo.",
            }

        m3u8, stream_headers = _seleccionar_mejor_hls_de_info(i, calidad=calidad)

        if not is_live_flag and not m3u8:
            return {
                "ok": False,
                "es_video_grabado": True,
                "url": url,
                "titulo": i.get("title") or "Vídeo Grabado",
                "canal": i.get("uploader") or i.get("channel") or "VOD",
                "miniatura": i.get("thumbnail") or "",
                "en_vivo": False,
                "mensaje": "Este enlace no contiene una señal de transmisión en directo activa. Usa la pestaña 'Vídeos'.",
            }

        if not m3u8 and formats and is_live_flag:
            m3u8 = formats[-1].get("url", "")
            stream_headers = formats[-1].get("http_headers") or i.get("http_headers") or {}

        es_live = bool(is_live_flag and not was_live_flag and live_status != "not_live" and (m3u8 or is_live_flag))
        canal = i.get("uploader") or i.get("channel") or info_res["canal"]
        titulo = i.get("title") or info_res["titulo"]
        raw_thumb = i.get("thumbnail") or info_res.get("miniatura") or info_res.get("avatar") or ""
        avatar_pic = info_res.get("avatar") or raw_thumb

        thumb_final = raw_thumb
        try:
            cache_dir = Path("workspace") / "cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^a-zA-Z0-9_]", "", canal).lower()
            badge_file = cache_dir / f"live_{plat}_{slug}_badge.jpg"
            componer_miniatura_directo_con_avatar(raw_thumb, avatar_pic, badge_file, canal)
            if badge_file.exists() and badge_file.stat().st_size > 1000:
                thumb_final = f"/workspace/cache/{badge_file.name}?t={int(time.time())}"
        except Exception as e_b:
            log.debug("No se pudo componer miniatura para %s: %s", canal, e_b)

        info_res.update({
            "ok": True,
            "titulo": titulo,
            "canal": canal,
            "miniatura": thumb_final,
            "avatar": avatar_pic,
            "en_vivo": es_live,
            "espectadores": i.get("view_count") or 0,
            "stream_url": m3u8,
            "http_headers": stream_headers,
        })
        return info_res
    except Exception as e:
        log.warning("yt-dlp no pudo confirmar directo activo (%s).", e)
        if en_vivo_confirmado_gql:
            _, sl_u, sl_h = _resolver_con_streamlink(url, calidad=calidad)
            info_res["ok"] = True
            info_res["en_vivo"] = True
            info_res["stream_url"] = sl_u or info_res.get("stream_url", "")
            if sl_h:
                info_res["http_headers"] = sl_h
            if not info_res["stream_url"]:
                info_res["mensaje"] = f"{info_res['canal']} está en vivo; reintentando enlace de captura."
            return info_res
        info_res["en_vivo"] = False
        info_res["stream_url"] = ""
        err_low = str(e).lower()
        es_programado = any(
            k in err_low
            for k in ("will begin in", "live event will begin", "has not started", "premiere will begin", "premieres in", "is_upcoming")
        )
        if es_programado:
            info_res["ok"] = True
            info_res["programado"] = True
            info_res["es_video_grabado"] = False
            m_yt = re.search(r"(?:youtu\.be/|v=|/live/)([\w-]{11})", url or "")
            if m_yt and not info_res.get("id"):
                info_res["id"] = m_yt.group(1)
            # Intentar rescatar título oficial por oEmbed sin bloquear
            try:
                import downloader as _dl_oemb
                fb = _dl_oemb._extraer_fallback_web(url)
                if fb:
                    if fb.get("titulo"):
                        info_res["titulo"] = fb["titulo"]
                    if fb.get("canal"):
                        info_res["canal"] = fb["canal"]
                    if fb.get("miniatura"):
                        info_res["miniatura"] = fb["miniatura"]
            except Exception:
                pass
            info_res["mensaje"] = "Emisión programada (aún no inicia). Deja Producción ACTIVADA para comenzar en automático cuando entre en vivo."
            return info_res
        if info_res["canal"] != "Canal Desconocido":
            info_res["ok"] = True
            info_res["mensaje"] = f"El canal {info_res['canal']} está offline o en espera de emisión."
        else:
            info_res["mensaje"] = f"Error al verificar transmisión: {str(e)[:180]}"
        return info_res


class LiveStreamSession:

    """Sesión de captura en caliente y extracción simultánea de clips 9:16."""


    def __init__(self, url: str, opciones: dict, work_dir: Path, cfg: Config):
        import copy as _copy
        self.url = limpiar_url_directo(url)
        self.opciones = dict(opciones or {})
        self.work_dir = Path(work_dir)
        self.cfg = _copy.copy(cfg)

        self.plat = detectar_plataforma(self.url)
        self.duracion_bloque = max(30, int(float(self.opciones.get("chunk_mins", 5)) * 60))
        self.modo_encuadre = self.opciones.get("framing_mode", "auto")
        self.calidad = self.opciones.get("calidad", "best")
        self.auto_queue = bool(self.opciones.get("auto_queue", True))
        self.criterio_ia = str(self.opciones.get("criterio_ia") or "").strip()
        self.modo_directo = str(self.opciones.get("modo_directo") or "general").strip().lower()
        self.modo_reality = False
        self.lacasa_elenco = ""
        self.lacasa_jerga = ""
        self.lacasa_sensibilidad = "alta"
        self.lacasa_hashtags = ""
        self.sub_plantilla = ""
        self.sub_posicion = ""
        self.marca_agua_custom = ""
        self.criterio_extra = ""
        self.retener_buffer_crudo = False
        self.buffer_crudo_mins = 0
        self._dia_reality = str(self.opciones.get("dia") or "").strip()
        self.subtitulos_activo = True
        self.clip_min_s = 24
        self.clip_max_s = 55
        self.umbral_spike_db = 6.5
        self.min_score_live = 7.2
        self._aplicar_opciones_lacasa(self.opciones, inicializar=True)
        raw_id = str(self.opciones.get("idioma") or getattr(self.cfg, "idioma", "es") or "es").strip().lower()
        if raw_id in ("", "default"):
            raw_id = str(getattr(self.cfg, "idioma", "es") or "es").strip().lower()
        self.idioma = "auto" if raw_id in ("auto", "detect", "detectar") else ("en" if raw_id.startswith("en") else "es")
        self.cfg.idioma = self.idioma
        self._lang_detectado: str = ""
        self.anti_content_id = bool(self.opciones.get("anti_content_id", getattr(self.cfg, "anti_content_id", False)))
        try:
            self.max_clips_bloque = max(1, min(6, int(self.opciones.get("max_clips_bloque", 2) or 2)))
        except (TypeError, ValueError):
            self.max_clips_bloque = 2
        try:
            self.max_clips_total = max(0, int(self.opciones.get("max_clips_total", 0) or 0))
        except (TypeError, ValueError):
            self.max_clips_total = 0

        raw_slot_id = self.opciones.get("slot_id")
        try:
            self.slot_id: int | None = int(raw_slot_id) if raw_slot_id is not None else None
        except (TypeError, ValueError):
            self.slot_id = None

        slug_canal = re.sub(r"[^a-zA-Z0-9_]", "", (self.url.rstrip("/").split("/")[-1] or "streamer")).lower()
        self.session_id = resolver_session_id_directo(self.work_dir, self.url, self.plat, slug_canal)

        if self.work_dir.name == "workspace":
            self.session_dir = self.work_dir / self.session_id
        else:
            self.session_dir = self.work_dir / "workspace" / self.session_id

        self.chunks_dir = self.session_dir / "chunks"
        self.clips_dir = self.work_dir / "clips" / self.session_id
        self._raw_snapshots_dir = self.session_dir / "raw_snapshots"
        self._raw_snapshots: list[Path] = []
        self._raw_ultimo_visor: str = ""
        self._raw_chunk_durs: dict[str, float] = {}
        self._raw_marcadores: list[dict] = []
        self._raw_offset_podado_s: float = 0.0
        self._chunk_en_proceso: str = ""
        self._compile_raw_lock = threading.Lock()

        self.stream_info: dict = {}
        self.activo = False
        self.finalizado = False
        self.pausado = False
        self.estado_conexion = "inactivo"  # inactivo | activo | reconectando | pausado | finalizado
        self.tiempo_inicio: float = 0.0

        self.bloque_actual: int = 1
        self.bloques_procesados: int = 0
        self.clips_generados: int = 0
        self.reconexiones: int = 0
        self.ultimo_error: str = ""
        self.ultimo_evento: str = "Esperando inicio..."
        self.fase_live: str = "Esperando señal..."
        self.en_proceso_live: bool = False
        self.ultimo_clip: dict | None = None
        self.clips_recientes: list[dict] = []
        self.eventos_log: list[dict] = []
        self.modo_ingesta: str = "HLS Directo"
        self._next_chunk_idx: int = 0
        self._chunks_detectados_total: int = 0
        self._ultimo_chunk_cerrado_ts: float = 0.0
        self._ultimo_dato_ts: float = 0.0
        self._ultimo_fflog_sig: tuple[int, int] = (0, 0)
        self._cam_anchor = None
        self._cam_anchor_checked: bool = False
        self._cam_anchor_intentos: int = 0
        self._titulos_emitidos: list[str] = []

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._ffmpeg_proc: subprocess.Popen | None = None
        self._ytdlp_proc: subprocess.Popen | None = None
        self._pipe_thread: threading.Thread | None = None
        self._pipe_stop_event = threading.Event()
        self._sl_fd = None
        self._hls_relay: _LocalHLSRelay | None = None
        self._ffmpeg_log_file = None
        self._stream_http_headers: dict = {}
        self._usar_pipe_ytdlp: bool = False
        self._nivel_ingesta: int = 0  # 0=FFmpeg directo, 1=Relay Python HLS, 2=Pipe Python streaming
        self._ultimo_inicio_ffmpeg: float = 0.0
        self._chunks_inicio_ffmpeg: int = 0
        self._watcher_th: threading.Thread | None = None
        self._worker_th: threading.Thread | None = None
        self._cola_chunks: queue.Queue[Path | None] = queue.Queue()
        self._lock = threading.RLock()

        self.resumen_final: dict = {}

    def _log_tag(self) -> str:
        canal = (self.stream_info or {}).get("canal") or self.session_id
        return f"[Directo #{self.slot_id} | {canal}]" if self.slot_id is not None else f"[{canal}]"

    def _agregar_evento(self, texto: str, tipo: str = "info") -> None:
        with self._lock:
            self.ultimo_evento = texto
            self.eventos_log.append({
                "hora": time.strftime("%H:%M:%S"),
                "tipo": tipo,
                "texto": str(texto)[:140],
            })
            if len(self.eventos_log) > 25:
                self.eventos_log = self.eventos_log[-25:]

    def _chunks_glob(self) -> list[Path]:
        if not self.chunks_dir.exists():
            return []
        arch = [
            p for p in self.chunks_dir.iterdir()
            if p.is_file() and re.match(r"^chunk_(\d+)\.(ts|mp4)$", p.name, re.I)
        ]
        def _k(p: Path) -> int:
            m = re.search(r"chunk_(\d+)\.", p.name)
            return int(m.group(1)) if m else 999999
        return sorted(arch, key=_k)

    def _build_ffmpeg_cmd(self, stream_source: str, start_number: int = 0, headers_dict: dict | None = None, from_pipe: bool = False) -> list[str]:
        """Construye comando FFmpeg continuo en MPEG-TS para capturar bloques sin cortes ni errores de atom MP4/ADTS."""
        plantilla = str(self.chunks_dir / "chunk_%04d.ts")

        if from_pipe:
            cmd = [
                "ffmpeg", "-y",
                "-fflags", "+genpts+discardcorrupt",
                "-i", "pipe:0",
                "-c", "copy",
                "-f", "segment",
            ]
        elif stream_source.startswith("http://127.0.0.1:"):
            # Entrada servida por _LocalHLSRelay (Python requests + certifi): sin cabeceras ni timeout TLS remoto
            cmd = [
                "ffmpeg", "-y",
                "-fflags", "+genpts+discardcorrupt",
                "-i", stream_source,
                "-c", "copy",
                "-f", "segment",
            ]
        else:
            hdr_map = {
                str(k): str(v)
                for k, v in (headers_dict or self._stream_http_headers or {}).items()
                if v and str(k).lower() != "sec-fetch-mode"
            }
            if "User-Agent" not in hdr_map:
                hdr_map["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            if "Referer" not in hdr_map:
                if self.plat == "twitch":
                    hdr_map["Referer"] = "https://www.twitch.tv/"
                elif self.plat == "kick":
                    hdr_map["Referer"] = "https://kick.com/"
                elif self.plat == "tiktok":
                    hdr_map["Referer"] = "https://www.tiktok.com/"
            headers_str = "".join(f"{k}: {v}\r\n" for k, v in hdr_map.items() if v)
            es_hls = (".m3u8" in stream_source or "manifest" in stream_source)

            cmd = [
                "ffmpeg", "-y",
                "-fflags", "+genpts+discardcorrupt",
                "-headers", headers_str,
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_on_network_error", "1",
                "-reconnect_delay_max", "5",
                "-rw_timeout", "15000000",
            ]
            if not es_hls:
                cmd.extend(["-reconnect_at_eof", "1"])
            cmd.extend([
                "-i", stream_source,
                "-c", "copy",
                "-f", "segment",
            ])

        if start_number > 0:
            cmd.extend(["-segment_start_number", str(start_number)])
        cmd.extend([
            "-segment_time", str(self.duracion_bloque),
            "-segment_format", "mpegts",
            "-flush_packets", "1",
            "-mpegts_flags", "+resend_headers",
            "-reset_timestamps", "1",
            plantilla,
        ])
        return cmd

    def _terminar_captura_actual(self) -> None:
        """Detiene limpiamente FFmpeg, Streamlink, el relay HTTP local y el hilo feeder pipe si existen."""
        if getattr(self, "_pipe_stop_event", None):
            self._pipe_stop_event.set()
        if getattr(self, "_sl_fd", None):
            try:
                self._sl_fd.close()
            except Exception:
                pass
            self._sl_fd = None
        if getattr(self, "_hls_relay", None):
            try:
                self._hls_relay.stop()
            except Exception:
                pass
            self._hls_relay = None
        for p_attr in ("_ffmpeg_proc", "_ytdlp_proc"):
            proc = getattr(self, p_attr, None)
            if proc:
                try:
                    if p_attr == "_ffmpeg_proc" and proc.stdin and not self._usar_pipe_ytdlp and self._nivel_ingesta < 2:
                        try:
                            proc.stdin.write(b"q\n")
                            proc.stdin.flush()
                        except Exception:
                            pass
                    proc.terminate()
                    proc.wait(timeout=2.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                setattr(self, p_attr, None)

    def _arrancar_feeder_http_pipe(self, stream_source: str, proc: subprocess.Popen, headers_dict: dict | None = None) -> None:
        """Alimenta FFmpeg stdin desde Python requests (streaming) cuando TLS/CDN bloquea FFmpeg nativo."""
        import requests
        self._pipe_stop_event.clear()
        clean_hdrs = {
            str(k): str(v)
            for k, v in (headers_dict or self._stream_http_headers or {}).items()
            if v and str(k).lower() not in ("host", "content-length", "sec-fetch-mode")
        }
        if "User-Agent" not in clean_hdrs:
            clean_hdrs["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

        def _feeder():
            try:
                with requests.get(stream_source, headers=clean_hdrs, stream=True, timeout=20) as r:
                    r.raise_for_status()
                    for chunk in r.iter_content(chunk_size=65536):
                        if self._pipe_stop_event.is_set() or self._stop_event.is_set():
                            break
                        if not proc or proc.poll() is not None or not proc.stdin:
                            break
                        if chunk:
                            proc.stdin.write(chunk)
                            proc.stdin.flush()
                            self._ultimo_dato_ts = time.time()
            except Exception as ex_f:
                log.debug("%s Feeder HTTP pipe cerrado: %s", self._log_tag(), ex_f)
            finally:
                try:
                    if proc and proc.stdin:
                        proc.stdin.close()
                except Exception:
                    pass

        self._pipe_thread = threading.Thread(target=_feeder, daemon=True, name="LiveHttpPipe")
        self._pipe_thread.start()

    def _arrancar_feeder_streamlink(self, stream_obj: Any, proc: subprocess.Popen) -> None:
        """Alimenta FFmpeg stdin desde Streamlink Python API (auto-refresca HLS y limpia cortes Twitch/Kick)."""
        self._pipe_stop_event.clear()

        def _feeder_sl():
            fd = None
            try:
                fd = stream_obj.open()
                self._sl_fd = fd
                while not self._pipe_stop_event.is_set() and not self._stop_event.is_set():
                    if not proc or proc.poll() is not None or not proc.stdin:
                        break
                    data = fd.read(65536)
                    if not data:
                        break
                    proc.stdin.write(data)
                    proc.stdin.flush()
                    self._ultimo_dato_ts = time.time()
            except Exception as ex_sl_p:
                log.debug("%s Feeder Streamlink cerrado: %s", self._log_tag(), ex_sl_p)
            finally:
                try:
                    if fd:
                        fd.close()
                except Exception:
                    pass
                self._sl_fd = None
                try:
                    if proc and proc.stdin:
                        proc.stdin.close()
                except Exception:
                    pass

        self._pipe_thread = threading.Thread(target=_feeder_sl, daemon=True, name="LiveStreamlinkPipe")
        self._pipe_thread.start()

    def _lanzar_captura(self, stream_source: str, start_number: int = 0, headers_dict: dict | None = None) -> None:
        """Lanza ingesta combinada: Streamlink Pipe (Twitch/Kick) -> FFmpeg directo -> Relay Python HLS -> Pipe HTTP."""
        self._terminar_captura_actual()
        log_fpath = self.session_dir / "ffmpeg_stream.log"
        self._cerrar_ffmpeg_log()
        self._ffmpeg_log_file = open(log_fpath, "a", encoding="utf-8", errors="replace")

        # Capa combinada principal para Twitch/Kick: Streamlink gestiona playlist/anuncios y entrega MPEG-TS continuo a FFmpeg pipe
        if self.plat in ("twitch", "kick") and self._nivel_ingesta == 0 and not self._usar_pipe_ytdlp:
            sl_obj, _, _ = _resolver_con_streamlink(self.url, calidad=self.calidad)
            if sl_obj is not None:
                self.modo_ingesta = f"Streamlink + FFmpeg ({self.calidad})"
                cmd_ffmpeg = self._build_ffmpeg_cmd(stream_source, start_number=start_number, headers_dict={}, from_pipe=True)
                log.info("%s Lanzando ingesta combinada Streamlink -> FFmpeg pipe desde bloque #%d", self._log_tag(), start_number + 1)
                self._ultimo_dato_ts = time.time()
                self._ffmpeg_proc = subprocess.Popen(
                    cmd_ffmpeg,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=self._ffmpeg_log_file,
                    creationflags=_NOWIN,
                )
                self._arrancar_feeder_streamlink(sl_obj, self._ffmpeg_proc)
                self._ultimo_inicio_ffmpeg = time.time()
                self._ultimo_chunk_cerrado_ts = self._ultimo_inicio_ffmpeg
                self._chunks_inicio_ffmpeg = len(self._chunks_glob())
                return

        if self._usar_pipe_ytdlp or self._nivel_ingesta >= 1:
            fresh_url, fresh_hdrs = _extract_ytdlp_stream_url(self.url, calidad=self.calidad)
            if fresh_url:
                stream_source = fresh_url
            if fresh_hdrs:
                headers_dict = fresh_hdrs
            if not stream_source:
                raise RuntimeError("No se encontró URL de transmisión válida para iniciar captura de respaldo.")

            es_no_hls = (".flv" in stream_source.lower() and ".m3u8" not in stream_source.lower())
            if self._nivel_ingesta >= 2 and es_no_hls:
                self.modo_ingesta = "Pipe Python HTTP"
                log.info("%s Lanzando ingesta Pipe Python HTTP -> FFmpeg desde bloque #%d", self._log_tag(), start_number + 1)
                cmd_ffmpeg = self._build_ffmpeg_cmd(stream_source, start_number=start_number, headers_dict={}, from_pipe=True)
                self._ultimo_dato_ts = time.time()
                self._ffmpeg_proc = subprocess.Popen(
                    cmd_ffmpeg,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=self._ffmpeg_log_file,
                    creationflags=_NOWIN,
                )
                self._arrancar_feeder_http_pipe(stream_source, self._ffmpeg_proc, headers_dict=headers_dict)
            else:
                self.modo_ingesta = "Relay Python HLS"
                self._hls_relay = _LocalHLSRelay(
                    stream_source,
                    headers_dict=headers_dict,
                    on_bytes=lambda _n: setattr(self, "_ultimo_dato_ts", time.time()),
                )
                log.info("%s Lanzando ingesta de respaldo (Relay Python HLS -> FFmpeg) desde bloque #%d", self._log_tag(), start_number + 1)
                cmd_ffmpeg = self._build_ffmpeg_cmd(self._hls_relay.local_url, start_number=start_number, headers_dict={}, from_pipe=False)
                self._ultimo_dato_ts = time.time()
                self._ffmpeg_proc = subprocess.Popen(
                    cmd_ffmpeg,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=self._ffmpeg_log_file,
                    creationflags=_NOWIN,
                )
        else:
            if not stream_source:
                raise RuntimeError("No se encontró URL de transmisión válida para iniciar FFmpeg.")
            self.modo_ingesta = f"FFmpeg HLS ({self.calidad})"
            cmd_ffmpeg = self._build_ffmpeg_cmd(stream_source, start_number=start_number, headers_dict=headers_dict, from_pipe=False)
            log.info("%s Lanzando grabador FFmpeg en caliente: %s", self._log_tag(), " ".join(cmd_ffmpeg[:8]))
            self._ultimo_dato_ts = time.time()
            self._ffmpeg_proc = subprocess.Popen(
                cmd_ffmpeg,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=self._ffmpeg_log_file,
                creationflags=_NOWIN,
            )
        self._ultimo_inicio_ffmpeg = time.time()
        self._ultimo_chunk_cerrado_ts = self._ultimo_inicio_ffmpeg
        self._chunks_inicio_ffmpeg = len(self._chunks_glob())

    def _leer_tail_ffmpeg_log(self) -> str:
        try:
            log_fpath = self.session_dir / "ffmpeg_stream.log"
            if log_fpath.exists():
                lineas = [l.strip() for l in log_fpath.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
                return " | ".join(lineas[-3:])[:260]
        except Exception:
            pass
        return ""

    def _cerrar_ffmpeg_log(self) -> None:
        if getattr(self, "_ffmpeg_log_file", None) and not self._ffmpeg_log_file.closed:
            try:
                self._ffmpeg_log_file.close()
            except Exception:
                pass
            self._ffmpeg_log_file = None

    def iniciar(self) -> dict:
        """Inicia el proceso de grabación continua y el worker de análisis paralelo."""
        with self._lock:
            if self.activo:
                return {"ok": False, "mensaje": "Ya hay una sesión de directo en curso."}

            self.chunks_dir.mkdir(parents=True, exist_ok=True)
            self.clips_dir.mkdir(parents=True, exist_ok=True)

            # Limpiar temporales/fragmentos huérfanos de sesiones anteriores para no mezclar audio/bloques viejos
            limpios = 0
            for f_old in list(self.chunks_dir.iterdir()):
                if f_old.is_file() and (
                    f_old.name.startswith("chunk_")
                    or f_old.name.startswith("_sub_")
                    or f_old.name.endswith("_work.mp4")
                ):
                    try:
                        f_old.unlink(missing_ok=True)
                        limpios += 1
                    except Exception:
                        pass
            if self._raw_snapshots_dir.is_dir():
                shutil.rmtree(self._raw_snapshots_dir, ignore_errors=True)
            self._raw_chunk_durs.clear()
            self._raw_marcadores.clear()
            self._raw_offset_podado_s = 0.0
            self._raw_snapshots.clear()
            self._raw_ultimo_visor = ""
            if limpios:
                log.info("%s Limpiados %d fragmentos residuales de sesión anterior.", self._log_tag(), limpios)

            self._next_chunk_idx = 0
            self._chunks_detectados_total = 0
            self._ultimo_dato_ts = time.time()
            self._ultimo_fflog_sig = (0, 0)

            log.info("%s Obteniendo información y manifiesto de emisión: %s", self._log_tag(), self.url)
            self._agregar_evento(f"Consultando señal en {self.plat.upper()}...", "info")

            info = obtener_info_stream(self.url, calidad=self.calidad, capturar_preview=False)
            self.stream_info = info
            self._stream_http_headers = dict(info.get("http_headers") or {})

            m3u8_url = info.get("stream_url", "")
            if not m3u8_url:
                _, sl_u, sl_h = _resolver_con_streamlink(self.url, calidad=self.calidad)
                if _es_stream_url_valida(sl_u):
                    m3u8_url = sl_u
                    if sl_h and not self._stream_http_headers:
                        self._stream_http_headers = sl_h
            if not m3u8_url:
                m3u8_url, ytdlp_hdrs = _extract_ytdlp_stream_url(self.url, calidad=self.calidad)
                if ytdlp_hdrs and not self._stream_http_headers:
                    self._stream_http_headers = ytdlp_hdrs

            es_stream_valido = _es_stream_url_valida(m3u8_url)
            if not es_stream_valido:
                if _es_stream_url_valida(self.url):
                    stream_source = self.url
                elif info.get("en_vivo"):
                    nom = self.stream_info.get("canal") or self.url
                    msg_err = info.get("mensaje") or f"{nom} figura en vivo, pero la señal aún no entrega vídeo utilizable. Reintenta en unos segundos."
                    self._agregar_evento(msg_err, "warn")
                    return {"ok": False, "mensaje": msg_err}
                else:
                    nom = self.stream_info.get("canal") or self.url
                    msg_err = info.get("mensaje") or f"El canal {nom} no está transmitiendo en directo en este momento. Verifica que el streamer esté en vivo."
                    self._agregar_evento(msg_err, "warn")
                    return {"ok": False, "mensaje": msg_err}
            else:
                stream_source = m3u8_url

            try:
                self._lanzar_captura(stream_source, start_number=0, headers_dict=self._stream_http_headers)
            except Exception as e:
                log.error("Error al iniciar FFmpeg directo (%s); probando Relay Python HLS...", e)
                self._usar_pipe_ytdlp = True
                self._nivel_ingesta = 1
                try:
                    self._lanzar_captura(stream_source, start_number=0, headers_dict=self._stream_http_headers)
                except Exception as e2:
                    self.ultimo_error = str(e2)
                    self._agregar_evento(f"Error al iniciar grabador: {e2}", "warn")
                    return {"ok": False, "mensaje": f"No se pudo iniciar grabador FFmpeg: {e2}"}

            self.activo = True
            self.finalizado = False
            self.pausado = False
            self._pause_event.clear()
            self.estado_conexion = "activo"
            self.ultimo_error = ""
            self.tiempo_inicio = time.time()
            self._ultimo_chunk_cerrado_ts = self.tiempo_inicio
            self._agregar_evento(f"Señal conectada ({self.modo_ingesta}) · Bloques de {round(self.duracion_bloque/60, 1)}m", "ok")

            self._registrar_directo_en_biblioteca()

            self._watcher_th = threading.Thread(target=self._bucle_watcher, daemon=True, name="LiveWatcher")
            self._worker_th = threading.Thread(target=self._bucle_worker, daemon=True, name="LiveWorker")
            self._watcher_th.start()
            self._worker_th.start()

            return {
                "ok": True,
                "session_id": self.session_id,
                "info": self.stream_info,
                "duracion_bloque": self.duracion_bloque,
            }

    def _bucle_watcher(self) -> None:
        """Supervisa fragmentos MPEG-TS, detecta caídas y pasa cada bloque terminado al análisis paralelo sin detener captura."""
        detectados: set[str] = set()
        ultimo_tam: dict[str, int] = {}
        ciclos_sin_crecer = 0
        fallos_instantaneos = 0

        def _extraer_idx(nombre_archivo: str) -> int:
            m = re.search(r"chunk_(\d+)\.", nombre_archivo)
            return int(m.group(1)) if m else -1

        while not self._stop_event.is_set():
            time.sleep(2.5)

            proc_vivo = self._ffmpeg_proc and (self._ffmpeg_proc.poll() is None)

            # Verificar señales vivas antes de juzgar congelamiento: feeder Python activo O log FFmpeg creciendo
            ahora_w = time.time()
            feeder_reciente = (self._ultimo_dato_ts > 0) and ((ahora_w - self._ultimo_dato_ts) < 12.0)
            fflog_crecio = False
            try:
                log_fpath_w = self.session_dir / "ffmpeg_stream.log"
                if log_fpath_w.exists():
                    st_l = log_fpath_w.stat()
                    sig_l = (int(st_l.st_size), int(st_l.st_mtime_ns))
                    if sig_l != self._ultimo_fflog_sig and st_l.st_size > 0:
                        fflog_crecio = True
                    self._ultimo_fflog_sig = sig_l
            except Exception:
                pass
            if feeder_reciente or fflog_crecio:
                ciclos_sin_crecer = 0

            if proc_vivo and self.activo and ciclos_sin_crecer >= 36:
                log.warning("%s Señal de directo congelada (sin datos nuevos en feeder/disco/log >90s). Reiniciando captura...", self._log_tag())
                self._agregar_evento("Señal congelada >90s; reiniciando captura...", "warn")
                self._terminar_captura_actual()
                proc_vivo = False
                ciclos_sin_crecer = 0

            if not proc_vivo and self.activo:
                if self._stop_event.is_set():
                    log.info("Emisión detenida por el usuario.")
                    break

                rc_ff = self._ffmpeg_proc.returncode if self._ffmpeg_proc else None
                dur_vivo = time.time() - (self._ultimo_inicio_ffmpeg or time.time())
                chunks_ahora = len(self._chunks_glob())
                produjo_datos = (chunks_ahora > self._chunks_inicio_ffmpeg) or (dur_vivo >= 15.0)
                if not produjo_datos:
                    fallos_instantaneos += 1
                    tail_log = self._leer_tail_ffmpeg_log()
                    if tail_log:
                        log.warning("FFmpeg salió prematuramente (rc=%s, %.1fs). Log: %s", rc_ff, dur_vivo, tail_log)
                    if fallos_instantaneos == 1:
                        self._usar_pipe_ytdlp = True
                        self._nivel_ingesta = 1
                        self._agregar_evento("Cambiando a ingesta Relay Python HLS...", "info")
                    elif fallos_instantaneos == 2:
                        self._nivel_ingesta = 2
                        self._agregar_evento("Probando ingesta Pipe Python HTTP...", "info")
                    if fallos_instantaneos >= 6:
                        self.ultimo_error = tail_log or "No se pudo capturar vídeo del directo (fallos repetidos al conectar)."
                        self._agregar_evento("Error repetido de captura al conectar con la señal", "warn")
                        log.error("Se detiene reconexión tras %d fallos instantáneos sin datos.", fallos_instantaneos)
                        break
                else:
                    fallos_instantaneos = 0

                log.info("Señal de directo interrumpida. Iniciando ventana de reconexión automática...")
                self.estado_conexion = "reconectando"
                self._agregar_evento("Señal caída, buscando reconexión...", "warn")
                reconectado = False
                intentos = 0
                offline_confirmados = 0
                max_intentos = 28

                while intentos < max_intentos and not self._stop_event.is_set():
                    intentos += 1
                    espera = 1.0 if (intentos <= 2 and self._usar_pipe_ytdlp) else (4.0 if intentos <= 5 else (8.0 if intentos <= 12 else 10.0))
                    time.sleep(espera)
                    if self._stop_event.is_set():
                        break

                    log.info("Verificando retorno de transmisión (%d/%d)...", intentos, max_intentos)
                    self.ultimo_evento = f"Reconectando intento {intentos}/{max_intentos}..."

                    try:
                        info_check = obtener_info_stream(self.url, calidad=self.calidad, capturar_preview=False)
                        if info_check.get("ok") and not info_check.get("en_vivo"):
                            offline_confirmados += 1
                            log.info("%s Canal offline confirmado por API (%d/3).", self._log_tag(), offline_confirmados)
                            if offline_confirmados >= 3:
                                self._agregar_evento("El streamer finalizó la transmisión", "warn")
                                log.info("%s Streamer desconectado definitivamente. Cerrando sesión sin esperar timeout.", self._log_tag())
                                break
                            continue
                        offline_confirmados = 0
                        nuevo_m3u8 = info_check.get("stream_url") or ""
                        nuevos_hdrs = dict(info_check.get("http_headers") or self._stream_http_headers or {})
                        if not nuevo_m3u8:
                            u_line, hdrs_extra = _extract_ytdlp_stream_url(self.url, calidad=self.calidad)
                            if _es_stream_url_valida(u_line):
                                nuevo_m3u8 = u_line
                                if hdrs_extra and not nuevos_hdrs:
                                    nuevos_hdrs = hdrs_extra

                        m3u8_valido = _es_stream_url_valida(nuevo_m3u8)
                        if not m3u8_valido and _es_stream_url_valida(self.url):
                            nuevo_m3u8 = self.url
                            m3u8_valido = True

                        if (info_check.get("en_vivo") or m3u8_valido) and (m3u8_valido or self._usar_pipe_ytdlp):
                            existentes = self._chunks_glob()
                            max_disk_idx = max((_extraer_idx(p.name) for p in existentes), default=-1)
                            next_idx = max(self._next_chunk_idx, max_disk_idx + 1)
                            self._next_chunk_idx = next_idx

                            self._stream_http_headers = nuevos_hdrs
                            self._lanzar_captura(nuevo_m3u8, start_number=next_idx, headers_dict=nuevos_hdrs)

                            self.reconexiones += 1
                            self.estado_conexion = "pausado" if self.pausado else "activo"
                            self.ultimo_error = ""
                            self._agregar_evento(f"Reconectado ({self.modo_ingesta}) · bloque #{next_idx + 1}", "ok")
                            ciclos_sin_crecer = 0
                            reconectado = True
                            log.info("¡Directo reanudado con éxito! Continuando desde chunk_%04d.", next_idx)
                            break

                    except Exception as ex_recon:
                        self.ultimo_error = str(ex_recon)[:160]
                        log.warning("Intento de reconexión falló temporalmente: %s", ex_recon)

                if not reconectado:
                    self.ultimo_error = "No se pudo restablecer la señal tras varios intentos."
                    self._agregar_evento("Señal finalizada o sin respuesta", "warn")
                    log.info("Ventana de reconexión agotada. Finalizando sesión de directo.")
                    break

            archivos = self._chunks_glob()
            if not archivos:
                if not (feeder_reciente or fflog_crecio):
                    ciclos_sin_crecer += 1
                continue

            max_disk_idx = max((_extraer_idx(p.name) for p in archivos), default=-1)
            if max_disk_idx + 1 > self._next_chunk_idx:
                self._next_chunk_idx = max_disk_idx + 1

            try:
                if shutil.disk_usage(self.chunks_dir).free < 900 * 1024 * 1024 and len(archivos) > 2:
                    archivos[0].unlink(missing_ok=True)
                    detectados.add(archivos[0].name)
                    self._agregar_evento("Espacio bajo (<900 MB): limpiado fragmento antiguo", "warn")
            except Exception:
                pass

            for idx, f in enumerate(archivos):
                nombre = f.name
                if nombre in detectados:
                    continue

                if idx < len(archivos) - 1:
                    detectados.add(nombre)
                    self._chunks_detectados_total += 1
                    self._ultimo_chunk_cerrado_ts = time.time()
                    ciclos_sin_crecer = 0
                    with self._lock:
                        self.bloque_actual = max(self.bloque_actual, self._chunks_detectados_total + 1)
                    log.info("%s Bloque completado: %s -> enviando a análisis paralelo mientras graba #%d", self._log_tag(), nombre, self.bloque_actual)
                    self._agregar_evento(f"Bloque #{self._chunks_detectados_total} cerrado -> analizando mientras graba #{self.bloque_actual}", "info")
                    self._cola_chunks.put(f)
                else:
                    try:
                        tam = _tamano_archivo_fresco(f)
                        if (tam > 0 and ultimo_tam.get(nombre) != tam) or feeder_reciente or fflog_crecio:
                            ciclos_sin_crecer = 0
                        else:
                            ciclos_sin_crecer += 1
                        ultimo_tam[nombre] = tam
                    except Exception:
                        pass

        time.sleep(1.5)
        archivos_finales = self._chunks_glob()
        for f in archivos_finales:
            try:
                if f.name not in detectados and f.stat().st_size > 50_000:
                    detectados.add(f.name)
                    self._chunks_detectados_total += 1
                    log.info("Último bloque encolado para procesar: %s", f.name)
                    self._cola_chunks.put(f)
            except Exception:
                pass

        self._cerrar_ffmpeg_log()
        self._cola_chunks.put(None)  # Sentinel
        log.info("Watcher finalizado. Esperando a que el worker agote los bloques pendientes...")

    def _bucle_worker(self) -> None:
        """Extrae, transcribe con Whisper, detecta momentos virales con Gemini y renderiza 9:16."""
        while True:
            while self.pausado and not self._stop_event.is_set():
                time.sleep(0.6)

            chunk = self._cola_chunks.get()
            if chunk is None:
                break

            # Poda inteligente anti-atraso: solo si se acumulan >= 4 bloques sin procesar,
            # descartar los más antiguos conservando los 3 más recientes para no perder material útil
            if self._cola_chunks.qsize() >= 4:
                pendientes = [chunk]
                while not self._cola_chunks.empty():
                    try:
                        nxt = self._cola_chunks.get_nowait()
                    except Exception:
                        break
                    self._cola_chunks.task_done()
                    if nxt is None:
                        self._cola_chunks.put(None)
                        break
                    pendientes.append(nxt)
                if len(pendientes) > 3:
                    descartados = 0
                    for old_c in pendientes[:-3]:
                        try:
                            if not (self.retener_buffer_crudo and self.buffer_crudo_mins > 0):
                                old_c.unlink(missing_ok=True)
                            descartados += 1
                        except Exception:
                            pass
                    chunk = pendientes[-3]
                    for keep_c in pendientes[-2:]:
                        self._cola_chunks.put(keep_c)
                    if descartados:
                        log.info("%s Poda anti-atraso: omitidos %d bloque(s) obsoletos para priorizar directo en vivo.", self._log_tag(), descartados)
                        with self._lock:
                            self.bloques_procesados += descartados
                        self._agregar_evento(f"Saltados {descartados} bloques viejos para ir al día", "info")

            while self.pausado and not self._stop_event.is_set():
                time.sleep(0.6)

            if self.max_clips_total > 0 and self.clips_generados >= self.max_clips_total:
                try:
                    if not (self.retener_buffer_crudo and self.buffer_crudo_mins > 0):
                        chunk.unlink(missing_ok=True)
                except Exception:
                    pass
                self._cola_chunks.task_done()
                if not self._stop_event.is_set():
                    self._agregar_evento(f"Límite alcanzado ({self.clips_generados}/{self.max_clips_total} clips). Deteniendo.", "ok")
                    self.detener()
                continue

            try:
                if chunk.exists():
                    self._chunk_en_proceso = chunk.name
                    self._procesar_chunk(chunk)
                    if self.max_clips_total > 0 and self.clips_generados >= self.max_clips_total and not self._stop_event.is_set():
                        self._agregar_evento(f"Objetivo cumplido ({self.clips_generados}/{self.max_clips_total} clips). Finalizando...", "ok")
                        self.detener()
            except Exception as e:
                self.ultimo_error = str(e)[:160]
                self._agregar_evento(f"Error analizando {chunk.name}: {str(e)[:80]}", "warn")
                log.error("Error procesando fragmento %s: %s", chunk.name, e, exc_info=True)
            finally:
                self._chunk_en_proceso = ""
                self._cola_chunks.task_done()
                with self._lock:
                    self.bloques_procesados += 1
                try:
                    if self.retener_buffer_crudo and self.buffer_crudo_mins > 0:
                        self._podar_buffer_crudo()
                    elif getattr(self.cfg, "limpiar_temporales", True):
                        chunk.unlink(missing_ok=True)
                    from hardware import liberar_memoria
                    liberar_memoria()
                except Exception:
                    pass

        self._concluir_sesion()


    def _procesar_chunk(self, chunk_path: Path) -> None:
        """Ejecuta el pipeline de extracción viral sobre un bloque cerrado mientras el siguiente ya se graba."""
        log.info("%s Iniciando análisis viral de bloque caliente: %s", self._log_tag(), chunk_path.name)
        audio_path = chunk_path.with_name(f"_tmp_{chunk_path.stem}.wav")
        work_mp4 = chunk_path.with_name(f"_tmp_{chunk_path.stem}_work.mp4")
        video_src = chunk_path
        temp_sub_wavs: list[Path] = []
        self.en_proceso_live = True
        self.fase_live = f"Preparando {chunk_path.name}..."

        try:
            # 0. Si el bloque vino en MPEG-TS, remux rápido (<0.5s) a MP4 indexado para seeks precisos en OpenCV/FFmpeg
            if chunk_path.suffix.lower() == ".ts":
                self.fase_live = f"Indexando vídeo ({chunk_path.name})..."
                p_rmx = subprocess.run(
                    ["ffmpeg", "-v", "error", "-y", "-i", str(chunk_path), "-c", "copy", "-movflags", "+faststart", str(work_mp4)],
                    capture_output=True, text=True, timeout=60, creationflags=_NOWIN,
                )
                if p_rmx.returncode != 0 or not work_mp4.is_file() or work_mp4.stat().st_size < 10_000:
                    subprocess.run(
                        ["ffmpeg", "-v", "error", "-y", "-i", str(chunk_path), "-c:v", "copy", "-c:a", "aac",
                         "-af", "aresample=async=1:min_hard_comp=0.050:first_pts=0", "-movflags", "+faststart", str(work_mp4)],
                        capture_output=True, text=True, timeout=90, creationflags=_NOWIN,
                    )
                if work_mp4.is_file() and work_mp4.stat().st_size > 10_000:
                    video_src = work_mp4

            try:
                dur_chunk = float(ffmpeg.probe(str(video_src))["format"].get("duration") or self.duracion_bloque)
            except Exception:
                dur_chunk = float(self.duracion_bloque)

            if dur_chunk < 15.0:
                log.info("%s Bloque %s demasiado corto (%.1fs); omitido.", self._log_tag(), chunk_path.name, dur_chunk)
                return

            # 1. Detección acústica rápida (~1.8s) ANTES de Whisper para no transcribir 5 min completos en CPU
            self.fase_live = f"Detectando picos de energía ({chunk_path.name})..."
            picos_energia: list[dict] = []
            picos_texto = ""
            try:
                from audio_energy import analizar_picos_energia, formatear_picos_ventana
                picos_energia = analizar_picos_energia(video_src, dur_chunk, umbral_spike_db=float(getattr(self, "umbral_spike_db", 6.5)))
                if picos_energia:
                    picos_texto = formatear_picos_ventana(picos_energia, 0.0, dur_chunk)
            except Exception:
                pass

            stop_dummy = threading.Event()
            transcript: dict = {"segments": []}
            segms: list[dict] = []
            clips_detectados: list[Clip] = []
            gemini_uso_en_chunk = False

            objetivo_clips = self.max_clips_bloque
            if self._cola_chunks.qsize() >= 2:
                objetivo_clips = min(objetivo_clips, max(1, min(self.max_clips_bloque, 2)))
            if self.max_clips_total > 0:
                objetivo_clips = min(objetivo_clips, max(0, self.max_clips_total - self.clips_generados))
            if objetivo_clips <= 0:
                return

            if picos_energia:
                # Filtrar picos espaciados (>= 40s entre sí) y evaluarlos EN LOTE (1 sola llamada Scout -lite por bloque)
                self._agregar_evento(f"Detectados {len(picos_energia)} picos sonoros; evaluando con Whisper + Equipo Gemini...", "info")
                candidatos_espaciados: list[dict] = []
                for p_cand in picos_energia:
                    p_seg = float(p_cand.get("pico_seg") or p_cand.get("start") or 0.0)
                    if all(abs(p_seg - float(u.get("pico_seg") or u.get("start") or 0.0)) >= 40.0 for u in candidatos_espaciados):
                        candidatos_espaciados.append(p_cand)
                    if len(candidatos_espaciados) >= max(4, objetivo_clips + 2):
                        break

                lote_picos: list[tuple[dict, float, float, list[dict], str]] = []
                lang_eff = self.idioma
                for idx_p, p_top in enumerate(candidatos_espaciados):
                    if self._stop_event.is_set():
                        break
                    self.fase_live = f"Transcribiendo pico {idx_p + 1}/{len(candidatos_espaciados)} (Whisper)..."
                    pico_c = float(p_top.get("pico_seg") or ((float(p_top.get("start", 0.0)) + float(p_top.get("end", 35.0))) / 2.0))
                    ini = max(0.0, pico_c - 22.0)
                    fin = min(dur_chunk, ini + 56.0)
                    if fin - ini < 20.0:
                        continue
                    if not video_src.is_file():
                        if chunk_path.is_file():
                            video_src = chunk_path
                        else:
                            log.warning("%s Archivo fuente de bloque desapareció durante espera (%s); omitiendo.", self._log_tag(), chunk_path.name)
                            break
                    sub_wav = chunk_path.with_name(f"_tmp_{chunk_path.stem}_p{idx_p}.wav")
                    temp_sub_wavs.append(sub_wav)
                    try:
                        subprocess.run(
                            [
                                "ffmpeg", "-v", "error", "-y",
                                "-ss", f"{ini:.3f}", "-t", f"{fin - ini:.3f}",
                                "-i", str(video_src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(sub_wav),
                            ],
                            check=True, timeout=45, creationflags=_NOWIN,
                        )
                    except Exception as e_ext:
                        log.warning("%s Extracción audio pico #%d falló (%s); probando siguiente.", self._log_tag(), idx_p + 1, e_ext)
                        continue
                    segms_sub: list[dict] = []
                    lang_sub = self.idioma
                    try:
                        tr_sub = transcriber.transcribir(
                            sub_wav, self.cfg, stop_dummy,
                            guardar_json=False, word_timestamps=True, beam_override=1,
                            model_override="base", prioridad_alta=True,
                        )
                        if tr_sub and tr_sub.get("language"):
                            lang_sub = str(tr_sub.get("language"))
                            self._lang_detectado = lang_sub
                        for s_raw in tr_sub.get("segments", []):
                            w_shift = [
                                {"w": w["w"], "s": round(float(w["s"]) + ini, 2), "e": round(float(w["e"]) + ini, 2)}
                                for w in (s_raw.get("words") or [])
                            ]
                            seg_obj = {
                                "id": len(segms),
                                "start": round(float(s_raw["start"]) + ini, 2),
                                "end": round(float(s_raw["end"]) + ini, 2),
                                "text": s_raw.get("text", ""),
                                "words": w_shift,
                            }
                            segms.append(seg_obj)
                            segms_sub.append(seg_obj)
                    except Exception as e_w:
                        log.warning("%s Whisper falló en tramo pico #%d (%s): %s", self._log_tag(), idx_p + 1, chunk_path.name, e_w)

                    texto_sub = " ".join(s.get("text", "").strip() for s in segms_sub if s.get("text", "").strip())
                    es_pico_fuerte = float(p_top.get("delta_db", 0.0)) >= 7.5 or p_top.get("patron") == "tension_explosion"
                    if (len(texto_sub) < 70 or len(texto_sub.split()) < 15) and not es_pico_fuerte:
                        log.info("%s Pico #%d descartado (sin diálogo coherente y pico débil: %d palabras)", self._log_tag(), idx_p + 1, len(texto_sub.split()))
                        continue
                    lang_eff = lang_sub if self.idioma == "auto" else self.idioma
                    lote_picos.append((p_top, ini, fin, segms_sub, texto_sub))

                if lote_picos and not self._stop_event.is_set():
                    clips_lote, gemini_uso_en_chunk = self._evaluar_lote_picos_live(
                        lote_picos, dur_chunk, picos_texto=picos_texto,
                        idioma=lang_eff, video_src=video_src, picos_energia=picos_energia,
                        objetivo_clips=objetivo_clips,
                    )
                    clips_detectados.extend(clips_lote)
                transcript = {"language": (self._lang_detectado or self.idioma), "segments": segms}
            else:
                # Respaldo para directos tranquilos sin picos acústicos: transcribir hasta 120s para detectar tema/gancho
                self.fase_live = f"Transcribiendo audio completo ({chunk_path.name})..."
                dur_scan = min(dur_chunk, 120.0)
                cmd_audio = [
                    "ffmpeg", "-v", "error", "-y", "-t", f"{dur_scan:.2f}", "-i", str(video_src),
                    "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(audio_path)
                ]
                subprocess.run(cmd_audio, check=True, creationflags=_NOWIN)
                try:
                    transcript = transcriber.transcribir(
                        audio_path, self.cfg, stop_dummy,
                        word_timestamps=False, beam_override=1,
                        model_override="base", prioridad_alta=True,
                    )
                except Exception as e:
                    log.warning("%s Whisper no pudo transcribir %s: %s", self._log_tag(), chunk_path.name, e)
                    return

                segms = transcript.get("segments", []) if transcript else []
                texto_acum = " ".join(s.get("text", "").strip() for s in segms if s.get("text", "").strip())
                if len(texto_acum) >= 40 or video_src.is_file():
                    clips_detectados = self._analizar_momentos_virales(
                        segms, dur_scan, picos_texto=picos_texto, video_path=video_src, picos_audio=picos_energia,
                    )
                    gemini_uso_en_chunk = bool(clips_detectados)

            if not clips_detectados and not picos_energia:
                log.info("%s Aplicando extracción heurística sobre bloque %s", self._log_tag(), chunk_path.name)
                clips_detectados = self._heuristic_clips(segms, dur_chunk)

            if clips_detectados:
                clips_detectados = self._validar_y_refinar_live_clips(
                    clips_detectados, video_src, dur_chunk, segms, picos_energia,
                    usar_juez=locals().get("gemini_uso_en_chunk", False),
                )

            if not clips_detectados:
                log.info("%s Bloque %s sin momentos de valor suficientes; esperando siguiente bloque.", self._log_tag(), chunk_path.name)
                return

            clips_detectados = clips_detectados[: objetivo_clips]
            if not clips_detectados:
                return

            log.info("%s Se han detectado %d momentos virales en %s", self._log_tag(), len(clips_detectados), chunk_path.name)
            self._agregar_evento(f"Detectados {len(clips_detectados)} clip(s) virales en {chunk_path.name}", "info")

            # 4. Renderizado 9:16 y guardado en biblioteca
            for idx_c, c in enumerate(clips_detectados):
                if self._stop_event.is_set() and self.max_clips_total > 0 and self.clips_generados >= self.max_clips_total:
                    break
                if self._stop_event.is_set():
                    break
                try:
                    self.fase_live = f"Renderizando clip {idx_c + 1}/{len(clips_detectados)}: {(c.title or 'Clip')[:24]}..."
                    self._renderizar_y_registrar_clip(video_src, c, transcript)
                    self._titulos_emitidos.append(str(c.title or "").lower().strip())
                    self._titulos_emitidos = self._titulos_emitidos[-20:]
                    item_clip = {
                        "id": c.id,
                        "titulo": c.title,
                        "score": c.score,
                        "duracion": round(c.duration, 1),
                        "hora": time.strftime("%H:%M:%S"),
                        "ruta": str(c.path or ""),
                    }
                    with self._lock:
                        self.clips_generados += 1
                        self.ultimo_clip = item_clip
                        self.clips_recientes.insert(0, item_clip)
                        self.clips_recientes = self.clips_recientes[:12]
                    self._agregar_evento(f"Clip #{self.clips_generados}: {c.title[:48]}", "clip")
                except Exception as err:
                    log.error("%s Error al renderizar clip %s: %s", self._log_tag(), c.id, err)
        finally:
            self.en_proceso_live = False
            self.fase_live = "Grabando y esperando próximo bloque..." if self.activo else "Finalizado"
            audio_path.unlink(missing_ok=True)
            work_mp4.unlink(missing_ok=True)
            for sw in temp_sub_wavs:
                sw.unlink(missing_ok=True)

    def _ajustar_bordes_segmento(
        self,
        ini: float,
        fin: float,
        segms: list[dict],
        dur_total: float,
        picos_audio: list[dict] | None = None,
        juez_ajusto: bool = False,
    ) -> tuple[float, float]:
        """Ajusta bordes usando la misma lógica quirúrgica de VOD (mega-segmentos normalizados, intro/cola muerta)."""
        if not segms:
            return round(max(0.0, ini), 2), round(min(dur_total, fin), 2)
        try:
            import bisect as _bs
            import analyzer as _az
            try:
                from vision_analyzer import normalizar_segmentos_transcript
                segms_n = normalizar_segmentos_transcript(segms, max_dur_s=12.0)
            except Exception:
                segms_n = segms
            palabras = [w for s in segms_n for w in (s.get("words") or [])]
            w_ini = sorted(float(w["s"]) for w in palabras)
            w_fin = sorted(float(w["e"]) for w in palabras)
            s_ini = sorted(float(s.get("start", 0.0)) for s in segms_n)
            s_fin = sorted(float(s.get("end", 0.0)) for s in segms_n)
            max_seg_l = max(25.0, float(getattr(self, "clip_max_s", 65) or 65))
            n_ini, n_fin = _az._ajustar_buen_comienzo_y_fin(
                ini, fin, segms_n, palabras, s_ini, s_fin, w_ini, w_fin,
                max_seg_l, float(dur_total or 0.0), picos_audio=picos_audio, juez_ajusto=juez_ajusto,
            )
            return round(n_ini, 2), round(n_fin, 2)
        except Exception:
            nuevo_ini, nuevo_fin = ini, fin
            for s in segms:
                st = float(s.get("start", 0.0))
                if abs(st - ini) <= 3.5:
                    nuevo_ini = max(0.0, st - 0.35)
                    break
            for s in reversed(segms):
                en = float(s.get("end", 0.0))
                if abs(en - fin) <= 4.0 and en > nuevo_ini + 15.0:
                    nuevo_fin = min(dur_total, en + 0.45)
                    break
            return round(nuevo_ini, 2), round(nuevo_fin, 2)

    def _validar_y_refinar_live_clips(
        self,
        clips_in: list[Clip],
        video_src: Path,
        dur_chunk: float,
        segms: list[dict],
        picos_energia: list[dict] | None = None,
        usar_juez: bool = False,
    ) -> list[Clip]:
        """Aplica la misma fábrica de calidad que VOD: Pasada 2 (Juez Multimodal MP4), 4 pilares,
        guardia anti-clip vacío, bordes quirúrgicos y pulido natural de títulos/descripciones."""
        if not clips_in:
            return []
        try:
            import analyzer as _az
        except Exception:
            return clips_in

        crudos: list[dict] = []
        for c in clips_in:
            crudos.append({
                "start": float(c.start),
                "end": float(c.end),
                "score": float(c.score),
                "title": c.title,
                "hook": c.hook,
                "reason": c.reason,
                "screen_title": c.titulo_pantalla,
                "description": c.descripcion,
                "category": getattr(c, "category", "general"),
                "hashtags": list(c.hashtags or []),
                "_clip_orig": c,
            })

        try:
            from vision_analyzer import normalizar_segmentos_transcript
            segs_n = normalizar_segmentos_transcript(segms, max_dur_s=12.0) if segms else []
        except Exception:
            segs_n = segms or []
        pals_n = [w for s in segs_n for w in (s.get("words") or [])]

        # Pasada 2 (Juez Multimodal MP4) sobre los 1-2 candidatos del bloque en directo
        claves_g = _az._claves_gemini(self.cfg)
        if usar_juez and claves_g and video_src.is_file():
            try:
                self.fase_live = "Juez IA verificando audio/video del clip en vivo..."
                tr_j = {
                    "duration": float(dur_chunk),
                    "language": (self._lang_detectado or self.idioma or "es"),
                    "segments": segs_n,
                }
                crudos = _az._juez_multimodal_clips(
                    crudos, Path(video_src), tr_j, self.cfg, _az._modelos_calidad(self.cfg),
                    picos_audio=picos_energia,
                )
            except Exception as ex_jl:
                log.debug("%s Juez multimodal live omitido: %s", self._log_tag(), ex_jl)

        canal_nom = str((self.stream_info or {}).get("canal") or "").strip()
        if canal_nom.lower() in ("streamer", "creador", "canal", "desconocido"):
            canal_nom = ""
        min_sc = float(getattr(self, "min_score_live", 7.3) or 7.3)
        min_dur = max(12.0, float(getattr(self, "clip_min_s", 24) or 24) * 0.75)

        validos: list[Clip] = []
        for cd in crudos:
            if cd.get("_rechazado_juez"):
                continue
            try:
                sc_fin = float(cd.get("score", 0.0))
                if sc_fin < min_sc:
                    continue
                n_ini, n_fin = self._ajustar_bordes_segmento(
                    float(cd["start"]), float(cd["end"]), segs_n, dur_chunk,
                    picos_audio=picos_energia, juez_ajusto=bool(cd.get("_juez_ajusto_bordes")),
                )
                if (n_fin - n_ini) < min_dur:
                    continue
                if segs_n and isinstance(picos_energia, list):
                    aud_l = _az._auditar_densidad_clip(n_ini, n_fin, segs_n, pals_n, picos_audio=picos_energia)
                    es_lite_j = "lite" in str(cd.get("_modelo_juez") or "").lower()
                    climax_j = float(cd.get("climax_score") or 0.0)
                    if aud_l["vacio_duro"] and not (cd.get("_aprobado_juez") and not es_lite_j and climax_j >= 8.5):
                        log.info("%s Descartado clip vacío en bloque (%s)", self._log_tag(), aud_l["resumen"])
                        continue
                t_p, d_p, s_p = _az._pulir_copys_naturales(
                    str(cd.get("title") or ""), str(cd.get("description") or ""),
                    str(cd.get("screen_title") or ""), canal=canal_nom,
                )
                if self._es_clip_duplicado(t_p):
                    continue
                c_orig = cd.get("_clip_orig")
                c_out = Clip(
                    start=n_ini,
                    end=n_fin,
                    score=sc_fin,
                    title=t_p or (c_orig.title if c_orig else "Clip en vivo"),
                    hook=str(cd.get("hook") or (c_orig.hook if c_orig else "")).strip(),
                    reason=str(cd.get("reason") or (c_orig.reason if c_orig else "")).strip(),
                    titulo_pantalla=s_p or (c_orig.titulo_pantalla if c_orig else ""),
                    descripcion=d_p or (c_orig.descripcion if c_orig else ""),
                    category=str(cd.get("category") or getattr(c_orig, "category", "general") or "general"),
                    hashtags=list(cd.get("hashtags") or (c_orig.hashtags if c_orig else [])),
                    palabras=[
                        w for s in segs_n for w in (s.get("words") or [])
                        if float(w.get("s", 0)) >= n_ini - 0.15 and float(w.get("e", 0)) <= n_fin + 0.15
                    ],
                )
                validos.append(c_out)
            except Exception:
                continue
        return validos

    def _es_clip_duplicado(self, titulo: str) -> bool:
        t_low = re.sub(r"[^a-z0-9áéíóúñ ]", "", str(titulo or "").lower()).strip()
        if not t_low:
            return False
        for prev in getattr(self, "_titulos_emitidos", []):
            p_low = re.sub(r"[^a-z0-9áéíóúñ ]", "", prev.lower()).strip()
            if t_low == p_low or (len(t_low) >= 16 and (t_low in p_low or p_low in t_low)):
                return True
        return False

    def _evaluar_lote_picos_live(
        self,
        lote_picos: list[tuple[dict, float, float, list[dict], str]],
        dur_chunk: float,
        picos_texto: str = "",
        idioma: str = "es",
        video_src: Path | None = None,
        picos_energia: list[dict] | None = None,
        objetivo_clips: int = 2,
    ) -> tuple[list[Clip], bool]:
        """Evalúa todos los picos válidos del bloque en UNA sola llamada Scout (-lite) para ahorrar cuota y comparar entre picos."""
        segms_lote: list[dict] = []
        vistos_s: set[tuple[float, float]] = set()
        for _, _, _, s_sub, _ in lote_picos:
            for s in s_sub:
                clave = (round(float(s.get("start", 0.0)), 2), round(float(s.get("end", 0.0)), 2))
                if clave not in vistos_s:
                    vistos_s.add(clave)
                    segms_lote.append(s)
        segms_lote.sort(key=lambda s: float(s.get("start", 0.0)))
        ini_lote = min(it[1] for it in lote_picos)
        fin_lote = max(it[2] for it in lote_picos)

        self.fase_live = f"Equipo Gemini Vision evaluando {len(lote_picos)} picos en lote..."
        ok_gem, clips_gem = self._llamar_gemini_live(
            segms_lote, dur_chunk, picos_texto=picos_texto, ini_min=ini_lote, fin_max=fin_lote,
            idioma=idioma, video_path=video_src, picos_audio=picos_energia,
        )
        out: list[Clip] = []
        if ok_gem:
            for c_g in sorted(clips_gem, key=lambda x: -float(getattr(x, "score", 0.0))):
                c_g.palabras = [
                    w for s in segms_lote for w in (s.get("words") or [])
                    if float(w.get("s", 0)) >= c_g.start - 0.15 and float(w.get("e", 0)) <= c_g.end + 0.15
                ]
                if self._es_clip_duplicado(c_g.title):
                    continue
                if any(not (c_g.end <= e.start - 20.0 or c_g.start >= e.end + 20.0) for e in out):
                    continue
                out.append(c_g)
                if len(out) >= max(1, objetivo_clips):
                    break
            if not out:
                log.info("%s Equipo Gemini descartó los %d picos del bloque por falta de valor/contexto.", self._log_tag(), len(lote_picos))
            return out, True

        for p_top, ini, fin, segms_sub, texto_sub in lote_picos:
            es_pico_voz_fuerte = float(p_top.get("delta_db", 0.0)) >= 8.5 and bool(p_top.get("es_voz_humana", True))
            if not es_pico_voz_fuerte or len(texto_sub.split()) < 18:
                continue
            c_ini, c_fin = self._ajustar_bordes_segmento(ini + 4.0, min(fin, ini + 42.0), segms_sub, dur_chunk, picos_audio=picos_energia)
            canal_nom = self.stream_info.get("canal") or ""
            t_tit, t_hook, t_pant, t_desc = _generar_metadatos_contextuales(canal_nom or "Streamer", self.plat, c_ini, c_fin, segms_sub, idioma=idioma)
            try:
                import analyzer as _az_fb
                t_tit, t_desc, t_pant = _az_fb._pulir_copys_naturales(t_tit, t_desc, t_pant, canal=canal_nom)
            except Exception:
                pass
            if not self._es_clip_duplicado(t_tit):
                out.append(Clip(
                    start=c_ini,
                    end=c_fin,
                    score=float(p_top.get("score_boost", 8.2)),
                    title=t_tit,
                    hook=t_hook,
                    titulo_pantalla=t_pant,
                    descripcion=t_desc,
                    palabras=[w for s in segms_sub for w in (s.get("words") or []) if c_ini - 0.15 <= float(w.get("s", 0)) <= c_fin + 0.15],
                    hashtags=["#live", f"#{self.plat}", "#stream", "#clip"] if str(idioma).startswith("en") else ["#directo", f"#{self.plat}", "#reaccion", "#clip"],
                ))
            if len(out) >= max(1, objetivo_clips):
                break
        return out, False

    def _llamar_gemini_live(self, segms: list[dict], dur_total: float, picos_texto: str = "", ini_min: float = 0.0, fin_max: float | None = None, idioma: str = "", video_path: Path | None = None, picos_audio: list[dict] | None = None) -> tuple[bool, list[Clip]]:
        """Llama a Gemini con esquema de 4 pilares + collage visual + separación STREAMER/JUEGO.
        Usa _pedir() para rotación automática multi-clave y salto instantáneo en cuota diaria (429 PerDay)."""
        limite_fin = fin_max if fin_max is not None else dur_total

        imgs_live: list[dict] = []
        resumen_vis = ""
        facecam_box = None
        segms_use = segms
        if video_path and Path(video_path).is_file():
            try:
                from vision_analyzer import construir_paquete_visual_ventana, etiquetar_hablante_segmentos
                imgs_live, resumen_vis, facecam_box = construir_paquete_visual_ventana(
                    Path(video_path), ini_min, limite_fin, picos_audio=picos_audio, segs=segms, max_collages=2,
                )
                if segms:
                    segms_use, _ = etiquetar_hablante_segmentos(
                        segms, video_path=Path(video_path), a=ini_min, b=limite_fin, facecam_box=facecam_box,
                    )
            except Exception:
                imgs_live = []
                resumen_vis = ""

        lineas_ts = []
        for s in segms_use:
            txt = (s.get("text") or "").strip()
            if txt:
                spk_tag = f" ({s['spk']})" if s.get("spk") else ""
                lineas_ts.append(f"[{float(s.get('start', 0)):.1f}s - {float(s.get('end', 0)):.1f}s]{spk_tag} {txt}")
        trans_con_ts = "\n".join(lineas_ts)

        if len(trans_con_ts) < 40 and not imgs_live:
            return True, []

        import analyzer as _az
        if not _az._claves_gemini(self.cfg) and not os.getenv("GEMINI_API_KEY", ""):
            return False, []
        if not getattr(self.cfg, "gemini_api_key", "") and os.getenv("GEMINI_API_KEY", ""):
            self.cfg.gemini_api_key = os.getenv("GEMINI_API_KEY", "")

        guia_modo = {
            "alofoke": (
                "MODO REALITY 24/7 / LA CASA DE ALOFOKE: Prioriza salseo, careos, peleas verbales, confesiones, romance/morbo, "
                "entradas de Foke, megafonía, Artículo 4, Jota y humor explosivo.\n"
                + (f"Participantes/Elenco activos: {self.lacasa_elenco}\n" if getattr(self, "lacasa_elenco", "") else "")
                + (f"Jerga y códigos de la casa: {self.lacasa_jerga}\n" if getattr(self, "lacasa_jerga", "") else "")
                + "Clasifica 'category' EXACTAMENTE como una de: 'careo', 'romance', 'cura', 'gala', 'chisme' o 'general'."
            ),
            "podcast": "MODO PODCAST/DEBATE: Prioriza argumentos contundentes, anécdotas completas con remate, revelaciones y desacuerdos intensos.",
            "gaming": "MODO GAMING: Prioriza clutches, fails reales, chistes brillantes, discusiones graciosas y reacciones memorables (ignora diálogos de NPCs sin reacción).",
            "reaccion": "MODO REACCIÓN: Prioriza opiniones fuertes, reacciones exageradas, risas contagiosas y comentarios virales.",
            "deportes": "MODO DEPORTES/FÚTBOL: Prioriza goles, atajadas, jugadas polémicas, celebraciones eufóricas y análisis apasionados.",
            "irl": "MODO IRL/VLOGS: Prioriza encuentros espontáneos, sustos, humor callejero y momentos impredecibles en vivo.",
            "educativo": "MODO EDUCATIVO/EXPLICATIVO: Prioriza datos sorprendentes, demostraciones rápidas y respuestas contundentes en una idea completa.",
            "musica": "MODO MÚSICA/FREESTYLE: Prioriza punchlines, drops explosivos, improvisaciones y ovaciones del público sin cortar versos a la mitad.",
        }.get(self.modo_directo, "MODO GENERAL: Prioriza momentos con gancho inmediato, conflicto, humor, anécdota completa o emoción genuina.")

        extra_usuario = f"\nCriterio personalizado del creador: {self.criterio_ia}\n" if self.criterio_ia else ""
        gustos_live = _az._perfil_gustos_usuario(self.cfg)
        bloque_picos = f"\nPicos de energía sonora:\n{picos_texto}\n" if picos_texto else ""
        bloque_vis = f"\nContexto visual:\n{resumen_vis}\n" if resumen_vis else ""
        lang_live = str(idioma or self._lang_detectado or self.idioma or getattr(self.cfg, "idioma", "es") or "es").strip().lower()
        canal_live = str(self.stream_info.get("canal") or "").strip()
        if canal_live.lower() in ("streamer", "creador", "canal", "desconocido"):
            canal_live = ""
        regla_voz = (
            f"Use '{canal_live}' when referring to the creator (NEVER 'The streamer' / 'the player' / 'In this clip')."
            if lang_live.startswith("en") and canal_live else
            ("NEVER say 'The streamer', 'the player' or 'In this clip'; write natural creator-style copy."
             if lang_live.startswith("en") else
             (f"Usa '{canal_live}' al referirte al creador (NUNCA digas 'El streamer', 'El jugador' ni 'En este clip')."
              if canal_live else
              "PROHIBIDO escribir 'El streamer', 'El creador', 'El jugador' ni 'En este clip'; redacta natural y cercano."))
        )
        if lang_live.startswith("en"):
            regla_idioma = (
                "4. ALL OUTPUT FIELDS MUST BE WRITTEN IN NATURAL, CONVERSATIONAL ENGLISH (fix minor Whisper transcription typos; NEVER translate into Spanish):\n"
                f"   - {regla_voz}\n"
                "   - 'title': specific, human-sounding TikTok/Shorts headline in normal sentence case (NO shouty ALL-CAPS, NO cheesy words like 'EPIC' / 'INSANE' / 'IMPOSSIBLE').\n"
                "   - 'screen_title': 2 to 5 punchy uppercase English words for the top HUD, WITHOUT trailing punctuation.\n"
                "   - 'description': 1-2 short natural sentences like a real social caption + engaging question only if it fits.\n"
            )
        elif lang_live == "auto":
            regla_idioma = (
                "4. TODOS LOS TEXTOS DEBEN IR EN EL MISMO IDIOMA HABLADO EN LA TRANSCRIPCIÓN (si hablan en inglés, todo en inglés natural; si hablan en español, todo en español cotidiano):\n"
                f"   - {regla_voz}\n"
                "   - 'title': titular humano y concreto en mayúsculas/minúsculas normales (prohibido TODO EN MAYÚSCULAS, '¡...!' gritando o clichés como 'Momento Épico' / 'Increíble' / 'Imposible').\n"
                "   - 'screen_title': 2 a 5 palabras impactantes para pantalla en el idioma del clip, SIN puntuación colgante.\n"
                "   - 'description': 1-2 frases naturales como un post real (cero tono robótico de noticia) + pregunta genuina.\n"
            )
        else:
            regla_idioma = (
                "4. TEXTOS EN ESPAÑOL NATURAL DE INTERNET (como escritos por un humano real, corrige errores menores de Whisper):\n"
                f"   - {regla_voz}\n"
                "   - 'title': titular concreto y natural en capitalización normal (NUNCA todo en mayúsculas, NUNCA ¡...!, prohibido 'Momento Épico', 'Brutal', 'Increíble', 'Imposible').\n"
                "   - 'screen_title': 2 a 5 palabras cortas para pantalla, SIN comas ni signos colgantes.\n"
                "   - 'description': 1-2 frases cotidianas contando qué pasa (cero redacción enciclopédica) + pregunta cercana.\n"
            )

        regla_vision_live = (
            "- COLLAGES VISUALES ADJUNTOS: Observa las imágenes con timestamps (`MM:SS (XXXs)`). Si el creador está callado pero las imágenes muestran una situación/reacción inconfundible, propón el clip. Si solo están durmiendo, en pasillos vacíos, caminando o escuchando diálogos de `(JUEGO)` sin reacción, descártalo devolviendo {\"clips\": []}.\n"
            if imgs_live else ""
        )
        txt_tr = trans_con_ts[:12000] if trans_con_ts else "(Sin diálogo hablado en este tramo: evalúa únicamente las imágenes adjuntas y los picos de audio)"

        prompt = (
            f"Analiza este tramo EN VIVO de {self.plat.upper()} | Canal: {self.stream_info.get('canal', 'Streamer')} | Ventana [{ini_min:.1f}s - {limite_fin:.1f}s].\n"
            f"{guia_modo}{extra_usuario}{gustos_live}{bloque_picos}{bloque_vis}\n"
            f"Transcripción con timestamps exactos:\n{txt_tr}\n\n"
            "Criterios estrictos (CALIDAD EXTREMA > CANTIDAD; NO clipear por clipear):\n"
            "1. FILTRO ANTI-RELLENO: Si en este bloque solo hay charla tibia, tiempos muertos, dormir/comer en silencio, conducir/caminar o diálogos del juego sin reacción real, devuelve EXACTAMENTE {\"clips\": []}.\n"
            f"{regla_vision_live}"
            f"2. Selecciona SOLO los mejores momentos reales (entre {getattr(self, 'clip_min_s', 24)} y {getattr(self, 'clip_max_s', 55)} s dentro de [{ini_min:.1f}s - {limite_fin:.1f}s]) con arco completo y 4 pilares honestos (`hook_score`, `context_score`, `climax_score`, `pacing_score` de 1 a 10).\n"
            "3. CUÁNDO EMPEZAR, SEGUIR O PARAR: arranca justo donde detona la situación/pregunta (sin >2.5s de silencio inicial), sigue solo si la reacción inmediata escala la escena, y corta limpio justo tras el remate/carcajada.\n"
            f"{regla_idioma}"
        )

        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}] + imgs_live}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": _az.SCHEMA, "temperature": 0.45},
        }
        modelos_a_probar = _az._modelos_rutina(self.cfg)
        try:
            r, _mod_usado = _az._pedir(body, self.cfg, modelos_a_probar)
        except _az.GeminiKeyError as e_key:
            log.warning("%s %s", self._log_tag(), e_key)
            return False, []
        except Exception as e_req:
            log.warning("Fallo llamando a Gemini para directo (%s).", e_req)
            return False, []
        if r is None:
            return False, []
        try:
            raw_txt = _az._extraer_texto_gemini(r.json())
            datos = json.loads(raw_txt) if raw_txt else {}
        except Exception as e:
            log.warning("Fallo parseando respuesta Gemini en directo (%s).", e)
            return False, []

        clips_out: list[Clip] = []
        cats_validas = {"careo", "chisme", "cura", "romance", "gala", "general"}
        min_sc = float(getattr(self, "min_score_live", 7.3) or 7.3)
        pals_live = [w for s in segms_use for w in (s.get("words") or [])]

        for item in (datos.get("clips") or []):
            if not isinstance(item, dict):
                continue
            try:
                ini = max(ini_min, float(item.get("start", ini_min)))
                fin = min(limite_fin, float(item.get("end", ini + 36.0)))
                if fin - ini < 15.0:
                    continue
                item_eval = dict(item)
                if segms_use and isinstance(picos_audio, list):
                    aud_i = _az._auditar_densidad_clip(ini, fin, segms_use, pals_live, picos_audio=picos_audio)
                    item_eval["_sospecha_vacio"] = aud_i["sospecha_vacio"]
                    if aud_i["vacio_duro"] and float(item.get("climax_score") or 0.0) < 8.4:
                        continue
                sc = _az._aplicar_matriz_4_pilares(item_eval)
                if sc < min_sc:
                    continue
                t_l, d_l, s_l = _az._pulir_copys_naturales(
                    str(item.get("title") or "Clip en vivo"),
                    str(item.get("description") or ""),
                    str(item.get("screen_title") or ""),
                    canal=canal_live,
                )
                scr_t = s_l or re.sub(r'[,\.;:]+$', '', str(item.get("screen_title") or t_l or "")).strip()
                cat = str(item.get("category") or "general").strip().lower()
                if cat not in cats_validas:
                    cat = "general"
                ht_list = list(item.get("hashtags") or ["#directo", f"#{self.plat}"])
                if self.modo_reality and getattr(self, "lacasa_hashtags", ""):
                    vistos = {str(h).lower() for h in ht_list}
                    for h_lc in self.lacasa_hashtags.replace(",", " ").split():
                        tag = h_lc if h_lc.startswith("#") else f"#{h_lc}"
                        if tag.lower() not in vistos:
                            ht_list.append(tag)
                            vistos.add(tag.lower())
                clips_out.append(Clip(
                    start=ini,
                    end=fin,
                    score=sc,
                    title=t_l or "Clip en vivo",
                    hook=str(item.get("hook") or "").strip(),
                    reason=str(item.get("reason") or "").strip(),
                    titulo_pantalla=scr_t or "EN DIRECTO",
                    descripcion=d_l,
                    hashtags=ht_list,
                    category=cat,
                ))
            except Exception:
                continue
        clips_out.sort(key=lambda c: -float(getattr(c, "score", 0.0)))
        return True, clips_out

    def _analizar_momentos_virales(self, segms: list[dict], dur_total: float, picos_texto: str = "", video_path: Path | None = None, picos_audio: list[dict] | None = None) -> list[Clip]:
        """Prompt multimodal especializado para momentos virales en directos de streaming."""
        ok_gem, clips_gem = self._llamar_gemini_live(segms, dur_total, picos_texto=picos_texto, video_path=video_path, picos_audio=picos_audio)
        if ok_gem:
            return clips_gem
        return self._heuristic_clips(segms, dur_total, picos_audio=picos_audio)

    def _heuristic_clips(self, segms: list[dict], dur_total: float, picos_audio: list[dict] | None = None) -> list[Clip]:
        """Extracción heurística rápida por densidad de palabras y energía cuando falla Gemini.
        Nunca inventa un clip genérico vacío si el bloque no tiene contenido real."""
        if dur_total < 20:
            return []
        try:
            import analyzer as _az
            tr_fake = {"duration": dur_total, "segments": segms or []}
            crudos = _az._analisis_heuristico_local(tr_fake, self.cfg, picos_audio=picos_audio)
            if crudos:
                c0 = crudos[0]
                canal_h = str((self.stream_info or {}).get("canal") or "").strip()
                t_h, d_h, s_h = _az._pulir_copys_naturales(
                    str(c0.get("title") or ""),
                    str(c0.get("description") or ""),
                    str(c0.get("screen_title") or ""),
                    canal=canal_h,
                )
                return [Clip(
                    start=float(c0["start"]),
                    end=float(c0["end"]),
                    score=float(c0.get("score", 7.8)),
                    title=t_h or f"Reacción de {canal_h or self.plat}",
                    hook=str(c0.get("hook") or "").strip(),
                    titulo_pantalla=s_h or "EN VIVO",
                    descripcion=d_h,
                    hashtags=["#directo", f"#{self.plat}", "#clip"],
                )]
        except Exception:
            pass
        return []


    def _renderizar_y_registrar_clip(self, chunk_path: Path, clip: Clip, transcript: dict) -> None:
        """Renderiza en 9:16 vertical con el encuadre seleccionado y lo añade a la biblioteca."""
        canal = self.stream_info.get("canal") or "Streamer"
        if not clip.title or "Momento en Vivo" in clip.title or "momento viral" in clip.title.lower():
            segms = transcript.get("segments", []) if transcript else []
            t_tit, t_hook, t_pant, t_desc = _generar_metadatos_contextuales(
                canal, self.plat, clip.start, clip.end, segms
            )
            clip.title = t_tit
            clip.hook = t_hook
            clip.titulo_pantalla = t_pant
            clip.descripcion = t_desc

        clip.anti_content_id = self.anti_content_id
        # Pass-2 de precisión: si la pasada rápida omitió timestamps por palabra, alinear solo este sub-clip (~8-12s)
        segms_raw = (transcript or {}).get("segments", [])
        tiene_palabras_clip = any(
            s.get("words") and float(s.get("end", 0)) > clip.start and float(s.get("start", 0)) < clip.end
            for s in segms_raw
        )
        transcript_render = transcript
        sub_wav = None
        if not tiene_palabras_clip and not getattr(clip, "palabras", None):
            sub_wav = self.chunks_dir / f"_sub_{clip.id}.wav"
            try:
                dur_seg = max(5.0, clip.end - clip.start)
                subprocess.run(
                    [
                        "ffmpeg", "-v", "error", "-y",
                        "-ss", f"{max(0.0, clip.start):.3f}", "-t", f"{dur_seg:.3f}",
                        "-i", str(chunk_path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(sub_wav),
                    ],
                    check=True, timeout=45, creationflags=_NOWIN,
                )
                tr_sub = transcriber.transcribir(
                    sub_wav, self.cfg, threading.Event(),
                    guardar_json=False, word_timestamps=True, beam_override=1,
                    model_override="base", prioridad_alta=True,
                )
                offset = max(0.0, clip.start)
                segms_shift = []
                for seg in tr_sub.get("segments", []):
                    w_shift = [
                        {
                            "w": w["w"],
                            "s": round(float(w["s"]) + offset, 2),
                            "e": round(float(w["e"]) + offset, 2),
                        }
                        for w in (seg.get("words") or [])
                    ]
                    segms_shift.append({
                        "id": seg.get("id", len(segms_shift)),
                        "start": round(float(seg["start"]) + offset, 2),
                        "end": round(float(seg["end"]) + offset, 2),
                        "text": seg.get("text", ""),
                        "words": w_shift,
                    })
                if segms_shift:
                    transcript_render = {"segments": segms_shift}
                    clip.palabras = [w for s in segms_shift for w in (s.get("words") or [])]
                    log.info("%s Subtítulos karaoke Pass-2 alineados para clip %s (%d palabras)", self._log_tag(), clip.id, len(clip.palabras))
            except Exception as ex_p2:
                log.warning("%s Pass-2 word_timestamps falló (%s); usando segmentos base", self._log_tag(), ex_p2)
            finally:
                try:
                    if sub_wav:
                        sub_wav.unlink(missing_ok=True)
                except Exception:
                    pass

        es_lc, modo_real_flag, dia_clip = self._meta_lacasa_live()

        # Ancla de webcam SOLO para streams gaming/reacción (PROHIBIDO en Reality/La Casa de Alofoke/IRL/Podcast)
        es_nicho_no_gamer = bool(
            es_lc
            or modo_real_flag
            or getattr(self, "modo_reality", False)
            or getattr(self, "modo_directo", "general") in ("alofoke", "irl", "podcast", "deportes", "musica", "educativo")
        )
        if not es_nicho_no_gamer and self._cam_anchor is None and self._cam_anchor_intentos < 5 and self.modo_encuadre in ("auto", "gamer", "streamer_pro"):
            self._cam_anchor_intentos += 1
            try:
                self._cam_anchor = editor.detectar_camara_global_video(chunk_path)
                if self._cam_anchor is not None:
                    self._cam_anchor_checked = True
            except Exception:
                self._cam_anchor = None

        # Si hay cámara de streamer anclada en stream gaming, bloquear 'gamer' (nunca en reality/IRL)
        modo_eff = self.modo_encuadre
        if es_nicho_no_gamer:
            self._cam_anchor = None
            if modo_eff in ("gamer", "streamer_pro"):
                modo_eff = "auto"
        elif modo_eff == "auto" and self._cam_anchor is not None:
            modo_eff = "gamer"

        if not getattr(self.cfg, "titulo_pantalla", True):
            clip.titulo_pantalla = ""
        clip.subtitulos_activo = bool(getattr(self, "subtitulos_activo", True))

        if es_lc and getattr(self, "lacasa_hashtags", ""):
            vistos_h = {str(h).lower() for h in (clip.hashtags or [])}
            for h_lc in self.lacasa_hashtags.replace(",", " ").split():
                tag = h_lc if h_lc.startswith("#") else f"#{h_lc}"
                if tag.lower() not in vistos_h:
                    clip.hashtags.append(tag)
                    vistos_h.add(tag.lower())

        # Corregir subtítulos del clip con Gemini escuchando el audio real (jerga rápida / streamers / Alofoke)
        if clip.subtitulos_activo and getattr(self.cfg, "corregir_gemini", True) and getattr(self.cfg, "gemini_api_key", ""):
            try:
                import copy as _cp
                import correccion as _corr
                corr_tmp = self.work_dir / "tmp_corr"
                corr_tmp.mkdir(parents=True, exist_ok=True)
                cfg_corr = _cp.copy(self.cfg)
                cfg_corr.idioma = str((transcript_render or {}).get("language") or getattr(self, "_lang_detectado", "") or self.idioma or "es")
                canal_st = str((self.stream_info or {}).get("canal") or "").strip()
                tit_st = str((self.stream_info or {}).get("titulo") or "").strip()
                extra_st = f"Directo en vivo de {canal_st}: {tit_st}".strip(": ")
                if extra_st:
                    ctx_prev = str(getattr(cfg_corr, "contexto", "") or "").strip()
                    cfg_corr.contexto = f"{extra_st}. {ctx_prev}".strip(". ")
                if self.lacasa_jerga and es_lc:
                    gl_prev = str(getattr(cfg_corr, "glosario", "") or "").strip()
                    cfg_corr.glosario = f"{gl_prev}, {self.lacasa_jerga}".strip(", ")
                if _corr.corregir_clip(chunk_path, clip, transcript_render, cfg_corr, corr_tmp):
                    log.info("%s Subtítulos de clip %s refinados con Gemini Audio", self._log_tag(), clip.id)
            except Exception as e_corr:
                log.debug("%s Corrección de subtítulos omitida para %s: %s", self._log_tag(), clip.id, e_corr)

        import copy as _cp_cfg
        cfg_render = _cp_cfg.copy(self.cfg)
        if getattr(self, "sub_plantilla", ""):
            cfg_render.sub_plantilla = self.sub_plantilla
            setattr(clip, "plantilla_subtitulos", self.sub_plantilla)
        if getattr(self, "sub_posicion", ""):
            cfg_render.posicion_subtitulos = self.sub_posicion
            setattr(clip, "posicion_subtitulos", self.sub_posicion)
        if getattr(self, "marca_agua_custom", ""):
            cfg_render.marca_agua = self.marca_agua_custom
        if es_nicho_no_gamer:
            cfg_render.modo_reality = bool(es_lc or modo_real_flag or getattr(self, "modo_reality", False))
            cfg_render.modo_directo = "alofoke" if es_lc else str(getattr(self, "modo_directo", "general") or "general").strip().lower()
            if getattr(cfg_render, "modo_encuadre", "auto") in ("gamer", "streamer_pro"):
                cfg_render.modo_encuadre = "auto"
        if es_lc:
            clip.es_lacasa = True
            clip.modo_reality = True

        out_clip_dir = self.clips_dir
        salida_mp4 = editor.renderizar(
            video=chunk_path,
            clip=clip,
            transcript=transcript_render,
            out_dir=out_clip_dir,
            cfg=cfg_render,
            modo_encuadre=modo_eff,
            anti_content_id=self.anti_content_id,
            cam_anchor=self._cam_anchor,
        )


        clip.path = salida_mp4


        # Generar miniatura

        thumb_path = self.work_dir / "biblioteca" / "miniaturas" / f"{clip.id}.jpg"

        thumb_path.parent.mkdir(parents=True, exist_ok=True)

        editor.miniatura(salida_mp4, thumb_path)


        # Entrada para biblioteca.json

        from library import Biblioteca

        bib = Biblioteca(self.work_dir)

        entrada_clip = {

            "id": clip.id,

            "video_id": self.session_id,

            "titulo": clip.title,

            "gancho": clip.hook,

            "titulo_pantalla": clip.titulo_pantalla,

            "descripcion": clip.descripcion,

            "hashtags": clip.hashtags,

            "score": clip.score,

            "inicio": clip.start,

            "fin": clip.end,

            "duracion": round(clip.duration, 1),

            "ruta": str(salida_mp4),
            "chunk_origen": str(chunk_path.resolve()),
            "miniatura": str(thumb_path) if thumb_path.exists() else "",

            "fuente": self.url,

            "es_directo": True,

            "es_lacasa": es_lc,

            "modo_reality": modo_real_flag,

            "category": getattr(clip, "category", "general") or "general",

            "dia": dia_clip,

            "plataforma": self.plat,

            "creado": time.strftime("%Y-%m-%d %H:%M:%S"),

            "favorito": bool(clip.score >= 9.5),

            "estado": "favorito" if clip.score >= 9.5 else "nuevo",

        }

        bib.agregar(entrada_clip)

        log.info("Clip de directo registrado con éxito: %s (%s)", clip.id, clip.title)


        # Encolar automáticamente para publicación solo si las subidas están habilitadas
        if self.auto_queue and not getattr(self.cfg, "modo_generador", True) and not getattr(self.cfg, "bloquear_subidas", True):

            try:

                from publisher import SubidaEngine

                subida = SubidaEngine(self.work_dir, self.cfg)

                destinos = []

                if self.cfg.publicar_youtube:

                    destinos.append("youtube")

                if getattr(self.cfg, "publicar_instagram", True):

                    destinos.append("instagram")

                if getattr(self.cfg, "publicar_facebook", True):

                    destinos.append("facebook")

                if not destinos:

                    destinos = ["youtube", "instagram", "facebook"]


                subida.agregar_a_cola(

                    clip_id=clip.id,

                    destinos=destinos,

                    titulo=clip.title,

                    descripcion=clip.descripcion,

                )

                log.info("Clip %s encolado automáticamente para publicación.", clip.id)

            except Exception as e:

                log.warning("No se pudo auto-encolar clip %s: %s", clip.id, e)


    def _meta_lacasa_live(self) -> tuple[bool, bool, str]:
        """Resuelve etiquetas de La Casa de Alofoke (es_lacasa, modo_reality, dia) normalizando 'Día N'."""
        titulo_v = str((self.stream_info or {}).get("titulo") or "")
        modo_real = bool(getattr(self, "modo_reality", False) or getattr(self, "modo_directo", "") == "alofoke")
        es_lc = modo_real
        m_dia = re.search(r'\b(?:d[ií]a|day|jornada)\s*[:#-]?\s*(\d+)\b', titulo_v, re.IGNORECASE) if es_lc else None
        if m_dia:
            dia_v = f"Día {int(m_dia.group(1))}"
        else:
            dia_raw = getattr(self, "_dia_reality", "") or ("Día 1" if es_lc else "")
            dia_v = _normalizar_dia_reality(dia_raw) if dia_raw else ""
        return es_lc, modo_real, dia_v

    def _registrar_directo_en_biblioteca(self) -> None:
        """Crea el contenedor del directo en biblioteca.json."""
        from library import Biblioteca
        bib = Biblioteca(self.work_dir)
        info = self.stream_info
        canal = info.get("canal") or "Streamer"

        # Garantizar miniatura compuesta del álbum con avatar
        thumb_album = info.get("miniatura") or ""
        avatar_url = info.get("avatar") or ""
        album_badge_path = self.work_dir / "biblioteca" / "miniaturas" / f"album_{self.session_id}.jpg"
        if not album_badge_path.exists() and (thumb_album or avatar_url):
            try:
                comp_path = componer_miniatura_directo_con_avatar(thumb_album, avatar_url, album_badge_path, canal)
                if Path(comp_path).exists():
                    thumb_album = str(album_badge_path)
            except Exception:
                pass
        elif album_badge_path.exists():
            thumb_album = str(album_badge_path)

        es_lc, modo_real, dia_v = self._meta_lacasa_live()
        bib.guardar_video({
            "id": self.session_id,
            "url": self.url,
            "titulo": info.get("titulo") or f"Directo {self.plat.capitalize()} - {canal}",
            "canal": canal,
            "avatar": avatar_url,
            "duracion": 0,
            "miniatura": thumb_album,
            "creado": time.strftime("%Y-%m-%d %H:%M:%S"),
            "carpeta": str(self.clips_dir),
            "es_directo": True,
            "es_lacasa": es_lc,
            "modo_reality": modo_real,
            "dia": dia_v,
            "plataforma": self.plat,
            "pendiente_info": False,
        })


    def _concluir_sesion(self) -> None:

        """Marca la sesión como finalizada y genera el resumen."""

        with self._lock:
            self.activo = False
            self.finalizado = True
            self.pausado = False
            self.estado_conexion = "finalizado"
            self.ultimo_evento = f"Finalizado ({self.clips_generados} clips)"

            dur_total = int(time.time() - self.tiempo_inicio) if self.tiempo_inicio else 0

            m, s = divmod(dur_total, 60)

            h, m = divmod(m, 60)

            tiempo_str = f"{h:02d}:{m:02d}:{s:02d}"


            self.resumen_final = {

                "session_id": self.session_id,

                "plataforma": self.plat,

                "canal": self.stream_info.get("canal", "Streamer"),

                "titulo": self.stream_info.get("titulo", "Directo"),

                "duracion_grabada": tiempo_str,

                "bloques_procesados": self.bloques_procesados,

                "clips_generados": self.clips_generados,

                "fecha_fin": time.strftime("%Y-%m-%d %H:%M:%S"),

            }

            log.info("Sesión de directo finalizada: %s | %d clips generados.", self.session_id, self.clips_generados)


    def disparar_clip_fuego_60s(self, segundos: int = 60) -> dict:
        """Captura y renderiza de inmediato los últimos N segundos del directo."""
        win_seg = max(20, min(120, int(segundos or 60)))
        with self._lock:
            archivos = self._chunks_glob()
            if not archivos:
                return {"ok": False, "mensaje": "Aún no hay suficiente emisión grabada para un Clip Fuego."}
            usar_copia = len(archivos) == 1
            target = archivos[-2] if len(archivos) >= 2 else archivos[-1]

        try:
            src_para_clip = target
            borrar_orig = False
            if usar_copia or target.suffix.lower() == ".ts":
                import shutil
                if target.suffix.lower() == ".ts":
                    snap_ts = target.with_name(f"fuego_snap_{int(time.time())}.ts")
                    snap_mp4 = target.with_name(f"fuego_snap_{int(time.time())}.mp4")
                    shutil.copy2(target, snap_ts)
                    try:
                        subprocess.run(
                            ["ffmpeg", "-v", "error", "-y", "-i", str(snap_ts), "-c", "copy", "-movflags", "+faststart", str(snap_mp4)],
                            check=True, timeout=30, creationflags=_NOWIN,
                        )
                        snap_ts.unlink(missing_ok=True)
                        src_para_clip = snap_mp4
                    except Exception:
                        src_para_clip = snap_ts
                    borrar_orig = True
                else:
                    copia = target.with_name(f"fuego_snap_{int(time.time())}.mp4")
                    shutil.copy2(target, copia)
                    src_para_clip = copia
                    borrar_orig = True

            dur = 60.0
            try:
                probe_res = ffmpeg.probe(str(src_para_clip), cmd="ffprobe")
                dur = float(probe_res.get("format", {}).get("duration") or 60.0)
            except Exception:
                pass

            ini = max(0.0, dur - float(win_seg))
            fin = dur

            c_fuego = Clip(
                start=ini,
                end=fin,
                score=9.9,
                title=f"MOMENTO FUEGO EN VIVO ({time.strftime('%H:%M:%S')})",
                hook="¡MIRA ESTE MOMENTO EXACTO!",
                titulo_pantalla="¡EN CALIENTE!",
                descripcion=f"Clip Fuego instantáneo de {self.stream_info.get('canal', 'Streamer')}",
                hashtags=["#clipfuego", "#viral", f"#{self.plat}"],
            )

            self._agregar_evento(f"Disparando Clip Fuego manual de últimos {win_seg}s...", "info")
            th = threading.Thread(
                target=self._renderizar_clip_fuego_async,
                args=(src_para_clip, c_fuego, borrar_orig),
                daemon=True,
                name="ClipFuegoWorker",
            )
            th.start()
            return {"ok": True, "mensaje": f"Generando Clip Fuego de los últimos {win_seg} segundos..."}
        except Exception as e:
            return {"ok": False, "mensaje": f"Error al generar Clip Fuego: {e}"}

    def _renderizar_clip_fuego_async(self, target: Path, clip: Clip, borrar_origen: bool = False) -> None:
        audio_tmp = target.with_suffix(".fuego.wav")
        try:
            subprocess.run([
                "ffmpeg", "-v", "error", "-y", "-ss", str(clip.start), "-t", str(clip.duration),
                "-i", str(target), "-vn", "-ac", "1", "-ar", "16000", str(audio_tmp)
            ], check=True, creationflags=_NOWIN)
            trans = transcriber.transcribir(
                audio_tmp, self.cfg, threading.Event(),
                guardar_json=False, word_timestamps=True, beam_override=2,
                model_override=("small" if getattr(self.cfg, "whisper_model", "base") in ("small", "medium", "large-v3", "turbo") else "base"),
                prioridad_alta=True,
            )
            segms_f = (trans or {}).get("segments", [])
            lang_f = str((trans or {}).get("language") or self.idioma or "es")
            canal_nom = self.stream_info.get("canal") or "Streamer"
            if segms_f:
                # Intentar refinado inteligente con Gemini dentro de los 60s de Clip Fuego (elige tramo con sentido completo + título/descripción)
                ok_g, clips_g = self._llamar_gemini_live(segms_f, clip.duration, ini_min=0.0, fin_max=clip.duration, idioma=lang_f)
                if ok_g and clips_g:
                    best = clips_g[0]
                    c_ini, c_fin = self._ajustar_bordes_segmento(best.start, best.end, segms_f, clip.duration)
                    clip.start = c_ini
                    clip.end = max(c_ini + 15.0, min(clip.duration, c_fin))
                    clip.title = best.title
                    clip.hook = best.hook
                    clip.titulo_pantalla = best.titulo_pantalla
                    clip.descripcion = best.descripcion
                    clip.palabras = [w for s in segms_f for w in (s.get("words") or []) if clip.start - 0.15 <= float(w.get("s", 0)) <= clip.end + 0.15]
                else:
                    # Sin Gemini: recortar al tramo de frase más denso y generar título/hook reales (nunca 'MOMENTO FUEGO EN VIVO')
                    c_ini, c_fin = self._ajustar_bordes_segmento(0.0, clip.duration, segms_f, clip.duration)
                    clip.start, clip.end = c_ini, max(c_ini + 15.0, min(clip.duration, c_fin))
                    t_tit, t_hook, t_pant, t_desc = _generar_metadatos_contextuales(canal_nom, self.plat, clip.start, clip.end, segms_f, idioma=lang_f)
                    clip.title = t_tit
                    clip.hook = t_hook
                    clip.titulo_pantalla = t_pant
                    clip.descripcion = t_desc
                    clip.palabras = [w for s in segms_f for w in (s.get("words") or []) if clip.start - 0.15 <= float(w.get("s", 0)) <= clip.end + 0.15]
            self._renderizar_y_registrar_clip(target, clip, trans)
            item_clip = {
                "id": clip.id,
                "titulo": clip.title,
                "score": clip.score,
                "duracion": round(clip.duration, 1),
                "hora": time.strftime("%H:%M:%S"),
                "ruta": str(clip.path or ""),
            }
            with self._lock:
                self.clips_generados += 1
                self.ultimo_clip = item_clip
                self.clips_recientes.insert(0, item_clip)
                self.clips_recientes = self.clips_recientes[:12]
            self._agregar_evento(f"Clip Fuego listo: {clip.title[:44]}", "clip")
            log.info("Clip Fuego completado y registrado exitosamente: %s", clip.title)
        except Exception as ex:
            self.ultimo_error = f"Clip Fuego: {ex}"[:160]
            log.error("Error en render de Clip Fuego: %s", ex)
        finally:
            audio_tmp.unlink(missing_ok=True)
            if borrar_origen:
                target.unlink(missing_ok=True)

    def _duracion_chunk_ts(self, p: Path) -> float:
        """Lee y cachea la duración real de un bloque .ts cerrado (fallback a duracion_bloque)."""
        if p.name in self._raw_chunk_durs:
            return self._raw_chunk_durs[p.name]
        dur = float(self.duracion_bloque)
        try:
            pr = ffmpeg.probe(str(p), cmd="ffprobe")
            d_r = float((pr.get("format") or {}).get("duration") or 0.0)
            if 1.0 <= d_r <= 3600.0:
                dur = d_r
        except Exception:
            pass
        self._raw_chunk_durs[p.name] = dur
        return dur

    def _podar_buffer_crudo(self) -> None:
        """Conserva una ventana móvil de los últimos N minutos crudos (ej. 30m) y poda los más viejos."""
        if not self.retener_buffer_crudo or self.buffer_crudo_mins <= 0:
            return
        limite_s = float(self.buffer_crudo_mins * 60)
        archivos = self._chunks_glob()
        if len(archivos) <= 1:
            return
        # Mantener al menos los bloques cerrados necesarios para cubrir limite_s
        cerrados = archivos[:-1]
        durs = [(p, self._duracion_chunk_ts(p)) for p in cerrados]
        total_s = sum(d for _, d in durs)
        try:
            libre_b = shutil.disk_usage(self.chunks_dir).free
        except Exception:
            libre_b = 10 * 1024 * 1024 * 1024
        espacio_bajo = libre_b < 1200 * 1024 * 1024

        while durs and (total_s > limite_s or (espacio_bajo and len(durs) > 1)):
            viejo, dur_v = durs[0]
            if viejo.name == self._chunk_en_proceso:
                break
            if (total_s - dur_v) < limite_s and not espacio_bajo:
                break
            durs.pop(0)
            total_s -= dur_v
            self._raw_offset_podado_s += dur_v
            self._raw_chunk_durs.pop(viejo.name, None)
            try:
                viejo.unlink(missing_ok=True)
            except OSError:
                pass

    def _inventario_buffer_crudo(self) -> tuple[list[tuple[Path, float, bool]], float, float]:
        """Devuelve ([(ruta, dur_s, es_cola_viva)], duracion_total_s, peso_mb)."""
        archivos = self._chunks_glob()
        if not archivos:
            return [], 0.0, 0.0
        entries: list[tuple[Path, float, bool]] = []
        peso_b = 0
        for p in archivos[:-1]:
            try:
                sz = p.stat().st_size
                if sz < 4096:
                    continue
                peso_b += sz
                entries.append((p, self._duracion_chunk_ts(p), False))
            except OSError:
                continue
        cola = archivos[-1]
        try:
            sz_c = cola.stat().st_size
            if sz_c > 8192:
                peso_b += sz_c
                dur_c = float(max(1.0, min(float(self.duracion_bloque), time.time() - cola.stat().st_ctime))) if self.activo else self._duracion_chunk_ts(cola)
                entries.append((cola, dur_c, self.activo))
        except OSError:
            pass
        total_s = sum(e[1] for e in entries)
        return entries, round(total_s, 1), round(peso_b / (1024 * 1024), 1)

    def marcar_pin_hype(self, etiqueta: str = "") -> dict:
        """Guarda un marcador temporal sobre el buffer crudo de la sesión para editarlo luego."""
        _, total_s, _ = self._inventario_buffer_crudo()
        with self._lock:
            t_stream = max(0.0, round(self._raw_offset_podado_s + total_s, 2))
            if self.activo and self.tiempo_inicio:
                t_stream = max(t_stream, round(time.time() - self.tiempo_inicio, 2))
            idx = len(self._raw_marcadores) + 1
            lbl = (etiqueta or "").strip() or f"Momento #{idx}"
            s_i = int(t_stream)
            mm, ss = divmod(s_i, 60)
            hh, mm = divmod(mm, 60)
            pin = {
                "id": f"pin_lc_{int(time.time() * 1000)}_{idx}",
                "t_dvr": t_stream,
                "tiempo_str": f"{hh:02d}:{mm:02d}:{ss:02d}",
                "hora": time.strftime("%H:%M:%S"),
                "etiqueta": lbl[:60],
            }
            self._raw_marcadores.append(pin)
            self._agregar_evento(f"Pin Hype marcado ({pin['tiempo_str']})", "info")
            return {"ok": True, "marcador": pin, "total": len(self._raw_marcadores)}

    def estado_buffer_crudo(self) -> dict:
        """Devuelve cuánto material crudo hay retenido actualmente listo para edición manual."""
        entries, total_s, peso_mb = self._inventario_buffer_crudo()
        s_i = max(0, int(round(total_s)))
        mm, ss = divmod(s_i, 60)
        hh, mm = divmod(mm, 60)
        es_lc, _, dia_v = self._meta_lacasa_live()
        return {
            "ok": True,
            "activo": bool(self.activo),
            "fuente": "clipeo_247",
            "clipeo_activo": bool(self.activo),
            "pregrabando": False,
            "grabado_s": total_s,
            "grabado_str": f"{hh:02d}:{mm:02d}:{ss:02d}",
            "limite_mins": int(self.buffer_crudo_mins or 30),
            "peso_mb": peso_mb,
            "segmentos": len(entries),
            "listo_editar": total_s >= 5.0,
            "marcadores": list(self._raw_marcadores),
            "es_lacasa": es_lc,
            "dia": dia_v,
        }

    def compilar_ultimos_minutos(self, minutos: float | None = None) -> dict:
        """Compila en <1s los últimos N minutos crudos (por defecto 30m) a un MP4 faststart para el Editor Manual."""
        with self._compile_raw_lock:
            entries, total_s, _ = self._inventario_buffer_crudo()
            if not entries or total_s < 5.0:
                return {
                    "ok": False,
                    "sin_grabacion": True,
                    "grabado_s": total_s,
                    "error": "Aún no hay suficientes segundos grabados para editar (espera al menos 5s).",
                }

            win_mins = float(minutos or self.buffer_crudo_mins or 30)
            limite_s = max(10.0, win_mins * 60.0)
            sel_rev: list[tuple[Path, float, bool]] = []
            acc = 0.0
            for item in reversed(entries):
                sel_rev.append(item)
                acc += item[1]
                if acc >= limite_s:
                    break
            elegidos = list(reversed(sel_rev))
            recortados_s = sum(x[1] for x in entries[: len(entries) - len(elegidos)])
            offset_base = self._raw_offset_podado_s + recortados_s

            self._raw_snapshots_dir.mkdir(parents=True, exist_ok=True)
            tmp_dir = self._raw_snapshots_dir / f"tmp_{uuid.uuid4().hex[:6]}"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            try:
                seg_paths: list[Path] = []
                for p, _, is_tail in elegidos:
                    if is_tail:
                        snap_tail = tmp_dir / f"_tail_{p.name}"
                        try:
                            shutil.copyfile(p, snap_tail)
                            if snap_tail.stat().st_size > 8192:
                                seg_paths.append(snap_tail)
                        except Exception:
                            pass
                    else:
                        seg_paths.append(p)
                if not seg_paths:
                    return {"ok": False, "sin_grabacion": True, "grabado_s": 0.0, "error": "No hay segmentos válidos en disco todavía."}

                out_mp4 = self._raw_snapshots_dir / f"lacasa_30m_{int(time.time())}_{uuid.uuid4().hex[:4]}.mp4"
                list_txt = tmp_dir / "concat.txt"
                lines = ["file '" + str(p.resolve()).replace("'", "'\\''") + "'" for p in seg_paths]
                list_txt.write_text("\n".join(lines), encoding="utf-8")

                def _concat(arch_l: Path, dst: Path, bsf: bool = True) -> subprocess.CompletedProcess:
                    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(arch_l), "-c", "copy"]
                    if bsf:
                        cmd += ["-bsf:a", "aac_adtstoasc"]
                    cmd += ["-movflags", "+faststart", str(dst)]
                    return subprocess.run(cmd, capture_output=True, text=True, timeout=240, creationflags=_NOWIN)

                res = _concat(list_txt, out_mp4, bsf=True)
                if (res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0) and len(seg_paths) >= 2:
                    list_txt.write_text("\n".join(lines[:-1]), encoding="utf-8")
                    res = _concat(list_txt, out_mp4, bsf=True)
                if res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
                    res = _concat(list_txt, out_mp4, bsf=False)

                if res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
                    try:
                        out_mp4.unlink(missing_ok=True)
                    except OSError:
                        pass
                    err = (res.stderr or "").strip()[-240:]
                    return {"ok": False, "error": f"No se pudo preparar el tramo de {int(win_mins)}m: {err or 'sin datos'}"}

                dur_real = acc
                try:
                    pr = ffmpeg.probe(str(out_mp4), cmd="ffprobe")
                    dur_real = float((pr.get("format") or {}).get("duration") or acc or 0.0)
                except Exception:
                    pass

                es_lc, _, dia_v = self._meta_lacasa_live()
                meta_info = {
                    "id": out_mp4.stem,
                    "url": self.url,
                    "titulo": self.stream_info.get("titulo") or "La Casa de Alofoke · Últimos 30 min",
                    "canal": self.stream_info.get("canal") or "La Casa de Alofoke",
                    "avatar": self.stream_info.get("avatar") or "",
                    "miniatura": self.stream_info.get("miniatura") or "",
                    "duracion": int(round(dur_real)),
                    "es_lacasa": es_lc,
                    "dia": dia_v,
                }
                try:
                    out_mp4.with_suffix(".meta.json").write_text(json.dumps(meta_info, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

                self._raw_snapshots.append(out_mp4)
                while len(self._raw_snapshots) > 2:
                    viejo = self._raw_snapshots.pop(0)
                    if str(viejo) != self._raw_ultimo_visor:
                        try:
                            viejo.unlink(missing_ok=True)
                            viejo.with_suffix(".meta.json").unlink(missing_ok=True)
                        except OSError:
                            pass
                self._raw_ultimo_visor = str(out_mp4.resolve())

                pins_rel = []
                with self._lock:
                    for pm in self._raw_marcadores:
                        rel_t = round(float(pm["t_dvr"]) - offset_base, 2)
                        if 0.0 <= rel_t <= dur_real + 2.0:
                            pins_rel.append({**pm, "t_video": min(dur_real, max(0.0, rel_t))})

                return {
                    "ok": True,
                    "ruta": str(out_mp4.resolve()),
                    "duracion": round(dur_real, 2),
                    "buffer_offset_s": round(offset_base, 2),
                    "marcadores": pins_rel,
                    "fuente": "clipeo_247",
                    "es_lacasa": es_lc,
                    "dia": dia_v,
                    "en_curso": bool(self.activo),
                }
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def pausar(self, pausar: bool = True) -> dict:
        """Pausa o reanuda el análisis IA del directo sin perder la grabación."""
        with self._lock:
            if not self.activo:
                return {"ok": False, "mensaje": "La sesión no está activa."}
            self.pausado = bool(pausar)
            if self.pausado:
                self._pause_event.set()
                self.estado_conexion = "pausado"
                self._agregar_evento("Análisis IA pausado (sigue grabando)", "warn")
            else:
                self._pause_event.clear()
                self.estado_conexion = "activo"
                self._agregar_evento("Análisis IA reanudado en vivo", "ok")
            return {"ok": True, "pausado": self.pausado, "estado_conexion": self.estado_conexion}

    def _aplicar_opciones_lacasa(self, opts: dict, inicializar: bool = False) -> None:
        """Sincroniza parámetros de Reality 24/7 y sensibilidad acústica al iniciar o actualizar en caliente."""
        self.modo_reality = bool(
            opts.get("modo_reality", self.modo_reality)
            or self.modo_directo == "alofoke"
            or (inicializar and getattr(self.cfg, "modo_reality", False))
        )
        if self.modo_reality:
            self.modo_directo = "alofoke"
            self.cfg.modo_reality = True
            self.cfg.modo_directo = "alofoke"
        if "lacasa_elenco" in opts or inicializar:
            self.lacasa_elenco = str(opts.get("lacasa_elenco") or getattr(self.cfg, "lacasa_elenco", "") or "").strip()
        if "lacasa_jerga" in opts or inicializar:
            self.lacasa_jerga = str(opts.get("lacasa_jerga") or getattr(self.cfg, "lacasa_jerga", "") or "").strip()
        if "lacasa_sensibilidad" in opts or inicializar:
            self.lacasa_sensibilidad = str(opts.get("lacasa_sensibilidad") or getattr(self.cfg, "lacasa_sensibilidad", "alta") or "alta").strip().lower()
        if "lacasa_hashtags" in opts or inicializar:
            self.lacasa_hashtags = str(opts.get("lacasa_hashtags") or getattr(self.cfg, "lacasa_hashtags", "") or "").strip()
        if "dia" in opts and str(opts.get("dia") or "").strip():
            self._dia_reality = _normalizar_dia_reality(str(opts.get("dia")))
        elif inicializar and getattr(self.cfg, "lacasa_dia", ""):
            self._dia_reality = _normalizar_dia_reality(str(self.cfg.lacasa_dia))
        if "sub_plantilla" in opts or inicializar:
            self.sub_plantilla = str(opts.get("sub_plantilla") or getattr(self.cfg, "lacasa_sub_plantilla", "") or "").strip().lower()
        if "sub_posicion" in opts or inicializar:
            self.sub_posicion = str(opts.get("sub_posicion") or getattr(self.cfg, "lacasa_sub_posicion", "") or "").strip().lower()
        if "marca_agua" in opts or inicializar:
            self.marca_agua_custom = str(opts.get("marca_agua") if "marca_agua" in opts else getattr(self.cfg, "lacasa_marca_agua", "") or "").strip()
        if "criterio_extra" in opts or inicializar:
            self.criterio_extra = str(opts.get("criterio_extra") if "criterio_extra" in opts else getattr(self.cfg, "lacasa_criterio_extra", "") or "").strip()
            if self.criterio_extra and self.criterio_extra not in self.criterio_ia:
                self.criterio_ia = f"{self.criterio_ia}. Prioridad del día: {self.criterio_extra}".strip(". ")
        if "retener_buffer_crudo" in opts or inicializar:
            def_ret = getattr(self.cfg, "lacasa_retener_buffer_crudo", True) if self.modo_reality else False
            self.retener_buffer_crudo = bool(opts.get("retener_buffer_crudo", def_ret))
        if "buffer_crudo_mins" in opts or inicializar:
            try:
                def_bm = int(getattr(self.cfg, "lacasa_buffer_mins", 30) or 30) if self.modo_reality else 0
                self.buffer_crudo_mins = max(0, min(120, int(opts.get("buffer_crudo_mins", def_bm) or 0)))
            except (TypeError, ValueError):
                self.buffer_crudo_mins = 30 if self.modo_reality else 0
        if "subtitulos" in opts or inicializar:
            def_sub = getattr(self.cfg, "lacasa_subtitulos", True) if self.modo_reality else True
            self.subtitulos_activo = bool(opts.get("subtitulos", def_sub))
        if self.modo_reality:
            if "split_screen" in opts or inicializar:
                self.cfg.split_screen = bool(opts.get("split_screen", getattr(self.cfg, "lacasa_split", True)))
            if "titulo_pantalla" in opts or inicializar:
                self.cfg.titulo_pantalla = bool(opts.get("titulo_pantalla", getattr(self.cfg, "lacasa_titulares", True)))
            self.clip_min_s = max(12, int(opts.get("clip_min_s") or getattr(self.cfg, "lacasa_dur_min", 25) or 25))
            self.clip_max_s = max(self.clip_min_s + 10, int(opts.get("clip_max_s") or getattr(self.cfg, "lacasa_dur_max", 60) or 60))
            self.cfg.clip_min_s = self.clip_min_s
            self.cfg.clip_max_s = self.clip_max_s
            if self.lacasa_jerga and self.lacasa_jerga not in getattr(self.cfg, "glosario", ""):
                self.cfg.glosario = f"{getattr(self.cfg, 'glosario', '')}, {self.lacasa_jerga}".strip(", ")
            if self.lacasa_elenco and self.lacasa_elenco not in getattr(self.cfg, "contexto", ""):
                self.cfg.contexto = f"La Casa de Alofoke 24/7. Elenco: {self.lacasa_elenco}. {getattr(self.cfg, 'contexto', '')}".strip()
            self.umbral_spike_db = 5.0 if self.lacasa_sensibilidad == "extrema" else (8.2 if self.lacasa_sensibilidad == "moderada" else 6.2)
            self.min_score_live = 6.6 if self.lacasa_sensibilidad == "extrema" else (7.8 if self.lacasa_sensibilidad == "moderada" else 7.3)
        elif inicializar:
            self.clip_min_s = max(12, int(opts.get("clip_min_s") or getattr(self.cfg, "clip_min_s", 24) or 24))
            self.clip_max_s = max(self.clip_min_s + 10, int(opts.get("clip_max_s") or getattr(self.cfg, "clip_max_s", 55) or 55))
            self.umbral_spike_db = 6.5
            self.min_score_live = 7.4

    def actualizar_opciones(self, opciones: dict) -> dict:
        """Actualiza opciones de encuadre, criterio IA, modo y límites en caliente."""
        with self._lock:
            if not opciones:
                return {"ok": False, "mensaje": "Sin opciones"}
            if "framing_mode" in opciones:
                fm_new = str(opciones["framing_mode"] or "auto")
                if getattr(self, "modo_reality", False) or getattr(self, "modo_directo", "general") in ("alofoke", "irl", "podcast", "deportes", "musica", "educativo"):
                    if fm_new in ("gamer", "streamer_pro"):
                        fm_new = "auto"
                self.modo_encuadre = fm_new
            if "auto_queue" in opciones:
                self.auto_queue = bool(opciones["auto_queue"])
            if "criterio_ia" in opciones:
                self.criterio_ia = str(opciones["criterio_ia"] or "").strip()
            if "modo_directo" in opciones:
                self.modo_directo = str(opciones["modo_directo"] or "general").strip().lower()
                if self.modo_directo in ("alofoke", "irl", "podcast", "deportes", "musica", "educativo"):
                    self._cam_anchor = None
                    if self.modo_encuadre in ("gamer", "streamer_pro"):
                        self.modo_encuadre = "auto"
            if "anti_content_id" in opciones:
                self.anti_content_id = bool(opciones["anti_content_id"])
            if "max_clips_bloque" in opciones:
                try:
                    self.max_clips_bloque = max(1, min(6, int(opciones["max_clips_bloque"] or 2)))
                except (TypeError, ValueError):
                    pass
            if "max_clips_total" in opciones:
                try:
                    self.max_clips_total = max(0, int(opciones["max_clips_total"] or 0))
                except (TypeError, ValueError):
                    pass
            if "chunk_mins" in opciones:
                try:
                    self.duracion_bloque = max(30, int(float(opciones["chunk_mins"]) * 60))
                except Exception:
                    pass
            if "idioma" in opciones and opciones["idioma"]:
                raw_id = str(opciones["idioma"]).strip().lower()
                self.idioma = "auto" if raw_id in ("auto", "detect", "detectar") else ("en" if raw_id.startswith("en") else "es")
                self.cfg.idioma = self.idioma
                self._lang_detectado = ""
            self.opciones.update(opciones)
            self._aplicar_opciones_lacasa(self.opciones, inicializar=False)
            self._agregar_evento("Parámetros actualizados en caliente", "info")
            return {"ok": True, "estado": self.get_estado()}

    def detener(self) -> dict:
        """Detiene la grabación de forma ordenada."""
        with self._lock:
            if not self.activo:
                return {"ok": True, "mensaje": "La sesión ya no está activa."}

            log.info("Deteniendo emisión de directo: %s", self.session_id)
            self.pausado = False
            self._pause_event.clear()
            self._stop_event.set()
            self._agregar_evento("Deteniendo captura y procesando último fragmento...", "info")
            self._terminar_captura_actual()
            self._cerrar_ffmpeg_log()
            return {"ok": True, "mensaje": "Finalizando emisión y procesando fragmentos restantes..."}

    def get_estado(self) -> dict:
        """Devuelve las métricas y telemetría de recolección completa en tiempo real."""
        with self._lock:
            ahora = time.time()
            seg = int(ahora - self.tiempo_inicio) if (self.activo and self.tiempo_inicio) else 0
            m, s = divmod(seg, 60)
            h, m = divmod(m, 60)
            tiempo_str = f"{h:02d}:{m:02d}:{s:02d}"

            transcurrido_bloque = max(0.0, ahora - (self._ultimo_chunk_cerrado_ts or self.tiempo_inicio or ahora)) if self.activo else 0.0
            prox_ext_s = max(0, int(round(self.duracion_bloque - transcurrido_bloque))) if self.activo else 0
            prog_bloque = int(min(99, max(0, round((transcurrido_bloque / max(1, self.duracion_bloque)) * 100)))) if self.activo else 0

            peso_bytes = 0
            try:
                if self.chunks_dir.exists():
                    for p in self.chunks_dir.iterdir():
                        if p.is_file():
                            peso_bytes += p.stat().st_size
            except Exception:
                pass
            peso_mb = round(peso_bytes / (1024 * 1024), 1)

            buf_info = self.estado_buffer_crudo() if (self.retener_buffer_crudo and self.buffer_crudo_mins > 0) else {}
            return {
                "activo": self.activo,
                "finalizado": self.finalizado,
                "pausado": self.pausado,
                "slot_id": self.slot_id,
                "estado_conexion": self.estado_conexion,
                "session_id": self.session_id,
                "url": self.url,
                "plataforma": self.plat,
                "canal": self.stream_info.get("canal", ""),
                "titulo": self.stream_info.get("titulo", ""),
                "miniatura": self.stream_info.get("miniatura", ""),
                "avatar": self.stream_info.get("avatar", ""),
                "tiempo_segundos": seg,
                "tiempo_str": tiempo_str,
                "bloque_actual": self.bloque_actual,
                "bloques_procesados": self.bloques_procesados,
                "bloques_en_cola": int(self._cola_chunks.qsize()),
                "proxima_extraccion_s": prox_ext_s,
                "progreso_bloque_pct": prog_bloque,
                "peso_disco_mb": peso_mb,
                "clips_generados": self.clips_generados,
                "reconexiones": self.reconexiones,
                "ultimo_error": self.ultimo_error,
                "ultimo_evento": self.ultimo_evento,
                "fase_live": self.fase_live,
                "en_proceso_live": bool(self.en_proceso_live),
                "ultimo_clip": self.ultimo_clip,
                "clips_recientes": list(self.clips_recientes),
                "eventos_log": list(self.eventos_log),
                "modo_ingesta": self.modo_ingesta,
                "calidad": self.calidad,
                "framing_mode": self.modo_encuadre,
                "auto_queue": self.auto_queue,
                "modo_directo": self.modo_directo,
                "modo_reality": bool(getattr(self, "modo_reality", False)),
                "es_lacasa": bool(self._meta_lacasa_live()[0]),
                "criterio_ia": self.criterio_ia,
                "idioma": self.idioma,
                "anti_content_id": self.anti_content_id,
                "max_clips_bloque": self.max_clips_bloque,
                "max_clips_total": self.max_clips_total,
                "chunk_mins": round(self.duracion_bloque / 60, 1),
                "buffer_crudo_s": buf_info.get("grabado_s", 0.0),
                "buffer_crudo_str": buf_info.get("grabado_str", "00:00:00"),
                "buffer_crudo_mins": int(self.buffer_crudo_mins or 0),
                "buffer_crudo_mb": buf_info.get("peso_mb", 0.0),
                "buffer_crudo_listo": bool(buf_info.get("listo_editar", False)),
                "resumen": self.resumen_final,
            }


# ──────────────────────────────────────────────────────────
# Instancia Global del Gestor de Directos
# ──────────────────────────────────────────────────────────

_SESION_ACTIVA: LiveStreamSession | None = None
_SESIONES_ACTIVAS: dict[str, LiveStreamSession] = {}
_SESIONES_POR_SLOT: dict[int, LiveStreamSession] = {}
_SESION_LOCK = threading.RLock()


def get_sesion_en_vivo() -> LiveStreamSession | None:
    global _SESION_ACTIVA
    with _SESION_LOCK:
        return _SESION_ACTIVA


def _sesion_grabando_activa(s: LiveStreamSession | None) -> bool:
    return bool(s and getattr(s, "activo", False) and not getattr(s, "_stop_event", threading.Event()).is_set())


def iniciar_grabacion_en_vivo(url: str, opciones: dict, work_dir: Path, cfg: Config) -> dict:
    global _SESION_ACTIVA
    with _SESION_LOCK:
        url = limpiar_url_directo(url)
        url_norm = (url or "").strip().rstrip("/").lower()
        slot_id = None
        if isinstance(opciones, dict) and opciones.get("slot_id") is not None:
            try:
                slot_id = int(opciones["slot_id"])
            except (TypeError, ValueError):
                slot_id = None

        # Si el mismo slot tenía una sesión vieja finalizada o deteniéndose, liberarlo para iniciar la nueva
        if slot_id is not None and slot_id in _SESIONES_POR_SLOT:
            prev_slot = _SESIONES_POR_SLOT[slot_id]
            if _sesion_grabando_activa(prev_slot):
                return {
                    "ok": False,
                    "mensaje": f"El Slot #{slot_id} ya tiene una transmisión activa. Detenla antes de iniciar otra."
                }
            _SESIONES_POR_SLOT.pop(slot_id, None)

        # Verificar si este directo ya está activo grabando en algún slot
        for s in list({id(v): v for v in list(_SESIONES_ACTIVAS.values()) + list(_SESIONES_POR_SLOT.values()) if v}.values()):
            if _sesion_grabando_activa(s):
                s_url = getattr(s, "url", "").strip().rstrip("/").lower()
                if s_url and s_url == url_norm:
                    return {
                        "ok": False,
                        "mensaje": "Este directo ya se está capturando en otro slot activo. No se permiten directos repetidos a la vez."
                    }

        # Verificar límites de slots de directos según configuración de rendimiento
        limite_streams = int(getattr(cfg, "slots_streams_activos", 2) or 0)
        if limite_streams <= 0:
            return {
                "ok": False,
                "mensaje": "Tienes 0 slots de directos habilitados en tu configuración de rendimiento. Activa al menos 1 slot de directo."
            }
        sesiones_unicas = {id(s): s for s in list(_SESIONES_ACTIVAS.values()) + list(_SESIONES_POR_SLOT.values()) if s}
        activos_count = sum(1 for s in sesiones_unicas.values() if _sesion_grabando_activa(s))
        if activos_count >= limite_streams:
            return {
                "ok": False,
                "mensaje": f"Se ha alcanzado el límite máximo de {limite_streams} transmisiones simultáneas permitidas para tu perfil de rendimiento."
            }

        sesion = LiveStreamSession(url, opciones, work_dir, cfg)
        res = sesion.iniciar()
        if res.get("ok"):
            _SESION_ACTIVA = sesion
            _SESIONES_ACTIVAS[url] = sesion
            _SESIONES_ACTIVAS[sesion.session_id] = sesion
            if slot_id is not None:
                _SESIONES_POR_SLOT[slot_id] = sesion
            res["slot_id"] = slot_id
        return res


def _buscar_sesion(url: str = "", solo_activas: bool = True, slot_id: int | None = None) -> LiveStreamSession | None:
    """Busca una sesión por slot_id o url/session_id. Nunca cae a otro slot si se especificó slot_id."""
    target_slot: int | None = None
    if slot_id is not None:
        try:
            target_slot = int(slot_id)
            s_slot = _SESIONES_POR_SLOT.get(target_slot)
            if s_slot and (not solo_activas or getattr(s_slot, "activo", False)):
                return s_slot
        except (TypeError, ValueError):
            target_slot = None
        if not url:
            return None

    if url:
        url_norm = url.strip().rstrip("/").lower()
        for sid, s in list(_SESIONES_ACTIVAS.items()):
            if not s:
                continue
            if solo_activas and not getattr(s, "activo", False):
                continue
            if target_slot is not None and s.slot_id is not None and s.slot_id != target_slot:
                continue
            s_url = getattr(s, "url", "").strip().rstrip("/").lower()
            s_id = getattr(s, "session_id", "").strip().rstrip("/").lower()
            if sid.strip().rstrip("/").lower() == url_norm or s_url == url_norm or s_id == url_norm:
                return s
        return None

    if _SESION_ACTIVA and (not solo_activas or getattr(_SESION_ACTIVA, "activo", False)):
        return _SESION_ACTIVA
    for s in list(_SESIONES_ACTIVAS.values()):
        if s and (not solo_activas or getattr(s, "activo", False)):
            return s
    return None


def descartar_sesion_slot(slot_id: int | None = None) -> dict:
    """Elimina referencias en memoria a sesiones ya finalizadas de un slot al limpiarlo o cambiar URL en la UI."""
    global _SESION_ACTIVA
    if slot_id is None:
        return {"ok": False}
    try:
        tid = int(slot_id)
    except (TypeError, ValueError):
        return {"ok": False}
    with _SESION_LOCK:
        s = _SESIONES_POR_SLOT.get(tid)
        if s and not getattr(s, "activo", False):
            _SESIONES_POR_SLOT.pop(tid, None)
            if _SESION_ACTIVA is s:
                _SESION_ACTIVA = None
            for k in [kk for kk, vv in _SESIONES_ACTIVAS.items() if vv is s]:
                _SESIONES_ACTIVAS.pop(k, None)
            return {"ok": True}
    return {"ok": False}


def detener_grabacion_en_vivo(url: str = "", slot_id: int | None = None) -> dict:
    global _SESION_ACTIVA
    with _SESION_LOCK:
        s = _buscar_sesion(url, solo_activas=True, slot_id=slot_id)
        if not s:
            return {"ok": False, "mensaje": "No hay ninguna transmisión en curso para ese slot."}
        res = s.detener()
        if _SESION_ACTIVA == s:
            _SESION_ACTIVA = None
        return res


def detener_todas_las_sesiones() -> None:
    """Detiene todas las sesiones de directos activas (ej. al cerrar app o revocar cuenta)."""
    global _SESION_ACTIVA
    with _SESION_LOCK:
        vistos = set()
        for s in list(_SESIONES_ACTIVAS.values()) + list(_SESIONES_POR_SLOT.values()):
            if s and id(s) not in vistos and getattr(s, "activo", False):
                vistos.add(id(s))
                try:
                    s.detener()
                except Exception:
                    pass
        _SESION_ACTIVA = None


def pausar_grabacion_en_vivo(url: str = "", pausar: bool = True, slot_id: int | None = None) -> dict:
    with _SESION_LOCK:
        s = _buscar_sesion(url, solo_activas=True, slot_id=slot_id)
        if not s:
            return {"ok": False, "mensaje": "No hay ninguna transmisión activa para pausar."}
        return s.pausar(pausar=pausar)


def actualizar_opciones_stream_vivo(url: str = "", opciones: dict | None = None, slot_id: int | None = None) -> dict:
    with _SESION_LOCK:
        s = _buscar_sesion(url, solo_activas=True, slot_id=slot_id)
        if not s:
            return {"ok": False, "mensaje": "No se encontró un directo activo para actualizar."}
        return s.actualizar_opciones(opciones or {})


def disparar_clip_fuego_en_vivo(url: str = "", slot_id: int | None = None, segundos: int = 60) -> dict:
    with _SESION_LOCK:
        s = _buscar_sesion(url, solo_activas=True, slot_id=slot_id)
        if not s:
            return {"ok": False, "mensaje": "No hay ninguna transmisión activa."}
        return s.disparar_clip_fuego_60s(segundos=segundos)


def estado_stream_en_vivo() -> dict:
    global _SESION_ACTIVA
    with _SESION_LOCK:
        if not _SESION_ACTIVA:
            return {
                "activo": False,
                "finalizado": False,
                "tiempo_str": "00:00:00",
                "bloque_actual": 0,
                "bloques_procesados": 0,
                "clips_generados": 0,
                "resumen": {},
            }
        return _SESION_ACTIVA.get_estado()


def estados_todos_los_streams() -> list[dict]:
    with _SESION_LOCK:
        estados = []
        vistos = set()
        # Priorizar sesiones registradas en _SESIONES_POR_SLOT (más recientes por slot)
        fuentes = list(_SESIONES_POR_SLOT.values()) + list(_SESIONES_ACTIVAS.values())
        for s in fuentes:
            if not s or id(s) in vistos:
                continue
            vistos.add(id(s))
            est = s.get_estado()
            est["url"] = s.url
            est["canal"] = s.stream_info.get("canal") or "Streamer"
            estados.append(est)
        return estados
