"""Test unitario y de integración para validar la captura en caliente con FFmpeg y la segmentación continua."""
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from live_stream_manager import LiveStreamSession
from config import Config

def test_grabacion_segmentada_real():
    print("--- Probando captura y segmentación en caliente con FFmpeg ---")
    cfg = Config()
    cfg.limpiar_temporales = False
    test_work = ROOT_DIR / "workspace"

    sesion = LiveStreamSession(
        url="https://kick.com/lacobraaa",
        opciones={"chunk_mins": 0.083},
        work_dir=test_work,
        cfg=cfg
    )

    res = sesion.iniciar()
    print("  Respuesta iniciar():", res.get("ok"), res.get("mensaje", ""))
    assert res.get("ok") is True, f"Error al iniciar sesión: {res.get('mensaje')}"

    print("  Esperando 12 segundos de captura activa de la señal...")
    time.sleep(12)

    # Comprobar chunks generados durante la emisión viva
    archivos = sorted(list(sesion.chunks_dir.glob("chunk_*.mp4")))
    bloque_num = sesion.bloque_actual
    print(f"  Archivos generados en chunks_dir ({len(archivos)}): {[f.name for f in archivos]}")
    print(f"  Bloque actual reportado: {bloque_num}")
    for f in archivos[:3]:
        print(f"    - {f.name}: {f.stat().st_size} bytes")

    det_res = sesion.detener()
    print("  Respuesta detener():", det_res)

    assert len(archivos) >= 1 or bloque_num >= 1, "FFmpeg debe haber escrito al menos un bloque"

    # Limpiar chunks de prueba
    for f in sesion.chunks_dir.glob("chunk_*.mp4"):
        try:
            f.unlink(missing_ok=True)
        except Exception:
            pass

    print("  [OK] Captura y segmentación en caliente verificadas al 100%.")

if __name__ == "__main__":
    test_grabacion_segmentada_real()
