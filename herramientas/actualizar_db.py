import json
from pathlib import Path
from datetime import datetime

DB_PATH = Path("workspace/biblioteca/biblioteca.json")

with open(DB_PATH, "r", encoding="utf-8") as f:
    db = json.load(f)

test_ids = {"clip_dotol_01", "clip_capri_02", "clip_peereira_03", "clip_illojuan_04"}
# Filter out old versions of these 4
db["clips"] = [c for c in db.get("clips", []) if c.get("id") not in test_ids]

ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

nuevos = [
    {
        "id": "clip_dotol_01",
        "video_id": "CP7w9VZAAGI",
        "titulo": "Franmil Reyes y El Dotol Nastra: Los Millones y la Mansión",
        "hook": "100 MILLONES EN AUTOS: LA VERDAD DE FRANMIL REYES",
        "titulo_pantalla": "FRANMIL REYES: CASI 100 MILLONES EN AUTOS",
        "descripcion": "Franmil Reyes muestra su impresionante colección de deportivos de lujo a El Dotol Nastra y revela las millonarias cifras en pesos.",
        "score": 9.7,
        "duracion": 21.6,
        "inicio": 0.0,
        "fin": 21.6,
        "estado": "generado",
        "favorito": False,
        "canal": "El Dotol Nastra",
        "avatar": "/workspace/biblioteca/avatares/el_dotol_nastra.jpg",
        "ruta": "workspace/clips_test_reales/clip_dotol_01.mp4",
        "ruta_relativa": "workspace/clips_test_reales/clip_dotol_01.mp4",
        "miniatura": "workspace/clips_test_reales/clip_dotol_01_thumb.jpg",
        "subtitulos_ass": "workspace/clips_test_reales/clip_dotol_01.ass",
        "posicion_subtitulos": "abajo",
        "chunk_origen": "workspace/slice_dotol.mp4",
        "plataforma": "youtube",
        "creado": ahora_str
    },
    {
        "id": "clip_capri_02",
        "video_id": "yb5X-ta_yXk",
        "titulo": "Haití al Límite: Cómo Reclutan las Pandillas Armadas",
        "hook": "EL TERROR EN PUERTO PRÍNCIPE: O MATAS O TE MATAN",
        "titulo_pantalla": "HAITÍ: EL RECLUTAMIENTO DE LAS PANDILLAS",
        "descripcion": "Impactante testimonio en Capricornio TV sobre cómo las bandas armadas de Haití reclutan jóvenes a la fuerza bajo amenaza de muerte.",
        "score": 9.6,
        "duracion": 29.2,
        "inicio": 0.0,
        "fin": 29.2,
        "estado": "generado",
        "favorito": False,
        "canal": "Capricornio TV",
        "avatar": "/workspace/biblioteca/avatares/capricornio_tv.jpg",
        "ruta": "workspace/clips_test_reales/clip_capri_02.mp4",
        "ruta_relativa": "workspace/clips_test_reales/clip_capri_02.mp4",
        "miniatura": "workspace/clips_test_reales/clip_capri_02_thumb.jpg",
        "subtitulos_ass": "workspace/clips_test_reales/clip_capri_02.ass",
        "posicion_subtitulos": "abajo",
        "chunk_origen": "workspace/slice_capri_good.mp4",
        "plataforma": "youtube",
        "creado": ahora_str
    },
    {
        "id": "clip_peereira_03",
        "video_id": "peereira7_live",
        "titulo": "Peereira7 en Vivo: Gangathon Día 6 GTA San Andreas",
        "hook": "PEEREIRA7 AL LÍMITE: LA MISIÓN MÁS TENSA DEL GANGATHON",
        "titulo_pantalla": "¡PEEREIRA7 EN VIVO! GANGATHON SAN ANDREAS",
        "descripcion": "Momento capturado en directo de la transmisión de Twitch de Peereira7 completando el maratón de GTA San Andreas en vivo.",
        "score": 9.8,
        "duracion": 20.0,
        "inicio": 0.0,
        "fin": 20.0,
        "estado": "generado",
        "favorito": False,
        "canal": "Peereira7",
        "avatar": "/workspace/biblioteca/avatares/peereira7.jpg",
        "ruta": "workspace/clips_test_reales/clip_peereira_03.mp4",
        "ruta_relativa": "workspace/clips_test_reales/clip_peereira_03.mp4",
        "miniatura": "workspace/clips_test_reales/clip_peereira_03_thumb.jpg",
        "subtitulos_ass": "workspace/clips_test_reales/clip_peereira_03.ass",
        "posicion_subtitulos": "abajo",
        "chunk_origen": "workspace/slice_peereira_real.mp4",
        "plataforma": "twitch",
        "creado": ahora_str
    },
    {
        "id": "clip_illojuan_04",
        "video_id": "illojuan_live",
        "titulo": "IlloJuan en Directo: Persecución y Escape Épico en GTA V",
        "hook": "¡VIENEN LOS MADEROS! ESCAPE IMPOSIBLE DE ILLOJUAN",
        "titulo_pantalla": "¡ILLOJUAN EN DIRECTO! PERSECUCIÓN EN GTA V",
        "descripcion": "Momento capturado en vivo del directo de IlloJuan en Twitch: persecución al límite con la policía en Los Santos.",
        "score": 9.9,
        "duracion": 20.5,
        "inicio": 0.0,
        "fin": 20.5,
        "estado": "generado",
        "favorito": False,
        "canal": "IlloJuan",
        "avatar": "/workspace/biblioteca/avatares/illojuan.jpg",
        "ruta": "workspace/clips_test_reales/clip_illojuan_04.mp4",
        "ruta_relativa": "workspace/clips_test_reales/clip_illojuan_04.mp4",
        "miniatura": "workspace/clips_test_reales/clip_illojuan_04_thumb.jpg",
        "subtitulos_ass": "workspace/clips_test_reales/clip_illojuan_04.ass",
        "posicion_subtitulos": "abajo",
        "chunk_origen": "workspace/slice_illo_real.mp4",
        "plataforma": "twitch",
        "creado": ahora_str
    }
]

# Append at the end
db["clips"].extend(nuevos)

with open(DB_PATH, "w", encoding="utf-8") as f:
    json.dump(db, f, ensure_ascii=False, indent=2)

print(f"Biblioteca actualizada con éxito. Total clips en biblioteca: {len(db['clips'])}")
