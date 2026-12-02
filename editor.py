"""Edición: auto-crop 9:16 que sigue la cara (o split-screen con 2 personas) + subtítulos karaoke,
título en pantalla y marca de agua (.ASS) + fundidos, todo en un render FFmpeg."""
from __future__ import annotations

import gc
import logging
import subprocess
import math
import os
import threading
import time
from functools import lru_cache
from pathlib import Path

import cv2
import ffmpeg
import numpy as np

from analyzer import Clip

log = logging.getLogger("zt.editor")
# CREATE_NO_WINDOW + BELOW_NORMAL_PRIORITY_CLASS: Windows da prioridad absoluta a la interfaz y al reproductor del usuario
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
# Semáforo global para que varios slots + editor manual no lancen más de 2 encodes pesados de FFmpeg a la vez
_FFMPEG_RENDER_SEM = threading.Semaphore(2)
# YuNet FaceDetectorYN muta setInputSize por instancia; serializar para uso multi-slot seguro
_DETECTOR_LOCK = threading.Lock()


# ───────────────────────── Detección de caras ─────────────────────────
# YuNet (detector oficial de OpenCV, funciona en OpenCV 4 y 5). Se descarga una sola vez junto al código.
MODELO = Path(__file__).with_name("face_detection_yunet_2023mar.onnx")
URLS_MODELO = [
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
]
MIN_CARA = 0.025  # ancho mínimo de una cara (fracción del frame) calibrado para capturar facecams de streamers (~16px en 640p / 48px en 1080p)
LOUDNORM_FILTER = "loudnorm=I=-14:LRA=11:TP=-1.0"  # Broadcast EBU R128 para TikTok, Reels y Shorts


def _asegurar_modelo() -> bool:
    if MODELO.exists() and MODELO.stat().st_size > 50_000:
        return True
    import requests
    for url in URLS_MODELO:
        try:
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            if len(r.content) > 50_000 and not r.content.startswith(b"version"):  # descarta punteros LFS
                MODELO.write_bytes(r.content)
                log.info("Modelo de caras descargado (%d KB)", len(r.content) // 1024)
                return True
        except Exception as e:
            log.warning("No pude bajar el modelo de caras (%s)", e)
    return False


@lru_cache(maxsize=1)  # se inicializa una sola vez para todos los clips
def _crear_detector():
    """Devuelve f(frame_bgr) -> [(cx, cy, ancho)] normalizados (0..1), de la cara más grande a la más chica.
    Cadena: YuNet → Haar (si existe) → sin detector (recorte centrado). Nunca rompe el render."""
    if hasattr(cv2, "FaceDetectorYN") and _asegurar_modelo():
        try:
            det = cv2.FaceDetectorYN.create(str(MODELO), "", (640, 360), 0.38, 0.3, 5000)

            def detectar(bgr):
                h, w = bgr.shape[:2]
                with _DETECTOR_LOCK:
                    det.setInputSize((w, h))
                    _, caras = det.detect(bgr)
                if caras is None:
                    return []
                out = [((x + fw / 2) / w, (y + fh / 2) / h, fw / w) for x, y, fw, fh in (c[:4] for c in caras)]
                return sorted([c for c in out if c[2] >= MIN_CARA and 0.04 <= c[1] <= 0.94 and 0.03 <= c[0] <= 0.97], key=lambda c: -c[2])
            log.info("Detector de caras: YuNet")
            return detectar
        except Exception as ex:
            log.warning("YuNet falló (%s)", ex)
    try:
        cascada = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if not cascada.empty():
            def detectar(bgr):
                h, w = bgr.shape[:2]
                caras = cascada.detectMultiScale(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), 1.1, 5, minSize=(40, 40))
                out = [((x + fw / 2) / w, (y + fh / 2) / h, fw / w) for x, y, fw, fh in caras]
                return sorted([c for c in out if c[2] >= MIN_CARA and 0.04 <= c[1] <= 0.94 and 0.03 <= c[0] <= 0.97], key=lambda c: -c[2])
            log.info("Detector de caras: Haar")
            return detectar
    except Exception:
        pass
    log.warning("Sin detector de caras disponible: el recorte irá centrado")
    return lambda bgr: []


def _frames(video: Path, ini: float, dur: float, paso: float, ancho: int, alto: int, solo_keyframes: bool = False):
    """Genera frames BGR reducidos (1 cada `paso` s) con FFmpeg por tubería.
    Si `solo_keyframes=True` (escaneo multimodal rápido de ventanas largas), hace seeks directos
    por índice (-ss antes de -i) con -an -sn -dn para tardar ~2-5s por ventana en lugar de minutos."""
    tam = ancho * alto * 3
    if solo_keyframes:
        step = max(float(paso), float(dur) / 16.0)
        t_cur = float(ini)
        t_fin = float(ini) + float(dur)
        frames_pyav: list[np.ndarray] = []
        pts_vistos: list[int | None] = []
        esperados = max(1, int(math.ceil(max(0.01, float(dur)) / step)))
        try:
            import av
            with av.open(str(video)) as cont:
                st = cont.streams.video[0]
                st.codec_context.skip_frame = "NONKEY"
                st.codec_context.thread_type = "AUTO"
                tb = float(st.time_base) if st.time_base else (1.0 / 1000.0)
                base_s = 0.0
                if st.start_time is not None and tb > 0:
                    base_s = float(st.start_time) * tb
                elif cont.start_time is not None:
                    base_s = float(cont.start_time) / float(getattr(av, "time_base", 1_000_000))
                if tb > 0:
                    while t_cur < t_fin:
                        seek_pts = max(0, int((base_s + t_cur) / tb))
                        cont.seek(seek_pts, stream=st, any_frame=False, backward=True)
                        try:
                            st.codec_context.flush_buffers()
                        except Exception:
                            pass
                        for fr in cont.decode(st):
                            pts_vistos.append(fr.pts)
                            frames_pyav.append(fr.reformat(width=ancho, height=alto, format="bgr24").to_ndarray())
                            break
                        t_cur += step
        except Exception:
            frames_pyav = []
            pts_vistos = []
        pts_unicos = len({p for p in pts_vistos if p is not None})
        avance_valido = (esperados <= 2) or (pts_unicos >= max(2, len(frames_pyav) // 2))
        if len(frames_pyav) >= max(1, esperados // 2) and avance_valido:
            for arr in frames_pyav:
                yield arr
            return
        t_cur = float(ini)
        while t_cur < t_fin:
            cmd = [
                "ffmpeg", "-v", "error", "-an", "-sn", "-dn",
                "-ss", f"{t_cur:.2f}", "-i", str(video),
                "-frames:v", "1", "-vf", f"scale={ancho}:{alto}:flags=fast_bilinear",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NOWIN)
            if len(res.stdout) >= tam:
                yield np.frombuffer(res.stdout[:tam], np.uint8).reshape(alto, ancho, 3)
            t_cur += step
        return

    cmd = [
        "ffmpeg", "-v", "error", "-an", "-sn", "-dn",
        "-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", str(video),
        "-vf", f"fps={1 / paso:.4f},scale={ancho}:{alto}:flags=fast_bilinear",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
    ]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    try:
        while True:
            buf = p.stdout.read(tam)
            if len(buf) < tam:
                break
            yield np.frombuffer(buf, np.uint8).reshape(alto, ancho, 3)
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


def _calcular_tramos_dinamicos(modos_frames: list[tuple[float, str]], dur: float, min_seg_sec: float = 7.0, max_tramos: int = 2) -> list[dict]:
    """Suaviza y agrupa los modos de encuadre por fotograma para evitar cambios bruscos o cortos (<7s)
    y limita a máximo 2 encuadres por clip para consistencia visual."""
    if not modos_frames:
        return [{"ini": 0.0, "fin": dur, "modo": "charla"}]

    bloques = []
    cur_modo = modos_frames[0][1]
    cur_ini = 0.0
    for t, m in modos_frames[1:]:
        if m != cur_modo:
            bloques.append({"ini": cur_ini, "fin": t, "modo": cur_modo})
            cur_modo = m
            cur_ini = t
    bloques.append({"ini": cur_ini, "fin": dur, "modo": cur_modo})

    if len(bloques) <= 1:
        return bloques

    # Fusión de tramos efímeros / parpadeos (< min_seg_sec) con el tramo adyacente dominante
    suavizados = [bloques[0]]
    for b in bloques[1:]:
        dur_b = b["fin"] - b["ini"]
        prev = suavizados[-1]
        if dur_b < min_seg_sec:
            prev["fin"] = b["fin"]
        elif prev["modo"] == b["modo"]:
            prev["fin"] = b["fin"]
        else:
            suavizados.append(b)

    if len(suavizados) > 1 and (suavizados[0]["fin"] - suavizados[0]["ini"]) < min_seg_sec:
        suavizados[1]["ini"] = 0.0
        suavizados.pop(0)

    # Limitar a como máximo max_tramos (ej. 2) fusionando el tramo más corto
    while len(suavizados) > max(1, max_tramos):
        idx_min = min(range(len(suavizados)), key=lambda i: suavizados[i]["fin"] - suavizados[i]["ini"])
        if idx_min == 0:
            suavizados[1]["ini"] = suavizados[0]["ini"]
            suavizados.pop(0)
        else:
            suavizados[idx_min - 1]["fin"] = suavizados[idx_min]["fin"]
            suavizados.pop(idx_min)
            # Consolidar si quedaron adyacentes iguales
            if idx_min < len(suavizados) and suavizados[idx_min - 1]["modo"] == suavizados[idx_min]["modo"]:
                suavizados[idx_min - 1]["fin"] = suavizados[idx_min]["fin"]
                suavizados.pop(idx_min)

    if suavizados:
        suavizados[0]["ini"] = 0.0
        suavizados[-1]["fin"] = dur

    return suavizados


def _dist_a_esquina(cx: float, cy: float) -> float:
    """Distancia mínima euclídea normalizada a una de las 4 esquinas de la pantalla."""
    return min(
        math.hypot(cx - 0.0, cy - 0.0),
        math.hypot(cx - 1.0, cy - 0.0),
        math.hypot(cx - 0.0, cy - 1.0),
        math.hypot(cx - 1.0, cy - 1.0),
    )


def _es_facecam_esquina(cx: float, cy: float, cw: float) -> bool:
    """Verifica con precisión si un rostro corresponde a una webcam fija o chroma de streamer/gamer en esquina o lateral."""
    # Rostro compacto típico de webcam/chroma streamer (2.5% a 21% del ancho 16:9).
    if not (0.025 <= cw <= 0.21):
        return False
    es_tl = (cx <= 0.34 and cy <= 0.40)
    es_tr = (cx >= 0.66 and cy <= 0.40)
    es_bl = (cx <= 0.30 and cy >= 0.60)
    es_br = (cx >= 0.70 and cy >= 0.60)
    # Permite streamers con chroma-key en la zona superior lateral aunque se inclinen algo hacia el centro
    en_esquina = (es_tl or es_tr or es_bl or es_br) and (_dist_a_esquina(cx, cy) <= 0.42 or (cy <= 0.36 and cw <= 0.14))
    es_borde_lat = (cx <= 0.24 or cx >= 0.76) and (0.12 <= cy <= 0.78) and cw <= 0.17
    return en_esquina or es_borde_lat


def _es_mesa_debate_multipers(caras: list[tuple]) -> bool:
    """Detecta si el frame muestra a >=2 personas de tamaño comparable conversando (debate/podcast/mesa),
    para NO confundir nunca a un panelista lateral con una webcam gamer de esquina."""
    validas = [c for c in caras if c[2] >= 0.036 and 0.05 <= c[1] <= 0.88]
    if len(validas) < 2:
        return False
    ord_tam = sorted(validas, key=lambda c: -c[2])
    c0, c1 = ord_tam[0], ord_tam[1]
    ratio_ok = (c0[2] <= 1.75 * max(0.01, c1[2]))
    mismo_plano_h = abs(c0[1] - c1[1]) <= 0.24
    # En un gamer solo con webcam superior + personaje abajo suele haber gran salto vertical u offset; en mesa/charla están a altura similar o son 3+
    return (len(ord_tam) >= 3 and ratio_ok) or (ratio_ok and mismo_plano_h and abs(c0[0] - c1[0]) >= 0.14)


def _construir_split_tramos(muestras: list[tuple], dur: float, min_tramo: float = 3.5, max_tramos: int = 4) -> list[dict]:
    """Agrupa las coordenadas de Split 50/50 por ángulo de cámara estable para no promediar planos incompatibles."""
    if len(muestras) < 2 or dur < 7.0:
        return []
    grupos: list[list[tuple]] = [[muestras[0]]]
    for m in muestras[1:]:
        prev_l = float(np.median([g[1][0] for g in grupos[-1]]))
        prev_r = float(np.median([g[2][0] for g in grupos[-1]]))
        dx_l = abs(m[1][0] - prev_l)
        dx_r = abs(m[2][0] - prev_r)
        if dx_l >= 0.15 or dx_r >= 0.15:
            grupos.append([m])
        else:
            grupos[-1].append(m)
    if len(grupos) <= 1:
        return []

    tramos = []
    for idx_g, g in enumerate(grupos):
        ini_g = 0.0 if idx_g == 0 else g[0][0]
        fin_g = dur if idx_g == len(grupos) - 1 else grupos[idx_g + 1][0][0]
        tramos.append({
            "ini": float(ini_g),
            "fin": float(fin_g),
            "modo": "split_2",
            "izq": (float(np.median([x[1][0] for x in g])), float(np.median([x[1][1] for x in g]))),
            "der": (float(np.median([x[2][0] for x in g])), float(np.median([x[2][1] for x in g]))),
            "span_izq": float(np.percentile([x[3] for x in g], 80)),
            "span_der": float(np.percentile([x[4] for x in g], 80)),
            "_raw": list(g),
        })

    # Absorber parpadeos breves (< min_tramo) o exceso de tramos en el adyacente más parecido
    while len(tramos) > 1:
        cortos = [i for i, t in enumerate(tramos) if (t["fin"] - t["ini"]) < min_tramo]
        if not cortos and len(tramos) <= max_tramos:
            break
        idx_m = min(cortos, key=lambda i: tramos[i]["fin"] - tramos[i]["ini"]) if cortos else min(range(len(tramos)), key=lambda i: tramos[i]["fin"] - tramos[i]["ini"])
        vecino = 1 if idx_m == 0 else idx_m - 1
        combinado_raw = tramos[vecino]["_raw"] + tramos[idx_m]["_raw"]
        tramos[vecino]["ini"] = min(tramos[vecino]["ini"], tramos[idx_m]["ini"])
        tramos[vecino]["fin"] = max(tramos[vecino]["fin"], tramos[idx_m]["fin"])
        tramos[vecino]["_raw"] = combinado_raw
        tramos[vecino]["izq"] = (float(np.median([x[1][0] for x in combinado_raw])), float(np.median([x[1][1] for x in combinado_raw])))
        tramos[vecino]["der"] = (float(np.median([x[2][0] for x in combinado_raw])), float(np.median([x[2][1] for x in combinado_raw])))
        tramos[vecino]["span_izq"] = float(np.percentile([x[3] for x in combinado_raw], 80))
        tramos[vecino]["span_der"] = float(np.percentile([x[4] for x in combinado_raw], 80))
        tramos.pop(idx_m)

    if len(tramos) < 2:
        return []
    for t in tramos:
        t.pop("_raw", None)
    tramos[0]["ini"] = 0.0
    tramos[-1]["fin"] = float(dur)
    return tramos


_ANCLA_CACHE: dict[str, tuple[float, float, float] | None] = {}


def detectar_camara_global_video(video: Path, duracion: float | None = None) -> tuple[float, float, float] | None:
    """Escanea muestras repartidas por el vídeo para detectar webcam/chroma fija de streamer.
    Ignora debates multi-persona (podcasts/mesa redonda) para nunca activar Gamer en tertulias."""
    try:
        key = str(Path(video).resolve())
    except Exception:
        key = str(video)
    if key in _ANCLA_CACHE:
        return _ANCLA_CACHE[key]

    try:
        if not duracion or duracion <= 0:
            pr = ffmpeg.probe(str(video))
            duracion = float(pr.get("format", {}).get("duration", 0) or 0)
        if not duracion or duracion < 10.0:
            _ANCLA_CACHE[key] = None
            return None
        detectar = _crear_detector()
        hits = []
        debate_hits = 0

        def _evaluar_pass(solo_kf: bool, paso_val: float):
            nonlocal debate_hits
            for frame in _frames(Path(video), ini=max(3.0, duracion * 0.04), dur=duracion * 0.88, paso=paso_val, ancho=480, alto=270, solo_keyframes=solo_kf):
                try:
                    caras = detectar(frame)
                except Exception:
                    caras = []
                if _es_mesa_debate_multipers(caras):
                    debate_hits += 1
                    continue
                c_esq = [c for c in caras if _es_facecam_esquina(c[0], c[1], c[2]) and c[1] <= 0.74 and c[2] >= 0.030]
                if c_esq:
                    c_esq.sort(key=lambda c: _dist_a_esquina(c[0], c[1]))
                    b = c_esq[0]
                    # Incluir a otras personas sentadas dentro de la misma webcam del streamer
                    grupo = [f for f in caras if abs(f[0] - b[0]) <= 0.28 and abs(f[1] - b[1]) <= 0.20 and f[2] >= 0.025]
                    if len(grupo) >= 2:
                        gx1 = max(0.0, min(f[0] - max(0.055, f[2] * 1.20) for f in grupo))
                        gx2 = min(1.0, max(f[0] + max(0.055, f[2] * 1.20) for f in grupo))
                        gy_m = float(np.mean([f[1] for f in grupo]))
                        gt_m = float(max(f[2] for f in grupo))
                        hits.append(((gx1 + gx2) / 2.0, gy_m, gt_m, max(0.24, gx2 - gx1)))
                    else:
                        hits.append((b[0], b[1], b[2], 0.0))

        paso_probe = max(10.0, (duracion * 0.88) / 7.0)
        _evaluar_pass(True, paso_probe)
        # Si keyframes escasos o chroma parcial dieron < 2 hits y no parece debate, probar 4 seeks exactos
        if len(hits) < 2 and debate_hits < 2:
            hits.clear()
            _evaluar_pass(False, max(20.0, (duracion * 0.88) / 4.0))

        if debate_hits >= 2:
            _ANCLA_CACHE[key] = None
            return None

        if len(hits) >= 2:
            xs = [h[0] for h in hits]
            ys = [h[1] for h in hits]
            ts = [h[2] for h in hits]
            spans_c = [h[3] for h in hits if len(h) >= 4 and h[3] > 0.0]
            # Comprobar que al menos 2 hits coinciden en la misma esquina/zona estable
            frac_izq = sum(1 for x in xs if x <= 0.5) / len(xs)
            frac_arr = sum(1 for y in ys if y <= 0.5) / len(ys)
            if (frac_izq >= 0.7 or frac_izq <= 0.3) and (frac_arr >= 0.7 or frac_arr <= 0.3) and (max(xs) - min(xs) <= 0.26) and (max(ys) - min(ys) <= 0.24):
                span_med = float(np.percentile(spans_c, 80)) if spans_c else 0.0
                ancla = (float(np.median(xs)), float(np.median(ys)), float(np.median(ts)), span_med)
                log.info("Ancla global de webcam detectada en vídeo: pos=(%.2f, %.2f) tam=%.3f span=%.2f (%d muestras)",
                         ancla[0], ancla[1], ancla[2], ancla[3], len(hits))
                _ANCLA_CACHE[key] = ancla
                return ancla
    except Exception as ex:
        log.debug("Scan de ancla global omitido: %s", ex)
    _ANCLA_CACHE[key] = None
    return None


def analizar_escena(video: Path, ini: float, fin: float, src_w: int, src_h: int, crop_w: int, paso: float = 0.5, forzar_gaming: bool = False, cam_anchor: tuple[float, float, float] | None = None, sensible_charla: bool = False, permitir_gamer: bool = True):
    """Un solo pase: trayectoria del recorte 9:16 (cara principal) + si hay DOS personas visibles
    + clasificación adaptativa por fotograma para composición multi-escena dinámica.
    Si `forzar_gaming=True`, protege la facecam en esquina y evita perseguir NPCs de juegos."""
    dur_clip = max(0.0, float(fin) - float(ini))
    if cam_anchor is not None and len(cam_anchor) >= 3:
        dur_a = max(0.1, dur_clip)
        ax, ay, aw = float(cam_anchor[0]), float(cam_anchor[1]), float(cam_anchor[2])
        aspan = float(cam_anchor[3]) if len(cam_anchor) >= 4 else 0.0
        escena_fast = {
            "frac_dos": 0.0,
            "n_dos": 0,
            "frac_cara": 1.0,
            "tam_cara_media": aw,
            "n_cam_esquina": 5,
            "pos_cam_esquina": (ax, ay),
            "tam_cam_esquina": aw,
            "cam_span_x": aspan if aspan > 0.0 else None,
            "es_cam_esquina": True,
            "pos_cara": (ax, ay),
            "n": 5,
            "izq": None,
            "der": None,
            "span_izq": 0.25,
            "span_der": 0.25,
            "tramos_dinamicos": [{"ini": 0.0, "fin": dur_a, "modo": "gamer"}],
            "es_multitramo": False,
        }
        return [(0.0, float(max(0, src_w - crop_w) // 2))], escena_fast

    usar_kf_rapido = False
    if paso == 0.5:
        if dur_clip > 90.0:
            paso = 1.0
        elif dur_clip > 45.0:
            paso = 0.75
    detectar = _crear_detector()
    max_x = src_w - crop_w
    actual = None  # Calibración: se inicializa directamente centrado en el rostro del primer frame
    ancho = 640
    alto = max(2, int(ancho * src_h / src_w) // 2 * 2)
    puntos, n, n_dos, izqs, ders = [], 0, 0, [], []
    n_multitud = 0
    spans_izq, spans_der = [], []
    split_samples = []
    tam_caras, pos_caras, n_cam_esquina = [], [], 0
    pos_cam_esquinas = []
    tam_cam_esquinas = []
    cam_spans_x = []
    modos_frames = []
    parches_boca_prev = {}
    hablante_activo_x = None
    t_ultimo_cambio = 0.0
    prev_thumb = None

    for k, frame in enumerate(_frames(video, ini, fin - ini, paso, ancho, alto, solo_keyframes=usar_kf_rapido)):
        t_f = k * paso
        n += 1
        corte_camara = False
        try:
            thumb_now = cv2.resize(frame, (64, 36)).astype(np.int16)
            if prev_thumb is not None and float(np.mean(np.abs(thumb_now - prev_thumb))) >= 24.0:
                corte_camara = True
            prev_thumb = thumb_now
        except Exception:
            pass
        if corte_camara:
            parches_boca_prev.clear()
            hablante_activo_x = None
        try:
            caras = detectar(frame)
        except Exception:  # un frame raro no debe tumbar el clip
            caras = []

        modo_f = "centrado"
        caras_validas = []
        if caras:
            # Filtrar caras para descartar falsos positivos extremos o caras diminutas en el fondo
            caras_validas = [c for c in caras if c[2] >= 0.045 and 0.06 <= c[1] <= 0.84 and 0.04 <= c[0] <= 0.96]
            if not caras_validas:
                caras_validas = [c for c in caras if c[2] >= 0.032 and 0.05 <= c[1] <= 0.88]

        es_debate_multi = (not forzar_gaming) and _es_mesa_debate_multipers(caras_validas or caras)

        # Detección específica de facecam de streamer (solo cuando NO es una mesa redonda/debate con varias personas y el nicho admite gamer)
        c_esquinas = [c for c in caras if _es_facecam_esquina(c[0], c[1], c[2])] if (permitir_gamer and not es_debate_multi) else []
        en_webcam_cluster = False
        if c_esquinas:
            # Ordenar por cercanía a la esquina más próxima (el streamer está anclado a la esquina)
            c_esquinas.sort(key=lambda c: _dist_a_esquina(c[0], c[1]))
            mejor_esq = c_esquinas[0]
            grupo_cam = [f for f in caras if abs(f[0] - mejor_esq[0]) <= 0.28 and abs(f[1] - mejor_esq[1]) <= 0.20 and f[2] >= 0.025]
            n_cam_esquina += 1
            if len(grupo_cam) >= 2:
                en_webcam_cluster = True
                gx1 = max(0.0, min(f[0] - max(0.055, f[2] * 1.20) for f in grupo_cam))
                gx2 = min(1.0, max(f[0] + max(0.055, f[2] * 1.20) for f in grupo_cam))
                pos_cam_esquinas.append(((gx1 + gx2) / 2.0, float(np.mean([f[1] for f in grupo_cam]))))
                tam_cam_esquinas.append(float(max(f[2] for f in grupo_cam)))
                cam_spans_x.append(max(0.24, gx2 - gx1))
            else:
                pos_cam_esquinas.append(mejor_esq[:2])
                tam_cam_esquinas.append(mejor_esq[2])

        if caras_validas:
            # Ordenar por tamaño descendente (la cara más grande y nítida en primer plano)
            caras_validas = sorted(caras_validas, key=lambda c: -c[2])
            c_main = caras_validas[0]

            # Verificar si la cara principal es claramente dominante (streamer / creador en primer plano)
            es_creador_dominante = len(caras_validas) >= 2 and (caras_validas[0][2] >= 1.55 * caras_validas[1][2])

            if len(caras_validas) >= 2 and not es_creador_dominante and not en_webcam_cluster:
                # En escenas con mucha gente, filtrar figurantes diminutos al fondo (< 60% del rostro principal)
                tam_ref = caras_validas[0][2]
                candidatos_hab = [c for c in caras_validas if c[2] >= tam_ref * 0.60][:4]
                if len(candidatos_hab) < 2:
                    candidatos_hab = caras_validas[:2]
                caras_horiz = sorted(candidatos_hab, key=lambda c: c[0])
                actividades = []
                nuevos_parches = {}
                for c in caras_horiz:
                    fcx, fcy, fcw = c[:3]
                    y_m1 = max(0, min(alto - 2, int((fcy - fcw * 0.20) * alto)))
                    y_m2 = max(y_m1 + 2, min(alto, int((fcy + fcw * 0.55) * alto)))
                    x_m1 = max(0, min(ancho - 2, int((fcx - fcw * 0.30) * ancho)))
                    x_m2 = max(x_m1 + 2, min(ancho, int((fcx + fcw * 0.30) * ancho)))

                    # Emparejar boca previa por posición espacial (evita falsos saltos si entra/sale otra persona)
                    clave_slot = int(round(fcx * 8.0))
                    prev_p = parches_boca_prev.get(clave_slot)
                    if prev_p is None:
                        # Ojo: los parches son arrays de NumPy. `a or b` intenta evaluar
                        # el array como booleano y lanza ValueError cuando tiene >1
                        # elemento (slot vecino ocupado). Comprobar None explícitamente.
                        prev_p = parches_boca_prev.get(clave_slot - 1)
                        if prev_p is None:
                            prev_p = parches_boca_prev.get(clave_slot + 1)

                    try:
                        patch_raw = cv2.cvtColor(frame[y_m1:y_m2, x_m1:x_m2], cv2.COLOR_BGR2GRAY)
                        patch_norm = cv2.resize(patch_raw, (36, 28)).astype(float)
                        nuevos_parches[clave_slot] = patch_norm
                        if prev_p is not None and not corte_camara:
                            diff_act = float(np.mean(np.abs(patch_norm - prev_p)))
                            actividades.append((diff_act, c))
                        else:
                            actividades.append((0.0, c))
                    except Exception:
                        actividades.append((0.0, c))
                parches_boca_prev = nuevos_parches

                if actividades:
                    max_diff, mejor_c = max(actividades, key=lambda m: m[0])
                    if hablante_activo_x is None:
                        hablante_activo_x = mejor_c[0]
                        c_main = mejor_c
                    else:
                        act_actual = next(
                            (d for d, ch in actividades if abs(ch[0] - hablante_activo_x) <= 0.14),
                            None,
                        )
                        c_actual = next(
                            (ch for _, ch in actividades if abs(ch[0] - hablante_activo_x) <= 0.14),
                            None,
                        )
                        tiempo_en_plano = t_f - t_ultimo_cambio
                        # En el encuadre manual "Hablante Activo (IA)" el relevo debe notarse:
                        # separación y ventaja oral más sensibles, con permanencia mínima de 1 s.
                        # El modo automático conserva los umbrales originales (sin cambios).
                        if sensible_charla:
                            sep_relevo = 0.08
                            umbral_relevo = max(1.15, (act_actual or 0.0) * 1.15)
                            permanencia_min = 1.0
                        else:
                            sep_relevo = 0.14
                            umbral_relevo = max(2.2, (act_actual or 0.0) * 1.35)
                            permanencia_min = 2.2
                        if (c_actual is None or (abs(mejor_c[0] - hablante_activo_x) > sep_relevo and max_diff >= umbral_relevo and tiempo_en_plano >= permanencia_min)):
                            hablante_activo_x = mejor_c[0]
                            t_ultimo_cambio = t_f
                            c_main = mejor_c
                        else:
                            hablante_activo_x = c_actual[0]
                            c_main = c_actual
            else:
                c_main = caras_validas[0]
                hablante_activo_x = c_main[0]

            cx, cy, cw_f = c_main[:3]
            # Si hay 2 personas cercanas que caben juntas dentro del encuadre 9:16, centrar entre ambas para no cortar caras
            if not forzar_gaming and len(caras_validas) == 2 and not en_webcam_cluster:
                c0, c1 = caras_validas[0], caras_validas[1]
                dx_par = abs(c0[0] - c1[0])
                ratio_par = c0[2] / max(0.01, c1[2])
                if dx_par <= 0.22 and ratio_par <= 1.55 and abs(c0[1] - c1[1]) <= 0.22:
                    cx = (c0[0] + c1[0]) / 2.0
                    cy = (c0[1] + c1[1]) / 2.0
            tam_caras.append(cw_f)
            pos_caras.append((cx, cy))

            # Facecam en esquina (solo si se detectó un rostro de streamer y NO un debate multi-persona)
            es_cam_esq = bool(c_esquinas)

            span_grupo = (max(c[0] for c in caras_validas) - min(c[0] for c in caras_validas)) if len(caras_validas) >= 2 else 0.0
            es_multitud_frame = (len(caras_validas) >= 4) or (len(caras_validas) == 3 and span_grupo >= 0.48)
            if es_multitud_frame and not es_cam_esq and not en_webcam_cluster:
                n_multitud += 1

            # 1. Split-Screen 50/50: Solo si hay exactamente 2-3 interlocutores claros (PROHIBIDO en multitudes de >=4 personas)
            if 2 <= len(caras_validas) <= 3 and not es_multitud_frame and not es_creador_dominante and not en_webcam_cluster:
                caras_ord = sorted(caras_validas, key=lambda c: c[0])
                # Buscar punto de corte natural si hay separación espacial entre los interlocutores
                punto_corte = 0.50
                gaps = [(caras_ord[i + 1][0] - caras_ord[i][0], (caras_ord[i + 1][0] + caras_ord[i][0]) / 2)
                        for i in range(len(caras_ord) - 1)]
                if gaps:
                    max_gap, mid_gap = max(gaps, key=lambda g: g[0])
                    if max_gap >= (0.14 if forzar_gaming else 0.18):
                        punto_corte = mid_gap

                g_izq = [c for c in caras_ord if c[0] < punto_corte]
                g_der = [c for c in caras_ord if c[0] >= punto_corte]

                # Si una mitad quedó vacía por inclinación del plano, dividir por la brecha máxima
                if not g_izq and len(caras_ord) >= 2:
                    g_izq = [caras_ord[0]]
                    g_der = caras_ord[1:]
                elif not g_der and len(caras_ord) >= 2:
                    g_izq = caras_ord[:-1]
                    g_der = [caras_ord[-1]]

                if g_izq and g_der and len(g_izq) <= 2 and len(g_der) <= 2:
                    # Bounding box con margen generoso de hombros/orejas para evitar caras cortadas en los bordes
                    izq_min = max(0.0, min(c[0] - max(0.075, c[2] * 1.45) for c in g_izq))
                    izq_max = min(1.0, max(c[0] + max(0.075, c[2] * 1.45) for c in g_izq))
                    span_i = max(0.24, izq_max - izq_min)
                    ref_x_izq = (izq_min + izq_max) / 2
                    ref_y_izq = float(np.mean([c[1] for c in g_izq]))

                    der_min = max(0.0, min(c[0] - max(0.075, c[2] * 1.45) for c in g_der))
                    der_max = min(1.0, max(c[0] + max(0.075, c[2] * 1.45) for c in g_der))
                    span_d = max(0.24, der_max - der_min)
                    ref_x_der = (der_min + der_max) / 2
                    ref_y_der = float(np.mean([c[1] for c in g_der]))

                    dist_x = ref_x_der - ref_x_izq
                    tam_max = max(max(c[2] for c in g_izq), max(c[2] for c in g_der))
                    tam_min = min(min(c[2] for c in g_izq), min(c[2] for c in g_der))
                    ratio_tam = tam_min / max(0.001, tam_max)

                    min_dist_split = 0.20 if forzar_gaming else 0.34
                    min_ratio_split = 0.50 if forzar_gaming else 0.58
                    min_tam_split = 0.050 if forzar_gaming else 0.055
                    if (dist_x >= min_dist_split) and (ratio_tam >= min_ratio_split) and (tam_min >= min_tam_split):
                        split_samples.append((t_f, (ref_x_izq, ref_y_izq), (ref_x_der, ref_y_der), span_i, span_d))
                        n_dos += 1
                        izqs.append((ref_x_izq, ref_y_izq))
                        ders.append((ref_x_der, ref_y_der))
                        spans_izq.append(span_i)
                        spans_der.append(span_d)
                        modo_f = "split_2"
                    elif es_cam_esq:
                        modo_f = "gamer"
                    else:
                        modo_f = "charla"
                elif es_cam_esq:
                    modo_f = "gamer"
                else:
                    modo_f = "charla"
            elif es_multitud_frame and not es_cam_esq and not en_webcam_cluster:
                modo_f = "cinematic" if span_grupo >= 0.34 else "charla"
            elif es_cam_esq:
                modo_f = "gamer"
            else:
                modo_f = "charla"

            objetivo = float(np.clip(cx * src_w - crop_w / 2, 0, max_x))
            if actual is None:
                # Encuadre instantáneo desde segundo 0: rostro 100% centrado en pantalla vertical
                actual = objetivo
            else:
                dist_actual = objetivo - actual
                deadzone_px = (0.095 if not forzar_gaming else 0.06) * crop_w  # Zona muerta más estable en reality/charla
                suavizado = 0.22 if not forzar_gaming else 0.32
                if corte_camara or abs(dist_actual) >= 0.45 * crop_w:
                    # En corte duro de cámara o salto de plano grande, re-centrar al instante sin paneo al vacío
                    actual = objetivo
                elif abs(dist_actual) > deadzone_px:
                    # Amortiguación cinemática suave y fluida
                    actual = actual + suavizado * dist_actual
        else:
            # Si se pierde la detección en un fotograma aislado, mantener la última posición centrada
            modo_f = "cinematic" if actual is None else "charla"

        if actual is None:
            actual = max_x / 2

        puntos.append((t_f, float(np.clip(actual, 0, max_x))))
        modos_frames.append((t_f, modo_f))

    dur_analisis = max(0.1, fin - ini)
    # Streamer consistente: en nicho gaming basta presencia sostenida en la misma esquina (>= 18%)
    # para proteger la facecam y evitar que caras realistas de NPCs roben el encuadre.
    misma_esquina = False
    if len(pos_cam_esquinas) >= 2:
        xs = [p[0] for p in pos_cam_esquinas]
        ys = [p[1] for p in pos_cam_esquinas]
        frac_izq = sum(1 for x in xs if x <= 0.5) / len(xs)
        frac_arriba = sum(1 for y in ys if y <= 0.5) / len(ys)
        mismo_lado_h = (frac_izq >= 0.78 or frac_izq <= 0.22)
        mismo_lado_v = (frac_arriba >= 0.78 or frac_arriba <= 0.22)
        estabilidad_espacial = ((max(xs) - min(xs)) <= 0.20) and ((max(ys) - min(ys)) <= 0.20)
        misma_esquina = mismo_lado_h and mismo_lado_v and estabilidad_espacial

    umbral_frac_esq = 0.16 if forzar_gaming else 0.25
    min_det_esq = 2 if forzar_gaming else 3
    tam_med_c = float(np.median(tam_caras)) if tam_caras else 0.0
    # Si hay facecam estable en esquina y los otros rostros no son grandes de estudio/podcast, proteger la facecam
    max_frac_dos = 0.35 if forzar_gaming else (0.48 if (misma_esquina and tam_med_c < 0.12) else 0.25)
    es_streamer_flag = (
        n_cam_esquina >= min_det_esq
        and (n_cam_esquina / max(1, n)) >= umbral_frac_esq
        and (n_dos / max(1, n)) < max_frac_dos
        and misma_esquina
    )

    # Si se detectó presencia consistente de streamer/facecam en el clip o ancla global del vídeo,
    # unificar a 'gamer' evitando saltos a cinematic/split_2 con NPCs o cutscenes oscuras
    if not es_streamer_flag and cam_anchor is not None:
        es_podcast_real = (n >= 4 and (n_dos / max(1, n)) >= 0.58 and len(tam_caras) >= 4 and float(np.median(tam_caras)) >= 0.13)
        if not es_podcast_real:
            es_streamer_flag = True
            if not pos_cam_esquinas:
                pos_cam_esquinas.append((cam_anchor[0], cam_anchor[1]))
            if not tam_cam_esquinas:
                tam_cam_esquinas.append(cam_anchor[2])

    if es_streamer_flag:
        modos_frames = [(t, "gamer") for t, _ in modos_frames]
        tramos_din = [{"ini": 0.0, "fin": dur_analisis, "modo": "gamer"}]
    elif forzar_gaming:
        # En nicho gaming sin facecam de esquina detectada, usar foco gamer centrado limpio (sin perseguir NPCs en 'charla')
        modos_frames = [(t, "gamer") for t, _ in modos_frames]
        tramos_din = [{"ini": 0.0, "fin": dur_analisis, "modo": "gamer"}]
    else:
        tramos_din = _calcular_tramos_dinamicos(modos_frames, dur_analisis, min_seg_sec=(9.0 if not forzar_gaming else 7.0))

    mediana = lambda L: tuple(float(np.median([p[i] for p in L])) for i in (0, 1)) if L else None  # noqa: E731
    escena = {
        "frac_dos": (n_dos / n) if n else 0.0,
        "n_dos": n_dos,
        "n_multitud": n_multitud,
        "frac_multitud": (n_multitud / n) if n else 0.0,
        "frac_cara": (len(tam_caras) / n) if n else 0.0,
        "tam_cara_media": float(np.median(tam_caras)) if tam_caras else 0.0,
        "n_cam_esquina": n_cam_esquina,
        "pos_cam_esquina": mediana(pos_cam_esquinas),
        "tam_cam_esquina": float(np.median(tam_cam_esquinas)) if tam_cam_esquinas else None,
        "cam_span_x": float(np.percentile(cam_spans_x, 80)) if cam_spans_x else None,
        "es_cam_esquina": es_streamer_flag,
        "pos_cara": mediana(pos_caras),
        "n": n,
        "izq": mediana(izqs),
        "der": mediana(ders),
        "span_izq": float(np.percentile(spans_izq, 75)) if spans_izq else 0.25,
        "span_der": float(np.percentile(spans_der, 75)) if spans_der else 0.25,
        "tramos_dinamicos": tramos_din,
        "split_tramos": _construir_split_tramos(split_samples, fin - ini),
        "es_multitramo": len(tramos_din) >= 2 and not es_streamer_flag,
    }
    return (puntos or [(0.0, float(actual if actual is not None else max_x / 2))]), escena


def analizar_encuadre_ia_manual(video: Path, clip, paso: float = 0.5, cache_dir: Path | None = None) -> dict:
    """Calcula los keyframes reales de 'Hablante Activo (IA)' y las cajas de '2 Podcast'
    para el editor manual (se guarda en clip.encuadre_ia y se comparte entre preview y render).
    Incluye caché en disco (tolerante a ajustes de ±1.5s) para evitar repetir ~45s de análisis.
    """
    import hashlib
    import json
    import tempfile
    import ffmpeg as _ffmpeg

    video = Path(video)
    ini, fin = float(clip.start), float(clip.end)
    dur = max(0.0, fin - ini)

    # Caché en disco usando work_dir/cache (o carpeta temporal, sin ensuciar la carpeta del vídeo fuente)
    try:
        st = video.stat()
        f_size, f_mtime = int(st.st_size), int(st.st_mtime)
    except OSError:
        f_size, f_mtime = 0, 0

    c_root = (Path(cache_dir) / "encuadre_ia_manual") if cache_dir else (Path(tempfile.gettempdir()) / "thunderclips_encuadre_ia")
    vid_sig = hashlib.sha1(f"{video.resolve()}|{f_size}|{f_mtime}".encode("utf-8", errors="ignore")).hexdigest()[:16]

    if f_size > 0 and c_root.is_dir():
        for cf in sorted(c_root.glob(f"{vid_sig}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                cached = json.loads(cf.read_text(encoding="utf-8"))
                c_ini = float(cached.get("start", -999))
                c_fin = float(cached.get("end", -999))
                c_paso = float(cached.get("paso", paso))
                c_kf = cached.get("keyframes")
                c_cajas = cached.get("cajas")
                if (
                    abs(c_paso - float(paso)) < 0.05
                    and abs(ini - c_ini) <= 1.5
                    and abs(fin - c_fin) <= 1.5
                    and isinstance(c_kf, list) and len(c_kf) >= 2
                    and isinstance(c_cajas, list) and len(c_cajas) >= 2
                ):
                    dt = c_ini - ini
                    kf_shift = []
                    for pt in c_kf:
                        t_new = max(0.0, min(dur, round(float(pt[0]) + dt, 3)))
                        x_new = float(pt[1])
                        if not kf_shift or t_new > kf_shift[-1][0]:
                            kf_shift.append([t_new, x_new])
                    if kf_shift[0][0] > 0.0:
                        kf_shift.insert(0, [0.0, kf_shift[0][1]])
                    if kf_shift[-1][0] < dur:
                        kf_shift.append([round(dur, 3), kf_shift[-1][1]])
                    if len(kf_shift) >= 2:
                        return {
                            "keyframes": kf_shift,
                            "cajas": c_cajas,
                            "src_w": int(cached["src_w"]),
                            "src_h": int(cached["src_h"]),
                            "crop_w": int(cached["crop_w"]),
                            "duracion": round(dur, 3),
                            "n_keyframes": len(kf_shift),
                            "desde_cache": True,
                        }
            except Exception:
                continue

    probe = _ffmpeg.probe(str(video))
    info = next(s for s in probe.get("streams", []) if s.get("codec_type") == "video")
    src_w, src_h = int(info["width"]), int(info["height"])
    crop_w = min(int(src_h * 9 / 16) // 2 * 2, src_w // 2 * 2)

    kf, escena = analizar_escena(
        video, ini, fin, src_w, src_h, crop_w,
        paso=paso, forzar_gaming=False, sensible_charla=True,
    )

    keyframes = [[round(max(0.0, float(t)), 3), round(float(x), 1)] for t, x in kf]
    if not keyframes:
        keyframes = [[0.0, float((src_w - crop_w) / 2)]]
    if keyframes[0][0] > 0.0:
        keyframes.insert(0, [0.0, keyframes[0][1]])
    if keyframes[-1][0] < dur:
        keyframes.append([round(dur, 3), keyframes[-1][1]])

    max_x = max(0, src_w - crop_w)
    keyframes = [[t, max(0.0, min(float(max_x), x))] for t, x in keyframes]

    # Cajas normalizadas para 2 Podcast (izquierda / derecha). Cada caja usa la
    # proporción 9:8 de un panel 1080x960: engloba al grupo sin estirarlo.
    izq, der = escena.get("izq"), escena.get("der")
    if izq and der:
        si = float(escena.get("span_izq") or 0.30)
        sd = float(escena.get("span_der") or 0.30)
        cajas = [
            _caja_split_9a8(izq[0], izq[1], si, src_w, src_h),
            _caja_split_9a8(der[0], der[1], sd, src_w, src_h),
        ]
    else:
        cajas = [
            _caja_split_9a8(0.25, 0.40, 0.30, src_w, src_h),
            _caja_split_9a8(0.75, 0.40, 0.30, src_w, src_h),
        ]

    res = {
        "keyframes": keyframes,
        "cajas": cajas,
        "src_w": src_w,
        "src_h": src_h,
        "crop_w": crop_w,
        "duracion": round(dur, 3),
        "n_keyframes": len(keyframes),
    }
    if f_size > 0:
        try:
            c_root.mkdir(parents=True, exist_ok=True)
            tramo_sig = hashlib.sha1(f"{ini:.2f}:{fin:.2f}:{paso:.2f}".encode("utf-8")).hexdigest()[:12]
            c_file = c_root / f"{vid_sig}_{tramo_sig}.json"
            payload = {"start": ini, "end": fin, "paso": float(paso), **res}
            c_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            viejos = sorted(c_root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for ob in viejos[150:]:
                ob.unlink(missing_ok=True)
        except Exception:
            pass
    return res


def _sumar_arbol_expr(terminos: list[str]) -> str:
    """Agrupa una lista de términos en árbol binario balanceado para evitar desbordar
    el límite de recursión del parser av_expr_parse de FFmpeg (~100 términos encadenados)."""
    if len(terminos) == 1:
        return terminos[0]
    mitad = len(terminos) // 2
    izq = _sumar_arbol_expr(terminos[:mitad])
    der = _sumar_arbol_expr(terminos[mitad:])
    return f"({izq}+{der})"


def _expr_x(kf: list[tuple[float, float]], umbral_corte_px: float = 220.0) -> str:
    """x(t): paneo cinemático suave en movimientos normales, y salto rápido en cortes duros de cámara."""
    terminos = [f"{kf[0][1]:.1f}"]
    t_ult, x_ult = kf[0]
    for (t1, x1) in kf[1:]:
        dx = x1 - x_ult
        # Filtrar micro-vibraciones (< 10 px) salvo cambios fuertes, evitando expresiones gigantes
        if abs(dx) >= 10.0:
            dt = max(0.08, t1 - t_ult)
            if abs(dx) >= umbral_corte_px:
                dt_snap = min(0.08, dt)
                t_ini_snap = max(t_ult, t1 - dt_snap)
                terminos.append(f"({dx:.1f})*(0.5*(1-cos(clip((t-{t_ini_snap:.2f})/{dt_snap:.2f},0,1)*PI)))")
            else:
                terminos.append(f"({dx:.1f})*(0.5*(1-cos(clip((t-{t_ult:.2f})/{dt:.2f},0,1)*PI)))")
            t_ult, x_ult = t1, x1
    return _sumar_arbol_expr(terminos)


# ───────────────────────── Subtítulos ASS: karaoke + título + marca de agua ─────────────────────────
ASS_HEAD = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Karaoke,__FONT__,__SUB__,__PRIMARY__,__SECONDARY__,__OUTLINE_COL__,__BACK_COL__,__BOLD__,0,0,0,100,100,0,0,__BORDER_STYLE__,__OUTLINE__,__SHADOW__,__ALIGN__,60,60,__MV__,1
Style: Titulo,Arial Black,__TAM_TIT__,__COLOR_TIT__,__COLOR_TIT__,&H00000000,&HB8000000,-1,0,0,0,100,100,0,0,3,8,0,__ALIGN_TIT__,70,70,__MV_TIT__,1
Style: Marca,Arial,44,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,9,40,40,170,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

EMOJIS_PALABRAS_CLAVE = {
    "dinero": "💰", "plata": "💰", "cuarto": "💰", "cuartos": "💰", "cash": "💰", "dolar": "💰",
    "dolares": "💰", "millon": "💰", "millones": "💰", "pagar": "💰", "comprar": "💰", "rico": "💰",
    "fuego": "🔥", "candela": "🔥", "prendio": "🔥", "quema": "🔥", "viral": "🔥", "duro": "🔥",
    "loco": "🤯", "locura": "🤯", "increible": "🤯", "wao": "🤯", "diablo": "🤯", "diache": "🤯",
    "muerto": "💀", "muerte": "💀", "mataron": "💀", "rip": "💀",
    "policia": "🚨", "preso": "🚨", "carcel": "🚨", "problema": "🚨", "alerta": "🚨",
    "rey": "👑", "reina": "👑", "corona": "👑", "jefe": "👑", "bichote": "👑", "top": "👑",
    "mira": "👀", "ojo": "👀", "chequea": "👀", "atento": "👀",
    "risa": "😂", "chiste": "😂", "jaja": "😂",
    "amor": "❤️", "mujer": "❤️", "jeva": "❤️", "corazon": "❤️",
    "musica": "🎵", "cantar": "🎵", "cancion": "🎵", "dembow": "🎵", "trap": "🎵"
}

PLANTILLAS_SUBTITULOS = {
    "hormozi": {
        "font": "Arial Black",
        "primary": "&H0015CCFA",     # Amarillo Hormozi (#facc15 en BGR)
        "secondary": "&H00FFFFFF",   # Blanco
        "outline_col": "&H00000000",
        "back_col": "&H80000000",
        "bold": -1,
        "outline": 8,
        "shadow": 2,
        "tam_defecto": 78,
        "palabras_max": 3
    },
    "beast": {
        "font": "Arial Black",
        "primary": "&H004444EF",     # Rojo MrBeast (#ef4444 en BGR)
        "secondary": "&H00FFFFFF",   # Blanco
        "outline_col": "&H00000000",
        "back_col": "&H80000000",
        "bold": -1,
        "outline": 9,
        "shadow": 2,
        "tam_defecto": 80,
        "palabras_max": 3
    },
    "mrbeast": {
        "font": "Arial Black",
        "primary": "&H004444EF",
        "secondary": "&H00FFFFFF",
        "outline_col": "&H00000000",
        "back_col": "&H80000000",
        "bold": -1,
        "outline": 9,
        "shadow": 2,
        "tam_defecto": 80,
        "palabras_max": 3
    },
    "neon": {
        "font": "Arial Black",
        "primary": "&H00EED322",     # Cian Neón (#22d3ee en BGR)
        "secondary": "&H00FFFFFF",
        "outline_col": "&H00332004",
        "back_col": "&H80000000",
        "bold": -1,
        "outline": 7,
        "shadow": 3,
        "tam_defecto": 76,
        "palabras_max": 3
    },
    "clean": {
        "font": "Arial",
        "primary": "&H00FFFFFF",     # Blanco limpio
        "secondary": "&H00CBD5E1",   # Gris claro
        "outline_col": "&H00000000",
        "back_col": "&H40000000",
        "bold": -1,
        "outline": 5,
        "shadow": 1,
        "tam_defecto": 70,
        "palabras_max": 3
    },
    "minimalista": {
        "font": "Arial",
        "primary": "&H00FFFFFF",     # Blanco limpio
        "secondary": "&H00CCCCCC",   # Gris claro
        "outline_col": "&H00000000",
        "back_col": "&H40000000",
        "bold": -1,
        "outline": 4,
        "shadow": 1,
        "tam_defecto": 70,
        "palabras_max": 3
    },
    "urbano": {
        "font": "Arial Black",
        "primary": "&H00FFFF00",     # Cian eléctrico
        "secondary": "&H00FFAAFF",   # Violeta / Rosa
        "outline_col": "&H00000000",
        "back_col": "&H80000000",
        "bold": -1,
        "outline": 7,
        "shadow": 2,
        "tam_defecto": 78,
        "palabras_max": 3
    }
}


def _t(seg: float) -> str:
    cs = int(round(max(seg, 0) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(txt: str) -> str:
    return str(txt or "").replace("\\", "").replace("{", "").replace("}", "").replace("\r", " ").replace("\n", " ").strip()


def _hex_a_ass_bgr(hex_col: str | None, default_ass: str) -> str:
    """Convierte '#RRGGBB' al formato ASS '&H00BBGGRR'."""
    if not hex_col or not isinstance(hex_col, str):
        return default_ass
    h = hex_col.strip().lstrip("#")
    if len(h) == 6 and all(c in "0123456789abcdefABCDEF" for c in h):
        rr, gg, bb = h[0:2].upper(), h[2:4].upper(), h[4:6].upper()
        return f"&H00{bb}{gg}{rr}"
    return default_ass


def generar_ass(palabras: list[dict], ini: float, dur: float, ruta: Path, titulo: str = "", marca: str = "",
                cfg=None, split: bool = False, posicion: str = "abajo",
                tam_sub: int | None = None, plantilla_id: str | None = None,
                tam_tit: int | None = None, pos_tit: str | float | dict | None = None,
                mostrar_titulo: bool = True, color_resalte: str | None = None,
                duracion_hud: str | float | None = None, color_titulo: str | None = None,
                palabras_por_linea: int | None = None, fuente: str | None = None,
                borde: int | None = None, sombra: int | None = None,
                fondo: bool | None = None, split_50_50: bool = False) -> None:
    """Karaoke por palabra con plantillas dinámicas (Hormozi, Beast, Neon, Clean, Urbano)."""
    plantilla_id = (plantilla_id or getattr(cfg, "sub_plantilla", "hormozi") or "hormozi").lower()
    p_cfg = dict(PLANTILLAS_SUBTITULOS.get(plantilla_id, PLANTILLAS_SUBTITULOS["hormozi"]))
    if fuente:
        p_cfg["font"] = str(fuente)[:80]
    if borde is not None:
        p_cfg["outline"] = max(0, min(16, int(borde)))
    if sombra is not None:
        p_cfg["shadow"] = max(0, min(10, int(sombra)))
    if fondo:
        p_cfg["back_col"] = "&H99000000"
    if color_resalte:
        p_cfg["primary"] = _hex_a_ass_bgr(color_resalte, p_cfg["primary"])
    col_tit_ass = _hex_a_ass_bgr(color_titulo, "&H00FFFFFF")
    usar_emojis = bool(getattr(cfg, "sub_emojis", False))

    n_pal = int(palabras_por_linea) if (palabras_por_linea and int(palabras_por_linea) > 0) else getattr(cfg, "sub_palabras", p_cfg["palabras_max"])
    n_pal = max(1, min(6, int(n_pal)))
    tam = int(tam_sub) if tam_sub is not None else getattr(cfg, "sub_tamano", p_cfg["tam_defecto"])
    tam = max(30, min(140, tam))
    opac = getattr(cfg, "marca_opacidad", 60)
    alpha = f"{int(round(255 * (100 - opac) / 100)):02X}"

    grupos, actual = [], []
    max_chars_grupo = max(26, 9 * n_pal)
    for w in palabras:
        txt_w = str(w.get("w") or "").strip()
        if not txt_w:
            continue
        largo = sum(len(x["w"]) for x in actual) + len(txt_w)
        if actual and (len(actual) >= n_pal or w["s"] - actual[-1]["e"] > 0.45 or largo > max_chars_grupo):
            grupos.append(actual)
            actual = []
        actual.append(w)
    if actual:
        grupos.append(actual)

    # Reemplazo de variables de plantilla ASS con soporte de posición 2D y tamaño dinámico de Título (HUD)
    tam_tit_val = int(tam_tit) if tam_tit is not None else getattr(cfg, "tamano_titulo", 50)
    tam_tit_val = max(28, min(110, tam_tit_val))
    if split and tam_tit is None:
        tam_tit_val = min(46, tam_tit_val)

    # En modo Gamer ancla el HUD justo bajo el divisor (y=690); en Split 50/50 (y=960) lo pone arriba (y=120) sin tapar la cara superior
    align_tit = "8"
    mv_tit = "120" if split_50_50 else ("690" if split else "230")
    tag_tit_pos_override = ""

    pos_tit_x = None
    pos_tit_num = None
    try:
        if isinstance(pos_tit, dict):
            if "x" in pos_tit or "pos_x" in pos_tit:
                pos_tit_x = float(pos_tit.get("x", pos_tit.get("pos_x", 0.50)))
            pos_tit_num = float(pos_tit.get("y", pos_tit.get("pos_y", 0.12)))
        elif isinstance(pos_tit, (int, float)):
            pos_tit_num = float(pos_tit)
        elif isinstance(pos_tit, str):
            pt_str = pos_tit.strip().lower()
            if "," in pt_str:
                partes_t = pt_str.split(",")
                pos_tit_x = float(partes_t[0].replace("%", "").strip())
                pos_tit_num = float(partes_t[1].replace("%", "").strip())
            elif pt_str.replace(".", "", 1).replace("%", "").isdigit() or (pt_str.startswith("-") and pt_str[1:].replace(".", "", 1).isdigit()):
                pos_tit_num = float(pt_str.replace("%", "").strip())
    except (ValueError, TypeError):
        pos_tit_num = None
        pos_tit_x = None

    if pos_tit_num is not None:
        if pos_tit_num > 1.0:
            pos_tit_num = pos_tit_num / 100.0
        pos_tit_num = max(0.04, min(0.90, pos_tit_num))
        if pos_tit_x is not None:
            if pos_tit_x > 1.0:
                pos_tit_x = pos_tit_x / 100.0
            pos_tit_x = max(0.10, min(0.90, pos_tit_x))
            tx_px = int(round(1080 * pos_tit_x))
            ty_px = int(round(1920 * pos_tit_num))
            tag_tit_pos_override = f"\\an5\\pos({tx_px},{ty_px})"
            align_tit = "5"
            mv_tit = "0"
        else:
            align_tit = "8"
            mv_tit = str(int(1920 * pos_tit_num))
    else:
        pos_tit_efectiva = str(pos_tit or "").lower().strip()
        if pos_tit_efectiva in ("arriba", "top"):
            align_tit = "8"
            mv_tit = "200"
        elif pos_tit_efectiva in ("centro", "center"):
            align_tit = "5"
            mv_tit = "0"
        elif pos_tit_efectiva in ("abajo", "bottom"):
            align_tit = "2"
            mv_tit = "320"

    align_sub = "2"
    mv_sub = "350" if split else "370"

    # Soporte para arrastre y posicionamiento libre 2D de subtítulos (horizontal X y vertical Y)
    pos_x_num = None
    pos_y_num = None
    tag_pos_override = ""

    try:
        if isinstance(posicion, dict):
            if "x" in posicion or "pos_x" in posicion:
                pos_x_num = float(posicion.get("x", posicion.get("pos_x", 0.50)))
            if "y" in posicion or "pos_y" in posicion:
                pos_y_num = float(posicion.get("y", posicion.get("pos_y", 0.76)))
        elif isinstance(posicion, (int, float)):
            pos_y_num = float(posicion)
            pos_x_num = 0.50
        elif isinstance(posicion, str):
            p_str = posicion.strip().lower()
            if "," in p_str:
                partes = p_str.split(",")
                px = float(partes[0].replace("%", "").strip())
                py = float(partes[1].replace("%", "").strip())
                pos_x_num = px
                pos_y_num = py
            elif p_str.replace(".", "", 1).replace("%", "").isdigit() or (p_str.startswith("-") and p_str[1:].replace(".", "", 1).isdigit()):
                pos_y_num = float(p_str.replace("%", "").strip())
                pos_x_num = 0.50
            elif p_str in ("arriba", "centro", "abajo"):
                pos_y_num = None
                pos_x_num = None
    except (ValueError, TypeError):
        pos_x_num = None
        pos_y_num = None

    if pos_y_num is not None:
        if pos_y_num > 1.0:
            pos_y_num = pos_y_num / 100.0
        pos_y_num = max(0.08, min(0.92, pos_y_num))

        if pos_x_num is not None:
            if pos_x_num > 1.0:
                pos_x_num = pos_x_num / 100.0
            pos_x_num = max(0.12, min(0.88, pos_x_num))
        else:
            pos_x_num = 0.50

        # En ASS PlayResX=1080, PlayResY=1920 con \an5\pos(X, Y) centramos con precisión 2D
        pos_x_px = int(round(1080 * pos_x_num))
        pos_y_px = int(round(1920 * pos_y_num))
        tag_pos_override = f"{{\\an5\\pos({pos_x_px},{pos_y_px})}}"
        align_sub = "5"
        mv_sub = "0"
    else:
        pos_efectiva = str(posicion or getattr(cfg, "posicion_subtitulos", "abajo")).lower().strip()
        if pos_efectiva == "arriba":
            align_sub = "8"
            mv_sub = "260"
        elif pos_efectiva == "centro":
            align_sub = "5"
            mv_sub = "0"
        else:  # abajo (zona segura inferior 9:16: despejada de HUD y acción central)
            align_sub = "2"
            mv_sub = "350" if split else "370"

    cab = (ASS_HEAD
           .replace("__FONT__", p_cfg["font"])
           .replace("__SUB__", str(tam))
           .replace("__TAM_TIT__", str(tam_tit_val))
           .replace("__PRIMARY__", p_cfg["primary"])
           .replace("__SECONDARY__", p_cfg["secondary"])
           .replace("__OUTLINE_COL__", p_cfg["outline_col"])
           .replace("__BACK_COL__", p_cfg["back_col"])
           .replace("__BOLD__", str(p_cfg["bold"]))
           .replace("__BORDER_STYLE__", "3" if fondo else "1")
           .replace("__OUTLINE__", str(p_cfg["outline"]))
           .replace("__SHADOW__", str(p_cfg["shadow"]))
           .replace("__ALIGN__", align_sub)
           .replace("__MV__", mv_sub)
           .replace("__ALIGN_TIT__", align_tit)
           .replace("__MV_TIT__", mv_tit)
           .replace("__COLOR_TIT__", col_tit_ass))

    lineas = [cab]
    # Cálculo dinámico de la duración del HUD / Gancho en pantalla
    dur_hud_str = str(duracion_hud or "").strip().lower()
    if dur_hud_str in ("siempre", "full", "todo", "clip_completo"):
        fin_titulo = max(dur - 0.1, 1.0)
    elif dur_hud_str:
        try:
            val_sec = float(dur_hud_str.replace("s", "").replace("seg", ""))
            fin_titulo = max(1.0, min(val_sec, dur - 0.2))
        except (ValueError, TypeError):
            fin_titulo = min(7.0 if dur <= 40 else 5.5, dur - 0.5)
    else:
        fin_titulo = min(7.0 if dur <= 40 else 5.5, dur - 0.5)

    if mostrar_titulo and titulo and fin_titulo > 1.0:
        lineas.append(f"Dialogue: 2,{_t(0.2)},{_t(fin_titulo)},Titulo,,0,0,0,,{{{tag_tit_pos_override}\\fad(250,250)}}{_esc(titulo)}\n")

    for g in grupos:
        txt = ""
        emoji_grupo = ""
        if usar_emojis:
            for w in g:
                pal_limpia = _esc(w["w"]).lower().strip(".,;:?!¡¿\"'")
                if pal_limpia in EMOJIS_PALABRAS_CLAVE:
                    emoji_grupo = " " + EMOJIS_PALABRAS_CLAVE[pal_limpia]
                    break

        for i, w in enumerate(g):
            sig_real = min(g[i + 1]["s"], float(w["e"]) + 0.08) if i + 1 < len(g) else float(w["e"])
            cs = max(1, int(round((sig_real - float(w["s"])) * 100)))
            sufijo = emoji_grupo if (i == len(g) - 1 and emoji_grupo) else ""
            txt += f"{{\\kf{cs}}}{_esc(w['w']).upper()}{sufijo} "
        lineas.append(f"Dialogue: 0,{_t(g[0]['s'] - ini)},{_t(g[-1]['e'] - ini)},Karaoke,,0,0,0,,{tag_pos_override}{txt.strip()}\n")

    if marca:
        posiciones = ["\\an9\\pos(1040,170)", "\\an1\\pos(40,1700)"]
        t, k = 0.0, 0
        while t < dur:
            fin = min(t + 6.0, dur)
            lineas.append(f"Dialogue: 1,{_t(t)},{_t(fin)},Marca,,0,0,0,,"
                          f"{{{posiciones[k % 2]}\\alpha&H{alpha}&\\fad(300,300)}}{_esc(marca)}\n")
            t, k = fin, k + 1

    ruta.write_text("".join(lineas), encoding="utf-8")


def recortar_clip_video(ruta_mp4: Path, ruta_salida: Path, inicio_rel: float, dur_nueva: float) -> bool:
    """Recorta un clip ya generado en base a timestamps afinados por transcripción.
    Mantiene sincronía A/V exacta (<1 frame) incluso en clips con desfase de cabecera o VFR."""
    try:
        fmt_s = 0.0
        tiene_aud = True
        try:
            pr = ffmpeg.probe(str(ruta_mp4))
            fmt_s = max(0.0, float((pr.get("format") or {}).get("start_time") or 0.0))
            tiene_aud = any(s.get("codec_type") == "audio" for s in (pr.get("streams") or []))
        except Exception:
            pass
        t_rec = max(0.0, float(inicio_rel)) + fmt_s
        # -ss antes de -i busca desde fmt_s del contenedor; nunca sumarle fmt_s o saltaría más allá de trim
        pre = max(0.0, float(inicio_rel) - 4.0)
        pre_args = ["-ss", f"{pre:.3f}"] if pre > 0.05 else []
        vf = f"trim=start={t_rec:.3f}:duration={dur_nueva:.3f},setpts=PTS-{t_rec:.3f}/TB,fps=30"
        af_args = (
            ["-af", f"atrim=start={t_rec:.3f}:duration={dur_nueva:.3f},asetpts=PTS-{t_rec:.3f}/TB,aresample=async=1:min_hard_comp=0.050:first_pts=0"]
            if tiene_aud else []
        )
        cmd = [
            "ffmpeg", "-v", "error", "-y",
            *pre_args, "-copyts", "-i", str(ruta_mp4),
            "-vf", vf, *af_args,
            "-fps_mode", "cfr", "-t", f"{dur_nueva:.3f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            str(ruta_salida)
        ]
        subprocess.run(cmd, capture_output=True, timeout=120, creationflags=_NOWIN)
        return ruta_salida.exists() and ruta_salida.stat().st_size > 0
    except Exception as e:
        log.error("Error al recortar clip %s: %s", ruta_mp4.name, e)
        return False


# ───────────────────────── Render final ─────────────────────────
CPU = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]


@lru_cache(maxsize=1)
def _codificador() -> list[str]:
    """Prueba una vez si hay encoder por hardware (Intel QSV / NVIDIA NVENC); si no, CPU."""
    for nombre, args in (("h264_qsv", ["-c:v", "h264_qsv", "-global_quality", "24", "-preset", "veryfast", "-look_ahead", "0"]),
                         ("h264_nvenc", ["-c:v", "h264_nvenc", "-cq", "23", "-preset", "p4"])):
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=640x360:d=0.2",
                            *args, "-f", "null", "-"], check=True, capture_output=True, timeout=20,
                           creationflags=_NOWIN)
            log.info("Codificador por hardware: %s", nombre)
            return args
        except Exception:
            continue
    log.info("Codificador: libx264 (CPU)")
    return CPU


def _caja_split_9a8(cx: float, cy: float, span: float, src_w: int, src_h: int) -> dict:
    """Caja normalizada con la misma proporción 9:8 que cada panel del split vertical.

    Cada mitad del resultado 1080x1920 mide 1080x960 (9:8). Recortar el origen con
    esta misma proporción evita estirar al hablante al escalar cada panel.
    """
    ratio_panel = 9.0 / 8.0
    span = max(0.18, float(span or 0.24))
    alto_px = float(np.clip(span * src_w * 1.05, src_h * 0.30, src_h * 0.86))
    ancho_px = alto_px * ratio_panel
    if ancho_px > src_w:
        ancho_px = float(src_w)
        alto_px = ancho_px / ratio_panel
    x = float(np.clip(float(cx) * src_w - ancho_px / 2.0, 0.0, src_w - ancho_px))
    y = float(np.clip(float(cy) * src_h - alto_px * 0.42, 0.0, src_h - alto_px))
    return {
        "x": round(x / src_w, 4), "y": round(y / src_h, 4),
        "w": round(ancho_px / src_w, 4), "h": round(alto_px / src_h, 4),
    }


def _filtro_split_segmento(in_pad: str, out_pad: str, escena: dict, src_w: int, src_h: int) -> str:
    # Cajas calculadas por el Editor Manual (2 Podcast IA): se respetan tal cual para
    # que preview y render usen exactamente el mismo recorte 9:8, sin deformación.
    cajas_ia = escena.get("cajas_ia")
    if isinstance(cajas_ia, list) and len(cajas_ia) >= 2:
        try:
            def _rect_ia(caja):
                cw = max(2, int(float(caja["w"]) * src_w) // 2 * 2)
                ch = max(2, int(float(caja["h"]) * src_h) // 2 * 2)
                x = max(0, min(src_w - cw, int(float(caja["x"]) * src_w) // 2 * 2))
                y = max(0, min(src_h - ch, int(float(caja["y"]) * src_h) // 2 * 2))
                return cw, ch, x, y

            cw_a, ch_a, xa, ya = _rect_ia(cajas_ia[0])
            cw_b, ch_b, xb, yb = _rect_ia(cajas_ia[1])
            return (f"[{in_pad}]split=2[a_{out_pad}][b_{out_pad}];"
                    f"[a_{out_pad}]crop={cw_a}:{ch_a}:{xa}:{ya},"
                    f"scale=1080:960:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:960,setsar=1[t_{out_pad}];"
                    f"[b_{out_pad}]crop={cw_b}:{ch_b}:{xb}:{yb},"
                    f"scale=1080:960:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:960,setsar=1[u_{out_pad}];"
                    f"[t_{out_pad}][u_{out_pad}]vstack=inputs=2,"
                    f"drawbox=y=959:w=1080:h=2:color=0x0b0f17@0.90:t=fill,setsar=1,format=yuv420p[{out_pad}]")
        except (KeyError, TypeError, ValueError):
            pass

    izq_ref = escena.get("izq") or (0.25, 0.4)
    der_ref = escena.get("der") or (0.75, 0.4)
    span_i = escena.get("span_izq") or 0.25
    span_d = escena.get("span_der") or 0.25

    # Bloque A (Superior / Interlocutor o Grupo Izquierdo): adaptado a la amplitud de las caras
    target_w_a = span_i * src_w * 1.38
    cw_a = int(np.clip(target_w_a, src_h * 0.45 * 9 / 8, src_w)) // 2 * 2
    ch_a = int(cw_a * 8 / 9) // 2 * 2
    if ch_a > src_h:
        ch_a = src_h // 2 * 2
        cw_a = int(ch_a * 9 / 8) // 2 * 2

    # Bloque B (Inferior / Interlocutor o Grupo Derecho, e.g. sofá o varios invitados)
    target_w_b = span_d * src_w * 1.38
    cw_b = int(np.clip(target_w_b, src_h * 0.45 * 9 / 8, src_w)) // 2 * 2
    ch_b = int(cw_b * 8 / 9) // 2 * 2
    if ch_b > src_h:
        ch_b = src_h // 2 * 2
        cw_b = int(ch_b * 9 / 8) // 2 * 2

    def pos_a(cx: float, cy: float) -> tuple[int, int]:
        x = float(np.clip(cx * src_w - cw_a / 2, 0, src_w - cw_a))
        y = float(np.clip(cy * src_h - ch_a * 0.38, 0, src_h - ch_a))
        return int(x) // 2 * 2, int(y) // 2 * 2

    def pos_b(cx: float, cy: float) -> tuple[int, int]:
        x = float(np.clip(cx * src_w - cw_b / 2, 0, src_w - cw_b))
        y = float(np.clip(cy * src_h - ch_b * 0.38, 0, src_h - ch_b))
        return int(x) // 2 * 2, int(y) // 2 * 2

    xa, ya = pos_a(*izq_ref)
    xb, yb = pos_b(*der_ref)

    return (f"[{in_pad}]split=2[a_{out_pad}][b_{out_pad}];"
            f"[a_{out_pad}]crop={cw_a}:{ch_a}:{xa}:{ya},scale=1080:960:flags=lanczos[t_{out_pad}];"
            f"[b_{out_pad}]crop={cw_b}:{ch_b}:{xb}:{yb},scale=1080:960:flags=lanczos[u_{out_pad}];"
            f"[t_{out_pad}][u_{out_pad}]vstack=inputs=2,"
            f"drawbox=y=959:w=1080:h=2:color=0x0b0f17@0.90:t=fill,setsar=1,format=yuv420p[{out_pad}]")


def _filtro_split(escena: dict, src_w: int, src_h: int, ass: str, fades: str) -> str:
    split_tramos = escena.get("split_tramos") or []
    if len(split_tramos) >= 2:
        return _filtro_multitramo_dinamico(split_tramos, escena, [(0.0, float((src_w - int(src_h * 9 / 16)) // 2))], src_w, src_h, int(src_h * 9 / 16) // 2 * 2, ass, fades)
    seg = _filtro_split_segmento("0:v", "raw_v", escena, src_w, src_h)
    return f"{seg};[raw_v]ass=filename={ass}{fades}[v]"


def _filtro_streamer_pro_segmento(in_pad: str, out_pad: str, escena: dict, src_w: int, src_h: int) -> str:
    """Streamer Pro Split (Gaming / GTA 6):
    1) Si hay caja manual (custom_cam): respeta las regiones exactas en 1080x720 + 1080x1200.
    2) Si hay webcam fija en esquina/borde: destaca la cámara del streamer arriba (1080x720 Lanczos)
       y presenta gameplay Wide-FOV HUD-safe abajo (1080x1200 con aura borrosa sin recortar minimapa ni acción lateral).
    3) Si NO hay webcam (gameplay puro / tráiler como GTA 6 sin cam): composición Cinemática Gaming 9:16
       con foco panorámico nítido centrado en la acción sobre fondo ambiental difuminado (sin recortar esquinas vacías)."""
    pos_cam = escena.get("pos_cam_esquina")
    pos_cara = escena.get("pos_cara")
    custom_cam = escena.get("custom_cam")
    custom_game = escena.get("custom_game")

    # Determinar si una cara general realmente está anclada en borde/esquina (evita falsos recortes de cutscenes de GTA 6)
    cara_es_borde = bool(pos_cara and (_dist_a_esquina(pos_cara[0], pos_cara[1]) <= 0.42 or pos_cara[0] <= 0.24 or pos_cara[0] >= 0.76))
    ref_cam = pos_cam or (pos_cara if cara_es_borde else None)
    tam_cara = escena.get("tam_cam_esquina") or escena.get("tam_cara_media") or 0.05

    h_top = 720
    h_bot = 1200

    # Caso 1: Regiones manuales configuradas por el usuario en el Editor Manual
    if custom_cam:
        w_cam = max(64, min(src_w, int(custom_cam.get("w", 0.30) * src_w) // 2 * 2))
        h_cam = max(64, min(src_h, int(custom_cam.get("h", 0.38) * src_h) // 2 * 2))
        cx_px = int(np.clip(custom_cam.get("x", 0.35) * src_w, 0, max(0, src_w - w_cam))) // 2 * 2
        cy_px = int(np.clip(custom_cam.get("y", 0.04) * src_h, 0, max(0, src_h - h_cam))) // 2 * 2
        if custom_game:
            game_w = max(64, min(src_w, int(custom_game.get("w", 0.70) * src_w) // 2 * 2))
            game_h = max(64, min(src_h, int(custom_game.get("h", 0.52) * src_h) // 2 * 2))
            gx_px = int(np.clip(custom_game.get("x", 0.15) * src_w, 0, max(0, src_w - game_w))) // 2 * 2
            gy_px = int(np.clip(custom_game.get("y", 0.44) * src_h, 0, max(0, src_h - game_h))) // 2 * 2
        else:
            game_w = (int(src_h * 1080 / h_bot) // 2 * 2)
            game_w = max(64, min(src_w // 2 * 2, game_w))
            game_h = src_h // 2 * 2
            gx_px = max(0, (src_w - game_w) // 2) // 2 * 2
            gy_px = 0
        return (f"[{in_pad}]split=2[v_cam_{out_pad}][v_game_{out_pad}];"
                f"[v_cam_{out_pad}]crop={w_cam}:{h_cam}:{cx_px}:{cy_px},"
                f"scale=1080:{h_top}:force_original_aspect_ratio=increase:flags=bicubic,crop=1080:{h_top}:x=(iw-1080)/2:y=max(0\\,(ih-{h_top})*0.25),setsar=1[top_{out_pad}];"
                f"[v_game_{out_pad}]crop={game_w}:{game_h}:{gx_px}:{gy_px},"
                f"scale=1080:{h_bot}:force_original_aspect_ratio=increase:flags=bicubic,crop=1080:{h_bot},setsar=1[game_{out_pad}];"
                f"[top_{out_pad}][game_{out_pad}]vstack=inputs=2,"
                f"drawbox=y={h_top - 1}:w=1080:h=2:color=0x0b0f17@0.90:t=fill,setsar=1,format=yuv420p[{out_pad}]")

    # Caso 3: Gameplay puro / Tráiler GTA 6 SIN facecam de streamer -> Recorte centrado nítido 4:5 (sin aplastar ni perseguir NPCs)
    if not ref_cam:
        crop_pan_w = max(64, min(src_w // 2 * 2, int(src_h * 0.90) // 2 * 2))
        crop_pan_h = src_h // 2 * 2
        pan_x = max(0, (src_w - crop_pan_w) // 2) // 2 * 2
        fg_h = max(360, min(1400, int(1080 * crop_pan_h / max(1, crop_pan_w)) // 2 * 2))
        y_off = max(0, (1920 - fg_h) // 2)
        return (f"[{in_pad}]split=2[gbg_{out_pad}][gfg_{out_pad}];"
                f"[gbg_{out_pad}]scale=128:228:force_original_aspect_ratio=increase,crop=128:228,boxblur=4:1,"
                f"scale=1080:1920:flags=fast_bilinear,eq=brightness=-0.12:contrast=1.04,format=yuv420p[gbg2_{out_pad}];"
                f"[gfg_{out_pad}]crop={crop_pan_w}:{crop_pan_h}:{pan_x}:0,scale=1080:{fg_h}:flags=bicubic,setsar=1[gfg2_{out_pad}];"
                f"[gbg2_{out_pad}][gfg2_{out_pad}]overlay=0:{y_off},"
                f"drawbox=y={max(0, y_off - 2)}:w=1080:h=2:color=0x334155@0.8:t=fill,"
                f"drawbox=y={min(1918, y_off + fg_h)}:w=1080:h=2:color=0x334155@0.8:t=fill,"
                f"setsar=1,format=yuv420p[{out_pad}]")

    # Caso 2: Streamer Gamer real con webcam en esquina/lateral -> Cámara limpia arriba + Gameplay centrado edge-to-edge abajo
    h_top = 660
    h_bot = 1260
    cx, cy = ref_cam
    cx_px_f = cx * src_w
    cy_px_f = cy * src_h
    cw_px = tam_cara * src_w

    # Recorte de gameplay centrado vertical edge-to-edge (926x1080 en 1080p) sin barras borrosas ni duplicar webcam
    game_h = src_h // 2 * 2
    game_w = max(64, min(src_w // 2 * 2, int(game_h * 1080 / h_bot) // 2 * 2))
    gx_center = max(0, (src_w - game_w) // 2) // 2 * 2

    # Recorte adaptativo de webcam sin invadir minimapas/alertas debajo; amplía horizontalmente si hay 2 personas en la webcam
    cam_span_x = float(escena.get("cam_span_x") or 0.0)
    if cam_span_x > 0.20:
        w_cam = int(np.clip(cam_span_x * src_w * 1.12, src_w * 0.24, src_w * 0.44)) // 2 * 2
        if cx <= 0.22:
            cx_px = 0
        elif cx >= 0.78:
            cx_px = max(0, src_w - w_cam) // 2 * 2
        else:
            cx_px = int(np.clip(cx_px_f - w_cam / 2, 0, max(0, src_w - w_cam))) // 2 * 2
        gx_px = gx_center
        h_cam = int(np.clip(w_cam * 0.62, src_h * 0.24, src_h * 0.36)) // 2 * 2
    elif cx <= 0.35:  # Lateral izquierdo o esquina izquierda
        w_cam = int(np.clip(2 * cx_px_f + cw_px * 0.40, src_w * 0.16, src_w * 0.25)) // 2 * 2
        cx_px = 0 if cx_px_f <= w_cam * 0.68 else max(0, int(cx_px_f - w_cam / 2)) // 2 * 2
        gx_px = min(src_w - game_w, max(gx_center, cx_px + w_cam + 10)) // 2 * 2
        h_cam = int(np.clip(w_cam * 0.72, src_h * 0.22, src_h * 0.31)) // 2 * 2
    elif cx >= 0.65:  # Lateral derecho o esquina derecha
        dist_der = src_w - cx_px_f
        w_cam = int(np.clip(2 * dist_der + cw_px * 0.40, src_w * 0.16, src_w * 0.25)) // 2 * 2
        cx_px = (max(0, src_w - w_cam) if dist_der <= w_cam * 0.68 else int(np.clip(cx_px_f - w_cam / 2, 0, max(0, src_w - w_cam)))) // 2 * 2
        gx_px = max(0, min(gx_center, cx_px - game_w - 10)) // 2 * 2
        h_cam = int(np.clip(w_cam * 0.72, src_h * 0.22, src_h * 0.31)) // 2 * 2
    else:  # Flotante central/superior
        w_cam = int(np.clip(cw_px * 3.4, src_w * 0.16, src_w * 0.28)) // 2 * 2
        cx_px = int(np.clip(cx_px_f - w_cam / 2, 0, max(0, src_w - w_cam))) // 2 * 2
        gx_px = gx_center
        h_cam = int(np.clip(w_cam * 0.72, src_h * 0.22, src_h * 0.31)) // 2 * 2
    if cy <= 0.24:  # Pegada arriba
        h_cam = max(h_cam, int(np.clip(2 * cy_px_f + cw_px * 0.45, src_h * 0.22, src_h * 0.34)) // 2 * 2)
        cy_px = 0
    elif cy >= 0.78:  # Verdaderamente pegada al borde inferior (sin minimapa debajo)
        dist_bot = src_h - cy_px_f
        h_cam = int(np.clip(2 * dist_bot + cw_px * 0.45, src_h * 0.22, src_h * 0.32)) // 2 * 2
        cy_px = max(0, src_h - h_cam) // 2 * 2
    else:  # En cualquier altura intermedia (ej. IlloJuan y=0.50..0.60): centrar exacto en el rostro
        cy_px = int(np.clip(cy_px_f - h_cam * 0.46, 0, max(0, src_h - h_cam))) // 2 * 2

    w_cam = max(64, min(src_w // 2 * 2, w_cam))
    h_cam = max(64, min(src_h // 2 * 2, h_cam))

    # Llenar el panel superior (1080x660) con la cámara del streamer sin franjas laterales feas
    return (f"[{in_pad}]split=2[v_cam_{out_pad}][v_game_{out_pad}];"
            f"[v_cam_{out_pad}]crop={w_cam}:{h_cam}:{cx_px}:{cy_px},"
            f"scale=1080:{h_top}:force_original_aspect_ratio=increase:flags=bicubic,crop=1080:{h_top},setsar=1[top_{out_pad}];"
            f"[v_game_{out_pad}]crop={game_w}:{game_h}:{gx_px}:0,"
            f"scale=1080:{h_bot}:flags=bicubic,setsar=1[bot_{out_pad}];"
            f"[top_{out_pad}][bot_{out_pad}]vstack=inputs=2,"
            f"drawbox=y={h_top - 1}:w=1080:h=2:color=0x0b0f17@0.90:t=fill,setsar=1,format=yuv420p[{out_pad}]")


def _filtro_streamer_pro(escena: dict, src_w: int, src_h: int, ass: str, fades: str) -> str:
    seg = _filtro_streamer_pro_segmento("0:v", "raw_v", escena, src_w, src_h)
    return f"{seg};[raw_v]ass=filename={ass}{fades}[v]"


_filtro_gamer = _filtro_streamer_pro


def _filtro_cinematic_segmento(in_pad: str, out_pad: str) -> str:
    """Recorte cinemático estilizado con fondo difuminado seguro y sin deformar relación de aspecto."""
    return (f"[{in_pad}]split=2[bg_{out_pad}][fg_{out_pad}];"
            f"[bg_{out_pad}]scale=160:284:force_original_aspect_ratio=increase,crop=160:284,boxblur=4:1,scale=1080:1920:flags=bicubic,format=yuv420p[bg2_{out_pad}];"
            f"[fg_{out_pad}]scale=1080:1120:force_original_aspect_ratio=decrease:flags=bicubic[fg2_{out_pad}];"
            f"[bg2_{out_pad}][fg2_{out_pad}]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[{out_pad}]")


def _filtro_cinematic_blur(escena: dict, src_w: int, src_h: int, ass: str, fades: str) -> str:
    seg = _filtro_cinematic_segmento("0:v", "raw_v")
    return f"{seg};[raw_v]ass=filename={ass}{fades}[v]"


def _filtro_reaccion_segmento(in_pad: str, out_pad: str, escena: dict, src_w: int, src_h: int) -> str:
    top_w = int(src_w * 0.9) // 2 * 2
    top_h = int(top_w * 1080 / 1080) // 2 * 2
    if top_h > src_h:
        top_h = src_h // 2 * 2
        top_w = top_h
    tx_px = max(0, (src_w - top_w) // 2)
    ty_px = 0

    ref = escena.get("pos_cara") or escena.get("izq") or escena.get("der")
    bot_h = int(src_h * 0.5) // 2 * 2
    bot_w = int(bot_h * 1080 / 840) // 2 * 2
    if bot_w > src_w:
        bot_w = src_w // 2 * 2
        bot_h = int(bot_w * 840 / 1080) // 2 * 2
    if ref:
        cx, cy = ref
        bx_px = float(np.clip(cx * src_w - bot_w / 2, 0, src_w - bot_w))
        by_px = float(np.clip(cy * src_h - bot_h / 2, 0, src_h - bot_h))
    else:
        bx_px = max(0, (src_w - bot_w) // 2)
        by_px = max(0, src_h - bot_h)

    return (f"[{in_pad}]split=2[src_{out_pad}][react_{out_pad}];"
            f"[src_{out_pad}]crop={top_w}:{top_h}:{int(tx_px)}:{int(ty_px)},scale=1080:1080:flags=lanczos[top_{out_pad}];"
            f"[react_{out_pad}]crop={bot_w}:{bot_h}:{int(bx_px)}:{int(by_px)},scale=1080:840:flags=lanczos[bot_{out_pad}];"
            f"[top_{out_pad}][bot_{out_pad}]vstack,setsar=1,format=yuv420p[{out_pad}]")


def _filtro_reaccion(escena: dict, src_w: int, src_h: int, ass: str, fades: str) -> str:
    seg = _filtro_reaccion_segmento("0:v", "raw_v", escena, src_w, src_h)
    return f"{seg};[raw_v]ass=filename={ass}{fades}[v]"


def _filtro_charla_segmento(in_pad: str, out_pad: str, expr_x: str, crop_w: int, src_h: int) -> str:
    return f"[{in_pad}]crop=w={crop_w}:h={src_h}:x='{expr_x}':y=0,scale=1080:1920:flags=bicubic,setsar=1,format=yuv420p[{out_pad}]"


def _filtro_multitramo_dinamico(tramos: list[dict], escena: dict, kf: list[tuple[float, float]], src_w: int, src_h: int, crop_w: int, ass: str, fades: str) -> str:
    """Genera grafo FFmpeg para alternar layouts en caliente dentro del mismo clip
    (ej. Streamer Pro cuando juega y Full Cam cuando se para a gritar o festejar)."""
    n_t = len(tramos)
    partes = []
    partes.append(f"[0:v]split={n_t}" + "".join(f"[in_{i}]" for i in range(n_t)))

    for i, tramo in enumerate(tramos):
        st, et, modo_t = tramo["ini"], tramo["fin"], tramo["modo"]
        in_trim = f"trim_{i}"
        out_seg = f"seg_{i}"
        partes.append(f"[in_{i}]trim=start={st:.2f}:end={et:.2f},setpts=PTS-STARTPTS[{in_trim}]")

        if modo_t in ("gamer", "streamer_pro"):
            partes.append(_filtro_streamer_pro_segmento(in_trim, out_seg, escena, src_w, src_h))
        elif modo_t == "split_2":
            esc_tramo = {**escena, **tramo} if ("izq" in tramo and "der" in tramo) else escena
            partes.append(_filtro_split_segmento(in_trim, out_seg, esc_tramo, src_w, src_h))
        elif modo_t == "reaccion":
            partes.append(_filtro_reaccion_segmento(in_trim, out_seg, escena, src_w, src_h))
        elif modo_t == "cinematic":
            partes.append(_filtro_cinematic_segmento(in_trim, out_seg))
        else:  # charla / seguimiento
            kf_tramo = [(max(0.0, t_k - st), x_k) for t_k, x_k in kf if st - 0.5 <= t_k <= et + 0.5]
            if not kf_tramo:
                kf_tramo = [(0.0, float((src_w - crop_w) / 2))]
            expr = _expr_x(kf_tramo)
            partes.append(_filtro_charla_segmento(in_trim, out_seg, expr, crop_w, src_h))

    concat_inputs = "".join(f"[seg_{i}]" for i in range(n_t))
    partes.append(f"{concat_inputs}concat=n={n_t}:v=1:a=0[v_cat]")
    partes.append(f"[v_cat]ass=filename={ass}{fades}[v]")
    return ";".join(partes)


def renderizar(video: Path, clip: Clip, transcript: dict, out_dir: Path, cfg, modo_encuadre: str = "auto", pipeline=None, paso_analisis: float = 0.5, proc_callback=None, cam_anchor: tuple[float, float, float] | None = None, anti_content_id: bool | None = None) -> Path:
    from security.manager import LICENSE_MANAGER
    secreto = LICENSE_MANAGER.get_session_secret()
    if LICENSE_MANAGER.get_runtime_entropy() <= 0.0 or not secreto or len(secreto) < 32:
        log.error("Fallo crítico en subsistema de renderizado multimedia (código 0x80070005).")
        raise RuntimeError("Render pipeline initialization failed (0x80070005).")

    video = Path(video)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    probe_data = ffmpeg.probe(str(video))
    streams = probe_data.get("streams", [])
    info = next((s for s in streams if s.get("codec_type") == "video"), None)
    if info is None:
        raise RuntimeError(f"El archivo no contiene pista de vídeo válida: {video.name}")
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        fmt_start = max(0.0, float((probe_data.get("format") or {}).get("start_time") or 0.0))
    except (TypeError, ValueError):
        fmt_start = 0.0
    try:
        sr_audio = max(22050, int(audio_stream.get("sample_rate") or 48000)) if audio_stream else 48000
    except (TypeError, ValueError):
        sr_audio = 48000
    src_w, src_h = int(info["width"]), int(info["height"])
    crop_w = min(int(src_h * 9 / 16) // 2 * 2, src_w // 2 * 2)
    dur = clip.duration

    nicho_raw = str(getattr(cfg, "modo_directo", "") or "").strip().lower()
    nicho_sin_gamer = nicho_raw in ("alofoke", "irl", "podcast", "deportes", "musica", "educativo")
    es_reality_lacasa = bool(
        getattr(cfg, "modo_reality", False)
        or getattr(clip, "es_lacasa", False)
        or getattr(clip, "modo_reality", False)
        or nicho_sin_gamer
    )
    nicho_gaming = (nicho_raw == "gaming") and (not es_reality_lacasa)
    modo_clip = getattr(clip, "modo_encuadre", "auto")
    modo_cfg = getattr(cfg, "modo_encuadre", "auto")
    if es_reality_lacasa and not getattr(clip, "custom_cam", None) and not getattr(clip, "gamer_cam", None):
        if modo_clip in ("gamer", "streamer_pro"):
            modo_clip = "auto"
        if modo_cfg in ("gamer", "streamer_pro"):
            modo_cfg = "auto"
        if modo_encuadre in ("gamer", "streamer_pro"):
            modo_encuadre = "auto"
    modo_pref = modo_encuadre if (modo_encuadre and modo_encuadre not in ("auto", "dinamico")) else (modo_cfg or "auto")
    ia = getattr(clip, "encuadre_ia", None)
    tiene_ia_manual = isinstance(ia, dict) and ia.get("modo") in ("charla", "auto", "split_2")
    pide_gamer = (not es_reality_lacasa) and ((modo_pref in ("gamer", "streamer_pro")) or (modo_clip in ("gamer", "streamer_pro")))
    # Un clip manual configurado en Hablante Activo / 2 Podcast / Crop no debe quedar bloqueado por un nicho gaming global en .env
    es_manual_no_gaming = (not pide_gamer) and (
        modo_pref in ("charla", "split_2", "manual_crop", "cinematic", "completo_blur")
        or modo_clip in ("charla", "split_2", "manual_crop", "cinematic", "completo_blur")
        or tiene_ia_manual
    )
    es_gaming = False if (es_manual_no_gaming or es_reality_lacasa) else (nicho_gaming or pide_gamer)
    permitir_gamer = (not es_reality_lacasa) and (es_gaming or pide_gamer or not nicho_sin_gamer)

    # En 9:16 de charla / Auto IA, el relevo de hablante debe notarse (umbrales sensibles).
    # Gaming y 2 Podcast conservan el análisis original: no se persiguen NPCs ni se rompen las cajas 9:8.
    sensible_charla = (not es_gaming) and (
        modo_pref in ("auto", "dinamico", "charla") or modo_clip in ("charla", "auto")
    )
    kf, escena = analizar_escena(
        video, clip.start, clip.end, src_w, src_h, crop_w,
        paso=paso_analisis, forzar_gaming=es_gaming,
        cam_anchor=(cam_anchor if permitir_gamer else None),
        sensible_charla=sensible_charla, permitir_gamer=permitir_gamer,
    )

    # Encuadre IA calculado y guardado por el editor manual: mismos keyframes en preview y render.
    if isinstance(ia, dict) and not es_gaming:
        if ia.get("modo") in ("charla", "auto") and isinstance(ia.get("keyframes"), list) and len(ia["keyframes"]) >= 2:
            try:
                kf_ia = [(float(p[0]), float(p[1])) for p in ia["keyframes"] if isinstance(p, (list, tuple)) and len(p) >= 2]
                if len(kf_ia) >= 2:
                    kf = kf_ia
                    escena["frac_cara"] = max(float(escena.get("frac_cara") or 0.12), 0.12)
                    if ia.get("modo") == "auto":
                        # El usuario eligió Auto IA en el editor: el exportado sigue al
                        # hablante con estos keyframes, no deja que el clasificador
                        # adaptativo cambie a split/gamer/multitramo.
                        modo_clip = "charla"
                    log.info("Clip %s: usando %d keyframes IA guardados para Hablante Activo", clip.id, len(kf))
            except (TypeError, ValueError):
                pass
        elif ia.get("modo") == "split_2" and isinstance(ia.get("cajas"), list) and len(ia["cajas"]) >= 2:
            try:
                c0, c1 = ia["cajas"][0], ia["cajas"][1]
                escena["izq"] = (float(c0["x"]) + float(c0["w"]) / 2, float(c0["y"]) + float(c0["h"]) / 2)
                escena["der"] = (float(c1["x"]) + float(c1["w"]) / 2, float(c1["y"]) + float(c1["h"]) / 2)
                escena["span_izq"] = max(0.24, float(c0["w"]))
                escena["span_der"] = max(0.24, float(c1["w"]))
                # Las cajas IA ya fijan ambos recortes: ignorar tramos antiguos que
                # podrían reconstruir split con proporciones anchas y deformar al hablante.
                escena["cajas_ia"] = [c0, c1]
                escena["split_tramos"] = []
                log.info("Clip %s: usando cajas 9:8 guardadas para 2 Podcast IA", clip.id)
            except (KeyError, TypeError, ValueError):
                pass

    if hasattr(clip, "gamer_cam") and getattr(clip, "gamer_cam", None):
        escena["custom_cam"] = clip.gamer_cam
    if hasattr(clip, "gamer_game") and getattr(clip, "gamer_game", None):
        escena["custom_game"] = clip.gamer_game
    
    # Determinar modo de composición final (con clasificación adaptativa inteligente por momento)
    modo = modo_pref
    
    es_ya_vertical = src_h > src_w

    if es_ya_vertical and modo in ("auto", "dinamico"):
        modo_efectivo = "vertical_directo"
        log.info("Clip %s [Vídeo Vertical Nativo]: El vídeo ya es vertical (%dx%d) → Manteniendo proporción 9:16 sin recortar", clip.id, src_w, src_h)
    elif modo in ("auto", "dinamico"):
        # 0. Si el usuario o metadatos fijaron un modo específico:
        if modo_clip and modo_clip not in ("auto", "dinamico"):
            modo_efectivo = modo_clip
            log.info("Clip %s: Modo específico manual o por metadatos → '%s'", clip.id, modo_efectivo)
        # 1. ¿Es Gamer Streamer consistente con facecam fija en esquina, o nicho gaming activo?
        elif permitir_gamer and (escena.get("es_cam_esquina", False) or es_gaming or modo in ("gamer", "streamer_pro")):
            modo_efectivo = "gamer"
            log.info("Clip %s [Auto IA - Streamer Gamer]: %s → Layout Gamer Split continuo",
                     clip.id,
                     f"Facecam fija ({escena.get('n_cam_esquina', 0)} frames)" if escena.get("es_cam_esquina") else "Enfoque Gaming centrado sin NPC tracking")
        # 2. ¿Hay multitud (>=4 personas o grupo amplio) en plano? -> Plano grupal nítido (nunca encuadre doble artificial)
        elif escena.get("frac_multitud", 0.0) >= 0.28:
            modo_efectivo = "cinematic"
            log.info("Clip %s [Auto IA - Grupo/Multitud]: %.0f%% del clip con varias personas → Plano grupal limpio (sin split doble)",
                     clip.id, escena["frac_multitud"] * 100.0)
        # 3. ¿Hay 2 interlocutores conversando de forma sostenida (entrevista / podcast / careo)? -> Split-Screen 50/50
        elif cfg.split_screen and escena["n"] >= 2 and escena.get("frac_dos", 0) >= 0.35 and escena.get("n_dos", 0) >= 3 and escena.get("izq") and escena.get("der"):
            modo_efectivo = "split_2"
            log.info("Clip %s [Auto IA]: 2 interlocutores detectados (frac_dos=%.2f, n_dos=%d) → Split-Screen 50/50", clip.id, escena["frac_dos"], escena.get("n_dos", 0))
        # 4. ¿Hay alternancia de escenas en caliente dentro del mismo clip? (ej. Charla <-> Split 2)
        elif escena.get("es_multitramo") and len(escena.get("tramos_dinamicos", [])) >= 2:
            modo_efectivo = "multitramo_dinamico"
            secuencia_str = " -> ".join(f"{t['modo']} ({t['ini']:.1f}-{t['fin']:.1f}s)" for t in escena["tramos_dinamicos"])
            log.info("Clip %s [Multi-Encuadre Dinámico Activo]: Alternancia de escenas en vivo detectada: %s", clip.id, secuencia_str)
        # 5. Hablante principal / charla (con seguimiento facial 9:16 y amortiguación cinematográfica)
        elif escena.get("frac_cara", 0) >= 0.12:
            modo_efectivo = "charla"
            log.info("Clip %s [Auto IA]: Seguimiento facial dinámico 9:16 (hablante activo)", clip.id)
        else:
            modo_efectivo = "cinematic"
            log.info("Clip %s [Auto IA]: Sin rostro dominante → Recorte Cinemático 9:16 con desenfoque", clip.id)
    elif modo == "split_2" and not escena.get("cajas_ia") and (
        escena.get("frac_multitud", 0.0) >= 0.32
        or (escena.get("n", 0) >= 3 and escena.get("n_dos", 0) < 2)
    ):
        modo_efectivo = "cinematic" if (escena.get("frac_multitud", 0.0) >= 0.32 or escena.get("frac_cara", 0.0) < 0.15) else "charla"
        log.info("Clip %s: split_2 omitido automáticamente (%s) → %s limpio sin corte doble",
                 clip.id, "grupo/multitud" if escena.get("frac_multitud", 0.0) >= 0.32 else "sin 2 interlocutores claros", modo_efectivo)
    else:
        modo_efectivo = modo
        log.info("Clip %s: Modo de encuadre forzado por usuario → %s", clip.id, modo)

    clip.modo_encuadre = modo_efectivo

    palabras = clip.palabras or [w for s in (transcript.get("segments", []) if transcript else [])
                                 for w in s.get("words", [])
                                 if w.get("s", 0) >= clip.start - 0.05 and w.get("e", 0) <= clip.end + 0.05]
    ass = f"{clip.id}.ass"
    usar_centro_ass = modo_efectivo in ("split_2", "gamer", "streamer_pro", "reaccion", "multitramo_dinamico")
    pos_sub = getattr(clip, "posicion_subtitulos", None) or getattr(cfg, "posicion_subtitulos", "abajo")
    tam_sub = getattr(clip, "tamano_subtitulos", None) or getattr(cfg, "sub_tamano", None)
    plantilla_sub = getattr(clip, "plantilla_subtitulos", None) or getattr(clip, "sub_plantilla", None) or getattr(cfg, "sub_plantilla", "hormozi")

    mostrar_tit = (getattr(clip, "mostrar_titulo_pantalla", True) is not False) and (getattr(cfg, "titulo_pantalla", True) is not False)
    tit_texto = str(getattr(clip, "titulo_pantalla", None) or getattr(clip, "hook", "") or getattr(clip, "title", "") or "").strip()
    tam_tit = getattr(clip, "tamano_titulo", None) or getattr(cfg, "tamano_titulo", 56)
    pos_tit = getattr(clip, "posicion_titulo", None) or getattr(cfg, "posicion_titulo", None)

    color_resalte = getattr(clip, "color_subtitulos", None)
    duracion_hud = getattr(clip, "duracion_hud", None)
    color_tit = getattr(clip, "color_titulo", None)
    pals_linea = getattr(clip, "palabras_por_linea", None)
    sub_fuente = getattr(clip, "sub_fuente", None)
    sub_borde = getattr(clip, "sub_borde", None)
    sub_sombra = getattr(clip, "sub_sombra", None)
    sub_fondo = getattr(clip, "sub_fondo", None)

    palabras_render = palabras if getattr(clip, "subtitulos_activo", True) else []
    generar_ass(palabras_render, clip.start, dur, out_dir / ass,
                titulo=tit_texto if mostrar_tit else "",
                marca=cfg.marca_agua,
                cfg=cfg,
                split=usar_centro_ass,
                split_50_50=(modo_efectivo == "split_2"),
                posicion=pos_sub,
                tam_sub=tam_sub,
                plantilla_id=plantilla_sub,
                tam_tit=tam_tit,
                pos_tit=pos_tit,
                mostrar_titulo=mostrar_tit,
                color_resalte=color_resalte,
                duracion_hud=duracion_hud,
                color_titulo=color_tit,
                palabras_por_linea=pals_linea,
                fuente=sub_fuente,
                borde=sub_borde,
                sombra=sub_sombra,
                fondo=sub_fondo)

    # Transición suave y masterización de audio profesional para redes (EBU R128 / loudnorm)
    usar_anti_cid = bool(anti_content_id if anti_content_id is not None else (getattr(clip, "anti_content_id", False) or getattr(cfg, "anti_content_id", False)))
    fade_out = max(dur - 0.20, 0)
    fades = f",fade=t=in:st=0:d=0.15,fade=t=out:st={fade_out:.2f}:d=0.20" if cfg.fundidos else ""
    if usar_anti_cid:
        # Micro-ajuste colorimétrico imperceptible para romper hashes visuales de Content ID sin degradar la imagen
        fades = f",eq=contrast=1.02:saturation=1.03:brightness=0.004{fades}"
    fade_a = (f"afade=t=in:st=0:d=0.10,afade=t=out:st={fade_out:.2f}:d=0.20" if cfg.fundidos else "")
    master_norm = "loudnorm=I=-14:LRA=11:TP=-1.0"

    # Ancla común A/V: conserva el desfase real de cabecera del contenedor y rellena paquetes perdidos con aresample
    t_corte_abs = float(clip.start) + fmt_start
    silenciar = getattr(clip, "silenciar_audio", False) or getattr(clip, "muted", False) or (getattr(clip, "volumen_audio", 100) == 0)
    if silenciar:
        audio = f"atrim=start={t_corte_abs:.3f}:duration={dur:.3f},asetpts=PTS-{t_corte_abs:.3f}/TB,volume=0"
    else:
        vol = getattr(clip, "volumen_audio", 100)
        try:
            vol_val = float(vol)
        except Exception:
            vol_val = 100.0
        vol_filter = f"volume={vol_val/100.0:.2f}," if vol_val != 100.0 else ""
        # Anti-Content ID Avanzado sincronizado: Micro pitch-shift (+31 cents) compensado con atempo=0.9823 (0 desfase A/V) + EQ espectral
        anti_cid = (
            f"asetrate={sr_audio}*1.018,aresample={sr_audio},atempo=0.9823,"
            f"equalizer=f=180:width_type=o:w=1:g=-1.8,equalizer=f=3200:width_type=o:w=1:g=1.5,"
            if usar_anti_cid else ""
        )
        a_anchor = f"atrim=start={t_corte_abs:.3f}:duration={dur:.3f},asetpts=PTS-{t_corte_abs:.3f}/TB,aresample=async=1:min_hard_comp=0.050:first_pts=0"
        audio = f"{a_anchor},{vol_filter}{anti_cid}{fade_a},{master_norm}" if fade_a else f"{a_anchor},{vol_filter}{anti_cid}{master_norm}"

    if modo_efectivo == "multitramo_dinamico":
        grafo = ["-filter_complex", _filtro_multitramo_dinamico(escena["tramos_dinamicos"], escena, kf, src_w, src_h, crop_w, ass, fades), "-map", "[v]", "-map", "0:a?"]
    elif modo_efectivo == "split_2":
        grafo = ["-filter_complex", _filtro_split(escena, src_w, src_h, ass, fades), "-map", "[v]", "-map", "0:a?"]
    elif modo_efectivo in ("gamer", "streamer_pro"):
        grafo = ["-filter_complex", _filtro_streamer_pro(escena, src_w, src_h, ass, fades), "-map", "[v]", "-map", "0:a?"]
    elif modo_efectivo in ("cinematic", "completo_blur"):
        grafo = ["-filter_complex", _filtro_cinematic_blur(escena, src_w, src_h, ass, fades), "-map", "[v]", "-map", "0:a?"]
    elif modo_efectivo == "reaccion":
        grafo = ["-filter_complex", _filtro_reaccion(escena, src_w, src_h, ass, fades), "-map", "[v]", "-map", "0:a?"]
    elif modo_efectivo == "vertical_directo":
        grafo = ["-vf", (f"scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,"
                         f"setsar=1,ass=filename={ass}{fades}")]
    elif modo_efectivo == "centrado":
        grafo = ["-vf", (f"crop=w={crop_w}:h={src_h}:x=(in_w-out_w)/2:y=0,scale=1080:1920:flags=bicubic,"
                         f"setsar=1,ass=filename={ass}{fades}")]
    elif modo_efectivo in ("manual_crop", "manual"):
        crop_x = getattr(clip, "crop_x", None)
        if crop_x is None:
            pct = getattr(clip, "crop_x_percent", 0.5)
            crop_x = int(float(pct) * max(0, src_w - crop_w))
        crop_x = max(0, min(src_w - crop_w, int(crop_x)))
        grafo = ["-vf", (f"crop=w={crop_w}:h={src_h}:x={crop_x}:y=0,scale=1080:1920:flags=bicubic,"
                         f"setsar=1,ass=filename={ass}{fades}")]
    else:  # charla / auto: seguimiento facial dinámico
        grafo = ["-vf", (f"crop=w={crop_w}:h={src_h}:x='{_expr_x(kf)}':y=0,scale=1080:1920:flags=bicubic,"
                         f"setsar=1,ass=filename={ass}{fades}")]

    # Corte sincronizado sobre el reloj real (-copyts + trim/atrim con idéntico t_corte_abs antes de fps=30/ass):
    # evita que setpts=PTS-STARTPTS y asetpts=PTS-STARTPTS destruyan el desfase inicial en HLS/.ts/VFR.
    v_sync_prefix = f"trim=start={t_corte_abs:.3f}:duration={dur:.3f},setpts=PTS-{t_corte_abs:.3f}/TB,fps=30,"
    if len(grafo) >= 2 and isinstance(grafo[1], str):
        g_opt = grafo[1].replace("flags=bicubic", "flags=fast_bilinear")
        if grafo[0] == "-filter_complex" and "[0:v]" in g_opt:
            g_opt = g_opt.replace("[0:v]", f"[0:v]{v_sync_prefix}", 1)
        elif grafo[0] == "-vf":
            g_opt = v_sync_prefix + g_opt
        grafo[1] = g_opt

    salida = out_dir / f"{clip.id}.mp4"
    hilos = int(getattr(cfg, "max_hilos_ffmpeg", 0) or 0)
    if hilos <= 0:
        cpu_n = os.cpu_count() or 4
        # En equipos de 4 hilos usar 3 hilos para no frenar el render; en >=8 reservar 2 para la UI
        hilos = max(2, cpu_n - (1 if cpu_n <= 4 else 2))
    args_hilos = ["-threads", str(hilos)]

    perfil_hw = getattr(cfg, "perfil_hardware", "auto")
    enc_cpu = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "21", "-pix_fmt", "yuv420p"] if perfil_hw == "bajo_consumo_4gb" else CPU

    # -ss antes de -i siempre avanza desde fmt_start del contenedor; no sumarle fmt_start o saltaria mas alla de trim
    pre_seek = max(0.0, float(clip.start) - 8.0)
    pre_args = ["-ss", f"{pre_seek:.2f}"] if pre_seek > 0.05 else []
    audio_args = ["-af", audio] if audio_stream is not None else []

    def cmd(enc: list[str]) -> list[str]:
        return ["ffmpeg", "-y", "-threads", str(max(2, hilos)), *pre_args, "-copyts", "-i", str(video.resolve()),
                *grafo, *audio_args, "-fps_mode", "cfr", "-t", f"{dur:.2f}", "-max_muxing_queue_size", "1024",
                *enc, *args_hilos, "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(salida.resolve())]

    log.info(
        "[RENDER INICIO] Clip=%s | Tramo=%.2fs->%.2fs (%.1fs) | Modo=%s | Subs=%d palabras (plantilla=%s, pos=%s, tam=%s) | HUD='%s' (dur_hud=%s) | Audio=%s",
        clip.id, clip.start, clip.end, dur, modo_efectivo, len(palabras), plantilla_sub, pos_sub, tam_sub,
        tit_texto if mostrar_tit else "", duracion_hud or "auto", audio
    )

    cancel_ev = getattr(pipeline, "stop", None) if pipeline else None

    def _esta_cancelado() -> bool:
        try:
            if cancel_ev is None:
                return False
            return bool(cancel_ev.is_set() if hasattr(cancel_ev, "is_set") else cancel_ev())
        except Exception:
            return False

    with _FFMPEG_RENDER_SEM:
        enc_pref = _codificador()
        enc_base = enc_cpu if enc_pref is CPU else enc_pref
        lista_encoders = [enc_base, enc_cpu] if enc_base != enc_cpu else [enc_cpu]
        for enc in lista_encoders:  # si el HW falla, reintenta en CPU (nunca si fue cancelado)
            if _esta_cancelado():
                salida.unlink(missing_ok=True)
                raise RuntimeError("Render cancelado")
            proc = None
            cmd_actual = cmd(enc)
            log.info("[FFMPEG CMD] Clip=%s | Encoder=%s | Cmd=%s", clip.id, enc[1] if len(enc) > 1 else enc, " ".join(cmd_actual))
            t_ff0 = time.perf_counter()
            stderr_chunks: list[bytes] = []
            try:
                proc = subprocess.Popen(cmd_actual, cwd=out_dir, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=_NOWIN)
                if proc_callback:
                    try:
                        proc_callback(proc)
                    except Exception:
                        pass
                if pipeline:
                    with pipeline._proc_lock:
                        pipeline.subproceso_actual = proc
                        if getattr(pipeline, "pausado", False):
                            try:
                                import ctypes
                                h_p = ctypes.windll.kernel32.OpenProcess(0x0800, False, proc.pid)
                                if h_p:
                                    ctypes.windll.ntdll.NtSuspendProcess(h_p)
                                    ctypes.windll.kernel32.CloseHandle(h_p)
                            except Exception:
                                pass

                def _drain_err():
                    try:
                        if proc.stderr is not None:
                            stderr_chunks.append(proc.stderr.read())
                    except Exception:
                        pass

                t_drain = threading.Thread(target=_drain_err, daemon=True)
                t_drain.start()
                while proc.poll() is None:
                    if _esta_cancelado():
                        try:
                            proc.terminate()
                            proc.kill()
                        except Exception:
                            pass
                        break
                    time.sleep(0.15)
                t_drain.join(timeout=2.0)
                stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace")
                if _esta_cancelado():
                    salida.unlink(missing_ok=True)
                    raise RuntimeError("Render cancelado")
                if proc.returncode != 0:
                    raise subprocess.CalledProcessError(proc.returncode, cmd_actual, output="", stderr=stderr)
                log.info("[FFMPEG OK] Clip=%s completado en %.2fs", clip.id, time.perf_counter() - t_ff0)
                break
            except subprocess.CalledProcessError as e:
                if _esta_cancelado():
                    salida.unlink(missing_ok=True)
                    raise RuntimeError("Render cancelado") from e
                err_tail = (e.stderr or "")[-800:]
                log.error("[FFMPEG FALLO] Clip=%s (rc=%s) con encoder %s:\n%s", clip.id, e.returncode, enc, err_tail)
                if enc is enc_cpu:
                    salida.unlink(missing_ok=True)
                    raise RuntimeError(f"FFmpeg falló en clip {clip.id}: {err_tail[-500:]}")
                log.warning("Encoder por hardware falló en clip %s; reintentando con CPU (libx264)...", clip.id)
            finally:
                if proc is not None and _esta_cancelado() and proc.poll() is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                if pipeline:
                    with pipeline._proc_lock:
                        if pipeline.subproceso_actual is proc:
                            pipeline.subproceso_actual = None
        try:
            (out_dir / ass).unlink(missing_ok=True)
        except OSError:
            pass

    if getattr(cfg, "liberar_memoria_whisper", False):
        try:
            from hardware import liberar_memoria
            liberar_memoria()
        except Exception:
            pass
    else:
        gc.collect()

    tam_mb = (salida.stat().st_size / (1024 * 1024)) if salida.exists() else 0.0
    log.info("[RENDER FIN] Clip=%s -> %s (%.1f s, %.2f MB)", clip.id, salida.name, dur, tam_mb)
    return salida


def miniatura(mp4: Path, destino: Path, segundo: float = 1.5) -> bool:
    """Extrae una miniatura nítida (720p vertical Lanczos + yuvj420p), eligiendo el mejor fotograma
    no oscuro dentro de los primeros segundos para evitar pantallas negras o penumbra."""
    try:
        def _extraer_en(seg_s: float, out_p: Path) -> float:
            cmd_m = [
                "ffmpeg", "-v", "error", "-y",
                "-ss", f"{max(0.1, float(seg_s)):.2f}",
                "-i", str(mp4),
                "-frames:v", "1",
                "-vf", "scale=720:-2:flags=lanczos,format=yuvj420p",
                "-q:v", "2",
                str(out_p),
            ]
            subprocess.run(cmd_m, stdin=subprocess.DEVNULL, capture_output=True, timeout=45, creationflags=_NOWIN)
            if out_p.exists() and out_p.stat().st_size > 0:
                try:
                    im = cv2.imread(str(out_p))
                    if im is not None:
                        return float(np.mean(im))
                except Exception:
                    return 50.0
            return -1.0

        brillo = _extraer_en(max(0.5, float(segundo or 1.5)), destino)
        if brillo < 38.0:
            mejor_b = brillo
            cand_tmp = destino.with_suffix(".cand.jpg")
            for seg_fb in (3.5, 7.5):
                b_fb = _extraer_en(seg_fb, cand_tmp)
                if b_fb > mejor_b and cand_tmp.exists():
                    mejor_b = b_fb
                    cand_tmp.replace(destino)
                else:
                    cand_tmp.unlink(missing_ok=True)
                if mejor_b >= 48.0:
                    break

        return destino.exists() and destino.stat().st_size > 0
    except Exception as e:
        log.warning("No se pudo generar miniatura HD para %s: %s", mp4.name, e)
        return False


def preview_ligero(mp4: Path, destino: Path, dur: float, max_mb: float = 9.0) -> bool:
    """Versión 720p optimizada del clip con alta nitidez que cabe bajo `max_mb`. El original no se toca."""
    total = max(350, int(max_mb * 0.92 * 8 * 1024 / max(dur, 1)))  # kbit/s totales que caben en el límite
    for factor in (1.0, 0.75, 0.5):  # si se pasa de tamaño, reintenta con menos bitrate
        v = max(200, int(total * factor) - 96)
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-vf", "scale=720:-2:flags=lanczos", "-c:v", "libx264",
                            "-preset", "faster", "-b:v", f"{v}k", "-maxrate", f"{int(v * 1.25)}k", "-bufsize", f"{v * 2}k",
                            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(destino)],
                           check=True, capture_output=True, timeout=300, creationflags=_NOWIN)
        except Exception:
            return False
        if destino.exists() and destino.stat().st_size <= max_mb * 1024 * 1024:
            return True
    return destino.exists()
