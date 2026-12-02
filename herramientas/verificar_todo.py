import os
import json
import cv2
from pathlib import Path
from web_app import sanear_biblioteca

print("=== VERIFICACIÓN EXHAUSTIVA DE LOS 4 CLIPS ===")

BASE_DIR = Path("C:/Users/Xavier Cuevas/Desktop/mio/ShowUrbanoClips")
test_clips = ["clip_dotol_01", "clip_capri_02", "clip_peereira_03", "clip_illojuan_04"]

with open(BASE_DIR / "workspace" / "biblioteca" / "biblioteca.json", "r", encoding="utf-8") as f:
    db = json.load(f)

clips_dict = {c["id"]: c for c in db.get("clips", [])}

todos_ok = True

for cid in test_clips:
    print(f"\n--- Probando {cid} ---")
    if cid not in clips_dict:
        print(f"❌ ERROR: {cid} no encontrado en biblioteca.json")
        todos_ok = False
        continue
    c = clips_dict[cid]
    
    # 1. Video
    ruta_mp4 = BASE_DIR / c["ruta"]
    if not ruta_mp4.exists():
        print(f"❌ Video no existe: {ruta_mp4}")
        todos_ok = False
    else:
        size_mb = ruta_mp4.stat().st_size / (1024 * 1024)
        cap = cv2.VideoCapture(str(ruta_mp4))
        fps = cap.get(cv2.CAP_PROP_FPS)
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        dur = frames / fps if fps > 0 else 0
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap.release()
        print(f"✅ Video MP4 OK: {ruta_mp4.name} ({size_mb:.1f} MB, {dur:.1f}s, {w}x{h} @ {fps:.1f}fps)")
    
    # 2. Thumbnail
    ruta_thumb = BASE_DIR / c["miniatura"]
    if not ruta_thumb.exists():
        print(f"❌ Miniatura no existe: {ruta_thumb}")
        todos_ok = False
    else:
        img = cv2.imread(str(ruta_thumb))
        if img is None:
            print(f"❌ Miniatura corrupta: {ruta_thumb}")
            todos_ok = False
        else:
            th_h, th_w, _ = img.shape
            print(f"✅ Miniatura OK: {ruta_thumb.name} ({ruta_thumb.stat().st_size / 1024:.1f} KB, {th_w}x{th_h})")
    
    # 3. Avatar
    ruta_avatar = BASE_DIR / c["avatar"].lstrip("/")
    if not ruta_avatar.exists():
        print(f"❌ Avatar no existe: {ruta_avatar}")
        todos_ok = False
    else:
        print(f"✅ Avatar OK: {ruta_avatar.name} ({ruta_avatar.stat().st_size / 1024:.1f} KB)")
    
    # 4. ASS Subtitle
    ruta_ass = BASE_DIR / c["subtitulos_ass"]
    if not ruta_ass.exists():
        print(f"❌ ASS Subtitle no existe: {ruta_ass}")
        todos_ok = False
    else:
        print(f"✅ Subtítulos ASS OK: {ruta_ass.name} ({ruta_ass.stat().st_size} bytes)")

# 5. Sanear biblioteca test
print("\n--- Probando sanear_biblioteca() para interfaz web ---")
test_obj_list = [clips_dict[cid] for cid in test_clips if cid in clips_dict]
sanit = sanear_biblioteca(test_obj_list)
print(f"✅ sanear_biblioteca procesó {len(sanit)} clips.")
for s in sanit:
    print(f"   Clip {s['id']}: ruta='{s['ruta']}', miniatura='{s['miniatura']}', avatar='{s['avatar']}'")

# 6. Junction test
print("\n--- Probando Junction clips_test_reales en raíz ---")
junction_path = BASE_DIR / "clips_test_reales"
if junction_path.exists():
    print(f"✅ Junction en raíz '{junction_path}' existe y es accesible.")
else:
    print(f"❌ Junction en raíz no existe.")
    todos_ok = False

if todos_ok:
    print("\n🎉 TODOS LOS CHEQUEOS PASARON AL 100%! LISTO PARA EL USUARIO.")
else:
    print("\n⚠️ SE ENCONTRARON ALGUNOS ERRORES.")
