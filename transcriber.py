"""Transcripción local con Faster-Whisper, con marcas de tiempo a nivel de palabra."""
from __future__ import annotations

import json
import logging
import os
import threading
import wave
import time
from pathlib import Path
from typing import Callable

import numpy as np

from config import Cancelado, Config

log = logging.getLogger("zt.transcriber")
_modelo, _clave = None, None  # se carga una vez (tarda) y se reutiliza; se recarga si cambia en Configuración
_MODELOS_CACHE: dict[tuple[str, str], object] = {}  # evita recargas en caliente cuando concurren VOD ('small') y Live ('base')
_whisper_lock = threading.Lock()
_prio_lock = threading.Lock()
_prio_cond = threading.Condition(_prio_lock)
_urgentes_esperando = 0


def _get_modelo(cfg: Config, model_override: str | None = None):
    global _modelo, _clave
    mod_nombre = (model_override or getattr(cfg, "whisper_model", "base") or "base").strip()
    clave = (mod_nombre, cfg.whisper_compute)
    if clave in _MODELOS_CACHE:
        _modelo = _MODELOS_CACHE[clave]
        _clave = clave
        return _modelo
    if _modelo is None or clave != _clave:
        from faster_whisper import WhisperModel
        log.info("Cargando Whisper '%s' (%s)…", *clave)
        cpu_n = os.cpu_count() or 4
        # Dejar 1 núcleo libre para mantener fluida la interfaz WebView2
        hilos_whisper = max(1, cpu_n - 1) if cpu_n >= 3 else cpu_n
        max_cache = 1 if getattr(cfg, "liberar_memoria_whisper", False) else 2
        while len(_MODELOS_CACHE) >= max_cache:
            viejo = next(iter(_MODELOS_CACHE))
            _MODELOS_CACHE.pop(viejo, None)
        _modelo = WhisperModel(mod_nombre, device="auto", compute_type=cfg.whisper_compute,
                               cpu_threads=hilos_whisper)
        _clave = clave
        _MODELOS_CACHE[clave] = _modelo
    return _modelo


_ALUCINACIONES_SUBS = (
    "subtítulos por", "subtítulos realizados por", "subtitulado por",
    "amara.org", "transcribed by", "captions by", "subtitles by",
    "gracias por ver el video", "gracias por ver el vídeo",
    "suscríbete al canal", "like and subscribe", "thank you for watching", "thanks for watching",
)


def _es_alucinacion_whisper(txt: str) -> bool:
    """Detecta créditos fantasmas, etiquetas musicales vacías y bucles repetitivos típicos de Whisper."""
    t = (txt or "").strip()
    if not t:
        return True
    tl = t.lower()
    if any(k in tl for k in _ALUCINACIONES_SUBS):
        return True
    sin_notas = t.replace("♪", "").replace("♫", "").strip(" .,-!?")
    if "♪" in t or "♫" in t:
        if len(sin_notas) < 4:
            return True
    if (sin_notas.startswith("[") and sin_notas.endswith("]")) or (sin_notas.startswith("(") and sin_notas.endswith(")")):
        if len(sin_notas) <= 32:
            return True
    pals = [p.strip(".,;:!?¡¿\"'").lower() for p in tl.split() if p.strip(".,;:!?¡¿\"'")]
    if len(pals) >= 6:
        if len(set(pals)) <= 2:
            return True
        rep = 1
        for k in range(1, len(pals)):
            rep = (rep + 1) if pals[k] == pals[k - 1] else 1
            if rep >= 5:
                return True
    return False


def _leer_wav(ruta: Path) -> np.ndarray:
    """Lee el WAV 16 kHz mono (PCM16) como float32 SIN pasar por PyAV (evita choques de versiones)."""
    with wave.open(str(ruta), "rb") as w:
        frames = w.readframes(w.getnframes())
    datos = np.frombuffer(frames, dtype=np.int16)
    del frames
    arr = datos.astype(np.float32)
    del datos
    arr *= (1.0 / 32768.0)
    return arr


def liberar_modelo_whisper() -> None:
    """Descarga el modelo Whisper de memoria RAM y fuerza la recolección de basura."""
    global _modelo, _clave
    if _modelo is not None or _MODELOS_CACHE:
        try:
            _MODELOS_CACHE.clear()
            del _modelo
        except Exception:
            pass
        _modelo, _clave = None, None
        try:
            from hardware import liberar_memoria
            liberar_memoria()
        except Exception:
            import gc
            gc.collect()
        log.info("Memoria RAM de Faster-Whisper liberada exitosamente.")


def transcribir(audio: Path, cfg: Config, stop: threading.Event | None = None,
                progreso: Callable[[float], None] | None = None,
                pause_check: Callable[[], bool] | None = None,
                guardar_json: bool = True,
                word_timestamps: bool = True,
                beam_override: int | None = None,
                model_override: str | None = None,
                prioridad_alta: bool = False) -> dict:
    """Devuelve {"segments": [{id,start,end,text,words:[{w,s,e}]}]} y lo guarda en JSON.
    Usa time-slicing (150s) en vídeos largos para ceder paso inmediato a Directos en Vivo (prioridad_alta=True)."""
    global _urgentes_esperando
    from diccionarios import obtener_glosario_combinado, obtener_prompt_whisper
    import re as _re_tr
    if stop is None:
        stop = threading.Event()

    senal = _leer_wav(audio)
    total_samples = len(senal)
    total_dur_s = total_samples / 16000.0
    slice_s = 150.0
    slice_n = int(slice_s * 16000)

    if prioridad_alta or total_dur_s <= 180.0 or total_samples == 0:
        tramos = [(0, total_samples, 0.0)]
    else:
        tramos = [(i, min(total_samples, i + slice_n), i / 16000.0) for i in range(0, total_samples, slice_n)]

    salida = []
    texto_prev = ""
    repeticiones = 0
    lang_final = (getattr(cfg, "idioma", "es") or "es").strip().lower() or "es"
    re_basura_no_latina = _re_tr.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff]+")

    if prioridad_alta:
        with _prio_cond:
            _urgentes_esperando += 1

    try:
        for idx_t, (i_ini, i_fin, offset_s) in enumerate(tramos):
            if stop.is_set():
                raise Cancelado()
            if not prioridad_alta:
                # Si hay directos en vivo esperando turno en Whisper, ceder paso antes del siguiente tramo largo
                with _prio_cond:
                    while _urgentes_esperando > 0:
                        if stop.is_set():
                            raise Cancelado()
                        _prio_cond.wait(timeout=0.6)

            with _whisper_lock:
                if stop.is_set():
                    raise Cancelado()
                modelo = _get_modelo(cfg, model_override=model_override)
                beam = max(1, int(beam_override if beam_override is not None else (getattr(cfg, "whisper_beam_size", 1) or 1)))
                idioma_cfg = (getattr(cfg, "idioma", "es") or "es").strip().lower()
                if idioma_cfg in ("auto", "detect", "detectar", ""):
                    idioma_cfg = "auto"
                elif idioma_cfg.startswith("en"):
                    idioma_cfg = "en"
                elif idioma_cfg.startswith("es"):
                    idioma_cfg = "es"
                lang_arg = None if idioma_cfg == "auto" else idioma_cfg
                kw = dict(
                    word_timestamps=bool(word_timestamps),
                    vad_filter=True,
                    vad_parameters=dict(min_silence_duration_ms=550, speech_pad_ms=200),
                    beam_size=beam,
                    no_speech_threshold=0.58,
                    log_prob_threshold=-0.95,
                    compression_ratio_threshold=2.2,
                    condition_on_previous_text=False,  # evita bucles de repetición en silencios largos
                    language=lang_arg,
                )

                # Inyectar jergas estrictamente separadas por idioma (ES vs EN) sin mezclar fonéticas.
                if idioma_cfg == "es":
                    paises = getattr(cfg, "paises_jergas", None)
                    estilo_mod = "alofoke" if (getattr(cfg, "modo_reality", False) or getattr(cfg, "modo_directo", "") == "alofoke") else "general"
                    prompt_dinamico = obtener_prompt_whisper(paises, cfg.glosario, estilo=estilo_mod, idioma="es")
                elif idioma_cfg == "en":
                    paises = getattr(cfg, "paises_jergas", None)
                    prompt_dinamico = obtener_prompt_whisper(paises, cfg.glosario, estilo="general", idioma="en")
                else:
                    gl_custom = (getattr(cfg, "glosario", "") or "").strip()
                    prompt_dinamico = gl_custom
                if prompt_dinamico:
                    kw["initial_prompt"] = prompt_dinamico[:220].strip()

                tramo_audio = senal[i_ini:i_fin]
                segmentos, info = modelo.transcribe(tramo_audio, **kw)
                lang_final = str(getattr(info, "language", "") or lang_final)
                lang_res = lang_final.lower()
                dur_log = info.duration if len(tramos) == 1 else total_dur_s
                if idx_t == 0:
                    log.info("Idioma: %s · duración: %.0f s (beam=%d, words=%s, tramos=%d)", info.language, dur_log, beam, bool(word_timestamps), len(tramos))

                for s in segmentos:
                    while pause_check and pause_check():
                        if stop.is_set():
                            raise Cancelado()
                        time.sleep(0.3)
                    if stop.is_set():
                        raise Cancelado()
                    if getattr(s, "no_speech_prob", 0.0) > 0.85:
                        continue
                    txt = s.text.strip()
                    if lang_res in ("es", "en", "pt", "fr", "it", "ca"):
                        txt = re_basura_no_latina.sub("", txt).strip()
                    if not txt or _es_alucinacion_whisper(txt):
                        continue
                    if txt.lower() == texto_prev.lower() and len(txt) > 3:
                        repeticiones += 1
                        if repeticiones >= 2:
                            continue
                    else:
                        repeticiones = 0
                    texto_prev = txt

                    palabras_limpias = []
                    for w in (getattr(s, "words", None) or []):
                        w_txt = w.word.strip()
                        if lang_res in ("es", "en", "pt", "fr", "it", "ca"):
                            w_txt = re_basura_no_latina.sub("", w_txt).strip()
                        if w_txt:
                            ws = round(float(w.start) + offset_s, 2)
                            we = round(float(w.end) + offset_s, 2)
                            if we - ws > 6.0:
                                ws = round(max(ws, we - 1.5), 2)
                            palabras_limpias.append({"w": w_txt, "s": ws, "e": we})

                    if word_timestamps and not palabras_limpias:
                        continue
                    salida.append({
                        "id": len(salida),
                        "start": round(float(s.start) + offset_s, 2),
                        "end": round(float(s.end) + offset_s, 2),
                        "text": " ".join(p["w"] for p in palabras_limpias) if palabras_limpias else txt,
                        "words": palabras_limpias,
                    })
                    if progreso and total_dur_s > 0:
                        progreso(min(1.0, (float(s.end) + offset_s) / total_dur_s))

        dur_out = round(total_dur_s, 2) if len(tramos) > 1 else info.duration
        del senal
        if guardar_json and getattr(cfg, "liberar_memoria_whisper", False):
            with _whisper_lock:
                liberar_modelo_whisper()
        else:
            try:
                from hardware import liberar_memoria
                liberar_memoria()
            except Exception:
                pass

        data = {"language": lang_final, "duration": dur_out, "segments": salida}
        if guardar_json:
            try:
                (audio.parent / "transcript.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        log.info("Transcripción lista: %d segmentos", len(salida))
        return data
    finally:
        if prioridad_alta:
            with _prio_cond:
                _urgentes_esperando = max(0, _urgentes_esperando - 1)
                if _urgentes_esperando == 0:
                    _prio_cond.notify_all()
