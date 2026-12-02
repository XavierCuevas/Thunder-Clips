"""Prueba unitaria de la lógica de anti-duplicados simultáneos entre slots y re-procesamiento de biblioteca."""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

def test_backend_live_stream_anti_duplicate_active():
    print("--- Probando bloqueo en backend de streams duplicados a la vez ---")
    import live_stream_manager
    from config import Config
    from unittest.mock import MagicMock

    cfg = Config()
    cfg.perfil_hardware = "estandar_8gb"
    cfg.slots_streams_activos = 4

    # Simular una sesión activa de Westcol en Kick
    sesion_mock = MagicMock()
    sesion_mock.activo = True
    sesion_mock.stream_info = {"canal": "Westcol", "plataforma": "kick"}
    live_stream_manager._SESIONES_ACTIVAS["https://kick.com/westcol"] = sesion_mock

    # Intentar iniciar OTRA sesión con la misma URL mientras la primera está activa
    res = live_stream_manager.iniciar_grabacion_en_vivo("https://kick.com/westcol", {}, Path("."), cfg)
    assert res["ok"] is False, "El backend debe rechazar iniciar el mismo directo dos veces a la vez"
    assert "repetidos a la vez" in res["mensaje"] or "ya se está capturando" in res["mensaje"]
    print(f"  [OK] Bloqueo en backend exitoso: '{res['mensaje']}'")

    # Limpiar mock
    live_stream_manager._SESIONES_ACTIVAS.clear()

def test_main_encolado_reprocesamiento():
    print("--- Probando que vídeos existentes en biblioteca se aceptan para sumar clips ---")
    from main import Controller
    from config import Config
    from queue import Queue

    q = Queue()
    ctrl = Controller(q)
    # Simular que un video 'vid_test123' ya está en biblioteca con 5 clips
    ctrl.bib._leer = lambda: {
        "videos": {"vid_test123": {"url": "https://youtube.com/watch?v=vid_test123", "titulo": "Test Video", "creado": "2026-11-01"}},
        "clips": [{"id": f"c_{i}", "video_id": "vid_test123", "inicio": i*30, "fin": i*30+20} for i in range(5)]
    }

    # Agregar a cola: NO debe fallar ni bloquearse, debe aceptar con mas_clips=True
    res = ctrl.agregar_video_cola("https://youtube.com/watch?v=vid_test123")
    assert res["ok"] is True, "Vídeo existente debe ser aceptado para sumar clips nuevos"
    assert res["item"]["mas_clips"] is True, "Debe marcarse automáticamente mas_clips=True para excluir los clips previos"
    print(f"  [OK] Vídeo aceptado en cola con mas_clips=True: '{res['item']['titulo']}'")

if __name__ == "__main__":
    test_backend_live_stream_anti_duplicate_active()
    test_main_encolado_reprocesamiento()
    print("\n=================================================================")
    print("  TODAS LAS PRUEBAS DE DUPLICADOS PASARON CON ÉXITO")
    print("=================================================================")
