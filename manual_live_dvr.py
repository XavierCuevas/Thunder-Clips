"""Motor DVR en Vivo e Ingesta CapCut para Recorte Manual.

Permite grabar un directo (Twitch, Kick, YouTube, TikTok o HLS/FLV) en segundo
plano con ventana móvil amplia (15–60 min o ilimitada), marcar momentos Hype
al instante y compilar snapshots lossless en <1s para recortar con márgenes
generosos dentro del Estudio Manual estilo CapCut.
"""
from __future__ import annotations

import array
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import ffmpeg

import live_stream_manager as lsm
from config import Config

log = logging.getLogger("zt.dvr")

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOCK = threading.RLock()
_SESIONES_DVR: dict[str, "ManualDvrSession"] = {}


def _fmt_hms(seg: float) -> str:
    s_tot = max(0, int(seg))
    m, s = divmod(s_tot, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def extraer_waveform(video_path: Path, cache_dir: Path | None = None, num_bins: int = 240) -> list[float]:
    """Calcula envolvente normalizada de audio (0.05..1.0) en <0.5s usando FFmpeg PCM 2kHz."""
    vp = Path(video_path)
    if not vp.is_file():
        return []
    bins = max(40, min(600, int(num_bins or 240)))

    cache_file = None
    try:
        st = vp.stat()
        sig = f"{st.st_size}_{int(st.st_mtime)}_{bins}"
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
            safe_stem = re.sub(r"[^A-Za-z0-9_-]", "_", vp.stem)[:48]
            path_hash = hashlib.md5(str(vp.resolve()).lower().encode("utf-8")).hexdigest()[:10]
            cache_file = cache_dir / f"wave_{safe_stem}_{path_hash}.json"
            if cache_file.is_file():
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if cached.get("sig") == sig and isinstance(cached.get("peaks"), list):
                    return cached["peaks"]
    except Exception:
        sig = ""

    cmd = [
        "ffmpeg", "-v", "error", "-i", str(vp),
        "-vn", "-ac", "1", "-ar", "2000", "-f", "s16le", "-",
    ]
    proc = None
    peaks: list[float] = []
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_NOWIN,
        )
        raw, _ = proc.communicate(timeout=40)
        if proc.returncode != 0 or not raw or len(raw) < 4:
            return []
        if len(raw) % 2:
            raw = raw[:-1]
        samples = array.array("h")
        samples.frombytes(raw)
        n = len(samples)
        if n == 0:
            return []
        step = max(1, n // bins)
        raw_peaks: list[float] = []
        for idx in range(0, n, step):
            chunk = samples[idx: idx + step]
            if not chunk:
                continue
            # RMS aproximado mediante percentil alto/pico suavizado
            mx = max(abs(int(v)) for v in chunk)
            raw_peaks.append(float(mx))
            if len(raw_peaks) >= bins:
                break
        if not raw_peaks:
            return []
        top = max(raw_peaks) or 1.0
        peaks = [round(max(0.06, min(1.0, (p / top) ** 0.72)), 3) for p in raw_peaks]
        if cache_file and sig:
            try:
                cache_file.write_text(json.dumps({"sig": sig, "peaks": peaks}), encoding="utf-8")
            except Exception:
                pass
    except Exception as e:
        log.debug("Waveform omitido para %s: %s", vp.name, e)
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        return []
    return peaks


class ManualDvrSession:
    """Grabación DVR continua en micro-segmentos MPEG-TS para edición CapCut en caliente."""

    def __init__(
        self,
        proyecto_id: str,
        url: str,
        work_dir: Path,
        cfg: Config,
        ventana_mins: int = 30,
        segment_secs: int = 6,
    ):
        self.proyecto_id = str(proyecto_id or "").strip() or f"proj_{uuid.uuid4().hex[:8]}"
        self.url = lsm.limpiar_url_directo(url)
        self.plat = lsm.detectar_plataforma(self.url)
        self.work_dir = Path(work_dir)
        self.cfg = cfg
        try:
            self.ventana_mins = max(0, min(240, int(ventana_mins)))
        except (TypeError, ValueError):
            self.ventana_mins = 30
        self.segment_secs = max(4, min(15, int(segment_secs or 6)))

        self.dvr_id = f"dvr_{re.sub(r'[^A-Za-z0-9_-]', '', self.proyecto_id)[:24]}_{int(time.time())}"
        self.dvr_dir = self.work_dir / "manual_dvr" / self.dvr_id
        self.segments_dir = self.dvr_dir / "segments"
        self.snapshots_dir = self.dvr_dir / "snapshots"
        self.exports_dir = self.work_dir / "descargas_manual"

        self.stream_info: dict[str, Any] = {}
        self._stream_http_headers: dict[str, str] = {}
        self._usar_relay: bool = False
        self._hls_relay: lsm._LocalHLSRelay | None = None
        self._ffmpeg_proc: subprocess.Popen | None = None
        self._ffmpeg_log_file = None

        self.activo: bool = False
        self.finalizado: bool = False
        self.estado_conexion: str = "inactivo"  # inactivo | activo | reconectando | detenido | error
        self.ultimo_error: str = ""
        self.ultimo_evento: str = "Preparando DVR..."
        self.tiempo_inicio: float = 0.0
        self.reconexiones: int = 0

        self._stop_event = threading.Event()
        self._watcher_th: threading.Thread | None = None
        self._compile_lock = threading.Lock()
        self._lock = threading.RLock()

        # Registro lineal de segmentos grabados (permite recorte por ventana móvil sin perder timestamps)
        self._next_seg_idx: int = 0
        self._segment_meta: dict[str, dict[str, float]] = {}
        self._offset_podado_s: float = 0.0
        self._dur_acumulada_s: float = 0.0
        self._ultimo_inicio_ff: float = 0.0
        self._segs_al_iniciar_ff: int = 0
        self._snapshots_creados: list[Path] = []
        self._ultimo_visor_mp4: str = ""
        self._ultimo_visor_offset_s: float = 0.0
        self._marcadores: list[dict[str, Any]] = []
        self.ruta_final_mp4: str = ""

    def _headers_str(self, hdrs: dict[str, str] | None = None) -> str:
        hdr_map = {
            str(k): str(v)
            for k, v in (hdrs or self._stream_http_headers or {}).items()
            if v and str(k).lower() != "sec-fetch-mode"
        }
        if "User-Agent" not in hdr_map:
            hdr_map["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        if "Referer" not in hdr_map:
            ref_map = {
                "twitch": "https://www.twitch.tv/",
                "kick": "https://kick.com/",
                "tiktok": "https://www.tiktok.com/",
            }
            if self.plat in ref_map:
                hdr_map["Referer"] = ref_map[self.plat]
        return "".join(f"{k}: {v}\r\n" for k, v in hdr_map.items() if v)

    def _build_ffmpeg_dvr_cmd(self, stream_source: str, start_number: int = 0, headers_dict: dict | None = None) -> list[str]:
        plantilla = str(self.segments_dir / "seg_%05d.ts")
        if stream_source.startswith("http://127.0.0.1:"):
            cmd = [
                "ffmpeg", "-y",
                "-fflags", "+genpts+discardcorrupt",
                "-i", stream_source,
            ]
        else:
            es_hls = ".m3u8" in stream_source.lower() or "manifest" in stream_source.lower()
            cmd = [
                "ffmpeg", "-y",
                "-fflags", "+genpts+discardcorrupt",
                "-headers", self._headers_str(headers_dict),
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_on_network_error", "1",
                "-reconnect_delay_max", "5",
                "-rw_timeout", "15000000",
            ]
            if not es_hls:
                cmd.extend(["-reconnect_at_eof", "1"])
            cmd.extend(["-i", stream_source])

        cmd.extend([
            "-c", "copy",
            "-f", "segment",
            "-segment_time", str(self.segment_secs),
            "-reset_timestamps", "1",
        ])
        if start_number > 0:
            cmd.extend(["-segment_start_number", str(start_number)])
        cmd.append(plantilla)
        return cmd

    def _terminar_proceso_actual(self) -> None:
        if self._hls_relay:
            try:
                self._hls_relay.stop()
            except Exception:
                pass
            self._hls_relay = None
        proc = self._ffmpeg_proc
        if proc:
            try:
                if proc.stdin and proc.poll() is None:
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
            self._ffmpeg_proc = None

    def _cerrar_log_ff(self) -> None:
        if self._ffmpeg_log_file and not self._ffmpeg_log_file.closed:
            try:
                self._ffmpeg_log_file.close()
            except Exception:
                pass
            self._ffmpeg_log_file = None

    def _tail_log_ff(self) -> str:
        try:
            lf = self.dvr_dir / "ffmpeg_dvr.log"
            if lf.is_file():
                lines = [ln.strip() for ln in lf.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
                return " | ".join(lines[-3:])[:240]
        except Exception:
            pass
        return ""

    def _lanzar_captura(self, stream_source: str, start_number: int = 0, headers_dict: dict | None = None) -> None:
        self._terminar_proceso_actual()
        self._cerrar_log_ff()
        self.dvr_dir.mkdir(parents=True, exist_ok=True)
        self._ffmpeg_log_file = open(self.dvr_dir / "ffmpeg_dvr.log", "a", encoding="utf-8", errors="replace")

        if self._usar_relay:
            fresh_url, fresh_hdrs = lsm._extract_ytdlp_stream_url(self.url)
            if fresh_url:
                stream_source = fresh_url
            if fresh_hdrs:
                headers_dict = fresh_hdrs
            if not stream_source:
                raise RuntimeError("No se pudo resolver la URL del directo para el relay DVR.")
            self._hls_relay = lsm._LocalHLSRelay(stream_source, headers_dict=headers_dict)
            cmd = self._build_ffmpeg_dvr_cmd(self._hls_relay.local_url, start_number=start_number, headers_dict={})
            log.info("DVR Manual [%s]: captura vía Relay HLS local desde seg #%d", self.proyecto_id, start_number)
        else:
            if not stream_source:
                raise RuntimeError("No se encontró URL de transmisión para iniciar DVR Manual.")
            cmd = self._build_ffmpeg_dvr_cmd(stream_source, start_number=start_number, headers_dict=headers_dict)
            log.info("DVR Manual [%s]: captura FFmpeg directa desde seg #%d", self.proyecto_id, start_number)

        self._ffmpeg_proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=self._ffmpeg_log_file,
            creationflags=_NOWIN,
        )
        self._ultimo_inicio_ff = time.time()
        self._segs_al_iniciar_ff = len(list(self.segments_dir.glob("seg_*.ts")))

    def _resolver_stream_actual(self) -> tuple[dict, str, dict]:
        if self.plat == "desconocido" and lsm._es_stream_url_valida(self.url):
            info_dir = {
                "ok": True,
                "plataforma": "stream",
                "canal": "Stream Directo",
                "titulo": "Transmisión Directa DVR",
                "en_vivo": True,
                "stream_url": self.url,
            }
            return info_dir, self.url, {}
        info = lsm.obtener_info_stream(self.url)
        m3u8 = info.get("stream_url") or ""
        hdrs = dict(info.get("http_headers") or {})
        if not m3u8:
            u2, h2 = lsm._extract_ytdlp_stream_url(self.url)
            if u2:
                m3u8 = u2
            if h2 and not hdrs:
                hdrs = h2
        if not lsm._es_stream_url_valida(m3u8) and lsm._es_stream_url_valida(self.url):
            m3u8 = self.url
        return info, m3u8, hdrs

    def iniciar(self) -> dict:
        with self._lock:
            if self.activo:
                return {"ok": False, "error": "Ya hay una grabación DVR activa en este proyecto."}
            self.dvr_dir.mkdir(parents=True, exist_ok=True)
            self.segments_dir.mkdir(parents=True, exist_ok=True)
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)

            info, src_url, hdrs = self._resolver_stream_actual()
            self.stream_info = info
            self._stream_http_headers = hdrs
            if not lsm._es_stream_url_valida(src_url):
                nom = info.get("canal") or self.url
                msg = info.get("mensaje") or f"El canal {nom} no está en vivo o no se pudo obtener su señal."
                return {"ok": False, "error": msg}

            try:
                self._lanzar_captura(src_url, start_number=0, headers_dict=hdrs)
            except Exception as e:
                self.ultimo_error = str(e)
                return {"ok": False, "error": f"No se pudo iniciar grabación DVR: {e}"}

            self.activo = True
            self.finalizado = False
            self.estado_conexion = "activo"
            self.ultimo_error = ""
            self.ultimo_evento = f"Grabando DVR ({self.plat.upper()}) · Ventana {'ilimitada' if self.ventana_mins == 0 else f'{self.ventana_mins}m'}"
            self.tiempo_inicio = time.time()

            self._watcher_th = threading.Thread(target=self._bucle_watcher, daemon=True, name=f"DvrWatcher-{self.proyecto_id[:8]}")
            self._watcher_th.start()
            return {"ok": True, "estado": self.get_estado()}

    def _refrescar_inventario_segmentos(self) -> float:
        """Actualiza duraciones reales de los segmentos terminados y aplica ventana móvil DVR."""
        segs = sorted(self.segments_dir.glob("seg_*.ts"))
        with self._lock:
            if segs:
                last_m = re.search(r"seg_(\d+)\.ts$", segs[-1].name)
                if last_m:
                    self._next_seg_idx = max(self._next_seg_idx, int(last_m.group(1)) + 1)

            # Solo sondamos segmentos cerrados (<= -2) o si es antiguo en espera
            for p in segs[:-1]:
                nom = p.name
                sz = p.stat().st_size if p.exists() else 0
                if sz < 2048:
                    continue
                if nom not in self._segment_meta:
                    dur = float(self.segment_secs)
                    try:
                        pr = ffmpeg.probe(str(p), cmd="ffprobe")
                        d_real = float(pr.get("format", {}).get("duration") or 0.0)
                        if 0.2 <= d_real <= 60.0:
                            dur = d_real
                    except Exception:
                        pass
                    self._segment_meta[nom] = {"dur": dur, "size": float(sz)}

            # Recortar cola antigua SOLO si ventana_mins > 0
            segs_cerrados = [p for p in segs[:-1] if p.name in self._segment_meta]
            total_cerrado = sum(self._segment_meta[p.name]["dur"] for p in segs_cerrados)
            if self.ventana_mins > 0:
                limite_s = float(self.ventana_mins * 60)
                while segs_cerrados and total_cerrado > limite_s:
                    viejo = segs_cerrados.pop(0)
                    dur_v = self._segment_meta.pop(viejo.name, {}).get("dur", float(self.segment_secs))
                    total_cerrado -= dur_v
                    self._offset_podado_s += dur_v
                    try:
                        viejo.unlink(missing_ok=True)
                    except Exception:
                        pass

            # Estimar tramo vivo del segmento activo más reciente
            extra_vivo = 0.0
            if segs and segs[-1].name not in self._segment_meta:
                try:
                    if segs[-1].stat().st_size > 4096 and self.activo:
                        extra_vivo = min(float(self.segment_secs), max(0.0, time.time() - segs[-1].stat().st_ctime))
                except Exception:
                    pass
            self._dur_acumulada_s = self._offset_podado_s + total_cerrado + extra_vivo
            return total_cerrado + extra_vivo

    def _bucle_watcher(self) -> None:
        fallos_inst = 0
        while not self._stop_event.is_set():
            time.sleep(2.0)
            self._refrescar_inventario_segmentos()

            proc_vivo = self._ffmpeg_proc and (self._ffmpeg_proc.poll() is None)
            if proc_vivo or not self.activo or self._stop_event.is_set():
                if proc_vivo and (time.time() - (self._ultimo_inicio_ff or time.time())) >= 15.0:
                    fallos_inst = 0
                continue

            dur_ff = time.time() - (self._ultimo_inicio_ff or time.time())
            segs_now = len(list(self.segments_dir.glob("seg_*.ts")))
            produjo = (segs_now > self._segs_al_iniciar_ff) or (dur_ff >= 14.0)
            if not produjo:
                fallos_inst += 1
                tail = self._tail_log_ff()
                if tail:
                    log.warning("DVR Manual [%s] FFmpeg salió rápido (%.1fs): %s", self.proyecto_id, dur_ff, tail)
                if fallos_inst >= 1 and not self._usar_relay:
                    self._usar_relay = True
                    log.info("DVR Manual [%s]: activando Relay HLS local tras fallo directo.", self.proyecto_id)
                if fallos_inst >= 5:
                    self.ultimo_error = tail or "No se pudo capturar la señal del directo para el DVR."
                    self.estado_conexion = "error"
                    self.ultimo_evento = "Error de conexión DVR"
                    break
            else:
                fallos_inst = 0

            with self._lock:
                self.estado_conexion = "reconectando"
                self.ultimo_evento = "Señal DVR interrumpida; reconectando..."

            reconectado = False
            for intento in range(1, 20):
                if self._stop_event.is_set():
                    break
                espera = 1.0 if (intento == 1 and self._usar_relay) else (3.5 if intento <= 5 else 8.0)
                time.sleep(espera)
                if self._stop_event.is_set():
                    break
                try:
                    info, new_url, new_hdrs = self._resolver_stream_actual()
                    if info.get("canal"):
                        self.stream_info.update(info)
                    if new_hdrs:
                        self._stream_http_headers = new_hdrs
                    if lsm._es_stream_url_valida(new_url):
                        self._refrescar_inventario_segmentos()
                        next_idx = max(self._next_seg_idx, len(list(self.segments_dir.glob("seg_*.ts"))))
                        self._next_seg_idx = next_idx
                        self._lanzar_captura(new_url, start_number=next_idx, headers_dict=self._stream_http_headers)
                        with self._lock:
                            self.reconexiones += 1
                            self.estado_conexion = "activo"
                            self.ultimo_error = ""
                            self.ultimo_evento = f"DVR reconectado (seg #{next_idx})"
                        reconectado = True
                        break
                except Exception as ex_r:
                    log.debug("Reintento DVR %d falló: %s", intento, ex_r)

            if not reconectado:
                with self._lock:
                    self.estado_conexion = "error"
                    self.ultimo_error = "Señal de directo finalizada o sin respuesta."
                    self.ultimo_evento = "Directo desconectado"
                break

        self._terminar_proceso_actual()
        self._cerrar_log_ff()
        with self._lock:
            self.activo = False
            self.finalizado = True
            if self.estado_conexion != "error":
                self.estado_conexion = "detenido"

    def marcar_momento(self, etiqueta: str = "", t_dvr: float | None = None) -> dict:
        self._refrescar_inventario_segmentos()
        with self._lock:
            t_abs = float(t_dvr) if t_dvr is not None else float(self._dur_acumulada_s or max(0.0, time.time() - self.tiempo_inicio))
            t_abs = max(0.0, round(t_abs, 2))
            idx = len(self._marcadores) + 1
            lbl = (etiqueta or "").strip() or f"Hype #{idx}"
            pin = {
                "id": f"pin_{int(time.time() * 1000)}_{idx}",
                "t_dvr": t_abs,
                "tiempo_str": _fmt_hms(t_abs),
                "hora": time.strftime("%H:%M:%S"),
                "etiqueta": lbl[:60],
            }
            self._marcadores.append(pin)
            self.ultimo_evento = f"Marcado: {lbl} ({pin['tiempo_str']})"
            return {"ok": True, "marcador": pin, "total": len(self._marcadores)}

    def _preparar_lista_segmentos(self, ultimos_seg: float | None = None, tmp_dir: Path | None = None) -> tuple[list[Path], float, float]:
        """Devuelve (segmentos_a_unir, offset_inicio_dvr_s, duracion_total_s)."""
        self._refrescar_inventario_segmentos()
        segs = sorted(self.segments_dir.glob("seg_*.ts"))
        if not segs:
            return [], 0.0, 0.0

        with self._lock:
            entries: list[tuple[Path, float, bool]] = []
            for p in segs[:-1]:
                if p.exists() and p.stat().st_size > 2048:
                    d = self._segment_meta.get(p.name, {}).get("dur", float(self.segment_secs))
                    entries.append((p, d, False))
            # Incluir segmento en curso mediante copia segura para latencia ~1s al capturar
            if segs[-1].exists() and segs[-1].stat().st_size > 8192:
                entries.append((segs[-1], float(self.segment_secs), True))

            if not entries:
                return [], 0.0, 0.0

            offset_base = self._offset_podado_s
            total_buf = sum(e[1] for e in entries)

            # Si pidieron solo últimos N segundos (opcional), recortamos desde la cola;
            # pero para visor CapCut recomendamos cargar el buffer amplio completo si caben los segmentos
            if ultimos_seg is not None and ultimos_seg > 0 and total_buf > ultimos_seg:
                acc = 0.0
                sel_rev: list[tuple[Path, float, bool]] = []
                for item in reversed(entries):
                    sel_rev.append(item)
                    acc += item[1]
                    if acc >= ultimos_seg:
                        break
                recortados = entries[: len(entries) - len(sel_rev)]
                offset_base += sum(x[1] for x in recortados)
                entries = list(reversed(sel_rev))

            out_paths: list[Path] = []
            for p, _, is_live_tail in entries:
                if is_live_tail and tmp_dir is not None:
                    snap_tail = tmp_dir / f"_tail_{p.name}"
                    try:
                        shutil.copyfile(p, snap_tail)
                        if snap_tail.stat().st_size > 4096:
                            out_paths.append(snap_tail)
                    except Exception:
                        pass
                elif not is_live_tail:
                    out_paths.append(p)

            if not out_paths:
                return [], 0.0, 0.0
            dur_sum = sum(self._segment_meta.get(p.name, {}).get("dur", float(self.segment_secs)) for p in out_paths)
            return out_paths, round(offset_base, 2), round(dur_sum, 2)

    def _escribir_meta_mp4(self, mp4_path: Path) -> None:
        try:
            es_lc = self.proyecto_id == "lacasa_manual_30m" or "lacasadealofoke" in (self.url or "").lower()
            meta = {
                "id": mp4_path.stem,
                "url": self.url,
                "titulo": self.stream_info.get("titulo") or (
                    "La Casa de Alofoke · Buffer 30m" if es_lc else f"Directo {self.stream_info.get('canal') or self.plat}"
                ),
                "canal": self.stream_info.get("canal") or ("La Casa de Alofoke" if es_lc else self.plat.capitalize()),
                "avatar": self.stream_info.get("avatar") or "",
                "miniatura": self.stream_info.get("miniatura") or "",
                "duracion": int(round(self._dur_acumulada_s)),
                "es_lacasa": es_lc,
            }
            mp4_path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def compilar_buffer_mp4(self, destino: Path | None = None, ultimos_seg: float | None = None) -> dict:
        """Une segmentos MPEG-TS sin re-codificar en un MP4 faststart navegable desde WebView2."""
        with self._compile_lock:
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)
            tmp_tail_dir = self.snapshots_dir / f"tmp_{uuid.uuid4().hex[:6]}"
            tmp_tail_dir.mkdir(parents=True, exist_ok=True)
            try:
                seg_paths, offset_s, dur_est = self._preparar_lista_segmentos(ultimos_seg=ultimos_seg, tmp_dir=tmp_tail_dir)
                if not seg_paths:
                    return {"ok": False, "error": "Aún se está almacenando el primer tramo del directo (espera unos segundos)."}

                out_mp4 = destino or (self.snapshots_dir / f"dvr_buf_{int(time.time())}_{uuid.uuid4().hex[:4]}.mp4")
                out_mp4.parent.mkdir(parents=True, exist_ok=True)
                list_txt = tmp_tail_dir / "concat.txt"
                lines = ["file '" + str(p.resolve()).replace("'", "'\\''") + "'" for p in seg_paths]
                list_txt.write_text("\n".join(lines), encoding="utf-8")

                def _run_concat(arch_list: Path, out_p: Path, con_bsf: bool = True) -> subprocess.CompletedProcess:
                    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(arch_list), "-c", "copy"]
                    if con_bsf:
                        cmd += ["-bsf:a", "aac_adtstoasc"]
                    cmd += ["-movflags", "+faststart", str(out_p)]
                    return subprocess.run(cmd, capture_output=True, text=True, timeout=180, creationflags=_NOWIN)

                res = _run_concat(list_txt, out_mp4, con_bsf=True)
                # Si la cola activa en escritura tuvo un paquete incompleto, reintentar sin el último segmento
                if (res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0) and len(seg_paths) >= 2:
                    list_txt.write_text("\n".join(lines[:-1]), encoding="utf-8")
                    res = _run_concat(list_txt, out_mp4, con_bsf=True)
                if res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
                    res = _run_concat(list_txt, out_mp4, con_bsf=False)

                if res.returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
                    try:
                        out_mp4.unlink(missing_ok=True)
                    except OSError:
                        pass
                    err = (res.stderr or "").strip()[-240:]
                    return {"ok": False, "error": f"No se pudo compilar el buffer DVR: {err or 'sin datos'}"}

                dur_real = dur_est
                try:
                    pr = ffmpeg.probe(str(out_mp4), cmd="ffprobe")
                    dur_real = float(pr.get("format", {}).get("duration") or dur_est or 0.0)
                except Exception:
                    pass

                self._escribir_meta_mp4(out_mp4)
                if destino is None:
                    self._snapshots_creados.append(out_mp4)
                    # Conservar los últimos 2 snapshots del visor para no saturar disco ni romper reproducción activa
                    while len(self._snapshots_creados) > 2:
                        viejo = self._snapshots_creados.pop(0)
                        if str(viejo) != self._ultimo_visor_mp4:
                            try:
                                viejo.unlink(missing_ok=True)
                                viejo.with_suffix(".meta.json").unlink(missing_ok=True)
                            except Exception:
                                pass
                self._ultimo_visor_mp4 = str(out_mp4.resolve())
                self._ultimo_visor_offset_s = offset_s

                pins_rel = []
                with self._lock:
                    for pm in self._marcadores:
                        rel_t = round(float(pm["t_dvr"]) - offset_s, 2)
                        if 0.0 <= rel_t <= dur_real + 2.0:
                            pins_rel.append({**pm, "t_video": min(dur_real, max(0.0, rel_t))})

                return {
                    "ok": True,
                    "ruta": str(out_mp4.resolve()),
                    "duracion": round(dur_real, 2),
                    "buffer_offset_s": offset_s,
                    "marcadores": pins_rel,
                    "en_curso": self.activo,
                }
            finally:
                shutil.rmtree(tmp_tail_dir, ignore_errors=True)

    def clip_rapido_con_margen(self, duracion_s: float = 120.0, buffer_contexto_min_s: float | None = None) -> dict:
        """Compila el buffer DVR en visor CapCut (con todo el margen previo) y calcula rango A->B del clip rápido."""
        # Compilar ventana amplia (todo el buffer si es <= ventana, o al menos duracion_s + margen amplio)
        res = self.compilar_buffer_mp4(ultimos_seg=buffer_contexto_min_s)
        if not res.get("ok"):
            return res
        dur_vid = float(res["duracion"] or 0.0)
        if dur_vid < 1.0:
            return {"ok": False, "error": "El buffer aún es menor a 1 segundo."}
        target_dur = max(10.0, float(duracion_s or 120.0))
        clip_end = round(dur_vid, 2)
        clip_start = round(max(0.0, clip_end - target_dur), 2)
        res.update({
            "clip_start": clip_start,
            "clip_end": clip_end,
            "clip_dur": round(clip_end - clip_start, 2),
        })
        return res

    def detener_y_consolidar(self) -> dict:
        """Detiene el DVR en caliente y genera el MP4 definitivo completo del proyecto."""
        log.info("DVR Manual [%s]: deteniendo grabación y consolidando proyecto...", self.proyecto_id)
        self._stop_event.set()
        self._terminar_proceso_actual()
        self._cerrar_log_ff()
        if self._watcher_th and self._watcher_th.is_alive():
            self._watcher_th.join(timeout=4.0)
        with self._lock:
            self.activo = False
            self.finalizado = True
            self.estado_conexion = "detenido"

        canal_safe = re.sub(r"[^A-Za-z0-9_-]", "_", self.stream_info.get("canal") or self.plat or "directo")[:28]
        final_mp4 = self.exports_dir / f"dvr_{canal_safe}_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        res = self.compilar_buffer_mp4(destino=final_mp4, ultimos_seg=None)
        if res.get("ok"):
            self.ruta_final_mp4 = res["ruta"]
            # Si ya consolidamos en disco el MP4 final, podemos limpiar segmentos crudos .ts
            shutil.rmtree(self.dvr_dir, ignore_errors=True)
            res["consolidado"] = True
            return res
        # Si no llegó a grabar ningún segmento completo, limpiar carpeta vacía y avisar limpio
        shutil.rmtree(self.dvr_dir, ignore_errors=True)
        return res

    def get_estado(self) -> dict:
        self._refrescar_inventario_segmentos()
        with self._lock:
            segs = list(self.segments_dir.glob("seg_*.ts")) if self.segments_dir.exists() else []
            peso_bytes = sum(p.stat().st_size for p in segs if p.exists())
            dur_buf = max(0.0, round(self._dur_acumulada_s - self._offset_podado_s, 1))
            seg_trans = int(time.time() - self.tiempo_inicio) if (self.activo and self.tiempo_inicio) else int(round(self._dur_acumulada_s))
            return {
                "ok": True,
                "dvr_id": self.dvr_id,
                "proyecto_id": self.proyecto_id,
                "url": self.url,
                "plataforma": self.plat,
                "canal": self.stream_info.get("canal") or self.plat.capitalize(),
                "titulo": self.stream_info.get("titulo") or "Directo DVR",
                "avatar": self.stream_info.get("avatar") or "",
                "miniatura": self.stream_info.get("miniatura") or "",
                "activo": self.activo,
                "finalizado": self.finalizado,
                "estado_conexion": self.estado_conexion,
                "ventana_mins": self.ventana_mins,
                "tiempo_segundos": seg_trans,
                "tiempo_str": _fmt_hms(seg_trans),
                "buffer_duracion_s": dur_buf,
                "buffer_str": _fmt_hms(dur_buf),
                "buffer_offset_s": round(self._offset_podado_s, 2),
                "segmentos": len(segs),
                "peso_disco_mb": round(peso_bytes / (1024 * 1024), 1),
                "reconexiones": self.reconexiones,
                "marcadores": list(self._marcadores),
                "ultimo_error": self.ultimo_error,
                "ultimo_evento": self.ultimo_evento,
                "ruta_visor": self._ultimo_visor_mp4,
                "ruta_final": self.ruta_final_mp4,
            }


def iniciar_dvr_manual(proyecto_id: str, url: str, work_dir: Path, cfg: Config, ventana_mins: int = 30) -> dict:
    with _LOCK:
        pid = str(proyecto_id or "").strip() or "default"
        prev = _SESIONES_DVR.get(pid)
        if prev and prev.activo:
            return {"ok": False, "error": "Este proyecto ya tiene una grabación DVR en directo activa."}
        ses = ManualDvrSession(pid, url, work_dir, cfg, ventana_mins=ventana_mins)
        res = ses.iniciar()
        if res.get("ok"):
            _SESIONES_DVR[pid] = ses
        return res


def obtener_sesion_dvr(proyecto_id: str = "") -> ManualDvrSession | None:
    with _LOCK:
        pid = str(proyecto_id or "").strip()
        if pid and pid in _SESIONES_DVR:
            return _SESIONES_DVR[pid]
        for s in reversed(list(_SESIONES_DVR.values())):
            if s.activo:
                return s
        return None


def estado_dvr_manual(proyecto_id: str = "") -> dict:
    s = obtener_sesion_dvr(proyecto_id)
    if not s:
        return {"ok": True, "activo": False, "finalizado": False, "estado_conexion": "inactivo", "buffer_duracion_s": 0, "buffer_str": "00:00:00", "marcadores": []}
    return s.get_estado()


def detener_todos_dvr_manuales() -> None:
    with _LOCK:
        for s in list(_SESIONES_DVR.values()):
            if s and s.activo:
                try:
                    s._stop_event.set()
                    s._terminar_proceso_actual()
                    s._cerrar_log_ff()
                except Exception:
                    pass


def limpiar_dvr_antiguos(work_dir: Path, max_edad_horas: float = 24.0) -> int:
    """Elimina carpetas residuales de DVR huérfanas (> max_edad_horas) sin tocar sesiones activas."""
    dvr_root = Path(work_dir) / "manual_dvr"
    if not dvr_root.is_dir():
        return 0
    with _LOCK:
        activos_dirs = {str(s.dvr_dir.resolve()) for s in _SESIONES_DVR.values() if getattr(s, "activo", False)}
    ahora = time.time()
    max_edad_s = max(3600.0, float(max_edad_horas) * 3600.0)
    borrados = 0
    for d in list(dvr_root.iterdir()):
        try:
            if not d.is_dir():
                continue
            if str(d.resolve()) in activos_dirs:
                continue
            if (ahora - d.stat().st_mtime) >= max_edad_s:
                shutil.rmtree(d, ignore_errors=True)
                borrados += 1
        except OSError:
            pass
    return borrados
