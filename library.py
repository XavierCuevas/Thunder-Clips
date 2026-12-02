"""Biblioteca: VÍDEOS como contenedores y CLIPS dentro de cada uno. JSON persistente con caché en memoria
(solo relee el archivo si cambió), escritura atómica y migración automática del formato anterior (lista plana)."""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

_YT = re.compile(r"(?:v=|youtu\.be/|/live/|/shorts/)([A-Za-z0-9_-]{11})")


def id_video(url: str) -> str:
    m = _YT.search(url or "")
    return m.group(1) if m else ""


class Biblioteca:
    def __init__(self, work_dir: Path):
        self.dir = Path(work_dir) / "biblioteca"
        self.thumbs = self.dir / "miniaturas"
        self.archivo = self.dir / "biblioteca.json"
        self._lock = threading.RLock()
        self._cache: tuple = (None, None)  # (mtime, datos)
        self.thumbs.mkdir(parents=True, exist_ok=True)

    # ── disco ──
    def _leer(self) -> dict:
        vacio = {"version": 2, "videos": {}, "clips": []}
        bak = self.archivo.with_suffix(".bak")
        try:
            mt = self.archivo.stat().st_mtime_ns
        except OSError:
            if bak.is_file():
                try:
                    datos_bak = json.loads(bak.read_text(encoding="utf-8"))
                    if isinstance(datos_bak, dict):
                        return datos_bak
                except (OSError, ValueError):
                    pass
            return vacio
        if self._cache[0] == mt:
            return self._cache[1]
        datos = None
        for ruta_cand in (self.archivo, bak):
            try:
                if ruta_cand.is_file():
                    datos = json.loads(ruta_cand.read_text(encoding="utf-8"))
                    break
            except (OSError, ValueError):
                datos = None
        if datos is None:
            return vacio
        if isinstance(datos, list):  # formato viejo: lista plana de clips
            datos = self._migrar(datos)
            self._escribir(datos)
            return datos
        self._cache = (mt, datos)
        return datos

    def _escribir(self, datos: dict) -> None:
        import gc
        import shutil
        import time
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.archivo.with_suffix(".tmp")  # escritura atómica: nunca queda un JSON a medias
        bak = self.archivo.with_suffix(".bak")
        payload = json.dumps(datos, ensure_ascii=False, indent=1)
        if self.archivo.is_file():
            try:
                shutil.copy2(self.archivo, bak)
            except OSError:
                pass
        for intento in range(6):
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.archivo)
                self._cache = (self.archivo.stat().st_mtime_ns, datos)
                return
            except PermissionError:
                gc.collect()
                time.sleep(0.08 * (intento + 1))
            except OSError:
                if intento == 5:
                    raise
                time.sleep(0.08 * (intento + 1))
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _migrar(lista: list[dict]) -> dict:
        videos: dict = {}
        for e in lista:
            vid = id_video(e.get("fuente", "")) or "sin-video"
            if vid not in videos:
                carpeta = str(Path(e["ruta"]).parent) if e.get("ruta") else ""
                videos[vid] = {"id": vid, "url": e.get("fuente", ""), "titulo": "", "canal": "", "duracion": 0,
                               "miniatura": "", "creado": e.get("creado", ""), "carpeta": carpeta,
                               "pendiente_info": vid != "sin-video"}
            e["video_id"] = vid
        return {"version": 2, "videos": videos, "clips": lista}

    # ── clips ──
    def listar(self) -> list[dict]:
        """Todos los clips, más nuevos primero (compatibilidad)."""
        with self._lock:
            return [dict(e) for e in reversed(self._leer()["clips"])]

    def agregar(self, entrada: dict) -> None:
        with self._lock:
            d = self._leer()
            d["clips"] = [e for e in d["clips"] if e.get("id") != entrada["id"]] + [entrada]
            self._escribir(d)

    def actualizar(self, clip_id: str, **campos) -> None:
        with self._lock:
            d = self._leer()
            for e in d["clips"]:
                if e.get("id") == clip_id:
                    e.update(campos)
            self._escribir(d)

    def quitar(self, clip_id: str) -> None:
        with self._lock:
            d = self._leer()
            vid_asociado = None
            for e in d["clips"]:
                if e.get("id") == clip_id:
                    vid_asociado = e.get("video_id")
                    if e.get("miniatura"):
                        Path(e["miniatura"]).unlink(missing_ok=True)
                    if e.get("ruta"):
                        Path(e["ruta"]).unlink(missing_ok=True)
            d["clips"] = [e for e in d["clips"] if e.get("id") != clip_id]
            # Si el vídeo ya no tiene ningún clip restante en la biblioteca, limpiarlo del índice
            # para que la memoria de duplicados no impida volver a procesar el enlace si el usuario lo desea
            if vid_asociado:
                clips_restantes = [e for e in d["clips"] if e.get("video_id") == vid_asociado]
                if not clips_restantes:
                    v_entry = d["videos"].pop(vid_asociado, None)
                    if v_entry and v_entry.get("miniatura"):
                        Path(v_entry["miniatura"]).unlink(missing_ok=True)
            self._escribir(d)

    # ── vídeos ──
    def guardar_video(self, v: dict) -> None:
        with self._lock:
            d = self._leer()
            d["videos"][v["id"]] = {**d["videos"].get(v["id"], {}), **v}
            self._escribir(d)

    def quitar_video(self, vid: str) -> None:
        """Quita el vídeo y todos sus clips de la biblioteca (no borra los MP4 del disco)."""
        with self._lock:
            d = self._leer()
            for e in d["clips"]:
                if e.get("video_id") == vid and e.get("miniatura"):
                    Path(e["miniatura"]).unlink(missing_ok=True)
            v = d["videos"].pop(vid, None)
            if v and v.get("miniatura"):
                Path(v["miniatura"]).unlink(missing_ok=True)
            d["clips"] = [e for e in d["clips"] if e.get("video_id") != vid]
            self._escribir(d)

    def videos_con_clips(self) -> list[dict]:
        """[{vídeo..., 'clips': [clips en orden de aparición en el vídeo]}], el vídeo más nuevo primero."""
        with self._lock:
            d = self._leer()
            grupos = {vid: [] for vid in d["videos"]}
            for e in d["clips"]:
                grupos.setdefault(e.get("video_id", "sin-video"), []).append(dict(e))
            salida = []
            for vid in reversed(list(grupos)):
                v = dict(d["videos"].get(vid) or {"id": vid, "titulo": "Sin vídeo", "miniatura": "", "canal": "", "duracion": 0})
                v["clips"] = sorted(grupos[vid], key=lambda c: c.get("inicio", 0))
                if v["clips"]:
                    # Salvaguarda: si el vídeo padre no tiene título o miniatura, inferir de sus clips
                    if v.get("titulo") in ("Sin vídeo", "", None) or not v.get("miniatura"):
                        c0 = v["clips"][0]
                        if v.get("titulo") in ("Sin vídeo", "", None):
                            c_canal = c0.get("canal") or "Canal"
                            v["titulo"] = f"Directo de {c_canal}" if c0.get("plataforma") in ("twitch", "kick") else (c0.get("titulo") or "Vídeo Procesado")
                        if not v.get("miniatura"):
                            v["miniatura"] = c0.get("miniatura", "")
                        if not v.get("canal"):
                            v["canal"] = c0.get("canal", "")
                        if not v.get("avatar"):
                            v["avatar"] = c0.get("avatar", "")
                        if v.get("es_directo") is None:
                            v["es_directo"] = c0.get("plataforma") in ("twitch", "kick") or "live" in str(vid).lower()
                        if not v.get("plataforma"):
                            v["plataforma"] = c0.get("plataforma") or "stream"
                    salida.append(v)
            return salida

    def pendientes_info(self) -> list[dict]:
        with self._lock:
            return [dict(v) for v in self._leer()["videos"].values() if v.get("pendiente_info")]
