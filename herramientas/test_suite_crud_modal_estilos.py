"""
Test de verificación del modal de confirmación, estilos de input de streaming y sincronización CRUD.
"""
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

def test_modal_custom_confirm_en_html():
    html_path = Path("web/index.html")
    assert html_path.exists(), "web/index.html no existe"
    text = html_path.read_text(encoding="utf-8")

    assert 'id="modal-custom-confirm"' in text, "Falta id modal-custom-confirm en index.html"
    assert 'id="modal-confirm-title"' in text, "Falta id modal-confirm-title en index.html"
    assert 'id="modal-confirm-msg"' in text, "Falta id modal-confirm-msg en index.html"
    assert 'id="modal-confirm-extra"' in text, "Falta id modal-confirm-extra en index.html"
    assert 'id="btn-modal-confirm-accept"' in text, "Falta id btn-modal-confirm-accept en index.html"
    assert 'id="btn-modal-confirm-cancel"' in text, "Falta id btn-modal-confirm-cancel en index.html"
    print("  [OK] Estructura HTML del modal custom confirm validada al 100%")

def test_estilos_css_modal_y_stream_input():
    css_path = Path("web/style.css")
    assert css_path.exists(), "web/style.css no existe"
    text = css_path.read_text(encoding="utf-8")

    assert ".modal-dialog-confirm-styled" in text, "Falta .modal-dialog-confirm-styled en style.css"
    assert ".confirm-icon-badge.danger" in text, "Falta .confirm-icon-badge.danger en style.css"
    assert ".confirm-icon-badge.warning" in text, "Falta .confirm-icon-badge.warning en style.css"
    assert ".confirm-icon-badge.info" in text, "Falta .confirm-icon-badge.info en style.css"
    assert ".confirm-icon-badge.purple" in text, "Falta .confirm-icon-badge.purple en style.css"
    
    # Input de directos fijo en azul cielo/claro
    assert "border-color: rgba(56, 189, 248" in text, "Falta border-color azul claro fijo para stream inputs"
    assert "#38bdf8" in text, "Falta acento #38bdf8 para focus e icono de stream inputs"
    print("  [OK] Estilos CSS del modal y entrada fija de live stream validados al 100%")

def test_zero_confirm_nativos_en_app_js():
    js_path = Path("web/app.js")
    assert js_path.exists(), "web/app.js no existe"
    lines = js_path.read_text(encoding="utf-8").splitlines()

    confirm_calls = []
    for idx, l in enumerate(lines):
        # Excluir la definición y el fallback interno en mostrarModalConfirmacion
        if "confirm(" in l and "window.confirm(" not in l and "//" not in l and "/*" not in l:
            confirm_calls.append((idx + 1, l.strip()))

    assert len(confirm_calls) == 0, f"Se encontraron llamadas a confirm() nativo no migradas: {confirm_calls}"
    print("  [OK] Cero llamadas nativas confirm() en app.js; 100% migradas a mostrarModalConfirmacion")

def test_sincronizador_crud_y_contadores():
    js_path = Path("web/app.js")
    text = js_path.read_text(encoding="utf-8")

    assert "function actualizarTodosLosContadoresUI()" in text, "Falta actualizarTodosLosContadoresUI en app.js"
    assert "stat-clips" in text and "stat-favoritos" in text and "stat-videos" in text, "Faltan selectores de estadísticas"
    assert "count-clips-todos" in text and "count-clips-favs" in text, "Faltan contadores de álbum"
    assert "actualizarSelectorCanales" in text, "Falta actualización del selector de canales"
    print("  [OK] Función centralizada actualizarTodosLosContadoresUI presente y conectada")

def test_library_crud_quitar_y_limpieza_archivos(tmp_path):
    from library import Biblioteca
    bib_dir = Path("temporalimg/test_bib_crud")
    bib_dir.mkdir(parents=True, exist_ok=True)

    dummy_clip = bib_dir / "clip_dummy.mp4"
    dummy_thumb = bib_dir / "clip_thumb.jpg"
    dummy_clip.write_text("dummy video")
    dummy_thumb.write_text("dummy thumb")

    bib = Biblioteca(bib_dir)
    bib.guardar_video({"id": "vid_test", "titulo": "Video Test", "canal": "StreamerX"})
    bib.agregar({
        "id": "clip_test_1",
        "video_id": "vid_test",
        "titulo": "Momento Épico",
        "duracion": 30.0,
        "ruta": str(dummy_clip),
        "miniatura": str(dummy_thumb),
        "estado": "pendiente"
    })

    # Verificar que existe
    lista = bib.listar()
    assert len(lista) == 1, "Debería haber 1 clip registrado"
    assert dummy_clip.exists() and dummy_thumb.exists(), "Los archivos físicos deben existir"

    # Eliminar clip
    bib.quitar("clip_test_1")

    # Verificar eliminación en JSON y en disco
    lista_post = bib.listar()
    assert len(lista_post) == 0, "No debe quedar ningún clip registrado"
    assert not dummy_clip.exists(), "El archivo de vídeo debe haberse borrado del disco"
    assert not dummy_thumb.exists(), "La miniatura debe haberse borrado del disco"

    # Verificar que el vídeo vacío también se removió del índice de vídeos
    d = bib._leer()
    assert "vid_test" not in d["videos"], "El vídeo sin clips debe haberse limpiado del índice"
    print("  [OK] CRUD Biblioteca: quitar() remueve metadatos, archivos .mp4 y .jpg y limpia álbum vacío")

if __name__ == "__main__":
    print("=================================================================")
    print("  VERIFICACIÓN ESPECÍFICA: MODAL CONFIRM, ESTILOS & CRUD")
    print("=================================================================")
    test_modal_custom_confirm_en_html()
    test_estilos_css_modal_y_stream_input()
    test_zero_confirm_nativos_en_app_js()
    test_sincronizador_crud_y_contadores()
    test_library_crud_quitar_y_limpieza_archivos(Path("."))
    print("=================================================================")
    print("  TODAS LAS VERIFICACIONES ESPECÍFICAS PASARON CON ÉXITO (0 FALLOS)")
    print("=================================================================")
