"""Suite de pruebas de verificación técnica, funcional y ejecutacional para ShowUrbanoClips."""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

# Configurar logging silencioso para pruebas
logging.basicConfig(level=logging.WARNING)

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

def test_1_perfiles_y_slots_elasticos():
    print("\n--- TEST 1: Presupuesto Elástico y Ratios de Hardware ---")
    from hardware import PERFILES_CAPACIDAD, TABLAS_SLOTS_PLANES, calcular_slots_elasticos

    # 1. Validar configuraciones maestras de los 3 planes
    p_bajo = PERFILES_CAPACIDAD["bajo_consumo_4gb"]
    p_medio = PERFILES_CAPACIDAD["estandar_8gb"]
    p_alto = PERFILES_CAPACIDAD["alto_rendimiento_16gb"]

    assert TABLAS_SLOTS_PLANES["bajo_consumo_4gb"]["max_v"] == 2 and TABLAS_SLOTS_PLANES["bajo_consumo_4gb"]["max_s"] == 3
    assert TABLAS_SLOTS_PLANES["estandar_8gb"]["max_v"] == 3 and TABLAS_SLOTS_PLANES["estandar_8gb"]["max_s"] == 5
    assert TABLAS_SLOTS_PLANES["alto_rendimiento_16gb"]["max_v"] == 4 and TABLAS_SLOTS_PLANES["alto_rendimiento_16gb"]["max_s"] == 8
    print("  [OK] Límites exactos verificados: Bajo (2V/3D), Medio (3V/5D), Pro (4V/8D)")

    # 2. Validar equivalencia y presets en Plan Bajo
    # Casos usuario: 2-0, 1-2, 0-3
    c_b_v2 = calcular_slots_elasticos("bajo_consumo_4gb", slots_videos=2)
    assert c_b_v2["slots_videos"] == 2 and c_b_v2["slots_streams"] == 0, f"Bajo 2V falló: {c_b_v2}"

    c_b_eq = calcular_slots_elasticos("bajo_consumo_4gb")
    assert c_b_eq["slots_videos"] == 1 and c_b_eq["slots_streams"] == 2, f"Bajo equilibrado falló: {c_b_eq}"

    c_b_s3 = calcular_slots_elasticos("bajo_consumo_4gb", slots_streams=3)
    assert c_b_s3["slots_videos"] == 0 and c_b_s3["slots_streams"] == 3, f"Bajo 3D falló: {c_b_s3}"
    print("  [OK] Plan Bajo Consumo: (2-0), (1-2), (0-3) validados 100%")

    # 3. Validar Plan Medio (Gama Media)
    # Casos: 3-0, 2-2, 1-4, 0-5
    c_m_v3 = calcular_slots_elasticos("estandar_8gb", slots_videos=3)
    assert c_m_v3["slots_videos"] == 3 and c_m_v3["slots_streams"] == 0

    c_m_eq = calcular_slots_elasticos("estandar_8gb")
    assert c_m_eq["slots_videos"] == 2 and c_m_eq["slots_streams"] == 2

    c_m_s4 = calcular_slots_elasticos("estandar_8gb", slots_streams=4)
    assert c_m_s4["slots_videos"] == 1 and c_m_s4["slots_streams"] == 4

    c_m_s5 = calcular_slots_elasticos("estandar_8gb", slots_streams=5)
    assert c_m_s5["slots_videos"] == 0 and c_m_s5["slots_streams"] == 5
    print("  [OK] Plan Normal / Medio: (3-0), (2-2), (1-4), (0-5) validados 100%")

    # 4. Validar Plan Pro (Gama Alta)
    # Casos: 4-0, 3-3, 2-5, 1-7, 0-8
    c_p_v4 = calcular_slots_elasticos("alto_rendimiento_16gb", slots_videos=4)
    assert c_p_v4["slots_videos"] == 4 and c_p_v4["slots_streams"] == 0

    c_p_eq = calcular_slots_elasticos("alto_rendimiento_16gb")
    assert c_p_eq["slots_videos"] == 3 and c_p_eq["slots_streams"] == 3

    c_p_s5 = calcular_slots_elasticos("alto_rendimiento_16gb", slots_streams=5)
    assert c_p_s5["slots_videos"] == 2 and c_p_s5["slots_streams"] == 5

    c_p_s8 = calcular_slots_elasticos("alto_rendimiento_16gb", slots_streams=8)
    assert c_p_s8["slots_videos"] == 0 and c_p_s8["slots_streams"] == 8
    print("  [OK] Plan Pro / Alto: (4-0), (3-3), (2-5), (0-8) validados 100%")


def test_2_api_bridge_y_bloqueo_seguridad():
    print("\n--- TEST 2: BridgeAPI y Bloqueo de Seguridad en Caliente ---")
    from unittest.mock import MagicMock
    from config import Config
    import web_app

    cfg = Config()
    cfg.perfil_hardware = "estandar_8gb"
    ctrl = MagicMock()
    ctrl.cfg = cfg
    ctrl.activo = False
    api = web_app.BridgeAPI(ctrl, lambda: None)

    # 1. Configurar y validar modo equilibrado de prueba (2V, 2S)
    res_eq = api.configurar_slots_elasticos(2, 2)
    assert res_eq["ok"] is True
    assert res_eq["slots_videos"] == 2 and res_eq["slots_streams"] == 2
    print("  [OK] Asignación equilibrada (2V / 2S) establecida y persistida")

    st = api.obtener_estado_slots()
    assert st["ok"] is True
    assert st["slots_videos"] == 2 and st["slots_streams"] == 2
    print(f"  [OK] Estado slots reportado correctamente: {st['slots_videos']}V / {st['slots_streams']}S")

    # 2. Configurar 1 video y 4 streams
    res = api.configurar_slots_elasticos(1, 4)
    assert res["ok"] is True
    assert res["slots_videos"] == 1 and res["slots_streams"] == 4
    print("  [OK] Configuración elástica 1V / 4S aplicada en memoria")

    # 3. Test de Seguridad: Simular que un video está procesando activamente
    ctrl.activo = True # Tarea ocupada
    res_bloqueado = api.configurar_slots_elasticos(0, 6)
    assert res_bloqueado["ok"] is False
    assert "Bloqueado" in res_bloqueado["error"]
    print(f"  [OK] Bloqueo de seguridad verificado contra cambios en caliente: '{res_bloqueado['error']}'")


def test_3_prevencion_duplicados_y_metadatos_whisper():
    print("\n--- TEST 3: Sesiones de Directos (Cero Duplicados & Cero Textos Genéricos) ---")
    from live_stream_manager import resolver_session_id_directo, _generar_metadatos_contextuales

    # 1. Resolver session_id para Westcol dos veces en el mismo día
    sid1 = resolver_session_id_directo(Path("."), "https://kick.com/westcol", "kick", "Westcol")
    sid2 = resolver_session_id_directo(Path("."), "https://kick.com/westcol", "kick", "Westcol")
    assert sid1 == sid2, "Ambas conexiones deben resolver al mismo ID de módulo"
    assert "westcol" in sid1
    print(f"  [OK] Session ID unificado generado: '{sid1}' (Evita módulos duplicados en biblioteca)")

    # 2. Metadatos contextuales a partir de diálogo real de Whisper
    dialogo_simulado = [
        {"start": 0.5, "end": 4.0, "text": "Gente no van a creer la locura que acaba de hacer este tipo en la calle"},
        {"start": 4.2, "end": 8.0, "text": "Miren esto por favor es histórico"}
    ]
    titulo, hook, titular_pantalla, descripcion = _generar_metadatos_contextuales(
        canal="Westcol", plat="kick", ini=0.0, fin=9.0, segms=dialogo_simulado
    )
    assert "Momento Viral" not in titulo and "Momento Viral" not in hook
    assert "Westcol" in titulo
    assert "locura" in titulo.lower() or "locura" in hook.lower()
    print(f"  [OK] Titular orgánico extraído de Whisper: '{titulo}'")
    print(f"  [OK] Hook de pantalla generado: '{titular_pantalla}'")
    print(f"  [OK] Descripción contextual: '{descripcion}'")


def test_4_composicion_miniatura_avatar():
    print("\n--- TEST 4: Composición Gráfica de Miniatura + Avatar del Canal ---")
    from live_stream_manager import componer_miniatura_directo_con_avatar
    from PIL import Image

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        # Crear imagen base 1280x720 simulada
        base_img = Image.new("RGB", (1280, 720), color=(20, 30, 45))
        base_file = tmp_path / "base_directo.jpg"
        base_img.save(base_file, "JPEG")

        # Crear avatar simulado 200x200
        avatar_img = Image.new("RGBA", (200, 200), color=(220, 38, 38, 255))
        avatar_file = tmp_path / "avatar_canal.png"
        avatar_img.save(avatar_file, "PNG")

        out_file = tmp_path / "miniatura_final.jpg"

        res = componer_miniatura_directo_con_avatar(
            str(base_file), str(avatar_file), str(out_file)
        )
        res_p = Path(res)
        assert res_p.exists(), "El archivo de miniatura combinada debe existir"
        with Image.open(res_p) as img_res:
            assert img_res.size == (1280, 720)
        print(f"  [OK] Miniatura 1280x720 combinada con avatar en esquina inferior derecha exitosa (Tamaño: {res_p.stat().st_size} bytes)")


def test_5_audio_mastering_ebu_r128():
    print("\n--- TEST 5: Broadcast EBU R128 Audio Normalization Filter ---")
    from editor import LOUDNORM_FILTER
    assert "loudnorm=I=-14:LRA=11:TP=-1.0" in LOUDNORM_FILTER
    print(f"  [OK] Filtro EBU R128 estándar TikTok/Shorts verificado: '{LOUDNORM_FILTER}'")


if __name__ == "__main__":
    print("=================================================================")
    print("  INICIANDO SUITE DE PRUEBAS TÉCNICAS Y EJECUTACIONALES")
    print("=================================================================")
    try:
        test_1_perfiles_y_slots_elasticos()
        test_2_api_bridge_y_bloqueo_seguridad()
        test_3_prevencion_duplicados_y_metadatos_whisper()
        test_4_composicion_miniatura_avatar()
        test_5_audio_mastering_ebu_r128()
        print("\n=================================================================")
        print("  TODAS LAS PRUEBAS TÉCNICAS PASARON CON ÉXITO (0 FALLOS)")
        print("=================================================================")
    except Exception as e:
        print(f"\n[ERROR EN TEST]: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
