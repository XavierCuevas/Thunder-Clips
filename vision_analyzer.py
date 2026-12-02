"""Análisis visual y separación Streamer vs. Juego para ThunderClips.

Construye storyboards en collage JPEG para Gemini Vision (incluyendo momentos sin diálogo)
y etiqueta segmentos de transcripción como STREAMER o JUEGO combinando actividad labial en
facecam y huella espectral acústica ligera en NumPy.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import logging
import math
import subprocess
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("zt.vision_analyzer")
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _formato_ts(seg: float) -> str:
    s = max(0, int(round(seg)))
    hh, rem = divmod(s, 3600)
    mm, ss = divmod(rem, 60)
    if hh > 0:
        return f"{hh}:{mm:02d}:{ss:02d}"
    return f"{mm:02d}:{ss:02d}"


@lru_cache(maxsize=16)
def _obtener_dimensiones_video(vp_str: str) -> tuple[int, int]:
    """Obtiene (ancho, alto) reales del vídeo una sola vez por archivo mediante ffprobe."""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", vp_str],
            text=True, timeout=10, creationflags=_NOWIN,
        ).strip()
        if "," in out:
            w_s, h_s = out.splitlines()[0].split(",")[:2]
            w_i, h_i = int(w_s), int(h_s)
            if w_i > 0 and h_i > 0:
                return w_i, h_i
    except Exception:
        pass
    return 1920, 1080


def normalizar_segmentos_transcript(segs: list[dict], max_dur_s: float = 12.0) -> list[dict]:
    """Divide mega-segmentos de Whisper (> max_dur_s) en pausas de palabras para no mezclar NPC + streamer."""
    if not segs:
        return []
    salida: list[dict] = []
    for s in segs:
        s_ini = float(s.get("start", 0.0))
        s_fin = float(s.get("end", s_ini))
        palabras = s.get("words") or []
        if (s_fin - s_ini) <= max_dur_s or len(palabras) < 4:
            salida.append(s)
            continue

        grupo: list[dict] = []
        for idx, w in enumerate(palabras):
            grupo.append(w)
            g_ini = float(grupo[0].get("s", s_ini))
            w_fin = float(w.get("e", s_fin))
            gap_sig = (float(palabras[idx + 1].get("s", w_fin)) - w_fin) if idx + 1 < len(palabras) else 9.9
            w_txt = str(w.get("w", "")).strip()
            es_corte = (gap_sig >= 0.70) or ((w_fin - g_ini) >= max_dur_s * 0.85 and w_txt.endswith((".", "?", "!", "…"))) or ((w_fin - g_ini) >= max_dur_s)
            if es_corte:
                txt_g = " ".join(str(x.get("w", "")).strip() for x in grupo if str(x.get("w", "")).strip()).strip()
                if txt_g:
                    salida.append({
                        "start": round(g_ini, 2),
                        "end": round(w_fin, 2),
                        "text": txt_g,
                        "words": list(grupo),
                    })
                grupo = []
        if grupo:
            txt_g = " ".join(str(x.get("w", "")).strip() for x in grupo if str(x.get("w", "")).strip()).strip()
            if txt_g:
                salida.append({
                    "start": round(float(grupo[0].get("s", s_ini)), 2),
                    "end": round(float(grupo[-1].get("e", s_fin)), 2),
                    "text": txt_g,
                    "words": list(grupo),
                })
    return salida


def extraer_frames_rango(
    video_path: Path,
    ini_s: float,
    fin_s: float,
    n_frames: int = 12,
    ancho: int = 320,
    alto: int = 180,
) -> list[tuple[float, np.ndarray]]:
    """Extrae `n_frames` BGR equiespaciados en [ini_s, fin_s] con su timestamp absoluto."""
    vp = Path(video_path)
    if not vp.is_file():
        return []
    ini = max(0.0, float(ini_s))
    fin = max(ini + 0.5, float(fin_s))
    dur = fin - ini
    n_req = max(2, min(24, int(n_frames)))
    tam = ancho * alto * 3

    # Para rangos >= 15s (panoramas y zooms): PyAV seeks directos a keyframes (~1.5s incluso en VODs de 8GB)
    if dur >= 15.0:
        paso = dur / float(n_req)
        try:
            import editor as _ed
            frames_raw = list(_ed._frames(vp, ini, dur, paso, ancho, alto, solo_keyframes=True))
            if len(frames_raw) >= min(4, n_req):
                n_got = len(frames_raw)
                return [
                    (round(ini + (idx + 0.5) * (dur / n_got), 2), fr)
                    for idx, fr in enumerate(frames_raw[:n_req])
                ]
        except Exception as ex:
            log.debug("Extracción PyAV rango falló: %s", ex)

    # Para tramos muy cortos (< 15s) o fallback con pocos keyframes: tubería FFmpeg exacta
    if dur <= 95.0:
        fps_val = max(0.05, n_req / dur)
        cmd = [
            "ffmpeg", "-v", "error", "-an", "-sn", "-dn",
            "-ss", f"{ini:.3f}", "-t", f"{dur:.3f}", "-i", str(vp),
            "-vf", f"fps={fps_val:.4f},scale={ancho}:{alto}:flags=fast_bilinear",
            "-frames:v", str(n_req),
            "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=35, creationflags=_NOWIN)
            raw = res.stdout or b""
            n_got = len(raw) // tam
            if n_got >= 2:
                out: list[tuple[float, np.ndarray]] = []
                for idx in range(min(n_req, n_got)):
                    arr = np.frombuffer(raw[idx * tam:(idx + 1) * tam], dtype=np.uint8).reshape((alto, ancho, 3)).copy()
                    t_abs = ini + (idx + 0.5) * (dur / n_got)
                    out.append((round(t_abs, 2), arr))
                return out
        except Exception as ex:
            log.debug("Extracción FFmpeg rango corto falló: %s", ex)

    # Último respaldo por seeks individuales FFmpeg
    out_fb: list[tuple[float, np.ndarray]] = []
    for idx in range(n_req):
        t_abs = ini + (idx + 0.5) * (dur / n_req)
        cmd_one = [
            "ffmpeg", "-v", "error", "-an", "-sn", "-dn",
            "-ss", f"{t_abs:.2f}", "-i", str(vp),
            "-frames:v", "1", "-vf", f"scale={ancho}:{alto}:flags=fast_bilinear",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
        ]
        try:
            r = subprocess.run(cmd_one, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12, creationflags=_NOWIN)
            if len(r.stdout) >= tam:
                arr = np.frombuffer(r.stdout[:tam], dtype=np.uint8).reshape((alto, ancho, 3)).copy()
                out_fb.append((round(t_abs, 2), arr))
        except Exception:
            break
    return out_fb


def calcular_actividad_visual(frames: list[tuple[float, np.ndarray]]) -> list[dict]:
    """Detecta cambios visuales bruscos entre frames consecutivos (acción, flashes, cambios de plano)."""
    if len(frames) < 3:
        return []
    grises = []
    for t_abs, bgr in frames:
        g = cv2.cvtColor(cv2.resize(bgr, (64, 36), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(np.float32)
        grises.append((t_abs, g))

    deltas: list[tuple[float, float]] = []
    for i in range(1, len(grises)):
        t_mid = (grises[i - 1][0] + grises[i][0]) * 0.5
        diff = float(np.mean(np.abs(grises[i][1] - grises[i - 1][1]))) / 255.0
        deltas.append((t_mid, diff))

    if not deltas:
        return []
    vals = np.array([d[1] for d in deltas], dtype=np.float32)
    med = float(np.median(vals))
    std = float(np.std(vals))
    umbral = max(0.085, med + max(0.04, 1.15 * std))

    picos: list[dict] = []
    for t_mid, val in deltas:
        if val >= umbral:
            picos.append({
                "start": round(max(0.0, t_mid - 16.0), 2),
                "end": round(t_mid + 20.0, 2),
                "pico_seg": round(t_mid, 2),
                "intensidad": round(val, 3),
                "tipo": "accion_visual",
            })
    return picos


def _superponer_pip_facecam(tile: np.ndarray, src_bgr: np.ndarray, facecam_box: dict) -> np.ndarray:
    """Si la facecam es pequeña en pantalla, incrusta un zoom nítido 'CAM' en la esquina inferior derecha."""
    sh, sw = src_bgr.shape[:2]
    th, tw = tile.shape[:2]
    cx = float(facecam_box.get("cx", 0.0))
    cy = float(facecam_box.get("cy", 0.0))
    cw = float(facecam_box.get("cw", 0.0))
    if cw <= 0.01 or cw >= 0.09 or sw < 420:
        return tile
    ch = cw * (sw / float(max(1, sh)))
    # Recortar caja amplia alrededor del rostro (cabeza + hombros/expresión)
    x1 = max(0, int((cx - cw * 1.35) * sw))
    x2 = min(sw, int((cx + cw * 1.35) * sw))
    y1 = max(0, int((cy - ch * 0.75) * sh))
    y2 = min(sh, int((cy + ch * 1.15) * sh))
    if x2 - x1 < 20 or y2 - y1 < 20:
        return tile
    pip_w = min(96, max(72, tw // 3))
    pip_h = max(56, int(pip_w * (y2 - y1) / float(max(1, x2 - x1))))
    pip_h = min(pip_h, th // 2)
    pip = cv2.resize(src_bgr[y1:y2, x1:x2], (pip_w, pip_h), interpolation=cv2.INTER_CUBIC)
    # Si la facecam original ya está abajo-derecha, poner el zoom arriba-derecha
    px = tw - pip_w - 4
    py = 4 if (cx > 0.55 and cy > 0.55) else (th - pip_h - 4)
    tile[py:py + pip_h, px:px + pip_w] = pip
    cv2.rectangle(tile, (px, py), (px + pip_w - 1, py + pip_h - 1), (80, 220, 255), 1)
    cv2.putText(tile, "CAM", (px + 3, py + 11), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (80, 220, 255), 1, cv2.LINE_AA)
    return tile


def construir_collage_gemini(
    frames: list[tuple[float, np.ndarray]],
    cols: int = 4,
    rows: int = 3,
    tile_w: int = 320,
    tile_h: int = 180,
    titulo_hdr: str = "",
    facecam_box: dict | None = None,
) -> dict | None:
    """Genera una imagen collage JPEG compacta con timestamps estampados para enviar a Gemini Vision."""
    if not frames:
        return None
    n = len(frames)
    cols_eff = max(1, min(cols, n))
    rows_eff = max(1, min(rows, math.ceil(n / cols_eff)))
    hdr_h = 26 if titulo_hdr else 0
    canvas = np.zeros((hdr_h + rows_eff * tile_h, cols_eff * tile_w, 3), dtype=np.uint8)
    canvas[:] = (16, 18, 24)

    if titulo_hdr:
        cv2.putText(
            canvas, titulo_hdr[:95], (10, 18),
            cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 224, 102), 1, cv2.LINE_AA
        )

    for idx, (t_abs, bgr) in enumerate(frames[:cols_eff * rows_eff]):
        r_idx = idx // cols_eff
        c_idx = idx % cols_eff
        y0 = hdr_h + r_idx * tile_h
        x0 = c_idx * tile_w
        tile = cv2.resize(bgr, (tile_w, tile_h), interpolation=cv2.INTER_AREA)
        if facecam_box:
            tile = _superponer_pip_facecam(tile, bgr, facecam_box)

        # Borde sutil separador entre cuadros
        cv2.rectangle(tile, (0, 0), (tile_w - 1, tile_h - 1), (42, 46, 58), 1)
        etq = f"{_formato_ts(t_abs)} ({int(round(t_abs))}s)"
        (tw, th), _ = cv2.getTextSize(etq, cv2.FONT_HERSHEY_SIMPLEX, 0.46, 1)
        cv2.rectangle(tile, (4, 4), (12 + tw, 12 + th), (0, 0, 0), -1)
        cv2.putText(tile, etq, (8, 8 + th), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (255, 240, 120), 1, cv2.LINE_AA)
        canvas[y0:y0 + tile_h, x0:x0 + tile_w] = tile

    ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
    if not ok:
        return None
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    return {"inlineData": {"mimeType": "image/jpeg", "data": b64}}


def detectar_huecos_silencio(segs: list[dict], a: float, b: float, min_gap_s: float = 10.0) -> list[tuple[float, float]]:
    """Devuelve tramos [ini, fin] dentro de [a, b] donde no hay texto hablado durante >= min_gap_s."""
    ordenados = sorted(
        [(max(a, float(s.get("start", 0.0))), min(b, float(s.get("end", 0.0)))) for s in (segs or [])],
        key=lambda x: x[0],
    )
    huecos: list[tuple[float, float]] = []
    cursor = float(a)
    for s_i, s_f in ordenados:
        if s_f <= cursor:
            continue
        if s_i - cursor >= min_gap_s:
            huecos.append((round(cursor, 2), round(s_i, 2)))
        cursor = max(cursor, s_f)
    if float(b) - cursor >= min_gap_s:
        huecos.append((round(cursor, 2), round(float(b), 2)))
    return huecos


def detectar_candidatos_visuales(
    video_path: Path,
    a: float,
    b: float,
    picos_audio: list[dict] | None,
    segs: list[dict],
    max_cands: int = 3,
    frames_globales: list[tuple[float, np.ndarray]] | None = None,
) -> list[tuple[float, float, str]]:
    """Selecciona hasta `max_cands` sub-tramos (~48s) con mayor probabilidad de momento visual/audio viral."""
    dur = max(0.0, float(b) - float(a))
    if dur < 12.0:
        return []
    if dur <= 65.0:
        return [(round(a, 2), round(b, 2), "TRAMO COMPLETO")]

    huecos = detectar_huecos_silencio(segs, a, b, min_gap_s=9.0)

    def _en_silencio(t_c: float) -> bool:
        return any(h0 <= t_c <= h1 + 5.0 for h0, h1 in huecos)

    puntajes: list[tuple[float, float, str]] = []

    # 1. Picos acústicos (priorizar tensión->explosión y los que ocurren tras silencio verbal)
    for p in (picos_audio or []):
        pico_t = float(p.get("pico_seg", p.get("start", -1.0)))
        if a - 3.0 <= pico_t <= b + 3.0:
            sc = float(p.get("delta_db", 6.5))
            motivo = "PICO SONORO"
            if p.get("patron") == "tension_explosion":
                sc += 3.5
                motivo = "TENSIÓN->EXPLOSIÓN"
            if _en_silencio(pico_t):
                sc += 3.0
                motivo += " + SILENCIO PREVIO"
            puntajes.append((sc, pico_t, motivo))

    # 2. Cortes de escena / ráfagas de acción FFmpeg (escalando a 160x90 para máxima velocidad)
    try:
        from audio_energy import detectar_cortes_ventana
        cortes = detectar_cortes_ventana(video_path, a, b, umbral=0.16, max_cortes=35)
    except Exception:
        cortes = []

    if cortes:
        # Buscar ventanas de 30s con más cortes (acción rápida, combates, muertes, repeticiones)
        for c_t in cortes:
            densidad = sum(1 for x in cortes if abs(x - c_t) <= 15.0)
            if densidad >= 2 or _en_silencio(c_t):
                sc = 5.0 + densidad * 2.0 + (2.5 if _en_silencio(c_t) else 0.0)
                motivo = "ACCIÓN VISUAL MUDA" if _en_silencio(c_t) else "ACCIÓN VISUAL"
                puntajes.append((sc, c_t, motivo))

    # 3. Deltas visuales sobre frames globales si los tenemos
    if frames_globales:
        for pv in calcular_actividad_visual(frames_globales):
            t_p = float(pv["pico_seg"])
            sc = 6.0 + float(pv["intensidad"]) * 12.0 + (2.5 if _en_silencio(t_p) else 0.0)
            puntajes.append((sc, t_p, "CAMBIO BRUSCO EN PANTALLA"))

    # 3b. Islas narrativas activas del STREAMER (alta densidad de palabras, exclamaciones o preguntas)
    for s in (segs or []):
        spk_s = str(s.get("spk") or "").upper()
        if spk_s == "JUEGO":
            continue
        s0, s1 = float(s.get("start", 0.0)), float(s.get("end", 0.0))
        if s1 < a or s0 > b:
            continue
        txt_s = str(s.get("text") or "").strip()
        pals_s = txt_s.split()
        if len(pals_s) < 6:
            continue
        tasa_s = len(pals_s) / max(1.0, s1 - s0)
        sc_txt = 0.0
        if spk_s == "STREAMER":
            sc_txt += 3.0
        if any(ch in txt_s for ch in ("?", "¿", "!", "¡")):
            sc_txt += 2.2
        if tasa_s >= 2.6:
            sc_txt += 2.0
        if sc_txt >= 3.5:
            puntajes.append((5.2 + sc_txt, (s0 + s1) * 0.5, "STORY BEAT STREAMER"))

    # 4. Si no hubo picos claros pero sí un hueco de silencio largo en gameplay, muestrear su tramo final
    if not puntajes and huecos:
        for h0, h1 in sorted(huecos, key=lambda h: -(h[1] - h[0]))[:2]:
            centro = min(b - 15.0, max(a + 15.0, h1 - 12.0))
            puntajes.append((5.5, centro, "GAMEPLAY SIN DIÁLOGO"))

    puntajes.sort(key=lambda x: -x[0])
    elegidos: list[tuple[float, float, str]] = []
    for _, t_c, motivo in puntajes:
        sub_a = max(a, t_c - 24.0)
        sub_b = min(b, sub_a + 50.0)
        if sub_b - sub_a < 20.0:
            sub_a = max(a, sub_b - 48.0)
        if any(not (sub_b <= e_a + 10.0 or sub_a >= e_b - 10.0) for e_a, e_b, _ in elegidos):
            continue
        elegidos.append((round(sub_a, 2), round(sub_b, 2), motivo))
        if len(elegidos) >= max_cands:
            break

    return sorted(elegidos, key=lambda x: x[0])


def _resumen_caras_rapido(frames: list[tuple[float, np.ndarray]]) -> tuple[str, dict | None]:
    """Evalúa presencia de facecam y rostros sobre frames ya extraídos (0 lecturas extra de disco)."""
    if not frames:
        return "", None
    try:
        import editor as _ed
        det = _ed._crear_detector()
    except Exception:
        return "", None

    con_facecam = 0
    total_caras = 0
    boxes_facecam: list[tuple[float, float, float]] = []
    for _, fr in frames:
        caras = det(fr)
        reales = [c for c in caras if c[2] >= 0.04]
        total_caras += len(reales)
        esqs = [c for c in caras if _ed._es_facecam_esquina(c[0], c[1], c[2])]
        if esqs:
            con_facecam += 1
            boxes_facecam.append(esqs[0])

    n = len(frames)
    frac_esq = con_facecam / max(1, n)
    avg_c = total_caras / max(1, n)
    facecam_box = None
    if frac_esq >= 0.35 and boxes_facecam:
        cx_m = float(np.median([x[0] for x in boxes_facecam]))
        cy_m = float(np.median([x[1] for x in boxes_facecam]))
        cw_m = float(np.median([x[2] for x in boxes_facecam]))
        facecam_box = {"cx": cx_m, "cy": cy_m, "cw": cw_m}
        desc = "STREAMER CON FACECAM EN ESQUINA + CONTENIDO/JUEGO EN PANTALLA"
    elif avg_c >= 1.5:
        desc = "VARIOS ROSTROS EN PLANO (DIÁLOGO / SPLIT / DEBATE)"
    elif avg_c >= 0.6:
        desc = "PRIMER PLANO DE ROSTRO (CHARLA / MONÓLOGO)"
    else:
        desc = "GAMEPLAY PURO / CINEMÁTICA SIN CÁMARA DE ROSTRO FIJA"
    return desc, facecam_box


def construir_paquete_visual_ventana(
    video_path: Path | None,
    a: float,
    b: float,
    picos_audio: list[dict] | None = None,
    segs: list[dict] | None = None,
    max_collages: int = 3,
) -> tuple[list[dict], str, dict | None]:
    """Construye los collages visuales para Gemini Vision + resumen textual y box de facecam.

    Devuelve (parts_inline_data, resumen_visual_txt, facecam_box).
    """
    if not video_path or not Path(video_path).is_file():
        return [], "", None
    vp = Path(video_path)
    dur = max(0.0, float(b) - float(a))
    if dur < 5.0:
        return [], "", None

    frames_glob = extraer_frames_rango(vp, a, b, n_frames=12, ancho=480, alto=270)
    if not frames_glob:
        return [], "", None

    desc_plano, facecam_box = _resumen_caras_rapido(frames_glob)
    es_cam_peq = bool(facecam_box and float(facecam_box.get("cw", 1.0)) < 0.09)
    parts_img: list[dict] = []
    lineas_resumen: list[str] = []
    if desc_plano:
        extra_cam = " (con zoom 'CAM' ampliado en cada cuadro)" if es_cam_peq else ""
        lineas_resumen.append(f"  * Plano visual dominante ({_formato_ts(a)}–{_formato_ts(b)}): {desc_plano}{extra_cam}")

    # Collage 1: si la ventana ya es corta (<= 75s), el collage global ya tiene resolución de ~4-6s/frame
    if dur <= 75.0:
        fr_main = extraer_frames_rango(vp, a, b, n_frames=12, ancho=640, alto=360) if es_cam_peq else frames_glob
        col_main = construir_collage_gemini(
            fr_main or frames_glob, cols=4, rows=3,
            titulo_hdr=f"SECUENCIA VISUAL {_formato_ts(a)} - {_formato_ts(b)}",
            facecam_box=facecam_box,
        )
        if col_main:
            parts_img.append(col_main)
        return parts_img, "\n".join(lineas_resumen), facecam_box

    col_global = construir_collage_gemini(
        frames_glob, cols=4, rows=3,
        titulo_hdr=f"PANORAMA {_formato_ts(a)} - {_formato_ts(b)} (contexto general)",
        facecam_box=facecam_box,
    )
    if col_global:
        parts_img.append(col_global)

    # Collages Zoom (alta densidad temporal ~4s/frame) sobre los mejores tramos candidatos (incl. mudos)
    n_zoom = max(0, int(max_collages) - len(parts_img))
    if n_zoom > 0:
        cands = detectar_candidatos_visuales(
            vp, a, b, picos_audio, segs or [], max_cands=n_zoom, frames_globales=frames_glob,
        )
        zw, zh = (640, 360) if es_cam_peq else (320, 180)
        for sub_a, sub_b, motivo in cands:
            fr_zoom = extraer_frames_rango(vp, sub_a, sub_b, n_frames=12, ancho=zw, alto=zh)
            if len(fr_zoom) >= 4:
                col_z = construir_collage_gemini(
                    fr_zoom, cols=4, rows=3,
                    titulo_hdr=f"DETALLE {_formato_ts(sub_a)}-{_formato_ts(sub_b)} | {motivo}",
                    facecam_box=facecam_box,
                )
                if col_z:
                    parts_img.append(col_z)
                    lineas_resumen.append(
                        f"  * Zoom visual adjunto {_formato_ts(sub_a)}–{_formato_ts(sub_b)} "
                        f"({int(sub_a)}s–{int(sub_b)}s): {motivo}"
                    )
        # Micro-vídeo 1 FPS (audio + imagen real) del Story Beat #1 en ventanas medianas/largas (Gemini muestrea nativamente a 1 FPS)
        if cands and dur > 90.0:
            top_a, top_b, top_mot = cands[0]
            v_ini = max(a, top_a - 8.0)
            v_fin = min(b, max(v_ini + 55.0, top_b + 8.0))
            if v_fin - v_ini > 85.0:
                v_fin = v_ini + 85.0
            clip_1fps = extraer_micro_clip_gemini(vp, v_ini, v_fin, max_mb=2.4, ancho_1fps=320, alto_1fps=180)
            if clip_1fps is not None:
                parts_img.append(clip_1fps)
                lineas_resumen.append(
                    f"  * Clip continuo 1-FPS con AUDIO REAL adjunto {_formato_ts(v_ini)}–{_formato_ts(v_fin)} "
                    f"({int(v_ini)}s–{int(v_fin)}s | {top_mot}): úsalo para oír el tono real del streamer vs NPCs."
                )

    return parts_img, "\n".join(lineas_resumen), facecam_box


def _medir_boca_en_segmentos(
    vp: Path,
    segs: list[dict],
    facecam_box: dict,
    max_segs_eval: int = 14,
) -> dict[int, float]:
    """Recorta la facecam en resolución nativa del vídeo (en paralelo) para medir actividad labial rápidamente."""
    if not segs or not facecam_box:
        return {}
    cx = float(facecam_box["cx"])
    cy = float(facecam_box["cy"])
    cw = max(0.025, float(facecam_box["cw"]))

    indices = list(range(len(segs)))
    if len(indices) > max_segs_eval:
        step = len(indices) / float(max_segs_eval)
        indices = [int(i * step) for i in range(max_segs_eval)]

    src_w, src_h = _obtener_dimensiones_video(str(vp))
    ch = cw * (src_w / float(max(1, src_h)))
    x1 = max(0, int((cx - cw * 0.52) * src_w))
    x2 = min(src_w, int((cx + cw * 0.52) * src_w))
    y1 = max(0, int((cy + ch * 0.0) * src_h))
    y2 = min(src_h, int((cy + ch * 0.62) * src_h))
    crop_w = max(16, x2 - x1)
    crop_h = max(12, y2 - y1)
    if crop_w < 16 or crop_h < 12:
        return {}

    tw_out, th_out = 72, 54
    tam = tw_out * th_out

    def _eval_seg(idx: int) -> tuple[int, float | None]:
        s = segs[idx]
        s_ini = float(s.get("start", 0.0))
        s_fin = float(s.get("end", s_ini))
        dur_s = s_fin - s_ini
        if dur_s < 0.45:
            return idx, None
        puntos = [s_ini]
        if dur_s >= 10.0:
            puntos.append(s_ini + dur_s * 0.48)
        diffs_seg: list[float] = []
        for pt in puntos:
            t_probe = max(0.0, pt - 0.15)
            t_dur = max(1.8, min(2.4, dur_s + 0.6))
            cmd = [
                "ffmpeg", "-v", "error", "-an", "-sn", "-dn",
                "-ss", f"{t_probe:.2f}", "-t", f"{t_dur:.2f}", "-i", str(vp),
                "-vf", f"fps=7,crop={crop_w}:{crop_h}:{x1}:{y1},scale={tw_out}:{th_out}:flags=bilinear",
                "-frames:v", "8", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
            ]
            try:
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, creationflags=_NOWIN)
                raw = res.stdout or b""
                n_fr = len(raw) // tam
                if n_fr < 3:
                    continue
                crops = [
                    np.frombuffer(raw[k * tam:(k + 1) * tam], dtype=np.uint8).reshape((th_out, tw_out)).astype(np.float32)
                    for k in range(n_fr)
                ]
                diffs_seg.extend(float(np.mean(np.abs(crops[k] - crops[k - 1]))) for k in range(1, len(crops)))
            except Exception:
                continue
        return idx, (float(np.percentile(diffs_seg, 75)) if diffs_seg else None)

    scores_boca: dict[int, float] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for idx, val in pool.map(_eval_seg, indices):
            if val is not None:
                scores_boca[idx] = val
    return scores_boca


def _extraer_vectores_voz_numpy(
    media_path: Path,
    segs: list[dict],
    a: float,
    b: float,
) -> dict[int, tuple[np.ndarray, float]]:
    """Extrae vectores espectrales ligeros (8 bandas log + graves/agudos + ZCR) por segmento en NumPy puro."""
    if not segs or not Path(media_path).is_file():
        return {}
    ini = max(0.0, float(a))
    dur = max(1.0, float(b) - ini)
    cmd = [
        "ffmpeg", "-v", "error", "-ss", f"{ini:.2f}", "-t", f"{dur:.2f}",
        "-i", str(media_path), "-vn", "-ac", "1", "-ar", "16000",
        "-f", "s16le", "-c:a", "pcm_s16le", "pipe:1",
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NOWIN)
        raw, _ = proc.communicate(timeout=30)
    except Exception:
        return {}
    if not raw or len(raw) < 6400:
        return {}

    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    sr = 16000
    freqs = np.fft.rfftfreq(512, 1.0 / sr)
    band_edges = [80, 180, 350, 700, 1200, 2000, 3200, 5000, 7500]
    band_masks = [(freqs >= band_edges[k]) & (freqs < band_edges[k + 1]) for k in range(len(band_edges) - 1)]

    feats: dict[int, tuple[np.ndarray, float]] = {}
    for idx, s in enumerate(segs):
        s_i = max(0, int((float(s.get("start", 0.0)) - ini) * sr))
        s_f = min(len(samples), int((float(s.get("end", 0.0)) - ini) * sr))
        if s_f - s_i < 4800:  # < 0.3s
            continue
        seg_x = samples[s_i:s_f]
        rms = float(np.sqrt(np.mean(seg_x * seg_x)))
        if rms < 0.005:
            continue
        # Promedio espectral por ventanas de 512 muestras con paso 256
        n_win = max(1, (len(seg_x) - 512) // 256)
        if n_win <= 0:
            continue
        step_w = max(1, n_win // 20)  # máximo 20 ventanas por segmento para velocidad O(1)
        band_acc = np.zeros(len(band_masks), dtype=np.float32)
        cnt = 0
        for w_idx in range(0, n_win, step_w):
            chunk = seg_x[w_idx * 256:w_idx * 256 + 512]
            if len(chunk) < 512:
                break
            mag = np.abs(np.fft.rfft(chunk * np.hanning(512))) + 1e-6
            for b_k, m in enumerate(band_masks):
                band_acc[b_k] += float(np.mean(mag[m]))
            cnt += 1
        if cnt == 0:
            continue
        band_log = np.log1p(band_acc / float(cnt))
        low_high = float((band_log[0] + band_log[1]) / max(1e-4, band_log[4] + band_log[5]))
        zcr = float(np.mean(np.abs(np.diff(np.signbit(seg_x)))))
        vec = np.concatenate([band_log, [low_high * 0.5, zcr * 4.0]]).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-6:
            feats[idx] = (vec / norm, low_high)
    return feats


def etiquetar_hablante_segmentos(
    segs: list[dict],
    video_path: Path | None = None,
    audio_path: Path | None = None,
    a: float = 0.0,
    b: float | None = None,
    facecam_box: dict | None = None,
) -> tuple[list[dict], dict]:
    """Etiqueta cada segmento con `spk` ('STREAMER', 'JUEGO' o '') para que la IA no confunda NPCs con el streamer."""
    if not segs:
        return [], {"streamer": 0, "juego": 0, "metodo": "sin_segmentos"}

    t_a = float(a)
    t_b = float(b) if b is not None else max(float(s.get("end", 0.0)) for s in segs)
    vp = Path(video_path) if (video_path and Path(video_path).is_file()) else None
    ap = Path(audio_path) if (audio_path and Path(audio_path).is_file()) else vp

    etiquetas: dict[int, str] = {}
    boca_scores: dict[int, float] = {}
    metodo = "ninguno"

    # 1. Señal labial si hay facecam detectada (solo si hay >= 4 segmentos para calibrar reposo vs habla)
    if vp and facecam_box and len(segs) >= 4:
        boca_scores = _medir_boca_en_segmentos(vp, segs, facecam_box)
        if len(boca_scores) >= 4:
            vals = np.array(list(boca_scores.values()), dtype=np.float32)
            p75 = float(np.percentile(vals, 75))
            p25 = float(np.percentile(vals, 25))
            # Solo etiquetar si hay contraste real entre boca activa y boca quieta
            if p75 >= max(1.2, p25 * 1.6):
                umbral_activo = p25 + (p75 - p25) * 0.48
                umbral_quieto = p25 + (p75 - p25) * 0.25
                for idx, val in boca_scores.items():
                    if val >= umbral_activo:
                        etiquetas[idx] = "STREAMER"
                    elif val <= umbral_quieto:
                        etiquetas[idx] = "JUEGO"
                metodo = "facecam_boca"

    # 2. Señal espectral acústica ligera (extiende las anclas de facecam o separa 2 clusters claros sin facecam)
    feats = _extraer_vectores_voz_numpy(ap, segs, t_a, t_b) if ap else {}
    if feats:
        anclas_st = [feats[i][0] for i, tag in etiquetas.items() if tag == "STREAMER" and i in feats]
        anclas_jg = [feats[i][0] for i, tag in etiquetas.items() if tag == "JUEGO" and i in feats]

        if len(anclas_st) >= 2:
            c_st = np.mean(anclas_st, axis=0)
            c_st /= max(1e-6, float(np.linalg.norm(c_st)))
            c_jg = None
            if len(anclas_jg) >= 2:
                c_jg = np.mean(anclas_jg, axis=0)
                c_jg /= max(1e-6, float(np.linalg.norm(c_jg)))
            for idx, (vec, _) in feats.items():
                if idx in etiquetas:
                    continue
                sim_st = float(np.dot(vec, c_st))
                if c_jg is not None:
                    sim_jg = float(np.dot(vec, c_jg))
                    if sim_st - sim_jg >= 0.035:
                        etiquetas[idx] = "STREAMER"
                    elif sim_jg - sim_st >= 0.035:
                        etiquetas[idx] = "JUEGO"
                elif sim_st < 0.90:
                    etiquetas[idx] = "JUEGO"
            metodo = "facecam+voz"
        elif not etiquetas and len(feats) >= 6:
            # Sin facecam: solo separar si hay 2 perfiles espectrales realmente distintos (k-means 2 en NumPy)
            idxs = list(feats.keys())
            mat = np.stack([feats[i][0] for i in idxs], axis=0)
            # Semillas: mayor relación graves/cercanía vs menor relación graves/cercanía
            ord_lh = sorted(idxs, key=lambda i: feats[i][1])
            c0 = feats[ord_lh[-1]][0].copy()  # probable streamer (mic cercano más cálido)
            c1 = feats[ord_lh[0]][0].copy()   # probable juego/NPC
            if float(np.dot(c0, c1)) < 0.965:
                asig = np.zeros(len(idxs), dtype=np.int32)
                for _ in range(6):
                    sim0 = mat @ c0
                    sim1 = mat @ c1
                    asig = (sim1 > sim0).astype(np.int32)
                    if np.sum(asig == 0) >= 2:
                        c0 = np.mean(mat[asig == 0], axis=0)
                        c0 /= max(1e-6, float(np.linalg.norm(c0)))
                    if np.sum(asig == 1) >= 2:
                        c1 = np.mean(mat[asig == 1], axis=0)
                        c1 /= max(1e-6, float(np.linalg.norm(c1)))
                sep = 1.0 - float(np.dot(c0, c1))
                n0, n1 = int(np.sum(asig == 0)), int(np.sum(asig == 1))
                # Umbral conservador: solo etiquetar si los clusters están claramente separados y ambos tienen peso
                if sep >= 0.055 and min(n0, n1) >= 2:
                    lh0 = float(np.mean([feats[idxs[k]][1] for k in range(len(idxs)) if asig[k] == 0]))
                    lh1 = float(np.mean([feats[idxs[k]][1] for k in range(len(idxs)) if asig[k] == 1]))
                    cl_streamer = 0 if lh0 >= lh1 else 1
                    for k, idx in enumerate(idxs):
                        etiquetas[idx] = "STREAMER" if asig[k] == cl_streamer else "JUEGO"
                    metodo = "voz_espectral"

    salida = []
    n_st = 0
    n_jg = 0
    for idx, s in enumerate(segs):
        copia = dict(s)
        tag = etiquetas.get(idx, "")
        if tag:
            copia["spk"] = tag
            if tag == "STREAMER":
                n_st += 1
            elif tag == "JUEGO":
                n_jg += 1
        salida.append(copia)

    return salida, {"streamer": n_st, "juego": n_jg, "metodo": metodo}


def extraer_micro_clip_gemini(
    video_path: Path,
    ini_s: float,
    fin_s: float,
    max_mb: float = 4.5,
    ancho_1fps: int | None = None,
    alto_1fps: int | None = None,
) -> dict | None:
    """Extrae un micro-MP4 ligero en inlineData (2-3fps para Juez o 1fps@320x180 para ventanas de Pasada 1)
    para que Gemini vea movimiento y escuche el audio real."""
    import tempfile
    vp = Path(video_path)
    if not vp.is_file():
        return None
    ini = max(0.0, float(ini_s))
    dur = max(2.0, min(55.0, float(fin_s) - ini))

    if ancho_1fps and alto_1fps:
        perfiles = ((int(ancho_1fps), int(alto_1fps), 1, 34),)
    elif dur >= 24.0:
        perfiles = ((320, 180, 1, 34),)
    else:
        perfiles = ((384, 216, 2, 33), (320, 180, 2, 35))
    for ancho, alto, fps_v, crf_v in perfiles:
        tmp_mp4 = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix="tc_juez_", suffix=".mp4")
            import os
            os.close(fd)
            tmp_mp4 = Path(tmp_name)
            cmd = [
                "ffmpeg", "-v", "error", "-y", "-threads", "2",
                "-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", str(vp),
                "-vf", f"fps={fps_v},scale={ancho}:{alto}:flags=fast_bilinear",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", str(crf_v),
                "-c:a", "aac", "-b:a", "48k", "-ac", "1",
                "-movflags", "+faststart", str(tmp_mp4),
            ]
            res = subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=85,
                creationflags=(_NOWIN | 0x00004000),
            )
            if res.returncode == 0 and tmp_mp4.is_file() and tmp_mp4.stat().st_size > 1024:
                sz_mb = tmp_mp4.stat().st_size / 1_048_576.0
                if sz_mb <= max_mb:
                    b64 = base64.b64encode(tmp_mp4.read_bytes()).decode("ascii")
                    return {"inlineData": {"mimeType": "video/mp4", "data": b64}}
        except Exception as ex:
            log.debug("Micro-clip juez falló (%sx%s): %s", ancho, alto, ex)
        finally:
            if tmp_mp4 is not None:
                try:
                    tmp_mp4.unlink(missing_ok=True)
                except Exception:
                    pass
    return None
