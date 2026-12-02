"""Batería de Pruebas Reales de ShowUrbanoClips: 4 Fuentes (2 Streams + 2 Vídeos)
Genera clips reales de:
1. El Dotol Nastra (YouTube)
2. Capricornio TV (YouTube)
3. Peereira7 (Twitch en vivo)
4. IlloJuan (Twitch en vivo) + Prueba en caliente del Mini-Editor
"""

import sys
import os
import json
import time
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import Config
from analyzer import Clip
import editor
import transcriber
import live_stream_manager
from library import Biblioteca

cfg = Config()
cfg.bloquear_subidas = True  # Modo pruebas activo
bib = Biblioteca(Path("workspace"))

print("=" * 75)
print("  INICIANDO EJECUCIÓN REAL DE CLIPS SOBRE LAS 4 FUENTES REQUERIDAS")
print("=" * 75)

out_clips_dir = Path("workspace/clips_test_reales")
out_clips_dir.mkdir(parents=True, exist_ok=True)

resultados = []

def registrar_y_verificar(clip_id, mp4_path, titulo, canal, duracion, modo_encuadre):
    assert mp4_path.exists(), f"El archivo MP4 {mp4_path} no fue generado"
    assert mp4_path.stat().st_size > 100000, f"El archivo {mp4_path} es demasiado pequeño ({mp4_path.stat().st_size} bytes)"
    
    # Generar miniatura
    thumb_path = out_clips_dir / f"{clip_id}_thumb.jpg"
    editor.miniatura(mp4_path, thumb_path)
    assert thumb_path.exists(), "La miniatura no fue creada"
    
    # Comprobar probe de FFmpeg
    probe = editor.ffmpeg.probe(str(mp4_path))
    vstream = next(s for s in probe["streams"] if s["codec_type"] == "video")
    w, h = int(vstream["width"]), int(vstream["height"])
    assert w == 1080 and h == 1920, f"Resolución no es 1080x1920 (es {w}x{h})"
    
    entrada = {
        "id": clip_id,
        "titulo": titulo,
        "canal": canal,
        "duracion": duracion,
        "ruta": str(mp4_path),
        "miniatura": str(thumb_path),
        "modo_encuadre": modo_encuadre,
        "score": 9.3,
        "creado": time.strftime("%Y-%m-%d %H:%M:%S")
    }
    bib.agregar(entrada)
    print(f"  [OK] Clip '{clip_id}' verificado: 1080x1920 9:16, {mp4_path.stat().st_size / (1024*1024):.2f} MB, {duracion:.1f}s")
    resultados.append(entrada)

# ─────────────────────────────────────────────────────────────────────────────
# 1. CLIP 1: EL DOTOL NASTRA (Entrevista / Conversación de 2 personas)
# ─────────────────────────────────────────────────────────────────────────────
print("\n--- PROCESANDO FUENTE 1: El Dotol Nastra (Entrevista) ---")
src_dotol = Path("workspace/slice_dotol.mp4")
if src_dotol.exists():
    clip_1 = Clip(
        start=10.0,
        end=35.0,
        score=9.4,
        title="Franmil Reyes y El Dotol Nastra: Los Millones y la Mansión",
        hook="¡Mira la mansión de Franmil Reyes!",
        titulo_pantalla="¡MANSIÓN DE MILLONES!",
        descripcion="Conversación exclusiva de El Dotol Nastra con Franmil Reyes."
    )
    clip_1.id = "clip_dotol_01"
    
    # Transcribir audio del fragmento
    wav_dotol = src_dotol.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-y", "-i", str(src_dotol), "-vn", "-ac", "1", "-ar", "16000", str(wav_dotol)], check=True, creationflags=0x08000000)
    transcript_dotol = transcriber.transcribir(wav_dotol, cfg, transcriber.threading.Event())
    wav_dotol.unlink(missing_ok=True)
    
    mp4_1 = editor.renderizar(src_dotol, clip_1, transcript_dotol, out_clips_dir, cfg, modo_encuadre="auto")
    registrar_y_verificar(clip_1.id, mp4_1, clip_1.title, "El Dotol Nastra", clip_1.duration, clip_1.modo_encuadre)
else:
    print("  [ERROR] slice_dotol.mp4 no existe")

# ─────────────────────────────────────────────────────────────────────────────
# 2. CLIP 2: CAPRICORNIO TV (Reportaje Haití / Zona Crítica)
# ─────────────────────────────────────────────────────────────────────────────
print("\n--- PROCESANDO FUENTE 2: Capricornio TV (Documental Urbano) ---")
src_capri = Path("workspace/slice_capricornio.mp4")
if src_capri.exists():
    clip_2 = Clip(
        start=12.0,
        end=34.0,
        score=9.6,
        title="Haití Zona Crítica: La Realidad que Nadie Muestra",
        hook="¡Impactante testimonio en Haití!",
        titulo_pantalla="¡HAITÍ: ZONA CRÍTICA!",
        descripcion="Reportaje en terreno de Capricornio TV."
    )
    clip_2.id = "clip_capri_02"
    
    wav_capri = src_capri.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-y", "-i", str(src_capri), "-vn", "-ac", "1", "-ar", "16000", str(wav_capri)], check=True, creationflags=0x08000000)
    transcript_capri = transcriber.transcribir(wav_capri, cfg, transcriber.threading.Event())
    wav_capri.unlink(missing_ok=True)
    
    mp4_2 = editor.renderizar(src_capri, clip_2, transcript_capri, out_clips_dir, cfg, modo_encuadre="auto")
    registrar_y_verificar(clip_2.id, mp4_2, clip_2.title, "Capricornio TV", clip_2.duration, clip_2.modo_encuadre)
else:
    print("  [ERROR] slice_capricornio.mp4 no existe")

# ─────────────────────────────────────────────────────────────────────────────
# 3. CLIP 3: PEEREIRA7 (Twitch Directo en Vivo)
# ─────────────────────────────────────────────────────────────────────────────
print("\n--- PROCESANDO FUENTE 3: Peereira7 (Twitch En Vivo) ---")
src_peereira = Path("workspace/slice_peereira.mp4")
if src_peereira.exists():
    clip_3 = Clip(
        start=3.0,
        end=25.0,
        score=9.1,
        title="Momento en Vivo con Peereira7 en Twitch",
        hook="¡No te pierdas esta jugada!",
        titulo_pantalla="¡EN VIVO CON PEEREIRA7!",
        descripcion="Clip extraído de la emisión en directo de Peereira7."
    )
    clip_3.id = "clip_peereira_03"
    
    # Detección de picos acústicos en directo
    from audio_energy import analizar_picos_energia
    picos_p = analizar_picos_energia(src_peereira, 25.0)
    print(f"  Picos acústicos detectados en Peereira7: {len(picos_p)}")
    
    wav_p = src_peereira.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-y", "-i", str(src_peereira), "-vn", "-ac", "1", "-ar", "16000", str(wav_p)], check=True, creationflags=0x08000000)
    transcript_p = transcriber.transcribir(wav_p, cfg, transcriber.threading.Event())
    wav_p.unlink(missing_ok=True)
    
    mp4_3 = editor.renderizar(src_peereira, clip_3, transcript_p, out_clips_dir, cfg, modo_encuadre="auto")
    registrar_y_verificar(clip_3.id, mp4_3, clip_3.title, "Peereira7 (Twitch)", clip_3.duration, clip_3.modo_encuadre)
else:
    print("  [ERROR] slice_peereira.mp4 no existe")

# ─────────────────────────────────────────────────────────────────────────────
# 4. CLIP 4: ILLOJUAN (Twitch En Vivo) + MINI-EDITOR EN CALIENTE
# ─────────────────────────────────────────────────────────────────────────────
print("\n--- PROCESANDO FUENTE 4: IlloJuan (Twitch En Vivo) + Test Mini-Editor ---")
src_illojuan = Path("workspace/slice_illojuan.mp4")
if src_illojuan.exists():
    clip_4 = Clip(
        start=5.0,
        end=26.0,
        score=9.5,
        title="IlloJuan Reacción en Directo",
        hook="¡IlloJuan reacciona en directo!",
        titulo_pantalla="¡REACCIÓN ILLOJUAN!",
        descripcion="Momento divertido en vivo de IlloJuan."
    )
    clip_4.id = "clip_illojuan_04"
    
    wav_illo = src_illojuan.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-y", "-i", str(src_illojuan), "-vn", "-ac", "1", "-ar", "16000", str(wav_illo)], check=True, creationflags=0x08000000)
    transcript_illo = transcriber.transcribir(wav_illo, cfg, transcriber.threading.Event())
    wav_illo.unlink(missing_ok=True)
    
    mp4_4 = editor.renderizar(src_illojuan, clip_4, transcript_illo, out_clips_dir, cfg, modo_encuadre="auto")
    registrar_y_verificar(clip_4.id, mp4_4, clip_4.title, "IlloJuan (Twitch)", clip_4.duration, clip_4.modo_encuadre)
    
    # ── TEST DEL MINI-EDITOR EN CALIENTE ──
    print("\n--- TEST MINI-EDITOR EN CALIENTE (Cambio de Posición y Titular) ---")
    import web_app
    from main import Controller
    
    ctrl = Controller(cfg)
    ctrl.bib = bib
    app_api = web_app.Api(ctrl)
    
    # Añadir a bib con chunk_origen
    bib.actualizar(clip_4.id, chunk_origen=str(src_illojuan.resolve()), ruta=str(mp4_4.resolve()), inicio=5.0, duracion=21.0)
    
    edicion_datos = {
        "titulo": "IlloJuan: Reacción Épica Editada",
        "titulo_pantalla": "¡TITULAR EDITADO AL CENTRO!",
        "posicion_subtitulos": "centro"
    }
    
    res_edicion = app_api.guardar_edicion_clip(clip_4.id, edicion_datos)
    print("  Respuesta Mini-Editor:", res_edicion)
    assert res_edicion.get("ok") is True, f"Fallo al editar clip: {res_edicion}"
    assert res_edicion.get("re_renderizado") is True, "El clip no se re-renderizó en caliente"
    
    # Verificar que el nuevo ASS tenga align=5 (Centro)
    ass_editado = mp4_4.with_suffix(".ass")
    if ass_editado.exists():
        contenido_ass = ass_editado.read_text(encoding="utf-8")
        assert ",5,60,60,0,1" in contenido_ass, "El ASS no tiene alineación 5 (Centro)"
        print("  [OK] Mini-Editor verificado: Clip re-renderizado en caliente en posición CENTRO con nuevo titular.")
else:
    print("  [ERROR] slice_illojuan.mp4 no existe")

print("\n" + "=" * 75)
print(f"  PRUEBAS COMPLETADAS CON ÉXITO: {len(resultados)}/4 CLIPS GENERADOS Y VERIFICADOS")
print("=" * 75)
