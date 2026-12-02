"""Detector de Energía Acústica y Picos de Emoción para Directos y Vídeos.
Inspirado en el algoritmo de Acoustic Waveform & Peak Detection de Opus Clip y Eklipse.gg.

Detecta gritos, carcajadas, reacciones exageradas (rage), subidas súbitas de volumen y momentos
de clímax sonoro analizando la envolvente RMS (Root-Mean-Square) en decibelios (dB).
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path
import numpy as np

log = logging.getLogger("zt.audio_energy")
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _caracteristicas_bloque_audio(bloque: np.ndarray, sample_rate: int = 16000) -> dict:
    """Extrae firma espectral y prosódica de un bloque PCM de 0.5s:
    distingue voz humana excitada / risa (300-3400 Hz + modulación rápida) frente a bajos/explosiones (<220 Hz)."""
    n = len(bloque)
    if n < 64:
        return {"ratio_vocal": 0.5, "zcr": 0.0, "prosodia": 0.0, "es_voz_humana": True}
    # 1. Zero-Crossing Rate normalizado
    signos = bloque >= 0
    zcr = float(np.mean(signos[1:] != signos[:-1]))
    # 2. Relación de energía vocal (300-3400 Hz) vs sub-graves (<220 Hz) via RFFT
    win = np.hanning(n).astype(np.float32)
    spec = np.abs(np.fft.rfft(bloque * win))
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    p_total = float(np.sum(spec * spec)) + 1e-9
    mask_vocal = (freqs >= 300.0) & (freqs <= 3400.0)
    mask_bass = (freqs >= 20.0) & (freqs < 220.0)
    e_vocal = float(np.sum(spec[mask_vocal] ** 2))
    e_bass = float(np.sum(spec[mask_bass] ** 2))
    ratio_vocal = e_vocal / max(1e-9, e_vocal + e_bass)
    # 3. Modulación prosódica (5 sub-ventanas de 100ms): risa/grito modula rápido frente a ruido constante
    sub_n = max(16, n // 5)
    sub_rms = [float(np.sqrt(np.mean(bloque[i * sub_n:(i + 1) * sub_n] ** 2))) for i in range(5)]
    med_s = float(np.mean(sub_rms)) + 1e-6
    prosodia = float(np.std(sub_rms) / med_s)
    es_voz = bool((ratio_vocal >= 0.44 and e_vocal / p_total >= 0.20) or zcr >= 0.04)
    return {
        "ratio_vocal": round(ratio_vocal, 3),
        "zcr": round(zcr, 4),
        "prosodia": round(prosodia, 3),
        "es_voz_humana": es_voz,
    }


def analizar_picos_energia(
    audio_o_video_path: Path,
    duracion_total: float | None = None,
    umbral_spike_db: float = 6.5,
) -> list[dict]:
    """Analiza la pista de audio y devuelve intervalos de alta energía y emoción sonora.

    Devuelve lista de momentos:
    [
        {
            "start": 14.0,
            "end": 48.0,
            "pico_seg": 22.5,
            "delta_db": 11.4,
            "tipo": "grito_euforia" | "risa_reaccion" | "pico_sonoro",
            "score_boost": 9.2
        },
        ...
    ]
    """
    ruta = Path(audio_o_video_path)
    if not ruta.exists():
        return []

    # Extraer audio PCM 16kHz mono a 16-bit por tubería FFmpeg ultrarrápida (~0.1s)
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-i", str(ruta),
        "-vn", "-ac", "1", "-ar", "16000",
        "-f", "s16le", "-c:a", "pcm_s16le", "pipe:1"
    ]

    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NOWIN)
        raw_audio, _ = proc.communicate(timeout=60)
    except Exception as e:
        log.warning("No se pudo extraer señal acústica para análisis de energía: %s", e)
        return []

    if not raw_audio or len(raw_audio) < 32000:  # Menos de 1 segundo
        return []

    samples = np.frombuffer(raw_audio, dtype=np.int16).astype(np.float32)
    sample_rate = 16000
    ventana_muestras = int(sample_rate * 0.5)  # Pasos de 0.5 segundos

    n_pasos = len(samples) // ventana_muestras
    if n_pasos < 4:
        return []

    # Calcular envolvente RMS por cada ventana de 0.5s (vectorizado con NumPy)
    total_muestras = n_pasos * ventana_muestras
    bloques = samples[:total_muestras].reshape(n_pasos, ventana_muestras)
    rms_arr = np.maximum(1.0, np.sqrt(np.mean(bloques * bloques, axis=1)))
    # Convertir a dB relativo
    db_arr = 20.0 * np.log10(rms_arr)

    # Filtrar silencios absolutos para no sesgar la mediana
    db_activos = db_arr[db_arr > 20.0]
    if len(db_activos) == 0:
        return []

    base_db = float(np.median(db_activos))
    std_db = float(np.std(db_activos))

    # Detectar picos donde el volumen supera la mediana + umbral
    delta_arr = db_arr - base_db
    picos_indices = np.where(delta_arr >= umbral_spike_db)[0]

    if len(picos_indices) == 0:
        return []

    # Agrupar índices contiguos en bloques de tiempo (momentos de 20s a 65s)
    intervalos_raw = []
    bloque_actual = [picos_indices[0]]

    for idx in picos_indices[1:]:
        if idx - bloque_actual[-1] <= 4:  # Separación máxima de 2 segundos entre picos
            bloque_actual.append(idx)
        else:
            intervalos_raw.append(bloque_actual)
            bloque_actual = [idx]
    if bloque_actual:
        intervalos_raw.append(bloque_actual)

    dur_max = duracion_total or (len(samples) / sample_rate)
    momentos_salida = []

    for bloque in intervalos_raw:
        t_ini_pico = bloque[0] * 0.5
        t_fin_pico = (bloque[-1] + 1) * 0.5
        delta_max = float(np.max(delta_arr[bloque]))
        # Descartar micro-golpes aislados (<0.5s) de intensidad moderada en vídeos largos (>2 min)
        if dur_max >= 120.0 and len(bloque) == 1 and delta_max < 10.5:
            continue
        pico_exacto = float(bloque[int(np.argmax(delta_arr[bloque]))] * 0.5)

        # Detectar patrón tensión -> explosión (calma previa >= 3s antes del estallido)
        idx0 = int(bloque[0])
        pasos_calma = 0
        for j in range(idx0 - 1, max(-1, idx0 - 17), -1):
            if delta_arr[j] <= 1.5:
                pasos_calma += 1
            else:
                break
        calma_previa_s = pasos_calma * 0.5
        es_tension_explosion = calma_previa_s >= 3.0

        # Contexto natural estilo Opus Clip:
        # 5s (o 7.5s si hubo tensión silenciosa previa) de preparación + desarrollo y desenlace
        margen_prev = 7.5 if es_tension_explosion else 5.0
        t_clip_ini = max(0.0, t_ini_pico - margen_prev)
        t_clip_fin = min(dur_max, max(t_clip_ini + 28.0, t_fin_pico + 16.0))

        # Clasificación enriquecida por firma espectral (voz excitada vs FX/graves de juego)
        feats_b = [_caracteristicas_bloque_audio(bloques[int(bi)], sample_rate) for bi in bloque]
        ratio_voc = float(np.mean([f["ratio_vocal"] for f in feats_b]))
        zcr_m = float(np.mean([f["zcr"] for f in feats_b]))
        pros_m = float(np.max([f["prosodia"] for f in feats_b]))
        es_voz = sum(1 for f in feats_b if f["es_voz_humana"]) >= max(1, len(feats_b) // 2)

        if not es_voz and ratio_voc < 0.40 and delta_max < 13.0:
            tipo = "efecto_juego"
            score = 7.4
        elif delta_max >= 12.0 or (es_voz and delta_max >= 10.0 and pros_m >= 0.35):
            tipo = "grito_euforia"
            score = 9.5
        elif delta_max >= 8.5 or (es_voz and pros_m >= 0.30):
            tipo = "risa_reaccion"
            score = 9.0
        else:
            tipo = "pico_sonoro"
            score = 8.6

        momentos_salida.append({
            "start": round(t_clip_ini, 2),
            "end": round(t_clip_fin, 2),
            "pico_seg": round(pico_exacto, 2),
            "delta_db": round(delta_max, 1),
            "tipo": tipo,
            "patron": "tension_explosion" if es_tension_explosion else "pico_continuo",
            "calma_previa_s": round(calma_previa_s, 1),
            "ratio_vocal": round(ratio_voc, 2),
            "zcr": round(zcr_m, 3),
            "prosodia": round(pros_m, 2),
            "es_voz_humana": bool(es_voz),
            "score_boost": score,
            "duracion": round(t_clip_fin - t_clip_ini, 1)
        })

    # Filtrar solapamientos manteniendo los más intensos
    momentos_salida = sorted(momentos_salida, key=lambda m: -m["delta_db"])
    filtrados = []
    for m in momentos_salida:
        if not any(not (m["end"] <= f["start"] + 5.0 or m["start"] >= f["end"] - 5.0) for f in filtrados):
            filtrados.append(m)

    log.info(
        "Acoustic Peak Engine: %d momentos de alta energía detectados (pico máx: +%.1f dB sobre base)",
        len(filtrados),
        filtrados[0]["delta_db"] if filtrados else 0.0
    )
    return sorted(filtrados, key=lambda m: m["start"])


def formatear_picos_para_gemini(picos: list[dict]) -> str:
    """Convierte los picos acústicos en texto contextual para el prompt de Gemini."""
    if not picos:
        return "No se detectaron anomalías acústicas fuertes."

    lineas = []
    for p in picos[:5]:
        lineas.append(
            f"- Entre {int(p['start'])}s y {int(p['end'])}s (Estallido en {int(p['pico_seg'])}s, "
            f"+{p['delta_db']} dB sobre la media): Reacción de {p['tipo'].replace('_', ' ').upper()}."
        )
    return "\n".join(lineas)


def formatear_picos_ventana(
    picos: list[dict] | None,
    ini_s: float = 0.0,
    fin_s: float | None = None,
    limite: int = 8,
) -> str:
    """Filtra y ordena los picos acústicos más intensos de una ventana [ini_s, fin_s] para el prompt de Gemini."""
    if not picos:
        return ""
    en_ventana = []
    for p in picos:
        pico_t = float(p.get("pico_seg", p.get("start", 0.0)))
        if pico_t >= ini_s - 5.0 and (fin_s is None or pico_t <= fin_s + 5.0):
            en_ventana.append(p)
    if not en_ventana:
        return ""
    top = sorted(en_ventana, key=lambda x: -float(x.get("delta_db", 0.0)))[:limite]
    top.sort(key=lambda x: float(x.get("pico_seg", x.get("start", 0.0))))
    lineas = []
    for p in top:
        pico_t = float(p.get("pico_seg", p.get("start", 0.0)))
        mm, ss = int(pico_t // 60), int(pico_t % 60)
        tipo = str(p.get("tipo", "pico_sonoro")).replace("_", " ").upper()
        extra_pat = " · TENSIÓN->EXPLOSIÓN" if p.get("patron") == "tension_explosion" else ""
        if p.get("es_voz_humana") and float(p.get("prosodia", 0.0)) >= 0.30:
            extra_voz = " · VOZ EXCITADA"
        elif p.get("es_voz_humana") is False:
            extra_voz = " · FX/BASS JUEGO"
        else:
            extra_voz = ""
        lineas.append(
            f"  * {pico_t:.1f}s ({mm:02d}:{ss:02d}) · +{float(p.get('delta_db', 0.0)):.1f} dB · "
            f"[{tipo}{extra_pat}{extra_voz}] (contexto aprox {int(p.get('start', pico_t))}s–{int(p.get('end', pico_t))}s)"
        )
    return "\n".join(lineas)


def detectar_cortes_ventana(
    video_path: Path,
    ini_s: float = 0.0,
    fin_s: float | None = None,
    umbral: float = 0.16,
    max_cortes: int = 35,
) -> list[float]:
    """Detecta cambios bruscos de escena o acción visual dentro de [ini_s, fin_s] escalando antes a 160x90 (muy rápido)."""
    vp = Path(video_path)
    if not vp.exists():
        return []
    ini = max(0.0, float(ini_s))
    dur = max(0.0, float(fin_s) - ini) if fin_s is not None else None
    if dur is not None and dur < 3.0:
        return []
    umbral_clamped = max(0.08, min(0.85, float(umbral)))
    cmd = ["ffmpeg", "-v", "info", "-ss", f"{ini:.2f}"]
    if dur is not None:
        cmd += ["-t", f"{dur:.2f}"]
    if dur is None or dur > 75.0:
        cmd += ["-skip_frame", "nokey"]
    cmd += [
        "-i", str(vp),
        "-vf", f"scale=160:90:flags=fast_bilinear,select='gt(scene,{umbral_clamped:.2f})',showinfo",
        "-an", "-sn", "-dn", "-f", "null", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=35, encoding="utf-8", errors="replace", creationflags=_NOWIN)
        cortes: list[float] = []
        for m in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", res.stderr or ""):
            t = round(ini + float(m.group(1)), 2)
            if not cortes or (t - cortes[-1]) >= 1.2:
                cortes.append(t)
                if len(cortes) >= max_cortes:
                    break
        return cortes
    except Exception:
        return []


def detectar_cortes_escena(video_path: Path, umbral: float = 0.35, max_cortes: int = 80) -> list[float]:
    """Detecta timestamps (en segundos) de cambios de plano/escena usando el filtro open-source de FFmpeg."""
    vp = Path(video_path)
    if not vp.exists():
        return []
    umbral_clamped = max(0.15, min(0.85, float(umbral)))
    cmd = [
        "ffmpeg", "-v", "info", "-i", str(vp),
        "-vf", f"fps=4,select='gt(scene,{umbral_clamped:.2f})',showinfo",
        "-an", "-f", "null", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=45, encoding="utf-8", errors="replace", creationflags=_NOWIN)
        cortes: list[float] = []
        for m in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", res.stderr or ""):
            t = round(float(m.group(1)), 2)
            if not cortes or (t - cortes[-1]) >= 1.0:
                cortes.append(t)
                if len(cortes) >= max_cortes:
                    break
        return cortes
    except Exception:
        return []
