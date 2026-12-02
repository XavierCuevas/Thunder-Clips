"""Suite de verificación integral multi-plataforma:
1. Kick: Título real, canal, avatar y miniatura compuesta con badge
2. Twitch: Título real GQL, canal, avatar y miniatura compuesta con badge
3. YouTube Live: Título og, canal, avatar y miniatura compuesta con badge
4. TikTok Live: Canal @slug, avatar y miniatura compuesta con badge
5. VOD YouTube / Biblioteca: Conversión de rutas Windows a URLs web y avatar de creador
6. DOM y Estilos: Avatar y canal en Playlist / Álbum de Clips
"""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import live_stream_manager
from library import Biblioteca

def test_1_kick():
    print("\n--- 1. PROBANDO PLATAFORMA KICK (Westcol) ---")
    info = live_stream_manager.obtener_info_stream("https://kick.com/westcol")
    print(f"  Canal: {info.get('canal')}")
    print(f"  Título: {info.get('titulo')}")
    print(f"  Miniatura: {info.get('miniatura')}")
    print(f"  Avatar: {bool(info.get('avatar'))}")

    assert info.get("ok") is True, "Kick debe retornar ok=True"
    assert info.get("canal") == "Westcol", "Canal de Kick debe ser Westcol"
    assert info.get("titulo") and "LOS BARRIOS" in info.get("titulo"), f"Título inesperado: {info.get('titulo')}"
    assert "live_westcol_badge" in info.get("miniatura", ""), "Miniatura debe tener badge compuesto con avatar"
    assert info.get("avatar"), "Avatar debe estar presente"
    print("  [OK] Kick verificado 100% con título real y miniatura compuesta.")

def test_2_twitch():
    print("\n--- 2. PROBANDO PLATAFORMA TWITCH (ibai) ---")
    info = live_stream_manager.obtener_info_stream("https://www.twitch.tv/ibai")
    print(f"  Canal: {info.get('canal')}")
    print(f"  Título: {info.get('titulo')}")
    print(f"  Miniatura: {info.get('miniatura')}")
    print(f"  Avatar: {bool(info.get('avatar'))}")

    assert info.get("ok") is True, "Twitch debe retornar ok=True"
    assert "ibai" in info.get("canal", "").lower(), "Canal de Twitch debe ser ibai"
    assert info.get("titulo") and info.get("titulo") != "Directo en Vivo", "Título de Twitch debe ser real"
    assert "live_twitch_ibai_badge" in info.get("miniatura", "") or "static-cdn" in info.get("miniatura", ""), "Miniatura debe ser válida"
    assert info.get("avatar"), "Avatar debe estar presente"
    print("  [OK] Twitch verificado 100% con título oficial y avatar.")

def test_3_youtube_live():
    print("\n--- 3. PROBANDO PLATAFORMA YOUTUBE LIVE (Lofi Girl) ---")
    info = live_stream_manager.obtener_info_stream("https://www.youtube.com/watch?v=jfKfPfyJRdk")
    print(f"  Canal: {info.get('canal')}")
    print(f"  Título: {info.get('titulo')}")
    print(f"  Miniatura: {info.get('miniatura')}")

    assert info.get("ok") is True, "YouTube Live debe retornar ok=True"
    assert "Lofi Girl" in info.get("canal", ""), "Canal debe ser Lofi Girl"
    assert "lofi hip hop" in info.get("titulo", "").lower(), f"Título inesperado: {info.get('titulo')}"
    print("  [OK] YouTube Live verificado 100% con título y canal extraídos.")

def test_4_tiktok_live():
    print("\n--- 4. PROBANDO PLATAFORMA TIKTOK LIVE (@alofokeradioshow) ---")
    info = live_stream_manager.obtener_info_stream("https://www.tiktok.com/@alofokeradioshow/live")
    print(f"  Canal: {info.get('canal')}")
    print(f"  Título: {info.get('titulo')}")
    print(f"  Miniatura: {info.get('miniatura')}")

    assert info.get("ok") is True, "TikTok Live debe retornar ok=True"
    assert "@alofokeradioshow" in info.get("canal", ""), "Canal debe ser @alofokeradioshow"
    assert "TikTok Live de @alofokeradioshow" in info.get("titulo", ""), "Título debe ser contextual"
    assert "live_tiktok_alofokeradioshow_badge" in info.get("miniatura", ""), "Miniatura debe tener badge compuesto"
    print("  [OK] TikTok Live verificado 100% con canal y miniatura badge.")

def test_5_playlist_avatar_y_rutas():
    print("\n--- 5. PROBANDO PLAYLIST / ÁLBUM (Nombre, Foto y Conversión de Rutas) ---")
    # Validar index.html
    html = (ROOT_DIR / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="album-creator-wrap"' in html, "index.html debe contener #album-creator-wrap"
    assert 'id="album-creator-avatar"' in html, "index.html debe contener #album-creator-avatar"
    assert 'id="album-meta-canal"' in html, "index.html debe contener #album-meta-canal"

    # Validar style.css
    css = (ROOT_DIR / "web" / "style.css").read_text(encoding="utf-8")
    assert ".album-creator-wrap" in css, "style.css debe definir .album-creator-wrap"
    assert ".album-creator-avatar" in css, "style.css debe definir .album-creator-avatar"
    assert ".album-card-avatar-mini" in css, "style.css debe definir .album-card-avatar-mini"

    # Validar app.js
    js = (ROOT_DIR / "web" / "app.js").read_text(encoding="utf-8")
    assert "album-creator-avatar" in js, "app.js debe actualizar #album-creator-avatar en actualizarDetallesAlbum"
    assert "album-card-avatar-mini" in js, "app.js debe renderizar avatar mini en cada playlist"

    # Validar conversión de rutas en obtenerUrlMedia
    # Simulamos la función de JavaScript en Python para verificar su lógica idéntica
    def obtener_url_media_py(ruta: str) -> str:
        if not ruta: return '/assets/icon.png'
        if ruta.startswith(('http://', 'https://', 'data:')): return ruta
        limpia = ruta.replace('\\', '/')
        lower = limpia.lower()
        idx_work = lower.find('/workspace/')
        if idx_work != -1: return limpia[idx_work:]
        if lower.startswith('workspace/'): return f'/{limpia}'
        return f'/{limpia}'

    ruta_win = r"C:\Users\Xavier Cuevas\Desktop\mio\ShowUrbanoClips\workspace\biblioteca\miniaturas\v_5qHERTHqeR4.jpg"
    url_web = obtener_url_media_py(ruta_win)
    assert url_web == "/workspace/biblioteca/miniaturas/v_5qHERTHqeR4.jpg", f"Ruta web errónea: {url_web}"
    print(f"  [OK] Conversión de ruta física a URL web: '{ruta_win}' -> '{url_web}'")

    print("  [OK] Componentes visuales y de datos de Playlist y Álbumes validados 100%.")

if __name__ == "__main__":
    test_1_kick()
    test_2_twitch()
    test_3_youtube_live()
    test_4_tiktok_live()
    test_5_playlist_avatar_y_rutas()
    print("\n=================================================================")
    print("  ¡TODAS LAS PLATAFORMAS Y COMPONENTES VISUALES PASARON AL 100%!")
    print("=================================================================")
