"""Punto de entrada: Controller (hilos, .env, stats) + Pipeline (Descarga ∥ Whisper → Gemini → FFmpeg → Discord)."""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Callable

from dotenv import set_key

import re
import urllib.parse
import shutil as _shutil

import analyzer
import meta
from gasto import GASTO, PresupuestoAgotado
from config import ENV_PATH, Cancelado, Config, actualizar_env_multiple
from analyzer import Clip
from library import Biblioteca

log = logging.getLogger("zt.main")


def guardar_miniatura(datos: bytes | None, destino: Path) -> str:
    """Guarda la miniatura de un vídeo reducida (≤320 px) de forma atómica. '' si no hay."""
    if not datos:
        return ""
    try:
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(datos)).convert("RGB")
        img.thumbnail((320, 320))
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp_dest = destino.with_name(f".{destino.stem}_{os.getpid()}.tmp.jpg")
        img.save(tmp_dest, "JPEG", quality=80)
        os.replace(tmp_dest, destino)
        return str(destino)
    except Exception:
        return ""


class ColaHandler(logging.Handler):
    """Redirige los logs de TODOS los módulos a la consola de la GUI (vía Queue, thread-safe)."""
    def __init__(self, q: queue.Queue):
        super().__init__()
        self.q = q
        self.setFormatter(logging.Formatter("%(asctime)s  %(name)-14s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        self.q.put(("log", record.levelname, self.format(record)))


class Pipeline:
    """Corre en un hilo aparte. Optimizaciones: el vídeo se descarga EN PARALELO mientras se
    transcribe y analiza el audio; los clips se suben a Discord mientras se renderiza el siguiente."""

    _locks_descarga: dict[str, threading.Lock] = {}
    _lock_descargas_global = threading.Lock()

    def __init__(self, cfg: Config, q: queue.Queue, stop: threading.Event, autopilot: Callable[[], bool],
                 on_clip: Callable[[Path, str], None], stat: Callable[[str], None], bib: Biblioteca,
                 encolar: Callable[[str], None], info_cb: Callable[[str], dict] | None = None,
                 on_done: Callable[[bool], None] | None = None, slot_id: int | str = 1,
                 pause_event: threading.Event | None = None):
        self.cfg, self.q, self.stop, self.autopilot = cfg, q, stop, autopilot
        self.on_clip, self.stat, self.bib, self.encolar = on_clip, stat, bib, encolar
        self.info_cb, self.vid = info_cb, "sin-video"
        self.on_done = on_done
        self.slot_id = slot_id
        self.pause_event = pause_event or threading.Event()
        self.pausado: bool = False
        self.subproceso_actual = None
        self._proc_lock = threading.Lock()
        self.actual = "ffmpeg"  # LED de la etapa en curso (para marcarlo en rojo si falla)

    def _led(self, nombre: str, estado: str) -> None:
        self.q.put(("led", nombre, estado))

    def _busy(self, nombre: str) -> None:
        self.actual = nombre
        self._led(nombre, "busy")

    def _prog(self, v: float, texto: str) -> None:
        self.q.put(("progress", v, texto, self.slot_id, self.vid))

    def _check(self) -> None:
        while self.pausado:
            if self.stop.is_set():
                raise Cancelado()
            time.sleep(0.3)
        if self.stop.is_set():
            raise Cancelado()

    def set_pausado(self, pausar: bool) -> None:
        self.pausado = pausar
        if pausar:
            self.pause_event.set()
        else:
            self.pause_event.clear()

        with self._proc_lock:
            proc = self.subproceso_actual
            if proc and proc.poll() is None:
                try:
                    import ctypes
                    handle = ctypes.windll.kernel32.OpenProcess(0x0800, False, proc.pid)
                    if handle:
                        if pausar:
                            ctypes.windll.ntdll.NtSuspendProcess(handle)
                            log.info("Proceso nativo (PID %s) en Slot #%s suspendido", proc.pid, self.slot_id)
                        else:
                            ctypes.windll.ntdll.NtResumeProcess(handle)
                            log.info("Proceso nativo (PID %s) en Slot #%s reanudado", proc.pid, self.slot_id)
                        ctypes.windll.kernel32.CloseHandle(handle)
                except Exception as ex:
                    log.warning("No se pudo suspender/reanudar proceso nativo: %s", ex)

    def _registrar(self, c: Clip, url: str, transcript: dict) -> None:
        """Guarda el clip en la biblioteca (título, descripción, miniatura, texto) y lo copia a Drive si hay carpeta."""
        from editor import miniatura
        mini = self.bib.thumbs / f"{c.id}.jpg"
        ruta_drive = self._copiar_a_drive(c)
        vid_meta = self.bib._leer().get("videos", {}).get(self.vid, {})
        dia_clip = getattr(c, "dia", "") or vid_meta.get("dia", "")
        categoria_clip = getattr(c, "category", "general") or "general"
        self.bib.agregar({
            "id": c.id, "video_id": self.vid, "inicio": round(c.start), "titulo": c.title, "titulo_pantalla": c.titulo_pantalla, "descripcion": c.descripcion,
            "hashtags": c.hashtags, "score": c.score, "duracion": round(c.duration, 1), "fuente": url,
            "category": categoria_clip, "dia": dia_clip, "modo_encuadre": getattr(c, "modo_encuadre", "auto"),
            "hook": c.hook, "texto": c.texto or analyzer.texto_de(transcript, c.start, c.end),
            "creado": time.strftime("%Y-%m-%d %H:%M"), "ruta": str(c.path), "ruta_drive": ruta_drive,
            "miniatura": str(mini) if miniatura(c.path, mini) else "", "url_remota": "", "estado": "pendiente",
            "inicio_exacto": float(c.start), "ruta_fuente": str(self.cfg.work_dir / "cache" / self.vid / f"{self.vid}.mp4")})
        self.q.put(("biblioteca",))

    def _registrar_video(self, url: str, vid: str, job: Path, transcript: dict, video_path: Path | None = None) -> None:
        """Crea/actualiza el contenedor del vídeo (miniatura, título, canal, duración) en la biblioteca."""
        info = {}
        try:
            info = (self.info_cb(url) if self.info_cb else {}) or {}
        except Exception:
            pass
        titulo_v = info.get("titulo") or f"Vídeo {vid}"
        es_modo_reality = bool(getattr(self.cfg, "modo_reality", False))
        m_dia = re.search(r'\b(?:d[ií]a|day)\s*(\d+)\b', titulo_v, re.IGNORECASE) if es_modo_reality else None
        dia_v = f"Día {m_dia.group(1)}" if m_dia else ""
        canal_v = info.get("canal", "")
        # Solo pertenece a "La Casa de Alofoke" si se inició explícitamente desde La Casa (modo_reality=True).
        # Un vídeo normal del Clipeador sobre Alofoke NUNCA debe desviarse automáticamente a La Casa.
        es_lacasa = bool(es_modo_reality)
        thumb_dest = self.bib.thumbs / f"v_{vid}.jpg"
        mini_guardada = guardar_miniatura(info.get("thumb_bytes"), thumb_dest)
        if not mini_guardada and thumb_dest.is_file() and thumb_dest.stat().st_size > 200:
            mini_guardada = str(thumb_dest)
        if not mini_guardada and video_path and Path(video_path).is_file():
            try:
                from editor import miniatura as _ed_mini
                if _ed_mini(Path(video_path), thumb_dest, 5.0):
                    mini_guardada = str(thumb_dest)
            except Exception:
                pass
        if not mini_guardada:
            url_th = str(info.get("miniatura") or "").strip()
            if url_th.startswith(("http://", "https://")):
                mini_guardada = url_th
        self.bib.guardar_video({
            "id": vid, "url": url, "titulo": titulo_v, "canal": canal_v,
            "duracion": info.get("duracion") or int(transcript.get("duration", 0)),
            "miniatura": mini_guardada,
            "avatar": info.get("avatar") or f"https://avatar.vercel.sh/{urllib.parse.quote(canal_v or 'Canal')}.png",
            "creado": time.strftime("%Y-%m-%d %H:%M"), "carpeta": str(job / "clips"), "pendiente_info": False,
            "dia": dia_v, "es_lacasa": es_lacasa, "modo_reality": es_modo_reality})
        self.q.put(("biblioteca",))

    def _copiar_a_drive(self, c: Clip) -> str:
        """Copia el MP4 a la carpeta sincronizada con Google Drive (Drive para escritorio lo sube solo)."""
        if getattr(self.cfg, "bloquear_subidas", False):
            return ""
        if not self.cfg.drive_dir:
            return ""
        try:
            destino = Path(self.cfg.drive_dir)
            destino.mkdir(parents=True, exist_ok=True)
            limpio = re.sub(r"[^\w\- ]", "", c.title).strip().replace(" ", "_")[:50] or "clip"
            archivo = destino / f"{time.strftime('%Y%m%d')}_{c.id}_{limpio}.mp4"
            _shutil.copy2(c.path, archivo)
            log.info("Copiado a Drive: %s", archivo.name)
            return str(archivo)
        except Exception as e:
            log.warning("No pude copiar a la carpeta de Drive (%s)", e)
            return ""

    def _estado_actual(self, cid: str) -> str:
        return next((e.get("estado", "pendiente") for e in self.bib.listar() if e["id"] == cid), "pendiente")

    def _enviar_discord(self, disc, clip: Clip, auto: bool) -> None:
        if getattr(self.cfg, "bloquear_subidas", False):
            return
        try:
            disc.enviar_aprobacion(clip, auto)
        except Exception as e:  # si falla un envío, el clip queda pendiente en la pestaña Clips
            log.error("Discord: no pude enviar el clip %s (%s)", clip.id, str(e)[:150])

    def _estado(self, cid: str, **campos) -> None:
        self.bib.actualizar(cid, **campos)
        self.q.put(("biblioteca",))

    def run(self, url: str, mas_clips: bool = False) -> None:
        from security.manager import LICENSE_MANAGER
        if not LICENSE_MANAGER.is_valid():
            log.warning("Ejecución cancelada en Slot #%s: licencia inválida o manipulada.", self.slot_id)
            self.q.put(("log", "ERROR", "Operación no autorizada: Licencia requerida."))
            self.q.put(("slot_done", self.slot_id, False))
            if self.on_done:
                self.on_done(False)
            return

        import correccion  # imports pesados (OpenCV, yt-dlp, Whisper) solo cuando de verdad se necesitan
        import discord_bot
        from downloader import descargar_audio, descargar_video, obtener_id
        from editor import renderizar
        from transcriber import transcribir
        cfg = self.cfg
        pool_dl = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dl-video")
        pool_up = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tg-upload")
        try:
            import uuid
            job = cfg.work_dir / f"job_{time.strftime('%Y%m%d_%H%M%S')}_s{self.slot_id}_{uuid.uuid4().hex[:6]}"
            job.mkdir(parents=True, exist_ok=True)
            log.info("═══ Nuevo trabajo en Slot #%s%s: %s", self.slot_id, " (generar más clips)" if mas_clips else "", url)

            # Verificación preventiva de espacio libre en disco (evita fallos corruptos a mitad de renderizado)
            try:
                import shutil
                total_b, used_b, free_b = shutil.disk_usage(cfg.work_dir)
                free_gb = free_b / (1024 ** 3)
                if free_gb < 1.5:
                    log.error("Espacio en disco critico: solo %.2f GB libres en %s", free_gb, cfg.work_dir)
                    self._prog(1.0, "Error: Espacio en disco insuficiente (<1.5 GB)")
                    self.q.put(("error", f"Espacio en disco insuficiente: te quedan solo {free_gb:.1f} GB libres. Limpia vídeos temporales desde Ajustes > Almacenamiento.", self.slot_id))
                    self.q.put(("slot_done", self.slot_id, False))
                    return
            except Exception as e_disk:
                log.warning("No se pudo verificar espacio en disco: %s", e_disk)

            # Caché por vídeo: si ya existe el vídeo o la transcripción, NO se repite (ahorra horas)
            vid = obtener_id(url)
            self.vid = vid
            fuente = cfg.work_dir / "cache" / vid
            fuente.mkdir(parents=True, exist_ok=True)
            tjson, video_listo = fuente / "transcript.json", fuente / f"{vid}.mp4"

            # Detección de emisión en vivo
            info_meta = {}
            try:
                info_meta = self.info_para(url)
            except Exception as e_info:
                from downloader import _fatal
                if _fatal(e_info) or "programada" in str(e_info).lower():
                    log.warning("No se puede procesar el enlace: %s", e_info)
                    self._prog(1.0, f"Error: {e_info}")
                    self._led("ffmpeg", "err")
                    self.q.put(("error", f"No se puede procesar el enlace: {e_info}"))
                    self.q.put(("slot_done", self.slot_id, False, f"error: {e_info}"))
                    return
                pass
            es_en_vivo = bool(info_meta.get("en_vivo"))
            dur_acumulada = info_meta.get("duracion")

            # Contexto enriquecido para guiar a Gemini con precisión sobre los personajes, canal y temática
            canal_nom = info_meta.get("canal") or info_meta.get("uploader") or ""
            titulo_vid = info_meta.get("titulo") or info_meta.get("title") or ""
            desc_vid = (info_meta.get("description") or "")[:400].strip()
            partes_ctx = []
            if canal_nom:
                partes_ctx.append(f"Canal / Creador: {canal_nom}")
            if titulo_vid:
                partes_ctx.append(f"Título del vídeo: {titulo_vid}")
            if desc_vid:
                partes_ctx.append(f"Resumen del contenido: {desc_vid}")
            if partes_ctx:
                meta_ctx_str = " · ".join(partes_ctx)
                if cfg.contexto:
                    if meta_ctx_str not in cfg.contexto:
                        cfg.contexto = f"{meta_ctx_str}\n{cfg.contexto}"
                else:
                    cfg.contexto = meta_ctx_str
                log.info("Contexto de video auto-generado para IA: %s", meta_ctx_str[:120])

            # 1) Video en segundo plano + audio ligero en primer plano (con lock anti-colision multi-slot)
            self._prog(0.03, "1/5 Descargando emision en vivo..." if es_en_vivo else "1/5 Descargando audio...")
            with Pipeline._lock_descargas_global:
                if vid not in Pipeline._locks_descarga:
                    Pipeline._locks_descarga[vid] = threading.Lock()
                lock_vid = Pipeline._locks_descarga[vid]

            def _descargar_seguro():
                with lock_vid:
                    if video_listo.exists() and video_listo.stat().st_size > 100_000 and not es_en_vivo:
                        log.info("Video ya descargado por otro slot o cache: se reutiliza")
                        return video_listo
                    if not es_en_vivo:
                        # Buscar variantes en caché (.mkv/.webm/.mp4) o descargas manuales previas antes de consultar YouTube
                        cands_cache = []
                        for ext_v in (".mp4", ".mkv", ".webm", ".mov", ".m4v"):
                            p_c = fuente / f"{vid}{ext_v}"
                            if p_c.is_file() and p_c.stat().st_size > 100_000:
                                cands_cache.append(p_c)
                        dl_man_dir = cfg.work_dir / "descargas_manual"
                        if dl_man_dir.is_dir():
                            cands_cache.extend(
                                p for p in sorted(dl_man_dir.glob(f"{vid}*.mp4"))
                                if p.is_file() and p.stat().st_size > 100_000
                            )
                        for p_reuse in cands_cache:
                            try:
                                if p_reuse.suffix.lower() == ".mp4":
                                    shutil.copy2(p_reuse, video_listo)
                                    log.info("Video reutilizado desde caché local/manual (0s): %s", p_reuse.name)
                                    return video_listo
                                log.info("Contenedor local hallado (%s), reutilizando fuente sin re-descargar.", p_reuse.name)
                                return p_reuse
                            except Exception:
                                pass
                    dur_meta = float(info_meta.get("duracion") or dur_acumulada or 0.0)
                    return descargar_video(
                        url, fuente, self.stop, es_en_vivo, dur_acumulada,
                        calidad=getattr(cfg, "download_calidad", "1080p"),
                        duracion_s=dur_meta,
                    )

            fut_video = pool_dl.submit(_descargar_seguro)

            # 2) Whisper local (progreso con throttle: >=1 % para no saturar la cola de la GUI)
            audio = None
            lang_req = str(getattr(cfg, "idioma", "es") or "es").strip().lower()
            cache_ok = False
            if tjson.exists() and not es_en_vivo:
                try:
                    tr_tmp = json.loads(tjson.read_text(encoding="utf-8"))
                    lang_cache = str(tr_tmp.get("language") or "").strip().lower()
                    if lang_req in ("", "auto") or not lang_cache or lang_cache.startswith(lang_req[:2]):
                        transcript = tr_tmp
                        cache_ok = True
                    else:
                        log.info("Idioma solicitado (%s) difiere de caché (%s): re-transcribiendo...", lang_req, lang_cache)
                except Exception:
                    cache_ok = False
            if cache_ok:
                log.info("Transcripcion en cache: se omite Whisper")
                self._led("whisper", "ok")
            else:
                def _prog_audio(pct: int, txt: str):
                    v = 0.03 + 0.08 * (pct / 100.0)
                    self._prog(v, txt)

                wav_cache = fuente / f"{vid}.wav"
                if video_listo.is_file() and video_listo.stat().st_size > 100_000 and not es_en_vivo:
                    if not wav_cache.is_file() or wav_cache.stat().st_size < 10_000:
                        self._prog(0.08, "1/5 Extrayendo audio del vídeo en caché...")
                        cflags_a = 0x08000000 if sys.platform.startswith("win") else 0
                        subprocess.run(
                            ["ffmpeg", "-v", "error", "-y", "-i", str(video_listo), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_cache)],
                            check=True, capture_output=True, creationflags=cflags_a,
                        )
                    audio = wav_cache
                else:
                    audio = descargar_audio(url, fuente, self.stop, es_en_vivo, dur_acumulada, prog_cb=_prog_audio)
                self._busy("whisper")
                ultimo = [0.0]

                def prog_whisper(p: float) -> None:
                    v = 0.12 + 0.43 * p
                    if v - ultimo[0] >= 0.01:
                        ultimo[0] = v
                        self._prog(v, "2/5 Transcribiendo audio…")
                transcript = transcribir(audio, cfg, self.stop, prog_whisper, pause_check=lambda: self.pausado)
                self._led("whisper", "ok")
            self._check()

            # Resolver ruta de vídeo disponible para análisis visual + picos acústicos
            video_para_caras = None
            if fut_video and fut_video.done():
                try:
                    v_res = fut_video.result(timeout=0)
                    if v_res and Path(v_res).is_file():
                        video_para_caras = Path(v_res)
                except Exception:
                    pass
            if not video_para_caras and video_listo.is_file() and (not fut_video or fut_video.done()):
                video_para_caras = video_listo

            picos_audio = []
            try:
                fuente_audio_analisis = audio if (audio and Path(audio).is_file()) else (video_para_caras or (video_listo if video_listo.is_file() else None))
                if fuente_audio_analisis:
                    from audio_energy import analizar_picos_energia
                    dur_est = float((transcript or {}).get("duration") or dur_acumulada or 0) or None
                    picos_audio = analizar_picos_energia(fuente_audio_analisis, duracion_total=dur_est)
            except Exception as ex_pico:
                log.warning("Análisis de energía acústica omitido: %s", ex_pico)

            # Verificación defensiva: permitir vídeos sin diálogo hablado si hay vídeo o picos de energía analizables
            if not transcript or not transcript.get("segments"):
                dur_fb = float((transcript or {}).get("duration") or dur_acumulada or 0.0)
                if video_para_caras or picos_audio:
                    log.info("Sin diálogo hablado detectado; continuando con análisis visual y de energía acústica.")
                    transcript = {
                        "language": str(getattr(cfg, "idioma", "es") or "es"),
                        "duration": dur_fb,
                        "segments": [],
                    }
                else:
                    log.warning("No se detectó diálogo ni voz en el audio.")
                    self._prog(1.0, "Aviso: No se detectaron diálogos hablados")
                    self._led("whisper", "err")
                    self.q.put(("error", "No se detectó diálogo o voz en este vídeo. Asegúrate de que el vídeo contenga conversaciones o audio audible."))
                    self.q.put(("slot_done", self.slot_id, False))
                    return

            # 3) Detección de momentos virales (transcript + energía acústica + visión por collages)
            self._prog(0.58, "3/5 Analizando momentos virales, visión y energía…")
            self._busy("gemini")
            # Excluir siempre los clips existentes para no generar clips repetidos
            clips_existentes = [c for c in self.bib.listar() if c.get("video_id") == vid]
            if clips_existentes:
                log.info("Vídeo ya registrado previamente: excluyendo %d clips previos para evitar repeticiones", len(clips_existentes))

            meta_analisis = {
                "_cache_dir": str(fuente),
                "_stop_check": self._check,
                "_audio_path": str(audio) if (audio and Path(audio).is_file()) else "",
            }
            clips = analyzer.analizar(
                transcript,
                cfg,
                clips_existentes=clips_existentes,
                picos_audio=picos_audio,
                video_path=video_para_caras,
                meta_resultado=meta_analisis,
            )
            if meta_analisis.get("gemini_error") == "api_key_invalida":
                self._led("gemini", "err")
                self.q.put(("error", "Tu API Key de Gemini fue rechazada por Google (verifica que esté completa y sin espacios en Configuración, o genera una nueva en Google AI Studio). Se usó análisis local temporal."))
            else:
                self._led("gemini", "ok")
            if meta_analisis.get("fallback_usado"):
                self.q.put(("alerta_minimo_clips", {
                    "video_id": vid,
                    "slot_id": self.slot_id,
                    "cumplieron_min_score": meta_analisis.get("cumplieron_min_score", 0),
                    "rescatados": meta_analisis.get("rescatados", []),
                    "total": meta_analisis.get("total", len(clips)),
                    "min_score": meta_analisis.get("min_score", cfg.min_score),
                    "min_garantizados": meta_analisis.get("min_garantizados", getattr(cfg, "min_clips_garantizados", 3)),
                }))
            if not clips:
                if clips_existentes:
                    log.warning("Gemini no encontró más clips nuevos con puntaje ≥ %.1f para %s (ya tiene %d clips). Fin.", cfg.min_score, vid, len(clips_existentes))
                    self._prog(1.0, f"Límite alcanzado ({len(clips_existentes)} clips ya extraídos)")
                    self.q.put(("alerta_video_limite", {
                        "video_id": vid,
                        "url": url,
                        "clips_existentes": len(clips_existentes),
                        "min_score": cfg.min_score,
                        "slot_id": self.slot_id,
                        "es_limite_alcanzado": True
                    }))
                else:
                    log.warning("Gemini no encontró clips nuevos con puntaje ≥ %.1f en %s. Fin.", cfg.min_score, vid)
                    self._prog(1.0, f"Sin momentos virales (Score < {cfg.min_score})")
                    self.q.put(("alerta_video_limite", {
                        "video_id": vid,
                        "url": url,
                        "clips_existentes": 0,
                        "min_score": cfg.min_score,
                        "slot_id": self.slot_id,
                        "es_limite_alcanzado": False
                    }))
                self.q.put(("slot_done", self.slot_id, True))
                return

            self._prog(0.62, "4/5 Terminando descarga de vídeo…")
            video = fut_video.result()  # normalmente ya terminó
            self._check()
            video_registrado = False

            cam_anchor = None
            modo_enc_cfg = str(getattr(cfg, "modo_encuadre", "auto") or "auto").lower()
            if modo_enc_cfg in ("auto", "dinamico", "gamer", "streamer_pro"):
                try:
                    import editor as _ed_mod
                    dur_est_vid = float(transcript.get("duration") or dur_acumulada or 0) or None
                    cam_anchor = _ed_mod.detectar_camara_global_video(video, duracion=dur_est_vid)
                except Exception:
                    cam_anchor = None

            # 4) Render + envío a Discord en paralelo
            disc = discord_bot.Discord(cfg)
            auto = self.autopilot()
            envios = []
            self._busy("ffmpeg")
            corregir = cfg.corregir_gemini
            clips_generados_sesion = 0
            for i, c in enumerate(clips, 1):
                self._check()

                # Comprobación dinámica de límite diario de producción antes de cada clip
                limite_dia = getattr(cfg, "limite_diario_clips", 500)
                pausar_al_limite = getattr(cfg, "pausar_al_limite", True)
                generados_hoy = 0
                try:
                    stats_file = cfg.work_dir / "stats.json"
                    if stats_file.exists():
                        d_st = json.loads(stats_file.read_text(encoding="utf-8"))
                        if d_st.get("fecha") == date.today().isoformat():
                            generados_hoy = d_st.get("generados", 0)
                except Exception:
                    pass

                if limite_dia > 0 and pausar_al_limite and generados_hoy >= limite_dia:
                    restantes_no_hechos = len(clips) - (i - 1)
                    log.warning(
                        "Limite diario de produccion alcanzado (%d/%d clips hoy). "
                        "Generación detenida: se completaron %d clips de este vídeo y quedaron %d pendientes sin procesar.",
                        generados_hoy, limite_dia, clips_generados_sesion, restantes_no_hechos
                    )
                    self.q.put(("alerta_cuota", {
                        "generados": generados_hoy,
                        "limite": limite_dia,
                        "completados_video": clips_generados_sesion,
                        "pendientes_video": restantes_no_hechos,
                        "motivo": "limite_diario_alcanzado"
                    }))
                    break

                self._prog(0.65 + 0.25 * i / len(clips), f"4/5 Editando y encuadrando clip {i}/{len(clips)}…")
                if corregir:  # Gemini escucha el clip y corrige la jerga de los subtítulos (centavos por clip)
                    try:
                        correccion.corregir_clip(video, c, transcript, cfg, job)
                    except PresupuestoAgotado as e:
                        log.warning("%s: se omite la corrección de subtítulos", e)
                        corregir = False
                try:
                    c.anti_content_id = bool(getattr(cfg, "anti_content_id", False))
                    if not getattr(cfg, "subtitulos_activo", True):
                        c.subtitulos_activo = False
                    c.path = renderizar(
                        video, c, transcript, job / "clips", cfg,
                        modo_encuadre=getattr(cfg, "modo_encuadre", "auto"),
                        pipeline=self,
                        cam_anchor=cam_anchor,
                    )
                except Exception:  # aislamiento por clip: se descarta ese y se sigue con el resto
                    log.exception("Clip %s falló al renderizar y se descarta", c.id)
                    continue
                if not video_registrado:
                    self._registrar_video(url, vid, job, transcript, video_path=video)  # registra el álbum cuando ya existe el 1er clip real
                    video_registrado = True
                self.on_clip(c.path, c.title)
                self.stat("generados")
                clips_generados_sesion += 1
                self._registrar(c, url, transcript)
                if disc.listo and not getattr(cfg, "bloquear_subidas", False):
                    envios.append(pool_up.submit(self._enviar_discord, disc, c, auto))
            clips = [c for c in clips if c.path]
            if not clips:
                raise RuntimeError("Todos los clips fallaron al renderizar")
            self._led("ffmpeg", "ok")
            if cfg.limpiar_temporales:  # Libera GBs de audio temporal y residuos .temp/.part conservando vídeo fuente para re-edición
                if audio:
                    audio.unlink(missing_ok=True)
                if video and "cache" not in str(video).lower():
                    video.unlink(missing_ok=True)
                try:
                    from downloader import _limpiar_residuos_descarga
                    _limpiar_residuos_descarga(fuente, incluir_part=True)
                except Exception:
                    pass
                log.info("Temporales de audio y residuos eliminados (vídeo en caché conservado para re-edición)")

            # 5) Aprobación por Discord / Modo YOLO / Encolado automático
            modo_yolo = getattr(cfg, "modo_yolo", False)
            bloquear_subidas = getattr(cfg, "bloquear_subidas", False)
            auto = self.autopilot()

            if bloquear_subidas:
                log.info("Modo Pruebas Activo (BLOQUEAR_SUBIDAS=True): Envío a Discord y redes cancelado. Todos los clips quedan aprobados y guardados localmente.")
                for c in clips:
                    self._estado(c.id, estado="local_pruebas")
                    self.stat("aprobados")
            elif modo_yolo:
                log.info("Modo YOLO activado: omitiendo revisión manual; aprobando todos los clips...")
                for c in clips:
                    self._estado(c.id, estado="aprobado")
                    self.stat("aprobados")
                    if auto:
                        self.encolar(c.id)
            elif disc.listo:
                self._prog(0.92, "5/5 Esperando aprobación en Discord…")
                self._busy("discord")
                pendientes = {c.id: c for c in clips}
                for f in envios:
                    try:
                        f.result()
                    except Exception as e:
                        log.warning("Fallo al enviar vista previa a Discord: %s", e)
                self._led("discord", "ok")
                decisiones = disc.esperar_decisiones(
                    pendientes, self.stop, omitir=lambda cid: self._estado_actual(cid) != "pendiente"
                )
                for cid, d in decisiones.items():
                    if d == "aprobado":
                        self._estado(cid, estado="aprobado")
                        self.stat("aprobados")
                        if auto:
                            self.encolar(cid)
                    elif d == "rechazado":
                        self._estado(cid, estado="rechazado")
                        self.stat("rechazados")
                    elif d == "timeout":
                        if auto:
                            self._estado(cid, estado="aprobado")
                            self.stat("aprobados")
                            self.encolar(cid)
                        else:
                            self._estado(cid, estado="pendiente")
            else:
                log.info("Discord sin configurar y Modo YOLO inactivo: clips registrados como pendientes en biblioteca")
                for c in clips:
                    if auto:
                        self._estado(c.id, estado="aprobado")
                        self.stat("aprobados")
                        self.encolar(c.id)
                    else:
                        self._estado(c.id, estado="pendiente")

            self._prog(1.0, "Completado")
            self.q.put(("slot_done", self.slot_id, True))
            log.info("═══ Trabajo terminado en Slot #%s: %d clips listos en la biblioteca (encolados: %s, yolo: %s)",
                     self.slot_id, len(clips), "Sí" if auto else "No", "Sí" if modo_yolo else "No")

        except Cancelado:
            log.warning("Automatización en Slot #%s detenida por el usuario", self.slot_id)
            self._prog(1.0, "Cancelado")
            self.q.put(("slot_done", self.slot_id, False, "cancelado"))
        except Exception as e_pipe:
            msg_limpio = str(e_pipe)
            es_bloqueo_conocido = any(k in msg_limpio.lower() for k in ("verificación anti-bot", "cookies.txt", "no se puede procesar", "sin diálogo", "espacio en disco"))
            if es_bloqueo_conocido:
                log.warning("Slot #%s detenido: %s", self.slot_id, msg_limpio)
            else:
                log.exception("Error en el pipeline del Slot #%s: %s", self.slot_id, e_pipe)
            self._led(self.actual, "error")
            self._prog(1.0, "Error: YouTube pidió verificación anti-bot" if "anti-bot" in msg_limpio.lower() else f"Error: {msg_limpio[:60]}")
            self.q.put(("error", f"Slot #{self.slot_id}: {msg_limpio[:220]}", self.slot_id))
            self.q.put(("slot_done", self.slot_id, False, f"error: {msg_limpio[:120]}"))
        finally:
            fue_cancelado_usuario = self.stop.is_set()
            exito_final = (not fue_cancelado_usuario) and bool(locals().get("clips"))
            self.stop.set()  # corta cualquier descarga/subida que siga viva
            pool_dl.shutdown(wait=True)
            pool_up.shutdown(wait=True)
            try:
                from hardware import liberar_memoria
                liberar_memoria()
            except Exception:
                pass
            self.q.put(("done", self.slot_id, exito_final))
            if getattr(self, "on_done", None):
                try:
                    self.on_done(exito_final)
                except Exception as ex:
                    log.warning("Error en callback on_done del pipeline: %s", ex)


class Controller:
    """Puente GUI ↔ hilos. La GUI solo llama a estos métodos."""

    def __init__(self, q: queue.Queue):
        self.q = q
        self.cfg = Config()
        # Aplicar parámetros de perfil hardware activo (ej. mantener Whisper cálido en RAM si hay >=8 GB)
        try:
            from hardware import PERFILES_CAPACIDAD, obtener_info_ram
            p_id = getattr(self.cfg, "perfil_hardware", "auto") or "auto"
            if p_id == "auto" or p_id not in PERFILES_CAPACIDAD:
                p_id = (obtener_info_ram() or {}).get("perfil_recomendado") or "estandar_8gb"
            perfil = PERFILES_CAPACIDAD.get(p_id)
            if perfil:
                if "LIBERAR_MEMORIA_WHISPER" not in os.environ:
                    self.cfg.liberar_memoria_whisper = bool(perfil.get("liberar_memoria_whisper", False))
                if "WHISPER_BEAM_SIZE" not in os.environ:
                    self.cfg.whisper_beam_size = int(perfil.get("whisper_beam_size", 1))
                if "MAX_HILOS_FFMPEG" not in os.environ and not getattr(self.cfg, "max_hilos_ffmpeg", 0):
                    self.cfg.max_hilos_ffmpeg = int(perfil.get("max_hilos_ffmpeg", 0))
        except Exception:
            pass
        self.stop = threading.Event()
        self._slots_activos: dict[int | str, dict] = {}
        self._slots_lock = threading.RLock()
        self._hilo_fuego: threading.Thread | None = None
        self.autopilot = self.cfg.piloto_auto
        self.ultimo_clip: Path | None = None
        self.bib = Biblioteca(self.cfg.work_dir)
        self._lock = threading.Lock()
        self._consulta = 0
        self.stats = self._cargar_stats()
        GASTO.configurar(self.cfg.work_dir, self.cfg.presupuesto_usd, lambda e: self.q.put(("gasto", e)), plan=getattr(self.cfg, "plan_gemini", "gratis"))
        self._info_cache: dict[str, dict] = {}
        self.cola_pausada = self.cfg.cola_pausada
        self.cola_videos_pausada: bool = False
        self.cola_videos: list[dict] = []
        self._video_actual_cola: dict | None = None
        self._cola_lock = threading.RLock()
        self._cola_json_previo = ""
        self._cargar_cola_videos()
        if not (getattr(self.cfg, "modo_generador", True) or getattr(self.cfg, "bloquear_subidas", True)):
            for e in self.bib.listar():  # si la app se cerró en pleno envío, no se reintenta solo (podría duplicar)
                if e.get("estado") == "publicando":
                    self.bib.actualizar(e["id"], estado="error", error="Se interrumpió mientras publicaba: revisa si salió en las redes")
            threading.Thread(target=self._scheduler, daemon=True, name="cola-publicacion").start()
        threading.Thread(target=self.enriquecer_videos, daemon=True, name="enriquecer").start()

    @property
    def work_dir(self) -> Path:
        return Path(self.cfg.work_dir)

    @property
    def hilo(self) -> threading.Thread | None:
        """Retrocompatibilidad: devuelve un hilo de slot activo si existe."""
        with self._slots_lock:
            for s in self._slots_activos.values():
                h = s.get("hilo")
                if h and h.is_alive():
                    return h
        if self._hilo_fuego and self._hilo_fuego.is_alive():
            return self._hilo_fuego
        return None

    @hilo.setter
    def hilo(self, valor: threading.Thread | None) -> None:
        self._hilo_fuego = valor

    @property
    def activo(self) -> bool:
        """Indica si hay al menos un slot de vídeo en ejecución activa."""
        with self._slots_lock:
            return any(s.get("hilo") and s["hilo"].is_alive() for s in self._slots_activos.values())

    # ── Ejecución de Slots Concurrentes ──
    def iniciar(self, url: str, mas_clips: bool = False, opciones: dict | None = None, slot_id: int | str | None = None) -> bool:
        from security.manager import LICENSE_MANAGER
        if not LICENSE_MANAGER.is_valid():
            log.warning("Intento de iniciar procesamiento sin licencia válida.")
            return False

        if isinstance(mas_clips, dict) and opciones is None:
            opciones = mas_clips
            mas_clips = bool(opciones.get("permitir_extra", False))

        if slot_id is None and opciones and "slot_id" in opciones:
            slot_id = opciones["slot_id"]
        if slot_id is None:
            slot_id = 1
        try:
            slot_id = int(slot_id)
        except Exception:
            pass

        with self._slots_lock:
            # Limpiar slots ya terminados y contar cuántos están corriendo realmente
            activos_otros = 0
            for sid_ex, sl_ex in list(self._slots_activos.items()):
                h_ex = sl_ex.get("hilo") if sl_ex else None
                st_ex = sl_ex.get("stop") if sl_ex else None
                if h_ex and h_ex.is_alive():
                    if sid_ex != slot_id and not (st_ex and st_ex.is_set()):
                        activos_otros += 1
                else:
                    if sid_ex != slot_id:
                        self._slots_activos.pop(sid_ex, None)

            limite_v = int(getattr(self.cfg, "slots_videos_activos", 0) or 0)
            limite_s = int(getattr(self.cfg, "slots_streams_activos", 0) or 0)
            if limite_v <= 0 and limite_s <= 0:
                limite_v = 1  # fallback seguro si aún no se inicializó tabla elástica
            if activos_otros >= limite_v:
                log.warning("Límite de slots de vídeo alcanzado (%d/%d activos). Rechazando inicio simultáneo en Slot #%s.",
                            activos_otros, limite_v, slot_id)
                return False

            slot_actual = self._slots_activos.get(slot_id)
            if slot_actual and slot_actual.get("hilo") and slot_actual["hilo"].is_alive():
                stop_ev = slot_actual.get("stop")
                if stop_ev and stop_ev.is_set():
                    slot_actual["hilo"].join(timeout=1.5)
                if slot_actual.get("hilo") and slot_actual["hilo"].is_alive():
                    if stop_ev and stop_ev.is_set():
                        # Hilo cancelado por el usuario pero atascado en una etapa no interrumpible (descarga/Whisper):
                        # se desacopla para liberar el slot; su cierre tardío ya no toca al trabajo nuevo.
                        log.warning("Slot #%s tenía un trabajo cancelado atascado: se libera el slot (el hilo viejo terminará solo)", slot_id)
                        try:
                            pipe_v = slot_actual.get("pipe")
                            if pipe_v is not None:
                                with pipe_v._proc_lock:
                                    if pipe_v.subproceso_actual and pipe_v.subproceso_actual.poll() is None:
                                        pipe_v.subproceso_actual.kill()
                        except Exception:
                            pass
                        self._slots_activos.pop(slot_id, None)
                    else:
                        log.warning("Slot #%s ya está ocupado y en ejecución (url: %s)", slot_id, slot_actual.get("url"))
                        return False

        self.cola_videos_pausada = False
        self.stop.clear()

        cfg = self.cfg
        auto_encolar = True

        if opciones:
            import copy
            cfg = copy.copy(self.cfg)
            if "min_score" in opciones or "score_min" in opciones:
                cfg.min_score = float(opciones.get("min_score", opciones.get("score_min", getattr(self.cfg, "min_score", 7.5))))
            if "min_clips_garantizados" in opciones or "min_clips" in opciones:
                try:
                    def_mg = getattr(self.cfg, "min_clips_garantizados", 1)
                    raw_mg = opciones.get("min_clips_garantizados", opciones.get("min_clips", def_mg))
                    cfg.min_clips_garantizados = max(0, int(raw_mg if raw_mg is not None else def_mg))
                except (TypeError, ValueError):
                    pass
            if "max_clips" in opciones:
                cfg.max_clips = int(opciones["max_clips"])
            if "analisis_ventana_min" in opciones or "ventana_min" in opciones:
                cfg.analisis_ventana_min = int(opciones.get("analisis_ventana_min", opciones.get("ventana_min", 15)))
            if "clip_min_s" in opciones or "dur_min" in opciones:
                cfg.clip_min_s = int(opciones.get("clip_min_s", opciones.get("dur_min", 20)))
            if "clip_max_s" in opciones or "dur_max" in opciones:
                cfg.clip_max_s = int(opciones.get("clip_max_s", opciones.get("dur_max", 75)))
            if "modo_encuadre" in opciones and opciones["modo_encuadre"]:
                cfg.modo_encuadre = str(opciones["modo_encuadre"])
            if "modo_directo" in opciones and opciones["modo_directo"] is not None:
                cfg.modo_directo = str(opciones["modo_directo"]).strip().lower() or "general"
            if "idioma" in opciones and opciones["idioma"]:
                id_v = str(opciones["idioma"]).strip().lower()
                if id_v != "default":
                    cfg.idioma = "auto" if id_v in ("auto", "detect", "detectar") else ("en" if id_v.startswith("en") else "es")
            if "criterio_ia" in opciones and opciones["criterio_ia"] is not None:
                cfg.criterio_ia = str(opciones["criterio_ia"]).strip()
            if "glosario" in opciones and opciones["glosario"]:
                cfg.glosario = str(opciones["glosario"]).strip()
            if "contexto" in opciones and opciones["contexto"]:
                cfg.contexto = str(opciones["contexto"]).strip()
            if "sub_plantilla" in opciones and opciones["sub_plantilla"]:
                cfg.sub_plantilla = str(opciones["sub_plantilla"])
            if "sub_emojis" in opciones:
                cfg.sub_emojis = bool(opciones["sub_emojis"])
            if "subtitulos" in opciones:
                cfg.subtitulos_activo = bool(opciones["subtitulos"])
            if "split_screen" in opciones:
                cfg.split_screen = bool(opciones["split_screen"])
            if "titulo_pantalla" in opciones:
                cfg.titulo_pantalla = bool(opciones["titulo_pantalla"])
            if "corregir_gemini" in opciones:
                cfg.corregir_gemini = bool(opciones["corregir_gemini"])
            if "anti_content_id" in opciones:
                cfg.anti_content_id = bool(opciones["anti_content_id"])
            if "publicar_cada_min" in opciones:
                cfg.publicar_cada_min = int(opciones["publicar_cada_min"])
                self.cfg.publicar_cada_min = cfg.publicar_cada_min
            if "subida_automatica" in opciones:
                auto_encolar = bool(opciones["subida_automatica"])
            if "modo_yolo" in opciones:
                cfg.modo_yolo = bool(opciones["modo_yolo"])
            if "modo_reality" in opciones:
                cfg.modo_reality = bool(opciones["modo_reality"])
            if "calidad" in opciones and opciones["calidad"]:
                cfg.download_calidad = str(opciones["calidad"]).strip().lower()
            if "pub_youtube" in opciones:
                cfg.pub_youtube = bool(opciones["pub_youtube"])
                self.cfg.pub_youtube = cfg.pub_youtube
            if "pub_instagram" in opciones:
                cfg.pub_instagram = bool(opciones["pub_instagram"])
                self.cfg.pub_instagram = cfg.pub_instagram
            if "pub_facebook" in opciones:
                cfg.pub_facebook = bool(opciones["pub_facebook"])
                self.cfg.pub_facebook = cfg.pub_facebook
            if "bloquear_subidas" in opciones:
                cfg.bloquear_subidas = bool(opciones["bloquear_subidas"])
                self.cfg.bloquear_subidas = cfg.bloquear_subidas
            if "tramos_tiempo" in opciones and opciones["tramos_tiempo"]:
                tramos_limpios = []
                for tr in opciones["tramos_tiempo"]:
                    try:
                        t_ini = float(tr[0] if isinstance(tr, (list, tuple)) else tr.get("inicio", 0))
                        t_fin = float(tr[1] if isinstance(tr, (list, tuple)) else tr.get("fin", 0))
                        if t_fin > t_ini:
                            tramos_limpios.append((t_ini, t_fin))
                    except (ValueError, TypeError, IndexError):
                        continue
                cfg.tramos_tiempo = tramos_limpios
                if tramos_limpios:
                    log.info("Configurados %d tramos de tiempo especificos para este video: %s", len(tramos_limpios), tramos_limpios)
            else:
                cfg.tramos_tiempo = []
            if getattr(cfg, "bloquear_subidas", False):
                auto_encolar = False
            log.info("Iniciando Slot #%s con score_min=%.1f, max_clips=%d, ventana=%d min, subida_auto=%s, yolo=%s",
                     slot_id, cfg.min_score, cfg.max_clips, cfg.analisis_ventana_min, auto_encolar, cfg.modo_yolo)

        slot_stop = threading.Event()
        slot_pause = threading.Event()

        def _on_slot_done(exito: bool):
            self.on_pipeline_done(slot_id, exito, token=slot_stop)

        pipe = Pipeline(cfg, self.q, slot_stop, lambda: auto_encolar, self._nuevo_clip, self.sumar_stat,
                        self.bib, self.encolar, self.info_para, on_done=_on_slot_done,
                        slot_id=slot_id, pause_event=slot_pause)

        hilo = threading.Thread(target=pipe.run, args=(url, mas_clips), name=f"pipeline-slot-{slot_id}", daemon=True)

        with self._slots_lock:
            self._slots_activos[slot_id] = {
                "hilo": hilo,
                "pipe": pipe,
                "stop": slot_stop,
                "pause": slot_pause,
                "url": url,
                "opciones": opciones or {},
                "pausado": False,
            }

        hilo.start()
        log.info("Pipeline iniciado exitosamente en Slot #%s para: %s", slot_id, url)
        return True

    def on_pipeline_done(self, slot_id: int | str, exito: bool, token=None) -> None:
        """Callback ejecutado al culminar un trabajo de pipeline en un slot específico.
        `token` es el Event de parada del trabajo: si el slot ya fue reasignado a otro trabajo, el cierre tardío se ignora."""
        with self._slots_lock:
            actual = self._slots_activos.get(slot_id)
            if token is not None and actual is not None and actual.get("stop") is not token:
                log.info("Cierre tardío del slot #%s ignorado (ya hay un trabajo nuevo).", slot_id)
                return
            slot_info = self._slots_activos.pop(slot_id, None)
            fue_cancelado = (not exito) and (slot_info["stop"].is_set() if slot_info else (token.is_set() if token is not None else False))

        with self._cola_lock:
            if self._video_actual_cola:
                if exito:
                    self._video_actual_cola["estado"] = "completado"
                elif fue_cancelado:
                    self._video_actual_cola["estado"] = "cancelado"
                else:
                    self._video_actual_cola["estado"] = "error"
                self._video_actual_cola = None
                self.q.put(("cola_videos", self.listar_cola_videos()))

        def _avanzar():
            time.sleep(1.2)
            try:
                from hardware import liberar_memoria
                liberar_memoria()
            except Exception:
                pass
            if not getattr(self, "cola_videos_pausada", False) and not self.stop.is_set():
                self._procesar_siguiente_cola()

        threading.Thread(target=_avanzar, daemon=True, name=f"siguiente-cola-s{slot_id}").start()

    def _archivo_cola_videos(self) -> Path:
        return Path(self.cfg.work_dir) / "cola_videos.json"

    def _cargar_cola_videos(self) -> None:
        """Restaura la cola de vídeos tras reiniciar. Lo que estaba 'procesando' se vuelve 'pendiente' (se retoma desde la caché)."""
        try:
            arch = self._archivo_cola_videos()
            if not arch.is_file():
                return
            datos = json.loads(arch.read_text(encoding="utf-8"))
            items = [it for it in datos.get("items", []) if isinstance(it, dict) and it.get("url") and it.get("id")]
            for it in items:
                if it.get("estado") == "procesando":
                    it["estado"] = "pendiente"
                    it["interrumpido"] = True
            self.cola_videos = items
            self.cola_videos_pausada = True  # tras reiniciar no arranca sola: el usuario decide con 'Reanudar'
            if items:
                log.info("Cola de vídeos restaurada: %d elemento(s). Pulsa Reanudar para continuar.", len(items))
        except Exception as e:
            log.warning("No se pudo restaurar la cola de vídeos: %s", e)

    def _persistir_cola_videos(self, items: list[dict], pausada: bool) -> None:
        try:
            txt = json.dumps({"items": items, "pausada": pausada}, ensure_ascii=False, default=str)
            if txt == self._cola_json_previo:
                return
            self._cola_json_previo = txt
            arch = self._archivo_cola_videos()
            arch.parent.mkdir(parents=True, exist_ok=True)
            tmp = arch.with_suffix(".tmp")
            tmp.write_text(txt, encoding="utf-8")
            os.replace(tmp, arch)  # escritura atómica
        except Exception as e:
            log.warning("No se pudo guardar la cola de vídeos: %s", e)

    def listar_cola_videos(self) -> dict:
        with self._cola_lock:
            items = [dict(it) for it in self.cola_videos]
            pausada = getattr(self, "cola_videos_pausada", False)
            self._persistir_cola_videos(items, pausada)  # toda modificación de la cola emite este listado
            return {"items": items, "pausada": pausada}

    def _recalcular_tiempos_cola_videos(self) -> None:
        """Recalcula horas estimadas de inicio y fin para los vídeos pendientes en la cola."""
        cursor = time.time()
        for it in self.cola_videos:
            dur = it.get("duracion") or 600
            estimado_s = max(180, int(dur * 0.45))
            if it.get("estado") == "procesando":
                cursor += estimado_s
            elif it.get("estado") == "pendiente":
                it["inicio_estimado"] = time.strftime("%H:%M", time.localtime(cursor))
                cursor += estimado_s
                it["fin_estimado"] = time.strftime("%H:%M", time.localtime(cursor))

    def pausar_cola_videos(self, pausar: bool) -> dict:
        """Pausa o reanuda la cola de vídeos. Al reanudar recalcula los tiempos proyectados."""
        with self._cola_lock:
            self.cola_videos_pausada = pausar
            if pausar:
                log.info("Cola de procesamiento de videos PAUSADA por el usuario.")
            else:
                log.info("Cola de procesamiento de videos REANUDADA: recalculando tiempos...")
                self._recalcular_tiempos_cola_videos()
                try:
                    self.reacomodar_cola()
                except Exception:
                    pass

            self.q.put(("cola_videos", self.listar_cola_videos()))

        if not pausar:
            if not self.hilo or not self.hilo.is_alive():
                self._procesar_siguiente_cola()

        return {"ok": True, "pausada": self.cola_videos_pausada}

    def agregar_video_cola(self, url: str, opciones: dict | None = None, mas_clips: bool = False, forzar: bool = False) -> dict:
        url = (url or "").strip()
        if not url:
            return {"ok": False, "error": "Debes ingresar una URL válida o seleccionar un archivo."}

        from downloader import obtener_id, info_video
        try:
            vid = obtener_id(url)
        except Exception:
            vid = "vid_" + str(abs(hash(url)))[:10]

        with self._cola_lock:
            # 0. Saneamiento: si el hilo no está vivo, limpiar estados zombis 'procesando'
            if not self.hilo or not self.hilo.is_alive():
                for it in self.cola_videos:
                    if it.get("estado") == "procesando":
                        it["estado"] = "cancelado"
                if self._video_actual_cola and self._video_actual_cola.get("estado") == "procesando":
                    self._video_actual_cola = None

            # 1. Comprobar si ya está en la cola pendiente o procesándose
            item_existente = next((it for it in self.cola_videos if (it["id"] == vid or it.get("url") == url)), None)
            if item_existente:
                estado_actual = item_existente.get("estado")
                hilo_activo = bool(self.hilo and self.hilo.is_alive() and not self.stop.is_set())

                if estado_actual == "procesando" and hilo_activo and not forzar:
                    return {
                        "ok": False,
                        "codigo": "DUPLICADO_COLA",
                        "error": "Este vídeo ya se está procesando actualmente.",
                        "item": item_existente
                    }
                elif estado_actual == "pendiente" and not forzar:
                    return {
                        "ok": False,
                        "codigo": "DUPLICADO_COLA",
                        "error": "Este vídeo ya se encuentra en espera en la cola.",
                        "item": item_existente
                    }
                else:
                    # Cancelado, terminado, error o forzado: remover la entrada anterior para re-encolar fresco
                    self.cola_videos = [it for it in self.cola_videos if not (it["id"] == vid or it.get("url") == url)]

            # Despausar la cola si fue detenida previamente y limpiar bandera de parada
            self.cola_videos_pausada = False
            self.stop.clear()

            # 2. Comprobar si ya existe en la biblioteca histórica (evitar duplicados accidentales)
            bib_data = self.bib._leer()
            videos_bib = bib_data.get("videos", {})
            v_encontrado_key = vid if vid in videos_bib else next((k for k, v in videos_bib.items() if v.get("url") == url), None)
            if v_encontrado_key:
                # Si el vídeo ya existe en la biblioteca, permitimos procesarlo para sumar nuevos clips
                # Activamos automáticamente mas_clips=True para excluir los clips existentes y evitar repeticiones
                mas_clips = True
                clips_existentes = len([c for c in bib_data.get("clips", []) if c.get("video_id") == v_encontrado_key])
                log.info("Vídeo registrado en biblioteca (%s). Encolando en modo 'más clips' (%d clips previos serán excluidos)",
                         v_encontrado_key, clips_existentes)

            # Obtener datos de presentación rápida (inmediato desde caché para no congelar la UI)
            meta = dict(self._info_cache.get(url, {}))

            item = {
                "id": vid,
                "url": url,
                "titulo": meta.get("titulo") or vid,
                "canal": meta.get("canal") or "YouTube / Local",
                "duracion": meta.get("duracion") or 0,
                "miniatura": meta.get("miniatura") or "",
                "en_vivo": bool(meta.get("en_vivo")),
                "estado": "pendiente",
                "opciones": opciones or {},
                "mas_clips": mas_clips,
                "fecha": time.strftime("%H:%M:%S")
            }
            self.cola_videos.append(item)
            self._recalcular_tiempos_cola_videos()
            self.q.put(("cola_videos", self.listar_cola_videos()))

            # Enriquecer miniatura/título en segundo plano si no estaban en caché
            if not meta.get("titulo"):
                def _enriquecer_item(it_ref, u):
                    try:
                        m = self.info_para(u)
                        with self._cola_lock:
                            it_ref["titulo"] = m.get("titulo") or it_ref["titulo"]
                            it_ref["canal"] = m.get("canal") or it_ref["canal"]
                            it_ref["duracion"] = m.get("duracion") or it_ref["duracion"]
                            it_ref["miniatura"] = m.get("miniatura") or it_ref["miniatura"]
                            it_ref["en_vivo"] = bool(m.get("en_vivo"))
                            self._recalcular_tiempos_cola_videos()
                            self.q.put(("cola_videos", self.listar_cola_videos()))
                    except Exception:
                        pass
                threading.Thread(target=_enriquecer_item, args=(item, url), daemon=True, name="enrich-item").start()

        # Si no hay ningún proceso activo y la cola no está pausada, arranca el primer elemento
        if not getattr(self, "cola_videos_pausada", False):
            if not self.hilo or not self.hilo.is_alive():
                self._procesar_siguiente_cola()

        return {"ok": True, "item": item, "posicion": len(self.cola_videos)}

    def quitar_video_cola(self, vid: str) -> bool:
        with self._cola_lock:
            orig = len(self.cola_videos)
            self.cola_videos = [it for it in self.cola_videos if it["id"] != vid]
            if len(self.cola_videos) != orig:
                self._recalcular_tiempos_cola_videos()
                self.q.put(("cola_videos", self.listar_cola_videos()))
                return True
            return False

    def limpiar_cola_videos(self) -> bool:
        with self._cola_lock:
            # Conservar solo el que está en proceso ACTIVO (si el hilo vive y no fue cancelado)
            if self.hilo and self.hilo.is_alive() and not self.stop.is_set():
                self.cola_videos = [it for it in self.cola_videos if it.get("estado") == "procesando"]
            else:
                self.cola_videos = []
                self._video_actual_cola = None
            self._recalcular_tiempos_cola_videos()
            self.q.put(("cola_videos", self.listar_cola_videos()))
            return True

    def _procesar_siguiente_cola(self) -> bool:
        with self._cola_lock:
            if getattr(self, "cola_videos_pausada", False):
                log.info("Cola de procesamiento en pausa. Pulsa 'Reanudar' para continuar.")
                return False
            if self.hilo and self.hilo.is_alive():
                return False

            # COMPROBACIÓN DE LÍMITE DIARIO DE PRODUCCIÓN (VENTANA 24H)
            limite = getattr(self.cfg, "limite_diario_clips", 500)
            pausar_al_limite = getattr(self.cfg, "pausar_al_limite", True)
            generados_hoy = self.stats.get("generados", 0)
            if limite > 0 and pausar_al_limite and generados_hoy >= limite:
                self.cola_videos_pausada = True
                log.warning("Limite diario de produccion alcanzado (%d/%d clips hoy). Cola pausada preventivamente.", generados_hoy, limite)
                self.q.put(("cola_videos", self.listar_cola_videos()))
                self.q.put(("alerta_cuota", {"generados": generados_hoy, "limite": limite}))
                return False

            pendiente = next((it for it in self.cola_videos if it["estado"] == "pendiente"), None)
            if not pendiente:
                self._video_actual_cola = None
                return False
            pendiente["estado"] = "procesando"
            self._video_actual_cola = pendiente
            self._recalcular_tiempos_cola_videos()
            self.q.put(("cola_videos", self.listar_cola_videos()))

        log.info("Iniciando video de la cola: %s (%s)", pendiente["titulo"], pendiente["url"])
        ok = self.iniciar(pendiente["url"], mas_clips=pendiente.get("mas_clips", False), opciones=pendiente.get("opciones"))
        if not ok:
            with self._cola_lock:
                if self._video_actual_cola:
                    self._video_actual_cola["estado"] = "error"
                    self._video_actual_cola = None
                    self.q.put(("cola_videos", self.listar_cola_videos()))
        return ok

    def clip_fuego_directo(self, url: str, duracion_s: int = 60) -> bool:
        """Corta y procesa inmediatamente los últimos segundos del directo en emisión."""
        if self.hilo and self.hilo.is_alive():
            return False
        self.stop.clear()

        def tarea():
            from downloader import capturar_flash_directo, obtener_id
            from editor import renderizar
            from transcriber import transcribir
            import analyzer
            cfg = self.cfg
            cflags = 0x08000000 if sys.platform.startswith("win") else 0
            try:
                self.q.put(("progreso", 0.10, "Capturando fragmento del directo..."))
                job = cfg.work_dir / time.strftime("fuego_%Y%m%d_%H%M%S")
                job.mkdir(parents=True, exist_ok=True)
                
                vid = obtener_id(url)
                self.vid = vid

                video_fragmento = capturar_flash_directo(url, job, duracion_s)
                
                # Extraer audio WAV para transcribir
                self.q.put(("progreso", 0.35, "Transcribiendo audio (Whisper)..."))
                wav_path = job / "audio.wav"
                cmd = ["ffmpeg", "-y", "-i", str(video_fragmento), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path)]
                subprocess.run(cmd, check=True, capture_output=True, creationflags=cflags)

                transcript = transcribir(wav_path, cfg, self.stop, lambda p: None)

                # Determinar gancho con Gemini (audio + visión por collage + energía)
                self.q.put(("progreso", 0.65, "Analizando gancho, visión y viralidad..."))
                picos_fuego = []
                try:
                    from audio_energy import analizar_picos_energia
                    picos_fuego = analizar_picos_energia(wav_path, duracion_total=float(transcript.get("duration") or duracion_s))
                except Exception:
                    pass
                clips = analyzer.analizar(
                    transcript,
                    cfg,
                    picos_audio=picos_fuego,
                    video_path=video_fragmento,
                    meta_resultado={"_audio_path": str(wav_path)},
                )
                dur_real = float(transcript.get("duration") or duracion_s)
                if not clips:
                    clips = [analyzer.Clip(
                        0.0, dur_real, 9.2, "Momento Fuego del Directo", "Momento en Vivo", "Captura rápida en directo",
                        titulo_pantalla="EN DIRECTO", descripcion="Capturado en vivo al momento de la transmisión.",
                        hashtags=["#EnVivo", "#Directo", "#Exclusiva", "#Viral"]
                    )]

                c = clips[0]
                self.q.put(("progreso", 0.85, "Renderizando clip 9:16..."))
                c.path = renderizar(video_fragmento, c, transcript, job / "clips", cfg)
                self.sumar_stat("generados")
                self.sumar_stat("favoritos")
                
                pipe = Pipeline(self.cfg, self.q, self.stop, lambda: False, self._nuevo_clip, self.sumar_stat, self.bib, self.encolar, self.info_para)
                pipe.vid = vid
                pipe._registrar_video(url, vid, job, transcript, video_path=video_fragmento)
                pipe._registrar(c, url, transcript)
                
                self.q.put(("progreso", 1.0, "Completado"))
                log.info("Clip de momento fuego generado: %s", c.path.name)
            except Exception as e:
                log.error("Error en clip_fuego_directo: %s", e, exc_info=True)
                self.q.put(("progreso", 0.0, f"Error: {e}"))

        h_fuego = threading.Thread(target=tarea, daemon=True, name="clip-fuego")
        self.hilo = h_fuego
        h_fuego.start()
        return True

    def consultar_url(self, url: str) -> None:
        """Vista previa del vídeo (miniatura, título, duración). Corre en hilo; ignora respuestas viejas."""
        self._consulta += 1
        mia = self._consulta

        def tarea():
            try:
                from downloader import info_video
                info = info_video(url)
                try:
                    import requests
                    if info.get("miniatura"):
                        _r_th = requests.get(info["miniatura"], timeout=10)
                        info["thumb_bytes"] = _r_th.content if (_r_th.ok and len(_r_th.content) > 200) else b""
                    else:
                        info["thumb_bytes"] = b""
                except Exception:
                    info["thumb_bytes"] = b""
                info["en_cache"] = (self.cfg.work_dir / "cache" / info["id"] / "transcript.json").exists()
                self._info_cache[url] = info
            except Exception as ex:
                info = {"error": str(ex).splitlines()[0][:160] if str(ex) else "enlace no válido"}
            if mia == self._consulta:  # si el usuario pegó otro enlace entre tanto, se descarta
                self.q.put(("preview", info))
        threading.Thread(target=tarea, daemon=True, name="preview").start()

    def info_para(self, url: str) -> dict:
        """Metadatos del vídeo: los de la vista previa si ya existen; si no, los consulta."""
        cached = self._info_cache.get(url)
        if cached and cached.get("thumb_bytes"):
            return cached
        from downloader import info_video
        info = info_video(url)
        try:
            import requests
            if info.get("miniatura"):
                _r_th = requests.get(info["miniatura"], timeout=10)
                info["thumb_bytes"] = _r_th.content if (_r_th.ok and len(_r_th.content) > 200) else b""
            else:
                info["thumb_bytes"] = b""
        except Exception:
            info["thumb_bytes"] = b""
        self._info_cache[url] = info
        return info

    def enriquecer_videos(self) -> None:
        """Vídeos migrados del formato anterior no tienen título ni miniatura: se completan solos, en segundo plano."""
        try:
            pendientes = self.bib.pendientes_info()
            if not pendientes:
                return
            time.sleep(5)
            cambios = False
            for v in pendientes[:15]:
                try:
                    info = self.info_para(v["url"])
                    self.bib.guardar_video({"id": v["id"], "titulo": info["titulo"], "canal": info["canal"],
                                            "duracion": info["duracion"], "pendiente_info": False,
                                            "avatar": info.get("avatar") or f"https://avatar.vercel.sh/{urllib.parse.quote(info.get('canal') or 'Canal')}.png",
                                            "miniatura": guardar_miniatura(info.get("thumb_bytes"), self.bib.thumbs / f"v_{v['id']}.jpg")})
                    cambios = True
                except Exception:
                    self.bib.guardar_video({"id": v["id"], "pendiente_info": False})  # no reintentar siempre
            if cambios:
                self.q.put(("biblioteca",))
        except Exception:
            log.debug("enriquecer_videos", exc_info=True)

    def biblioteca_videos(self) -> list[dict]:
        return self.bib.videos_con_clips()

    def quitar_video(self, vid: str) -> None:
        self.bib.quitar_video(vid)
        self.q.put(("biblioteca",))

    def aprobar_video(self, vid: str) -> None:
        """Aprueba todos los clips pendientes de un vídeo: entran a la cola, los de mayor puntaje primero."""
        v = next((x for x in self.bib.videos_con_clips() if x["id"] == vid), None)
        for c in sorted((c for c in (v or {}).get("clips", []) if c.get("estado") in ("pendiente", "error")),
                        key=lambda c: -float(c.get("score", 0))):
            self.encolar(c["id"])

    def detener(self, slot_id: int | str | None = None) -> None:
        if slot_id is not None:
            try:
                slot_id = int(slot_id)
            except Exception:
                pass
            with self._slots_lock:
                slot_info = self._slots_activos.get(slot_id)
                if slot_info:
                    slot_info["stop"].set()
                    pipe = slot_info.get("pipe")
                    if pipe:
                        pipe.set_pausado(False)
                        with pipe._proc_lock:
                            if pipe.subproceso_actual:
                                try:
                                    pipe.subproceso_actual.terminate()
                                except Exception:
                                    pass
                    log.info("Cancelado proceso individual en Slot #%s", slot_id)
                    self.q.put(("slot_done", slot_id, False))
            return

        self.stop.set()
        with self._slots_lock:
            for s_id, s_info in list(self._slots_activos.items()):
                s_info["stop"].set()
                pipe = s_info.get("pipe")
                if pipe:
                    pipe.set_pausado(False)
                    with pipe._proc_lock:
                        if pipe.subproceso_actual:
                            try:
                                pipe.subproceso_actual.terminate()
                            except Exception:
                                pass
                self.q.put(("slot_done", s_id, False))

        with self._cola_lock:
            self.cola_videos_pausada = True
            if self._video_actual_cola:
                self._video_actual_cola["estado"] = "cancelado"
                self._video_actual_cola = None
            for it in self.cola_videos:
                if it.get("estado") in ("procesando", "pendiente"):
                    it["estado"] = "cancelado"
            self._recalcular_tiempos_cola_videos()
            self.q.put(("cola_videos", self.listar_cola_videos()))
            self.q.put(("pipeline_activo", False))
            self.q.put(("progreso", 0.0, "Procesos cancelados por el usuario", 0))

    def pausar(self, slot_id: int | str = 1, pausar: bool = True) -> dict:
        """Pausa o reanuda un slot de vídeo congelando su estado exacto sin perder progreso."""
        try:
            slot_id = int(slot_id)
        except Exception:
            pass
        with self._slots_lock:
            slot_info = self._slots_activos.get(slot_id)
            if not slot_info:
                return {"ok": False, "error": f"Slot #{slot_id} no está en ejecución"}
            slot_info["pausado"] = pausar
            pipe = slot_info.get("pipe")
            if pipe:
                pipe.set_pausado(pausar)
            self.q.put(("slot_pausado", slot_id, pausar))
            log.info("Slot #%s %s con éxito", slot_id, "PAUSADO" if pausar else "REANUDADO")
            return {"ok": True, "slot_id": slot_id, "pausado": pausar}

    def _nuevo_clip(self, ruta: Path, titulo: str = "") -> None:
        self.ultimo_clip = ruta
        self.q.put(("clip", str(ruta), titulo))

    def previsualizar(self, ruta: str | None = None) -> None:
        destino = Path(ruta) if ruta else self.ultimo_clip
        if not destino or not destino.exists():
            log.warning("Aún no hay clips para previsualizar")
            return
        ruta = str(destino.resolve())
        if sys.platform.startswith("win"):
            os.startfile(ruta)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", ruta])

    # ── Biblioteca de clips ──
    def biblioteca_listar(self) -> list[dict]:
        return self.bib.listar()

    def biblioteca_actualizar(self, clip_id: str, **campos) -> None:
        self.bib.actualizar(clip_id, **campos)

    def biblioteca_quitar(self, clip_id: str) -> None:
        self.bib.quitar(clip_id)

    def regenerar(self, clip_id: str, instruccion: str) -> None:
        """Nuevo título y descripción con Gemini (en hilo). No cambia el vídeo: el título quemado queda como está."""
        entrada = next((e for e in self.bib.listar() if e["id"] == clip_id), None)
        if not entrada:
            return

        def tarea():
            try:
                log.info("Regenerando título y descripción del clip %s…", clip_id)
                nuevo = analyzer.regenerar(entrada, instruccion, self.cfg)
                self.bib.actualizar(clip_id, **nuevo)
                log.info("Nuevo título: %s", nuevo["titulo"])
            except Exception as e:
                log.error("No se pudo regenerar: %s", e)
            self.q.put(("biblioteca",))
        threading.Thread(target=tarea, daemon=True, name="regenerar").start()

    def probar_discord(self) -> None:
        def tarea():
            import discord_bot
            ok, msg = discord_bot.probar(self.cfg)
            (log.info if ok else log.error)("Discord: %s", msg)
            self.q.put(("led", "discord", "ok" if ok else "error"))
        threading.Thread(target=tarea, daemon=True, name="tg-test").start()

    # ── Cola de publicación (espaciada) ──
    def encolar(self, clip_id: str, ahora: bool = False) -> None:
        """Aprueba un clip y lo programa: 1 cada `publicar_cada_min` minutos (o ya mismo con ahora=True)."""
        with self._lock:
            entradas = self.bib.listar()
            ult = max([e.get("programado", 0) for e in entradas if e.get("estado") in ("en_cola", "publicado")] + [0])
            ahora_ts = time.time()
            prog = ahora_ts if ahora else max(ahora_ts, ult + self.cfg.publicar_cada_min * 60)
            self.bib.actualizar(clip_id, estado="en_cola", programado=prog, error="")
        log.info("Clip %s en cola de publicación para las %s", clip_id, time.strftime("%H:%M", time.localtime(prog)))
        self.q.put(("biblioteca",))

    def desencolar(self, clip_id: str) -> None:
        self.bib.actualizar(clip_id, estado="pendiente", programado=0)
        self.q.put(("biblioteca",))

    def posponer_clip(self, clip_id: str, minutos: int = 30) -> None:
        """Pospone la publicación de un clip en cola N minutos."""
        with self._lock:
            e = next((x for x in self.bib.listar() if x["id"] == clip_id), None)
            if not e:
                return
            prog = max(time.time(), float(e.get("programado", time.time()))) + (minutos * 60)
            self.bib.actualizar(clip_id, programado=prog)
        log.info("Clip %s pospuesto para las %s (+%d min)", clip_id, time.strftime("%H:%M", time.localtime(prog)), minutos)
        self.q.put(("biblioteca",))

    def _scheduler(self) -> None:
        """Hilo permanente: cada 20 s publica el clip en cola que ya le toque. La cola sobrevive al cierre de la app."""
        while True:
            time.sleep(20)
            try:
                self._procesar_cola()
            except Exception:
                log.exception("Cola de publicación")

    def _procesar_cola(self) -> None:
        if self.cola_pausada:
            return
        ahora = time.time()
        vencidos = [e for e in self.bib.listar() if e.get("estado") == "en_cola" and e.get("programado", 0) <= ahora]
        if vencidos:
            self._publicar_entrada(min(vencidos, key=lambda x: x["programado"]))

    def cola_cuenta(self) -> int:
        return sum(1 for e in self.bib.listar() if e.get("estado") == "en_cola")

    # ── Vista «Cola de subida» ──
    def cola(self) -> dict:
        todos = self.bib.listar()
        videos = {v["id"]: v.get("titulo", "") for v in self.bib.videos_con_clips()}
        for e in todos:
            e["video_titulo"] = videos.get(e.get("video_id"), "")
        cfg = self.cfg
        return {
            "en_cola": sorted((e for e in todos if e.get("estado") == "en_cola"), key=lambda e: e.get("programado", 0)),
            "publicando": [e for e in todos if e.get("estado") == "publicando"],
            "recientes": sorted((e for e in todos if e.get("estado") in ("publicado", "error") and e.get("programado")),
                                key=lambda e: -e.get("programado", 0))[:6],
            "pausada": self.cola_pausada, "intervalo": cfg.publicar_cada_min,
            "destinos": " + ".join(n for n, on in (("YouTube", cfg.pub_youtube), ("Instagram", cfg.pub_instagram), ("Facebook", cfg.pub_facebook)) if on) or "ninguno",
        }

    def pausar_cola(self, pausar: bool) -> None:
        self.cola_pausada = pausar
        ENV_PATH.touch(exist_ok=True)
        set_key(str(ENV_PATH), "COLA_PAUSADA", str(pausar), quote_mode="never")
        os.environ["COLA_PAUSADA"] = str(pausar)
        log.info("Cola de publicación %s", "PAUSADA: no se publicará nada hasta reanudarla" if pausar else "reanudada")
        self.q.put(("biblioteca",))

    def mover_cola(self, clip_id: str, delta: int) -> None:
        """Sube (-1) o baja (+1) un clip intercambiando su hora con el vecino."""
        with self._lock:
            cola = self.cola()["en_cola"]
            ids = [e["id"] for e in cola]
            if clip_id not in ids:
                return
            i, j = ids.index(clip_id), ids.index(clip_id) + delta
            if 0 <= j < len(cola):
                a, b = cola[i], cola[j]
                self.bib.actualizar(a["id"], programado=b["programado"])
                self.bib.actualizar(b["id"], programado=a["programado"])
        self.q.put(("biblioteca",))

    def reacomodar_cola(self) -> None:
        """Recalcula los horarios en el orden actual, separados por el intervalo (cierra los huecos de lo cancelado)."""
        with self._lock:
            todos = self.bib.listar()
            ult = max([e.get("programado", 0) for e in todos if e.get("estado") in ("publicado", "publicando")] + [0])
            t = max(time.time(), ult + self.cfg.publicar_cada_min * 60)
            for e in self.cola()["en_cola"]:
                self.bib.actualizar(e["id"], programado=t)
                t += max(1, self.cfg.publicar_cada_min) * 60
        log.info("Horarios de la cola reacomodados")
        self.q.put(("biblioteca",))

    def cancelar_cola(self) -> None:
        for e in self.cola()["en_cola"]:
            self.bib.actualizar(e["id"], estado="pendiente", programado=0)
        log.info("Cola cancelada: los clips volvieron a «pendiente»")
        self.q.put(("biblioteca",))

    def _publicar_entrada(self, e: dict) -> None:
        if getattr(self.cfg, "bloquear_subidas", False):
            log.info("Modo Pruebas Activo (BLOQUEAR_SUBIDAS=True): Omitiendo subida externa de clip %s a redes sociales.", e["id"])
            self.bib.actualizar(e["id"], estado="local_pruebas", plataformas={"simulado": "modo_pruebas_activo"})
            self.sumar_stat("aprobados")
            self.q.put(("biblioteca",))
            return
        ruta = next((e[k] for k in ("ruta", "ruta_drive") if e.get(k) and Path(e[k]).exists()), "")
        self.bib.actualizar(e["id"], estado="publicando")  # en este estado ya no se puede cancelar
        self.q.put(("biblioteca",))
        if not ruta:
            self.bib.actualizar(e["id"], estado="error", error="El archivo del clip ya no existe")
            log.error("Clip %s: no encuentro el archivo para publicar", e["id"])
        else:
            clip = Clip(0.0, float(e.get("duracion", 0)), float(e.get("score", 0)), e.get("titulo", ""), e.get("hook", ""),
                        titulo_pantalla=e.get("titulo_pantalla", ""), descripcion=e.get("descripcion", ""),
                        hashtags=e.get("hashtags", []), id=e["id"], path=Path(ruta))
            log.info("Publicando clip %s (%s)…", e["id"], e.get("titulo", ""))

            # Protección contra duplicación: si ya se subió a YouTube, omitir YouTube y solo enviar a Instagram/Facebook
            plataformas_previas = e.get("plataformas", {}) or {}
            ya_subido_youtube = bool("youtube" in plataformas_previas or e.get("url_remota"))
            ya_subido_instagram = bool(plataformas_previas.get("instagram") and plataformas_previas["instagram"] != "n8n")
            ya_subido_facebook = bool(plataformas_previas.get("facebook") and plataformas_previas["facebook"] != "n8n")
            dest_deseados = {
                "youtube": self.cfg.pub_youtube and not ya_subido_youtube,
                "instagram": self.cfg.pub_instagram and not ya_subido_instagram,
                "facebook": self.cfg.pub_facebook and not ya_subido_facebook,
            }

            res = self._publicar_con_limite(clip, plataformas_dest=dest_deseados)
            if res:
                self.sumar_stat("publicados")
                err_parcial = getattr(self, "_ultimo_error", "")
                plataformas_totales = dict(plataformas_previas)
                plataformas_totales.update(res)
                self.bib.actualizar(e["id"], estado="publicado", plataformas=plataformas_totales,
                                    url_remota=plataformas_totales.get("youtube", e.get("url_remota", "")),
                                    error=(f"Aviso parcial: {err_parcial}" if err_parcial else ""))
                log.info("Clip %s publicado en: %s", e["id"], ", ".join(plataformas_totales.keys()))
                if err_parcial:
                    log.warning("Clip %s aviso de distribución: %s", e["id"], err_parcial)
            else:
                self.bib.actualizar(e["id"], estado="error",
                                    error=(getattr(self, "_ultimo_error", "") or "Sin destinos configurados: revisa los logs")[:300])
                log.error("Clip %s: no se pudo publicar en ningún destino", e["id"])
        self.q.put(("biblioteca",))

    def _publicar_con_limite(self, clip: Clip, plataformas_dest: dict | None = None, limite_s: int = 600) -> dict:
        """Publica en un hilo con tiempo máximo: si algo se cuelga, la cola NO se queda bloqueada y se avisa."""
        caja: dict = {}

        def tarea():
            try:
                import publisher
                pub = publisher.Publisher(self.cfg)
                caja["pub"] = pub
                caja["res"] = pub.publicar(clip, plataformas_dest=plataformas_dest)
            except Exception as ex:
                caja["error"] = str(ex)
        t = threading.Thread(target=tarea, daemon=True, name="publicar")
        t.start()
        t.join(limite_s)
        self._ultimo_error = "; ".join(getattr(caja.get("pub"), "errores", [])) or caja.get("error", "")
        if t.is_alive():
            self._ultimo_error = f"Sin respuesta en {limite_s} s durante la subida"
            log.error("Publicar %s: sin respuesta tras %d s durante la distribución en redes", clip.id, limite_s)
            return {}
        if "error" in caja:
            log.error("Publicar %s: %s", clip.id, caja["error"])
            return {}
        return caja.get("res", {})

    def republicar_destinos_pendientes(self, clip_id: str) -> None:
        """Encola de inmediato un clip para completar los destinos pendientes (ej: Instagram/Facebook)."""
        with self._lock:
            e = next((x for x in self.bib.listar() if x["id"] == clip_id), None)
            if not e:
                return
            plats = e.get("plataformas", {}) or {}
            nuevas_plats = {k: v for k, v in plats.items() if v != "n8n"}
            self.bib.actualizar(clip_id, estado="en_cola", programado=time.time(), plataformas=nuevas_plats, error="")
        self.q.put(("biblioteca",))
        log.info("Clip %s programado para completar publicación en redes pendientes", clip_id)

    def republicar_todos_parciales(self) -> int:
        """Encola todos los clips que salieron en YouTube pero faltan en Instagram o Facebook."""
        count = 0
        with self._lock:
            todos = self.bib.listar()
            ahora = time.time()
            t = ahora
            for e in todos:
                plats = e.get("plataformas", {}) or {}
                tiene_yt = bool("youtube" in plats or e.get("url_remota"))
                falta_ig = self.cfg.pub_instagram and (not plats.get("instagram") or plats.get("instagram") == "n8n")
                falta_fb = self.cfg.pub_facebook and (not plats.get("facebook") or plats.get("facebook") == "n8n")
                if tiene_yt and (falta_ig or falta_fb):
                    nuevas_plats = {k: v for k, v in plats.items() if v != "n8n"}
                    self.bib.actualizar(e["id"], estado="en_cola", programado=t, plataformas=nuevas_plats, error="")
                    t += 30  # espaciado de 30 segundos entre envíos
                    count += 1
        if count > 0:
            log.info("Encolados %d clips para completar subida a Instagram/Facebook", count)
            self.q.put(("biblioteca",))
        return count

    def detectar_meta(self, token_usuario: str) -> None:
        """Con un token de usuario de Meta busca tus Páginas e Instagram y rellena token/IDs de la Página."""
        def tarea():
            try:
                r = meta.detectar(token_usuario, self.cfg.meta_app_id, self.cfg.meta_app_secret, self.cfg.meta_api_version)
                for aviso in r["avisos"]:
                    log.warning("Meta: %s", aviso)
                log.info("Meta: encontré %d página(s): %s", len(r["paginas"]),
                         ", ".join(f"{p['nombre']}{' (+IG @' + p['ig_user'] + ')' if p['ig_user'] else ''}" for p in r["paginas"]))
                p = next((x for x in r["paginas"] if x["ig_id"]), r["paginas"][0])
                self.guardar_config({"META_PAGE_ID": p["id"], "META_PAGE_TOKEN": p["token"], "META_IG_ID": p["ig_id"]})
                log.info("Meta: guardé la Página «%s»%s", p["nombre"], "" if p["ig_id"] else " (sin Instagram vinculado)")
                self.q.put(("config",))
            except Exception as ex:
                log.error("Meta: %s", ex)
        threading.Thread(target=tarea, daemon=True, name="meta").start()

    def mostrar_en_carpeta(self, ruta: str) -> None:
        p = Path(ruta)
        if p.is_dir():
            os.startfile(str(p)) if sys.platform.startswith("win") else subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(p)])
        elif sys.platform.startswith("win"):
            subprocess.Popen(["explorer", "/select,", str(p)])
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(p.parent)])

    # ── Configuración (.env dinámico) ──
    def valores_config(self) -> dict[str, str]:
        return dict(os.environ)  # la GUI toma las claves que le interesan

    def guardar_config(self, valores: dict[str, str]) -> None:
        pares = {str(k): str("" if v is None else v) for k, v in (valores or {}).items()}
        if pares and not actualizar_env_multiple(pares):
            ENV_PATH.touch(exist_ok=True)
            for k, v_str in pares.items():
                set_key(str(ENV_PATH), k, v_str, quote_mode="never")
                os.environ[k] = v_str
        self.cfg = Config()  # aplica en el siguiente trabajo (el actual conserva su copia)
        self.bib = Biblioteca(self.cfg.work_dir)
        GASTO.configurar(self.cfg.work_dir, self.cfg.presupuesto_usd, plan=getattr(self.cfg, "plan_gemini", "gratis"))
        self.emitir_stats()
        log.info("Configuración guardada en %s", ENV_PATH.name)
        self.verificar_servicios()

    def set_autopilot(self, valor: bool) -> None:
        self.autopilot = valor
        ENV_PATH.touch(exist_ok=True)
        set_key(str(ENV_PATH), "PILOTO_AUTOMATICO", str(valor), quote_mode="never")
        os.environ["PILOTO_AUTOMATICO"] = str(valor)

    # ── Estadísticas del día (persisten en workspace/stats.json) ──
    def _archivo_stats(self) -> Path:
        return self.cfg.work_dir / "stats.json"

    def _cargar_stats(self) -> dict:
        hoy = date.today().isoformat()
        try:
            d = json.loads(self._archivo_stats().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return d if d.get("fecha") == hoy else {"fecha": hoy, "generados": 0, "publicados": 0, "rechazados": 0}

    def _escribir_stats_atomico(self) -> None:
        try:
            self.cfg.work_dir.mkdir(parents=True, exist_ok=True)
            dest = self._archivo_stats()
            tmp = dest.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.stats), encoding="utf-8")
            os.replace(tmp, dest)
        except OSError:
            pass

    def sumar_stat(self, clave: str) -> None:
        with self._lock:
            hoy = date.today().isoformat()
            if self.stats.get("fecha") != hoy:
                self.stats = {"fecha": hoy, "generados": 0, "publicados": 0, "rechazados": 0}
            self.stats[clave] = self.stats.get(clave, 0) + 1
            self._escribir_stats_atomico()
        self.emitir_stats()

    def emitir_stats(self) -> None:
        st = dict(self.stats)
        try:
            todos_clips = self.bib.listar()
            st["favoritos"] = len([c for c in todos_clips if c.get("estado") == "favorito"])
            st["videos"] = len(self.bib.videos_con_clips())
            st["total_clips_historico"] = len(todos_clips)
        except Exception:
            pass
        self.q.put(("stats", st))
        self.q.put(("gasto", GASTO.estado()))

    def reiniciar_stats_hoy(self) -> dict:
        """Reinicia a cero el contador de clips del ciclo diario actual."""
        with self._lock:
            hoy = date.today().isoformat()
            self.stats = {"fecha": hoy, "generados": 0, "publicados": 0, "rechazados": 0}
            self._escribir_stats_atomico()
        self.emitir_stats()
        log.info("Contador diario de clips reiniciado a 0.")
        return {"ok": True, "stats": self.stats}

    # ── Salud de servicios → LEDs ──
    def verificar_servicios(self) -> None:
        cfg = self.cfg

        def tarea():
            def led(nombre, ok):  # True=verde · False=rojo · None=gris (sin configurar)
                self.q.put(("led", nombre, "idle" if ok is None else "ok" if ok else "error"))
            led("ffmpeg", bool(shutil.which("ffmpeg")))
            led("whisper", importlib.util.find_spec("faster_whisper") is not None)
            led("gemini", analyzer.check_api(cfg))
            led("drive", (Path(cfg.drive_dir).exists() if cfg.drive_dir else None))
            if not getattr(cfg, "modo_generador", True):
                import discord_bot
                import publisher
                led("discord", discord_bot.check(cfg))
                led("n8n", publisher.check_n8n(cfg))
                led("youtube", publisher.check_youtube(cfg))
                led("meta", meta.check(cfg.meta_page_id, cfg.meta_page_token, cfg.meta_api_version))
        threading.Thread(target=tarea, daemon=True).start()


def main() -> None:
    from gui import App  # import tardío: la ventana abre rápido

    q: queue.Queue = queue.Queue()
    raiz = logging.getLogger("zt")
    raiz.setLevel(logging.INFO)
    raiz.addHandler(ColaHandler(q))
    App(Controller(q), q).mainloop()


if __name__ == "__main__":
    main()
