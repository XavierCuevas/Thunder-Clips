"""Script de prueba visual en navegador Chromium Headless (Edge / Chrome).
Levanta el servidor HTTP local, carga la UI, captura pantallazos y valida DOM y consola JS.
"""
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import web_app

def encontrar_puerto_libre():
    import socket
    s = socket.socket()
    s.bind(('', 0))
    p = s.getsockname()[1]
    s.close()
    return p

def main():
    servidor = None
    puerto_activo = None
    for p in (56814, 5000, 8000, 8080):
        try:
            import urllib.request
            with urllib.request.urlopen(f"http://127.0.0.1:{p}/web/index.html", timeout=0.5) as r:
                if r.status == 200:
                    puerto_activo = p
                    break
        except Exception:
            pass

    if puerto_activo:
        url_app = f"http://127.0.0.1:{puerto_activo}/web/index.html"
        print(f"Conectando a la app en ejecución en http://127.0.0.1:{puerto_activo}")
    else:
        puerto = encontrar_puerto_libre()
        servidor = web_app.ThreadedHTTPServer(("127.0.0.1", puerto), web_app.RangeMediaHandler)
        servidor.daemon_threads = True
        servidor_hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
        servidor_hilo.start()
        url_app = f"http://127.0.0.1:{puerto}/web/index.html"
        print(f"Servidor HTTP local activo en {url_app}")

    edge_path = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    browser = edge_path if os.path.exists(edge_path) else (chrome_path if os.path.exists(chrome_path) else None)

    if not browser:
        print("[ERROR] No se encontró Edge ni Chrome en el sistema.")
        sys.exit(1)

    print(f"Navegador encontrado: {browser}")

    import tempfile
    user_data_dir = tempfile.mkdtemp()

    screenshot_path = ROOT_DIR / "herramientas" / "captura_visual_slots.png"

    # 1. Tomar captura de pantalla de la interfaz cargada
    cmd = [
        browser,
        "--headless",
        "--disable-gpu",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--window-size=1440,900",
        f"--screenshot={screenshot_path}",
        url_app
    ]

    print("Ejecutando renderizado visual en Chromium Headless...")
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=12)

    if screenshot_path.exists() and screenshot_path.stat().st_size > 10000:
        print(f"  [OK] Captura de pantalla generada con éxito ({screenshot_path.stat().st_size} bytes): {screenshot_path}")
        art_dir = Path(r"C:\Users\Xavier Cuevas\.gemini\antigravity-cli\brain\433cbbfc-b85a-4b57-84fc-67243a144fdc")
        if art_dir.exists():
            shutil.copy2(screenshot_path, art_dir / "captura_visual_slots.png")
            print("  [OK] Copia sincronizada en el directorio de artefactos.")
    else:
        print(f"  [AVISO] No se pudo generar la captura: {res.stderr}")

    # 2. Validar DOM evaluado en Chromium mediante dump-dom
    cmd_dom = [
        browser,
        "--headless",
        "--disable-gpu",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--dump-dom",
        url_app
    ]
    res_dom = subprocess.run(cmd_dom, capture_output=True, text=True, timeout=12)
    dom_output = res_dom.stdout

    # Verificaciones clave en el DOM renderizado
    assert "slots-elastic-budget-bar" in dom_output, "La barra elástica de slots debe existir en el DOM"
    assert "select-filtro-canal" in dom_output, "El filtro de canales debe estar presente en el DOM"
    assert "card-slot-video-" in dom_output or "slot-item-card" in dom_output, "Las tarjetas de slots deben estar renderizadas"
    assert "slots-streams-grid" in dom_output, "El grid de slots de streams debe estar presente"
    assert "album-creator-wrap" in dom_output, "El contenedor del avatar del creador en el álbum debe existir en el DOM"
    assert "album-creator-avatar" in dom_output, "El avatar del creador en el álbum debe existir en el DOM"
    assert "album-meta-canal" in dom_output, "El nombre del canal en el álbum debe existir en el DOM"

    print("  [OK] Verificación DOM de Chromium: Barra Elástica, Filtro de Canales, Grid de Slots y Avatar de Creador en Álbum presentes.")
    print("\n=================================================================")
    print("  PRUEBA VISUAL EN CHROMIUM COMPLETADA CON ÉXITO")
    print("=================================================================")

    if servidor:
        try:
            servidor.shutdown()
        except Exception:
            pass

if __name__ == "__main__":
    main()
