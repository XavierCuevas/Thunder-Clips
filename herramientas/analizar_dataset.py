import os
import sys
import json
import time
import subprocess
from pathlib import Path
import cv2
import numpy as np

DIR_CLIPS = Path(r"temporalimg\Clase de clips-20261108T151958Z-1-001\Clase de clips")
OUT_JSON = Path(r"datos_aprendizaje_clips.json")
FRAME_DIR = Path(r"temporalimg\frames_analisis")
FRAME_DIR.mkdir(parents=True, exist_ok=True)

# Inicializar detector YuNet
YUNET_PATH = Path("assets/face_detection_yunet_2023mar.onnx")
detector_yunet = None
if YUNET_PATH.exists():
    detector_yunet = cv2.FaceDetectorYN.create(
        model=str(YUNET_PATH),
        config="",
        input_size=(320, 320),
        score_threshold=0.6,
        nms_threshold=0.3,
        top_k=5000,
        backend_id=cv2.dnn.DNN_BACKEND_OPENCV,
        target_id=cv2.dnn.DNN_TARGET_CPU
    )

def extraer_fotogramas(video_path: Path, duracion: float, max_muestras: int = 6) -> list[tuple[float, np.ndarray]]:
    """Extrae fotogramas representativos a lo largo del vídeo."""
    tiempos = []
    if duracion <= 20:
        tiempos = [duracion * 0.25, duracion * 0.70]
    elif duracion <= 45:
        tiempos = [duracion * 0.15, duracion * 0.50, duracion * 0.85]
    else:
        paso = duracion / (max_muestras + 1)
        tiempos = [paso * (i + 1) for i in range(max_muestras)]

    frames = []
    for t in tiempos:
        cmd = [
            "ffmpeg", "-v", "error", "-y",
            "-ss", f"{t:.2f}",
            "-i", str(video_path),
            "-frames:v", "1",
            "-f", "image2pipe",
            "-vcodec", "rawvideo",
            "-pix_fmt", "bgr24",
            "-"
        ]
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            raw, _ = p.communicate(timeout=10)
            if raw:
                # Obtener resolución
                probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                        "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(video_path)],
                                       capture_output=True, text=True)
                wh = probe.stdout.strip().split("x")
                if len(wh) == 2:
                    w, h = int(wh[0]), int(wh[1])
                    arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 3))
                    frames.append((t, arr))
        except Exception:
            continue
    return frames

def detectar_caras(frame: np.ndarray) -> list[dict]:
    h, w, _ = frame.shape
    if detector_yunet is None:
        return []
    detector_yunet.setInputSize((w, h))
    _, faces = detector_yunet.detect(frame)
    res = []
    if faces is not None:
        for f in faces:
            fx, fy, fw, fh = f[:4]
            cx, cy = (fx + fw / 2) / w, (fy + fh / 2) / h
            conf = float(f[14])
            res.append({
                "cx": float(cx),
                "cy": float(cy),
                "w_rel": float(fw / w),
                "h_rel": float(fh / h),
                "conf": conf
            })
    return res

def clasificar_composicion(frame: np.ndarray, caras: list[dict]) -> dict:
    h, w, _ = frame.shape
    
    # Análisis de bordes horizontales para detectar líneas divisorias (layouts split/streamer pro)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    sobel_y = cv2.Sobel(gray, cv2.CV_64F, 0, 1, ksize=3)
    perfil_horizontal = np.mean(np.abs(sobel_y), axis=1)
    
    # Buscar pico de división en el tercio medio (y entre 35% y 65%)
    rango_mid = perfil_horizontal[int(h * 0.35):int(h * 0.65)]
    idx_pico_rel = np.argmax(rango_mid)
    pico_val = rango_mid[idx_pico_rel]
    pos_division_y = (int(h * 0.35) + idx_pico_rel) / h

    # Detección de bandas con desenfoque ambiental (Cinematic Blur)
    top_band = gray[:int(h * 0.22), :]
    bot_band = gray[int(h * 0.78):, :]
    mid_band = gray[int(h * 0.30):int(h * 0.70), :]
    
    var_top = cv2.Laplacian(top_band, cv2.CV_64F).var()
    var_bot = cv2.Laplacian(bot_band, cv2.CV_64F).var()
    var_mid = cv2.Laplacian(mid_band, cv2.CV_64F).var()
    
    es_cinematic_blur = (var_mid > 80 and var_top < 50 and var_bot < 50)

    # Evaluar posición y tamaño de caras
    caras_top = [c for c in caras if c["cy"] <= 0.50]
    caras_bot = [c for c in caras if c["cy"] > 0.50]

    layout = "VERTICAL_STANDARD"
    if es_cinematic_blur:
        layout = "CINEMATIC_BLUR_16_9"
    elif len(caras_top) >= 1 and len(caras_bot) == 0:
        # Típico Streamer Pro: facecam enorme arriba y juego/contenido abajo
        c_p = caras_top[0]
        if c_p["h_rel"] >= 0.15 or c_p["w_rel"] >= 0.18:
            layout = "STREAMER_PRO_SPLIT"
    elif len(caras_top) >= 1 and len(caras_bot) >= 1:
        # Split 50/50: dos streamers (ej. Davoo y otro, o llamada Discord)
        layout = "SPLIT_SCREEN_50_50"
    elif len(caras) == 1:
        c = caras[0]
        if c["h_rel"] >= 0.22 or (0.25 <= c["cy"] <= 0.60):
            layout = "FULL_CAM_IRL_CHARLA"
        else:
            layout = "VERTICAL_TRACKING"

    # Detectar presencia de titular / gancho de texto en el medio
    # Si hay una franja de alto contraste blanco/negro en y entre 0.40 y 0.55
    franja_texto = gray[int(h * 0.40):int(h * 0.58), :]
    std_texto = np.std(franja_texto)
    tiene_banner_medio = bool(std_texto > 55 and pico_val > 15)

    return {
        "layout": layout,
        "pos_division_y": round(float(pos_division_y), 3),
        "tiene_banner_medio": tiene_banner_medio,
        "n_caras": len(caras),
        "caras": caras
    }

def main():
    print("=== INICIANDO ANÁLISIS EXHAUSTIVO DEL DATASET DE CLIPS ===")
    if not DIR_CLIPS.exists():
        print(f"Error: no existe {DIR_CLIPS}")
        return

    mp4s = sorted(list(DIR_CLIPS.glob("*.mp4")))
    print(f"Total vídeos encontrados: {len(mp4s)}")

    # Deduplicar por tamaño de archivo
    unicos = {}
    for f in mp4s:
        s = f.stat().st_size
        if s not in unicos:
            unicos[s] = f
    
    videos_analizar = list(unicos.values())
    print(f"Vídeos únicos a analizar: {len(videos_analizar)}")

    resultados = []
    conteo_layouts = {}
    alturas_facecam = []
    alturas_gameplay = []
    pos_divisiones = []
    banners_count = 0

    t_inicio = time.time()

    for idx, vid in enumerate(videos_analizar):
        try:
            # Obtener duración y resolución
            probe_cmd = [
                "ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", str(vid)
            ]
            r = subprocess.run(probe_cmd, capture_output=True, text=True)
            d = json.loads(r.stdout)
            v_stream = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
            if not v_stream:
                continue

            dur = float(d.get("format", {}).get("duration", 0))
            w = int(v_stream.get("width", 0))
            h = int(v_stream.get("height", 0))

            frames = extraer_fotogramas(vid, dur, max_muestras=4)
            muestras_info = []

            for t_f, f_img in frames:
                caras = detectar_caras(f_img)
                comp = clasificar_composicion(f_img, caras)
                muestras_info.append({"t": round(t_f, 2), **comp})

            if not muestras_info:
                continue

            # Modo dominante en este vídeo
            modos = [m["layout"] for m in muestras_info]
            modo_dom = max(set(modos), key=modos.count)
            conteo_layouts[modo_dom] = conteo_layouts.get(modo_dom, 0) + 1

            div_media = float(np.mean([m["pos_division_y"] for m in muestras_info]))
            pos_divisiones.append(div_media)

            tiene_banner = any(m["tiene_banner_medio"] for m in muestras_info)
            if tiene_banner:
                banners_count += 1

            info_vid = {
                "archivo": vid.name,
                "duracion": round(dur, 1),
                "resolucion": f"{w}x{h}",
                "aspect_ratio": round(w / h, 2) if h else 0.56,
                "modo_dominante": modo_dom,
                "pos_division_media": round(div_media, 3),
                "tiene_banner_medio": tiene_banner,
                "muestras": muestras_info
            }
            resultados.append(info_vid)

            if (idx + 1) % 10 == 0 or (idx + 1) == len(videos_analizar):
                print(f"[{idx+1}/{len(videos_analizar)}] Procesado: {vid.name} -> {modo_dom} (dur: {dur:.1f}s)")

        except Exception as e:
            print(f"Error procesando {vid.name}: {e}")

    tiempo_total = time.time() - t_inicio

    resumen = {
        "total_analizados": len(resultados),
        "tiempo_segundos": round(tiempo_total, 1),
        "distribucion_layouts": conteo_layouts,
        "porcentaje_banners_titulo": round((banners_count / max(1, len(resultados))) * 100, 1),
        "posicion_corte_promedio_y": round(float(np.mean(pos_divisiones)), 3) if pos_divisiones else 0.50,
        "videos": resultados
    }

    with open(OUT_JSON, "w", encoding="utf-8") as out_f:
        json.dump(resumen, out_f, indent=2, ensure_ascii=False)

    print("\n=== RESUMEN DE APRENDIZAJE DEL DATASET ===")
    print(f"Total vídeos analizados: {resumen['total_analizados']} en {tiempo_total:.1f}s")
    print(f"Distribución de Layouts: {json.dumps(conteo_layouts, indent=2, ensure_ascii=False)}")
    print(f"Posición de División promedio: {resumen['posicion_corte_promedio_y'] * 100:.1f}%")
    print(f"Presencia de Banners de Gancho en el medio: {resumen['porcentaje_banners_titulo']}%")
    print(f"Resultados guardados en {OUT_JSON}")

if __name__ == "__main__":
    main()
