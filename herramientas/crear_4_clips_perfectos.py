import os
import sys
import subprocess
import json
import cv2
from pathlib import Path

BASE_DIR = Path("C:/Users/Xavier Cuevas/Desktop/mio/ShowUrbanoClips")
CLIPS_DIR = BASE_DIR / "workspace" / "clips_test_reales"
CLIPS_DIR.mkdir(parents=True, exist_ok=True)

def get_h264_encoder():
    try:
        res = subprocess.run(['ffmpeg', '-encoders'], capture_output=True, text=True)
        if 'h264_qsv' in res.stdout:
            return ['-c:v', 'h264_qsv', '-global_quality', '23', '-preset', 'veryfast']
        elif 'h264_nvenc' in res.stdout:
            return ['-c:v', 'h264_nvenc', '-preset', 'p4', '-cq', '23']
    except Exception:
        pass
    return ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '22']

enc_args = get_h264_encoder()
print(f"Using video encoder: {enc_args}")

def guardar_miniatura_cv2(mp4_path, thumb_path, pos_seg=None):
    cap = cv2.VideoCapture(str(mp4_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    if pos_seg is not None:
        target_frame = int(pos_seg * fps)
    else:
        target_frame = int(total_frames * 0.4)
    target_frame = max(0, min(target_frame, int(total_frames - 1)))
    cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
    ret, frame = cap.read()
    if ret:
        cv2.imwrite(str(thumb_path), frame)
        print(f"Miniatura generada con éxito ({frame.shape[1]}x{frame.shape[0]}): {thumb_path.name}")
    else:
        print(f"Error extrayendo frame para miniatura: {thumb_path.name}")
    cap.release()

def escribir_ass(ruta_ass, titulo_hook, eventos_karaoke):
    ass_content = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Karaoke,Arial Black,74,&H0000FFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,8,2,2,60,60,540,1
Style: Titulo,Arial Black,54,&H00FFFFFF,&H00FFFFFF,&H00000000,&HB0000000,-1,0,0,0,100,100,0,0,3,10,0,8,70,70,250,1
Style: Marca,Arial,42,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,9,40,40,170,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 2,0:00:00.20,0:00:08.00,Titulo,,0,0,0,,{{\\fad(250,250)}}{titulo_hook}
Dialogue: 1,0:00:00.00,0:00:08.00,Marca,,0,0,0,,{{\\an9\\pos(1040,170)\\alpha&H66&\\fad(300,300)}}ShowUrbanoClips
Dialogue: 1,0:00:08.00,0:00:16.00,Marca,,0,0,0,,{{\\an1\\pos(40,1700)\\alpha&H66&\\fad(300,300)}}ShowUrbanoClips
Dialogue: 1,0:00:16.00,0:00:30.00,Marca,,0,0,0,,{{\\an9\\pos(1040,170)\\alpha&H66&\\fad(300,300)}}ShowUrbanoClips
"""
    for ev in eventos_karaoke:
        ass_content += f"Dialogue: 0,{ev['start']},{ev['end']},Karaoke,,0,0,0,,{ev['text']}\n"
    
    with open(ruta_ass, 'w', encoding='utf-8') as f:
        f.write(ass_content)

# ==========================================
# 1. RENDER DOTOL NASTRA (21.6s)
# ==========================================
print("\n--- 1. Renderizando Clip Dotol Nastra ---")
ass_dotol = CLIPS_DIR / "clip_dotol_01.ass"
mp4_dotol = CLIPS_DIR / "clip_dotol_01.mp4"
thumb_dotol = CLIPS_DIR / "clip_dotol_01_thumb.jpg"
src_dotol = BASE_DIR / "workspace" / "slice_dotol.mp4"

eventos_dotol = [
    {"start": "0:00:00.00", "end": "0:00:02.10", "text": "{\\kf35}EN {\\kf65}DOMINICANA, {\\kf60}¡AY {\\kf50}MI MADRE!"},
    {"start": "0:00:02.10", "end": "0:00:04.50", "text": "{\\kf30}ESE {\\kf40}CARRO {\\kf50}CUESTA {\\kf60}UN MELÓN. 🚗"},
    {"start": "0:00:04.50", "end": "0:00:06.50", "text": "{\\kf25}ESE {\\kf25}ES {\\kf25}UN {\\kf35}60 {\\kf35}Y UNO."},
    {"start": "0:00:06.70", "end": "0:00:08.10", "text": "{\\kf25}SE {\\kf35}SIENTE {\\kf20}UN {\\kf40}MILLÓN,"},
    {"start": "0:00:08.10", "end": "0:00:09.80", "text": "{\\kf25}Y {\\kf30}ESTANDO {\\kf35}AQUÍ {\\kf35}EN DOMINICANA,"},
    {"start": "0:00:09.80", "end": "0:00:11.50", "text": "{\\kf25}TIENE {\\kf25}QUE {\\kf35}RONDAR {\\kf35}LOS 500."},
    {"start": "0:00:11.50", "end": "0:00:14.00", "text": "{\\kf25}O SEA, {\\kf35}¡AHÍ {\\kf25}HAY 60 {\\kf35}Y AQUÍ 30 Y PICO!"},
    {"start": "0:00:14.00", "end": "0:00:15.80", "text": "{\\kf25}¡SÍ! {\\kf35}¡AHÍ {\\kf25}HAY {\\kf40}100 MILLONES DE PESOS! 💰"},
    {"start": "0:00:15.80", "end": "0:00:19.50", "text": "{\\kf25}¡AY {\\kf35}DIOS {\\kf35}MÍO! {\\kf35}ESO ES COMPRAR DESPUÉS DE 2024."},
    {"start": "0:00:20.00", "end": "0:00:21.60", "text": "{\\kf30}AHORA {\\kf30}NEGRO, {\\kf30}TÚ {\\kf30}SABES. 🔥"}
]
escribir_ass(ass_dotol, "FRANMIL REYES: CASI 100 MILLONES EN AUTOS", eventos_dotol)

ass_escaped_dotol = str(ass_dotol).replace("\\", "/").replace(":", "\\:")
vf_dotol = f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bg];[0:v]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[base];[base]subtitles='{ass_escaped_dotol}'[v]"

cmd = ['ffmpeg', '-y', '-i', str(src_dotol), '-t', '21.6', '-filter_complex', vf_dotol, '-map', '[v]', '-map', '0:a'] + enc_args + ['-c:a', 'aac', '-b:a', '192k', str(mp4_dotol)]
print("Ejecutando ffmpeg Dotol...")
subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
guardar_miniatura_cv2(mp4_dotol, thumb_dotol, pos_seg=12.0)
print(f"Dotol completado: {mp4_dotol} ({mp4_dotol.stat().st_size} bytes)")


# ==========================================
# 2. RENDER CAPRICORNIO TV (29.2s)
# ==========================================
print("\n--- 2. Renderizando Clip Capricornio TV ---")
ass_capri = CLIPS_DIR / "clip_capri_02.ass"
mp4_capri = CLIPS_DIR / "clip_capri_02.mp4"
thumb_capri = CLIPS_DIR / "clip_capri_02_thumb.jpg"
src_capri = BASE_DIR / "workspace" / "slice_capri_good.mp4"

eventos_capri = [
    {"start": "0:00:00.00", "end": "0:00:03.20", "text": "{\\kf30}¿ES {\\kf20}VERDAD {\\kf25}LO {\\kf25}QUE {\\kf35}PASA {\\kf40}EN PUERTO PRÍNCIPE?"},
    {"start": "0:00:03.20", "end": "0:00:06.20", "text": "{\\kf25}SI {\\kf25}TÚ {\\kf30}VAS {\\kf25}A {\\kf35}VISITAR {\\kf25}A UN FAMILIAR NORMAL..."},
    {"start": "0:00:06.40", "end": "0:00:07.20", "text": "{\\kf35}—SÍ, {\\kf35}RESPETO {\\kf20}POR ESO."},
    {"start": "0:00:07.20", "end": "0:00:10.00", "text": "{\\kf25}Y {\\kf35}ESPÉRATE, {\\kf25}¡LA {\\kf35}BANDA {\\kf35}TE DICE: ⚠️"},
    {"start": "0:00:10.00", "end": "0:00:12.00", "text": "{\\kf25}AHORA {\\kf25}TÚ {\\kf35}TIENES {\\kf25}QUE {\\kf35}MATAR {\\kf35}POR NOSOTROS!"},
    {"start": "0:00:12.00", "end": "0:00:13.40", "text": "{\\kf25}¡TE {\\kf25}PONEN {\\kf30}UN ARMA {\\kf30}Y TIENES QUE OBLIGADO! 🔫"},
    {"start": "0:00:13.40", "end": "0:00:15.00", "text": "{\\kf30}¿O {\\kf30}SI {\\kf30}NO, {\\kf40}TE MATAN?"},
    {"start": "0:00:15.00", "end": "0:00:18.60", "text": "{\\kf35}—SÍ... {\\kf35}¿ENTIENDEN {\\kf35}EL NIVEL {\\kf35}DE RECLUTAMIENTO?"},
    {"start": "0:00:18.60", "end": "0:00:21.20", "text": "{\\kf35}TIENEN {\\kf25}A {\\kf25}LA {\\kf35}GENTE {\\kf45}OBLIGATORIAMENTE."},
    {"start": "0:00:21.70", "end": "0:00:25.50", "text": "{\\kf30}ENTONCES {\\kf30}LA {\\kf35}FUERZA {\\kf30}DE {\\kf35}TAREA {\\kf35}DE BUKELE..."},
    {"start": "0:00:25.50", "end": "0:00:29.20", "text": "{\\kf30}VA {\\kf25}A {\\kf35}TERMINAR {\\kf35}PELEANDO {\\kf30}CON {\\kf35}JÓVENES OBLIGADOS."}
]
escribir_ass(ass_capri, "HAITÍ: EL RECLUTAMIENTO DE LAS PANDILLAS", eventos_capri)

ass_escaped_capri = str(ass_capri).replace("\\", "/").replace(":", "\\:")
vf_capri = f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bg];[0:v]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[base];[base]subtitles='{ass_escaped_capri}'[v]"

cmd = ['ffmpeg', '-y', '-i', str(src_capri), '-t', '29.2', '-filter_complex', vf_capri, '-map', '[v]', '-map', '0:a'] + enc_args + ['-c:a', 'aac', '-b:a', '192k', str(mp4_capri)]
print("Ejecutando ffmpeg Capricornio...")
subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
guardar_miniatura_cv2(mp4_capri, thumb_capri, pos_seg=12.0)
print(f"Capricornio completado: {mp4_capri} ({mp4_capri.stat().st_size} bytes)")


# ==========================================
# 3. RENDER ILLOJUAN (DIRECTO EN VIVO) (20.5s)
# ==========================================
print("\n--- 3. Renderizando Clip IlloJuan (Live GTA V) ---")
ass_illo = CLIPS_DIR / "clip_illojuan_04.ass"
mp4_illo = CLIPS_DIR / "clip_illojuan_04.mp4"
thumb_illo = CLIPS_DIR / "clip_illojuan_04_thumb.jpg"
src_illo = BASE_DIR / "workspace" / "slice_illo_real.mp4"

eventos_illo = [
    {"start": "0:00:00.00", "end": "0:00:03.20", "text": "{\\kf35}¡PARA TI, {\\kf35}ESPÉRATE {\\kf35}QUE VAN {\\kf35}A GIRAR AQUÍ! 🚨"},
    {"start": "0:00:03.20", "end": "0:00:05.60", "text": "{\\kf30}¡LOS {\\kf40}HIJOS DE PUTA! {\\kf35}¡AGUANTAN, {\\kf35}AGUANTAN!"},
    {"start": "0:00:05.60", "end": "0:00:08.60", "text": "{\\kf35}¡QUE {\\kf35}VIENEN {\\kf40}LOS MADEROS! 🚔"},
    {"start": "0:00:08.60", "end": "0:00:11.00", "text": "{\\kf35}¡QUE {\\kf35}VIENEN {\\kf40}LOS VERDES!"},
    {"start": "0:00:11.00", "end": "0:00:12.50", "text": "{\\kf40}VALE, {\\kf40}YA ESTÁ... 😮‍💨"},
    {"start": "0:00:12.50", "end": "0:00:15.60", "text": "{\\kf35}Y AHORA {\\kf35}EL EVENTO {\\kf35}PUEDE {\\kf35}QUE NO ME SALGA..."},
    {"start": "0:00:15.60", "end": "0:00:20.00", "text": "{\\kf35}¡A TOMAR {\\kf35}POR CULO {\\kf35}LO QUE {\\kf35}NOS SALTA Y FUERA! 😂"}
]
escribir_ass(ass_illo, "¡ILLOJUAN EN DIRECTO! PERSECUCIÓN EN GTA V", eventos_illo)

ass_escaped_illo = str(ass_illo).replace("\\", "/").replace(":", "\\:")
vf_illo = f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bg];[0:v]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[base];[base]subtitles='{ass_escaped_illo}'[v]"

cmd = ['ffmpeg', '-y', '-i', str(src_illo), '-filter_complex', vf_illo, '-map', '[v]', '-map', '0:a'] + enc_args + ['-c:a', 'aac', '-b:a', '192k', str(mp4_illo)]
print("Ejecutando ffmpeg IlloJuan...")
subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
guardar_miniatura_cv2(mp4_illo, thumb_illo, pos_seg=6.0)
print(f"IlloJuan completado: {mp4_illo} ({mp4_illo.stat().st_size} bytes)")


# ==========================================
# 4. RENDER PEEREIRA7 (DIRECTO EN VIVO) (20.0s)
# ==========================================
print("\n--- 4. Renderizando Clip Peereira7 (Live GTA San Andreas) ---")
ass_peer = CLIPS_DIR / "clip_peereira_03.ass"
mp4_peer = CLIPS_DIR / "clip_peereira_03.mp4"
thumb_peer = CLIPS_DIR / "clip_peereira_03_thumb.jpg"
src_peer = BASE_DIR / "workspace" / "slice_peereira_real.mp4"

eventos_peer = [
    {"start": "0:00:00.00", "end": "0:00:03.50", "text": "{\\kf35}¡PEEREIRA7 {\\kf35}EN DIRECTO {\\kf35}CON GANGATHON! 🔥"},
    {"start": "0:00:03.50", "end": "0:00:06.50", "text": "{\\kf35}¡MIRA, {\\kf35}PUEDE {\\kf35}PONER ESTA! 🎮"},
    {"start": "0:00:06.50", "end": "0:00:09.50", "text": "{\\kf35}¡CUIDADO! {\\kf35}VAMOS {\\kf35}A VER, {\\kf35}CON LA AUXILIAR... ⚠️"},
    {"start": "0:00:09.50", "end": "0:00:13.50", "text": "{\\kf35}¡VEN {\\kf35}A POR {\\kf35}LA MANO! {\\kf35}¡MOMENTAZO EN VIVO! 💥"},
    {"start": "0:00:13.50", "end": "0:00:17.50", "text": "{\\kf35}¡DÍA 6 {\\kf35}DE SUBATHON {\\kf35}GTA SAN ANDREAS! 🚀"},
    {"start": "0:00:17.50", "end": "0:00:20.00", "text": "{\\kf35}¡VAMOS {\\kf35}A REVENTAR {\\kf35}LA MISIÓN! 👑"}
]
escribir_ass(ass_peer, "¡PEEREIRA7 EN VIVO! GANGATHON SAN ANDREAS", eventos_peer)

ass_escaped_peer = str(ass_peer).replace("\\", "/").replace(":", "\\:")
vf_peer = f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bg];[0:v]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[base];[base]subtitles='{ass_escaped_peer}'[v]"

cmd = ['ffmpeg', '-y', '-i', str(src_peer), '-filter_complex', vf_peer, '-map', '[v]', '-map', '0:a'] + enc_args + ['-c:a', 'aac', '-b:a', '192k', str(mp4_peer)]
print("Ejecutando ffmpeg Peereira7...")
subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
guardar_miniatura_cv2(mp4_peer, thumb_peer, pos_seg=6.0)
print(f"Peereira7 completado: {mp4_peer} ({mp4_peer.stat().st_size} bytes)")

print("\n=== TODOS LOS 4 CLIPS RENDERIZADOS CON ÉXITO ===")
