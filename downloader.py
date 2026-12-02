"""Ingesta con yt-dlp (sin cookies). Audio y vídeo se bajan POR SEPARADO para poder transcribir
mientras el vídeo (lo más pesado) sigue descargándose en paralelo."""
from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import ffmpeg
import yt_dlp

from config import Cancelado, reintentar

log = logging.getLogger("zt.downloader")


def _cookiefile_opcional() -> str | None:
    """Devuelve ruta a cookies.txt solo si el usuario la configuró explícitamente en Ajustes (YT_COOKIES_FILE)."""
    raw = os.environ.get("YT_COOKIES_FILE", "").strip().strip('"').strip("'")
    if not raw:
        return None
    try:
        p = Path(raw)
        if p.is_file() and p.stat().st_size > 0 and os.access(p, os.R_OK):
            return str(p)
    except Exception:
        pass
    return None


def _opts(stop: threading.Event, etiqueta: str, formato: str, plantilla: str, prog_cb=None) -> dict:
    ultimo = {"pct": -10}

    def hook(d: dict) -> None:
        if stop.is_set():
            raise Cancelado()
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] == "downloading" and total:
            pct = int(d["downloaded_bytes"] * 100 / total)
            if pct >= ultimo["pct"] + 10:  # log cada 10 %: no inunda la consola
                ultimo["pct"] = pct
                log.info("%s… %d%%", etiqueta, pct)
                if prog_cb:
                    try:
                        prog_cb(pct, f"1/5 Descargando {etiqueta.lower()} ({pct}%)")
                    except Exception:
                        pass

    opts = {"format": formato, "merge_output_format": "mp4", "outtmpl": plantilla, "noplaylist": True,
            "continuedl": True, "nopart": False,
            "quiet": True, "no_warnings": True, "retries": 5, "fragment_retries": 5,
            "concurrent_fragment_downloads": 4,  # fragmentos HLS/DASH en paralelo = más rápido
            "progress_hooks": [hook]}
    cf = _cookiefile_opcional()
    if cf:
        opts["cookiefile"] = cf
    return opts


# Errores permanentes: reintentar no sirve de nada (vídeo privado, borrado, bloqueado, emisión futura…)
_FATALES = ("private video", "video unavailable", "not available", "members-only",
            "sign in to confirm", "confirm you're not a bot", "confirm you’re not a bot",
            "not a bot", "use --cookies-from-browser",
            "copyright", "unsupported url", "age-restricted",
            "live event will begin", "will begin in", "premiere will begin", "premieres in",
            "has not started", "is not live", "this live event")

# Caché en memoria de 45s para metadatos (evita peticiones de red redundantes y aceleración de UI)
_INFO_CACHE: dict[str, tuple[float, dict]] = {}


def limpiar_url(url: str) -> str:
    """Sanitiza y normaliza URLs introducidas por el usuario eliminando parámetros sucios (playlists, timestamps, tracking)."""
    if not url:
        return ""
    u = str(url).strip().strip('"').strip("'")
    if u.startswith("file:///"):
        return u[8:]
    m = _YT_REGEX.search(u)
    if m:
        vid = m.group(1)
        # Normalizar siempre a formato canónico sin &list= ni &t= ni &pp=
        return f"https://www.youtube.com/watch?v={vid}"
    return u


def _archivo_local(url: str) -> Path | None:
    """Verifica si la entrada corresponde a una ruta existente en el disco del usuario."""
    if not url:
        return None
    try:
        u = str(url).strip().strip('"').strip("'")
        if u.startswith("file:///"):
            u = u[8:]
        p = Path(u)
        if p.is_file():
            exts_validas = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv", ".ts", ".m4v", ".wmv"}
            if p.suffix.lower() in exts_validas:
                return p
    except Exception:
        pass
    return None


def _es_error_bot_yt(exc: Exception) -> bool:
    s = str(exc).lower()
    return any(k in s for k in ("sign in to confirm", "confirm you're not a bot", "confirm you’re not a bot", "not a bot", "cookies-from-browser"))


def _mensaje_error_descarga_limpio(exc: Exception) -> str:
    if _es_error_bot_yt(exc):
        return (
            "YouTube pidió verificación anti-bot en tu red actual ('Sign in to confirm you're not a bot'). "
            "Solución: espera unos minutos o cambia de red, carga tu archivo cookies.txt en Ajustes, o importa el MP4 local."
        )
    txt = re.sub(r"\x1b\[[0-9;]*m", "", str(exc) or exc.__class__.__name__)
    txt = re.sub(r"^ERROR:\s*(?:\[[^\]]+\]\s*[^:]+:\s*)?", "", txt.strip())
    return txt[:240] or "No se pudo completar la descarga."


def _fatal(e: Exception) -> bool:
    return any(k in str(e).lower() for k in _FATALES)


def _bajar(url: str, opts: dict, stop: threading.Event) -> tuple[dict, str]:
    es_yt = ("youtube.com" in url.lower()) or ("youtu.be" in url.lower())
    clientes = [None]
    if es_yt and not opts.get("cookiefile"):
        clientes = [None, ["android"], ["tv"]]

    ultimo_err: Exception | None = None
    for cli in clientes:
        if stop.is_set():
            raise Cancelado()
        opts_cli = dict(opts)
        if cli is not None:
            opts_cli["extractor_args"] = {"youtube": {"player_client": cli}}

        def intento():
            with yt_dlp.YoutubeDL(opts_cli) as ydl:
                info = ydl.extract_info(url, download=True)
                return info, ydl.prepare_filename(info)

        try:
            return reintentar(intento, "Descarga", stop, fatal=_fatal)
        except Cancelado:
            raise
        except Exception as e:
            ultimo_err = e
            # Si YouTube exige verificación anti-bot o error fatal distinto a cliente, detener de inmediato sin evadir bloqueos
            if _es_error_bot_yt(e) or not es_yt or (cli is clientes[-1]):
                break

    assert ultimo_err is not None
    raise RuntimeError(_mensaje_error_descarga_limpio(ultimo_err)) from ultimo_err


def _formatear_dur_segundos(s: int) -> str:
    if not s or s <= 0:
        return "--:--"
    m, sec = divmod(int(s), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


_YT_REGEX = re.compile(r"(?:v=|youtu\.be/|/live/|/shorts/)([A-Za-z0-9_-]{11})")


def _extraer_fallback_web(url: str) -> dict | None:
    """Extrae metadatos mínimos (título, canal, miniatura) mediante oEmbed cuando yt-dlp es bloqueado por bot check."""
    import json
    import urllib.request

    m = _YT_REGEX.search(url)
    if m:
        vid = m.group(1)
        oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json"
        try:
            req = urllib.request.Request(oembed_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            canal = data.get("author_name") or "YouTube"
            titulo = data.get("title") or vid
            thumb = data.get("thumbnail_url") or f"https://img.youtube.com/vi/{vid}/hqdefault.jpg"
            avatar = f"https://unavatar.io/youtube/{canal}"
            return {
                "id": vid,
                "titulo": titulo,
                "canal": canal,
                "duracion": 0,
                "duracion_str": "--:--",
                "miniatura": thumb,
                "avatar": avatar,
                "en_vivo": False,
                "fue_en_vivo": False,
                "es_local": False
            }
        except Exception as ex:
            log.warning("oEmbed de YouTube no disponible para %s: %s", vid, ex)
            return {
                "id": vid,
                "titulo": f"Vídeo de YouTube ({vid})",
                "canal": "YouTube",
                "duracion": 0,
                "duracion_str": "--:--",
                "miniatura": f"https://img.youtube.com/vi/{vid}/hqdefault.jpg",
                "avatar": "https://unavatar.io/youtube/youtube",
                "en_vivo": False,
                "fue_en_vivo": False,
                "es_local": False
            }

    # OpenGraph / HTML fallback para VODs de Twitch, Kick, TikTok y genéricos
    try:
        import html as _html_mod
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw_html = resp.read(200_000).decode("utf-8", errors="ignore")

        def _meta(prop: str) -> str:
            p = re.search(rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']', raw_html, re.IGNORECASE)
            if not p:
                p = re.search(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']', raw_html, re.IGNORECASE)
            return _html_mod.unescape(p.group(1)).strip() if p else ""

        thumb = _meta("og:image") or _meta("twitter:image")
        titulo = _meta("og:title") or _meta("twitter:title")
        if not titulo:
            tm = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.IGNORECASE | re.DOTALL)
            titulo = _html_mod.unescape(tm.group(1)).strip() if tm else ""
        u_l = (url or "").lower()
        plat = "twitch" if "twitch.tv" in u_l else ("kick" if "kick.com" in u_l else ("tiktok" if "tiktok.com" in u_l else "web"))
        canal = plat.capitalize()
        m_ch = re.search(r"(?:twitch\.tv|kick\.com|tiktok\.com)/@?([A-Za-z0-9_.-]+)", u_l)
        if m_ch and m_ch.group(1) not in ("videos", "video", "clip", "directory"):
            canal = m_ch.group(1)
        if thumb or titulo:
            return {
                "id": f"{plat}_{abs(hash(url)) % 100000000}",
                "titulo": titulo or f"VOD de {canal}",
                "canal": canal,
                "duracion": 0,
                "duracion_str": "--:--",
                "miniatura": thumb,
                "avatar": f"https://unavatar.io/{plat}/{canal}" if plat in ("twitch", "kick", "tiktok") else "",
                "en_vivo": False,
                "fue_en_vivo": False,
                "es_local": False,
            }
    except Exception:
        pass
    return None


def info_video(url: str) -> dict:
    """Metadatos para la vista previa: título, canal, duración, miniatura, y detección de directo en vivo."""
    url = limpiar_url(url)
    u_key = (url or "").strip()
    ahora = time.time()
    if u_key and u_key in _INFO_CACHE:
        t_cache, cached_info = _INFO_CACHE[u_key]
        if ahora - t_cache < 45.0:
            return dict(cached_info)

    p = _archivo_local(url)
    if p:
        if p.stat().st_size == 0:
            raise ValueError(f"El archivo local '{p.name}' está vacío (0 bytes).")
        dur = 0
        try:
            probe = ffmpeg.probe(str(p))
            dur = int(float(probe["format"].get("duration", 0)))
        except Exception:
            dur = 0
        vid = f"local_{abs(hash(str(p.resolve()) + str(p.stat().st_size))) % 1000000000}"
        thumb_path = p.parent / f"thumb_{vid}.jpg"
        if not thumb_path.exists():
            try:
                (ffmpeg.input(str(p), ss=min(2, max(0, dur / 4)))
                 .filter("scale", 720, -1)
                 .output(str(thumb_path), vframes=1, qscale=2)
                 .overwrite_output().run(quiet=True))
            except Exception:
                pass
        res_loc = {
            "id": vid,
            "titulo": p.stem,
            "canal": "Archivo Local",
            "duracion": dur,
            "duracion_str": _formatear_dur_segundos(dur),
            "miniatura": str(thumb_path) if thumb_path.exists() else "",
            "en_vivo": False,
            "fue_en_vivo": False,
            "es_local": True
        }
        if u_key:
            _INFO_CACHE[u_key] = (ahora, dict(res_loc))
        return res_loc

    try:
        ydl_info_opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 12}
        cf = _cookiefile_opcional()
        if cf:
            ydl_info_opts["cookiefile"] = cf
        with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
            i = ydl.extract_info(url, download=False)
    except Exception as e:
        err_msg = str(e).lower()
        if any(k in err_msg for k in ("will begin in", "live event will begin", "has not started", "premiere will begin", "premieres in")):
            raise ValueError("Esta transmisión en vivo está programada y aún no ha comenzado.") from e
        fb = _extraer_fallback_web(url)
        if fb:
            log.info("yt-dlp no pudo extraer metadatos (%s). Usando extracción web oEmbed.", e)
            if u_key:
                _INFO_CACHE[u_key] = (ahora, dict(fb))
            return fb
        raise RuntimeError(_mensaje_error_descarga_limpio(e)) from e
    is_live_flag = bool(i.get("is_live") or i.get("live_status") == "is_live")
    live_status = str(i.get("live_status") or "").lower()
    was_live = bool(i.get("was_live") or live_status in ("was_live", "post_live"))
    dur = int(i.get("duration") or 0)

    # Si el directo ya finalizó (was_live, post_live, o live_status no es "is_live" y tiene duración),
    # es un VOD completamente grabado que se puede procesar y clipiar como cualquier vídeo.
    if was_live or live_status in ("was_live", "post_live", "not_live"):
        es_en_vivo = False
        fue_en_vivo = True
    elif is_live_flag:
        if dur > 0 and live_status != "is_live":
            es_en_vivo = False
            fue_en_vivo = True
        else:
            es_en_vivo = True
            fue_en_vivo = False
    else:
        es_en_vivo = False
        fue_en_vivo = bool(i.get("was_live"))

    if es_en_vivo and not dur:
        epoch = i.get("epoch") or int(time.time())
        release = i.get("release_timestamp") or i.get("timestamp") or epoch
        dur = max(60, epoch - release) if epoch > release else 3600

    uploader_name = i.get("uploader") or i.get("channel") or ""
    uploader_id = i.get("uploader_id") or uploader_name
    u_low = (url or "").lower()
    if "twitch.tv" in u_low:
        plat_ava = "twitch"
    elif "tiktok.com" in u_low:
        plat_ava = "tiktok"
    elif "kick.com" in u_low:
        plat_ava = "kick"
    else:
        plat_ava = "youtube"
    avatar_url = f"https://unavatar.io/{plat_ava}/{uploader_id}" if uploader_id else ""
    thumb_url = i.get("thumbnail") or ""
    if not thumb_url and isinstance(i.get("thumbnails"), list) and i["thumbnails"]:
        for t_item in reversed(i["thumbnails"]):
            if isinstance(t_item, dict) and t_item.get("url"):
                thumb_url = t_item["url"]
                break
    if not thumb_url and ("twitch.tv" in u_low or "kick.com" in u_low or "tiktok.com" in u_low):
        fb_th = _extraer_fallback_web(url)
        if fb_th and fb_th.get("miniatura"):
            thumb_url = fb_th["miniatura"]
    res = {"id": i["id"], "titulo": i.get("title") or "", "canal": uploader_name,
           "duracion": dur, "duracion_str": _formatear_dur_segundos(dur), "miniatura": thumb_url,
           "avatar": avatar_url,
           "en_vivo": es_en_vivo, "fue_en_vivo": fue_en_vivo, "es_local": False}
    if u_key:
        if len(_INFO_CACHE) > 60:
            _INFO_CACHE.clear()
        _INFO_CACHE[u_key] = (ahora, dict(res))
    return res


_YT_REGEX = re.compile(r"(?:v=|youtu\.be/|/live/|/shorts/)([A-Za-z0-9_-]{11})")


def obtener_id(url: str) -> str:
    """ID del vídeo (sin descargar). Sirve de clave para la caché de vídeo/transcripción."""
    p = _archivo_local(url)
    if p:
        return f"local_{abs(hash(str(p.resolve()) + str(p.stat().st_size))) % 1000000000}"
    if url:
        m = _YT_REGEX.search(url)
        if m:
            return m.group(1)
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
            return ydl.extract_info(url, download=False)["id"]
    except Exception:
        return "vid_" + str(abs(hash(url)))[:10]


def obtener_manifest_en_vivo(url: str) -> tuple[dict, str]:
    """Extrae metadatos y la mejor URL HLS muxed (vídeo+audio) para transmisiones en vivo."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "extractor_args": {"youtube": {"player_client": ["android", "web"]}},
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    m3u8_url = ""
    http_hdrs = dict(info.get("http_headers") or {})
    formats = info.get("formats", []) or []
    for f in reversed(formats):
        u = f.get("url", "") or ""
        if ("manifest" in u or ".m3u8" in u) and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none"):
            m3u8_url = u
            http_hdrs = dict(f.get("http_headers") or http_hdrs)
            break
    if not m3u8_url:
        for f in reversed(formats):
            u = f.get("url", "") or ""
            if "manifest" in u or ".m3u8" in u:
                m3u8_url = u
                http_hdrs = dict(f.get("http_headers") or http_hdrs)
                break
    if not m3u8_url and formats:
        m3u8_url = formats[-1].get("url", "")
        http_hdrs = dict(formats[-1].get("http_headers") or http_hdrs)
    info["_resolved_http_headers"] = http_hdrs
    return info, m3u8_url


def _ejecutar_ffmpeg_directo_con_respaldo(cmd_direct: list[str], m3u8: str, hdrs: dict | None, timeout: int, creationflags: int, transformar_entrada=None) -> None:
    """Ejecuta FFmpeg directo y si falla en Sandbox por I/O HTTPS, reintenta mediante _LocalHLSRelay."""
    try:
        subprocess.run(cmd_direct, check=True, capture_output=True, timeout=timeout, creationflags=creationflags)
        return
    except Exception:
        from live_stream_manager import _LocalHLSRelay
        relay = _LocalHLSRelay(m3u8, headers_dict=hdrs)
        try:
            cmd_rel = transformar_entrada(relay.local_url)
            subprocess.run(cmd_rel, check=True, capture_output=True, timeout=timeout, creationflags=creationflags)
        finally:
            relay.stop()


def _limpiar_residuos_descarga(out_dir: Path, prefijo: str = "", incluir_part: bool = False) -> int:
    """Elimina archivos temporales residuales de yt-dlp (.temp.*, *_audio*, .ytdl, .part) en out_dir."""
    borrados = 0
    try:
        for f in Path(out_dir).iterdir():
            if not f.is_file():
                continue
            nom = f.name.lower()
            if prefijo and not nom.startswith(prefijo.lower()):
                continue
            es_temp = (
                ".temp." in nom
                or nom.endswith((".ytdl", ".tmp"))
                or "_audio." in nom
                or "_audio_" in nom
                or (incluir_part and nom.endswith(".part"))
            )
            if es_temp:
                try:
                    f.unlink(missing_ok=True)
                    borrados += 1
                except Exception:
                    pass
    except Exception:
        pass
    return borrados


def _formato_por_calidad(calidad: str = "1080p", duracion_s: float = 0.0) -> str:
    """Construye el selector yt-dlp priorizando H.264/VP9 y evitando 1080p60 de 8-17GB en VODs largas (>45 min)."""
    c = str(calidad or "1080p").strip().lower()
    if c in ("best", "4k", "2160p", "original", "max"):
        return "bv*[vcodec^=avc]+ba/bv*[vcodec^=vp9]+ba/bv*+ba/best"
    max_h = 1080
    if "360" in c:
        max_h = 360
    elif "480" in c:
        max_h = 480
    elif "720" in c:
        max_h = 720
    elif "1440" in c:
        max_h = 1440

    # Para VODs largas (>= 45 min) en calidad por defecto (1080p): preferir 1080p<=30fps/bitrate medio o 720p (~2-3GB por 2h vs 8-10GB en 1080p60)
    if max_h == 1080 and float(duracion_s or 0.0) >= 2700.0:
        return (
            "bv*[height<=1080][fps<=32][tbr<=4500][vcodec^=avc]+ba/"
            "bv*[height<=720][vcodec^=avc]+ba/"
            "b[height<=1080][tbr<=4500]/"
            "b[height<=720]/"
            "bv*[height<=720]+ba/"
            "bv*[height<=1080][vcodec^=avc]+ba/bv*+ba/best"
        )

    return (
        f"bv*[height<={max_h}][vcodec^=avc]+ba/"
        f"bv*[height<={max_h}][vcodec^=vp9]+ba/"
        f"bv*[height<={max_h}]+ba/b[height<={max_h}]/bv*+ba/best"
    )


def descargar_video(url: str, out_dir: Path, stop: threading.Event, en_vivo: bool = False, max_s: float = None, prog_cb=None, calidad: str = "1080p", duracion_s: float = 0.0) -> Path:
    """Vídeo en la resolución elegida (por defecto ≤1080p) + audio, mezclado en mp4. Para directos, vuelca la emisión acumulada."""
    out_dir.mkdir(parents=True, exist_ok=True)
    p = _archivo_local(url)
    if p:
        vid = obtener_id(url)
        salida = out_dir / f"{vid}.mp4"
        if not salida.exists():
            cflags = 0x08000000 if sys.platform.startswith("win") else 0
            cmd = ["ffmpeg", "-y", "-i", str(p), "-c", "copy", str(salida)]
            try:
                subprocess.run(cmd, check=True, capture_output=True, creationflags=cflags)
            except Exception:
                # Si -c copy falla (códec raro), re-codifica rápido
                cmd = ["ffmpeg", "-y", "-i", str(p), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(salida)]
                subprocess.run(cmd, check=True, capture_output=True, creationflags=cflags)
        log.info("Vídeo local preparado: %s", salida.name)
        return salida

    if en_vivo:
        info, m3u8 = obtener_manifest_en_vivo(url)
        vid = info.get("id", "live")
        hdrs = info.get("_resolved_http_headers") or {}
        hdr_str = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items() if v and str(k).lower() != "sec-fetch-mode")
        salida = out_dir / f"{vid}.mp4"
        cflags = 0x08000000 if sys.platform.startswith("win") else 0

        def _mk_cmd(src_u: str, usar_hdrs: bool = True) -> list[str]:
            c = ["ffmpeg", "-y"]
            if usar_hdrs and hdr_str:
                c += ["-headers", hdr_str]
            if max_s:
                c += ["-t", str(int(max_s))]
            c += ["-i", src_u, "-c", "copy", "-bsf:a", "aac_adtstoasc", str(salida)]
            return c

        _ejecutar_ffmpeg_directo_con_respaldo(
            _mk_cmd(m3u8, True), m3u8, hdrs, timeout=int((max_s or 120) + 60), creationflags=cflags,
            transformar_entrada=lambda lu: _mk_cmd(lu, False),
        )
        if not salida.exists() or salida.stat().st_size == 0:
            raise RuntimeError("FFmpeg no pudo capturar el vídeo del directo")
        log.info("Vídeo del directo capturado: %s", salida.name)
        return salida

    # Priorizar H.264 (avc1) en la resolución elegida (en VODs >=45min limita bitrate/720p para no bajar 8-17GB)
    fmt = _formato_por_calidad(calidad, duracion_s=duracion_s)
    info, _ = _bajar(url, _opts(stop, "Vídeo", fmt,
                                str(out_dir / "%(id)s.%(ext)s"), prog_cb=prog_cb), stop)
    vid_dl = str((info or {}).get("id") or obtener_id(url))
    video = out_dir / f"{vid_dl}.mp4"
    if not video.exists():
        cand = None
        for ext in (".mkv", ".webm", ".mov", ".m4v", ".ts", ".avi", ".flv"):
            p_cand = out_dir / f"{vid_dl}{ext}"
            if p_cand.is_file() and p_cand.stat().st_size > 0:
                cand = p_cand
                break
        if cand is not None:
            cflags = 0x08000000 if sys.platform.startswith("win") else 0
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(cand), "-c", "copy", str(video)],
                    check=True, capture_output=True, creationflags=cflags,
                )
            except Exception:
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(cand), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(video)],
                    check=True, capture_output=True, creationflags=cflags,
                )
            try:
                if video.exists() and video.stat().st_size > 0:
                    cand.unlink(missing_ok=True)
            except Exception:
                pass
    if not video.exists():
        raise FileNotFoundError(f"yt-dlp no generó {video}")
    _limpiar_residuos_descarga(out_dir, prefijo=vid_dl, incluir_part=True)
    log.info("Vídeo listo: %s (%.1f MB)", video.name, video.stat().st_size / 1_048_576.0)
    return video


def descargar_audio(url: str, out_dir: Path, stop: threading.Event, en_vivo: bool = False, max_s: float = None, prog_cb=None) -> Path:
    """Solo audio (ligero) → WAV 16 kHz mono para Whisper. Para directos, vuelca la emisión acumulada."""
    out_dir.mkdir(parents=True, exist_ok=True)
    p = _archivo_local(url)
    if p:
        vid = obtener_id(url)
        wav = out_dir / f"{vid}.wav"
        if not wav.exists():
            cflags = 0x08000000 if sys.platform.startswith("win") else 0
            cmd = ["ffmpeg", "-y", "-i", str(p), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)]
            subprocess.run(cmd, check=True, capture_output=True, creationflags=cflags)
        log.info("Audio de archivo local listo (16 kHz mono): %s", wav.name)
        return wav

    if en_vivo:
        info, m3u8 = obtener_manifest_en_vivo(url)
        vid = info.get("id", "live")
        hdrs = info.get("_resolved_http_headers") or {}
        hdr_str = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items() if v and str(k).lower() != "sec-fetch-mode")
        wav = out_dir / f"{vid}.wav"
        cflags = 0x08000000 if sys.platform.startswith("win") else 0

        def _mk_cmd_a(src_u: str, usar_hdrs: bool = True) -> list[str]:
            c = ["ffmpeg", "-y"]
            if usar_hdrs and hdr_str:
                c += ["-headers", hdr_str]
            if max_s:
                c += ["-t", str(int(max_s))]
            c += ["-i", src_u, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)]
            return c

        _ejecutar_ffmpeg_directo_con_respaldo(
            _mk_cmd_a(m3u8, True), m3u8, hdrs, timeout=int((max_s or 120) + 60), creationflags=cflags,
            transformar_entrada=lambda lu: _mk_cmd_a(lu, False),
        )
        if not wav.exists() or wav.stat().st_size == 0:
            raise RuntimeError("FFmpeg no pudo capturar el audio del directo")
        log.info("Audio del directo listo (16 kHz mono)")
        return wav

    # Priorizar audio puro; si la plataforma (Kick/Twitch HLS) solo tiene vídeo+audio muxed, usar la resolución mínima (~200MB vs 6GB)
    fmt_audio = "bestaudio[vcodec=none]/bestaudio[acodec!=none][vcodec=none]/worst[height>=240][acodec!=none]/worst"
    info, crudo = _bajar(url, _opts(stop, "Audio", fmt_audio,
                                    str(out_dir / "%(id)s_audio.%(ext)s"), prog_cb=prog_cb), stop)
    crudo = Path(crudo)
    vid_a = str((info or {}).get("id") or obtener_id(url))
    wav = out_dir / f"{vid_a}.wav"
    try:
        (ffmpeg.input(str(crudo)).output(str(wav), ac=1, ar=16000, format="wav")
         .overwrite_output().run(quiet=True))
    except ffmpeg.Error as e:
        raise RuntimeError(f"FFmpeg falló extrayendo audio: {e.stderr.decode(errors='ignore')[-400:]}")
    finally:
        try:
            crudo.unlink(missing_ok=True)
        except Exception:
            pass
        _limpiar_residuos_descarga(out_dir, prefijo=f"{vid_a}_audio", incluir_part=True)
    log.info("Audio listo (16 kHz mono)")
    return wav


def capturar_flash_directo(url: str, out_dir: Path, duracion_s: int = 60) -> Path:
    """Captura instantáneamente los últimos N segundos del directo en emisión."""
    out_dir.mkdir(parents=True, exist_ok=True)
    info, m3u8 = obtener_manifest_en_vivo(url)
    vid = info.get("id", "live")
    hdrs = info.get("_resolved_http_headers") or {}
    hdr_str = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items() if v and str(k).lower() != "sec-fetch-mode")
    ts = int(time.time())
    salida = out_dir / f"fuego_{vid}_{ts}.mp4"
    cflags = 0x08000000 if sys.platform.startswith("win") else 0

    def _mk_cmd_f(src_u: str, usar_hdrs: bool = True) -> list[str]:
        c = ["ffmpeg", "-y"]
        if usar_hdrs and hdr_str:
            c += ["-headers", hdr_str]
        c += ["-i", src_u, "-t", str(duracion_s), "-c", "copy", "-bsf:a", "aac_adtstoasc", "-reset_timestamps", "1", "-movflags", "+faststart", str(salida)]
        return c

    _ejecutar_ffmpeg_directo_con_respaldo(
        _mk_cmd_f(m3u8, True), m3u8, hdrs, timeout=duracion_s + 25, creationflags=cflags,
        transformar_entrada=lambda lu: _mk_cmd_f(lu, False),
    )
    if not salida.exists() or salida.stat().st_size == 0:
        raise RuntimeError("No se pudo capturar el fragmento en vivo")
    return salida
