"""
storage_manager.py - Gestión de Almacenamiento, Limpieza y Copias de Seguridad en Google Drive
Diseñado con enfoque estilo WhatsApp Backup para ZeroTouch Studio.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("zt.storage")

BACKUP_DIR_NAME = "ZeroTouch_Backups"


def calcular_tamano_dir(ruta: Path) -> float:
    """Calcula el tamaño total en bytes de un directorio."""
    total = 0
    if not ruta.exists():
        return 0.0
    try:
        for f in ruta.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except OSError:
                    pass
    except Exception:
        pass
    return float(total)


def _rutas_videos_proyectos_manuales(work_dir: Path) -> set[Path]:
    """Devuelve las rutas absolutas resueltas de los vídeos fuente vinculados a proyectos manuales activos."""
    protegidos: set[Path] = set()
    proy_file = Path(work_dir) / "proyectos_manuales.json"
    if not proy_file.is_file():
        return protegidos
    try:
        datos = json.loads(proy_file.read_text(encoding="utf-8"))
        if isinstance(datos, list):
            for p in datos:
                if isinstance(p, dict) and p.get("videoPath"):
                    try:
                        protegidos.add(Path(p["videoPath"]).resolve())
                    except Exception:
                        pass
    except Exception:
        pass
    return protegidos


def obtener_estado_almacenamiento(work_dir: Path, drive_dir_str: str = "") -> dict:
    """
    Escanea workspace y calcula el desglose de espacio ocupado:
    - Vídeos de origen descargados (yt-dlp)
    - Archivos de audio y temporales (.wav, .part, etc.)
    - Clips generados (.mp4)
    - Clips ya publicados (desechables)
    - Estado de la copia de seguridad en Google Drive
    """
    work_dir = Path(work_dir).resolve()
    videos_origen_bytes = 0
    temporales_bytes = 0
    clips_totales_bytes = 0
    clips_publicados_bytes = 0
    total_clips_count = 0
    clips_publicados_count = 0

    # Cargar biblioteca para saber cuáles están publicados
    clips_publicados_ids = set()
    bib_file = work_dir / "biblioteca" / "biblioteca.json"
    if bib_file.exists():
        try:
            b_data = json.loads(bib_file.read_text(encoding="utf-8"))
            for c in b_data.get("clips", []):
                if c.get("estado") == "publicado" or c.get("url_remota"):
                    clips_publicados_ids.add(c.get("id"))
        except Exception as e:
            log.warning("No se pudo leer biblioteca.json para auditar espacio: %s", e)

    # Escaneo inteligente de carpetas de trabajo
    if work_dir.exists():
        for f in work_dir.rglob("*"):
            if not f.is_file():
                continue
            nombre = f.name.lower()
            try:
                sz = f.stat().st_size
            except OSError:
                continue

            es_carpeta_clips = any(p in f.parts for p in ("clips", "clips_test_reales", "clips_manuales"))

            # Clips generados
            if es_carpeta_clips and nombre.endswith(".mp4"):
                clips_totales_bytes += sz
                total_clips_count += 1
                clip_id = f.stem
                if clip_id in clips_publicados_ids:
                    clips_publicados_bytes += sz
                    clips_publicados_count += 1
                continue

            # Vídeos grandes de origen descargados y grabaciones de directos (fuera de clips)
            if nombre.endswith((".mp4", ".mkv", ".webm", ".avi", ".mov", ".ts", ".m4v")) and not es_carpeta_clips:
                videos_origen_bytes += sz
                continue

            # Archivos temporales o de caché
            if (
                nombre.endswith((".part", ".tmp", ".wav", ".aac", ".m4a"))
                or "cache" in f.parts
                or nombre.startswith(("tmp_", "inspect_", "frame_", "layout_"))
            ):
                temporales_bytes += sz
                continue

    total_workspace_bytes = videos_origen_bytes + temporales_bytes + clips_totales_bytes

    # Estado del disco físico local (margen y capacidad total)
    disco_fisico = {}
    try:
        drive_letter = work_dir.drive or (str(work_dir)[:2] if len(str(work_dir)) >= 2 and str(work_dir)[1] == ":" else "C:")
        total_d, used_d, free_d = shutil.disk_usage(work_dir)
        disco_total_gb = round(total_d / (1024**3), 1)
        disco_libre_gb = round(free_d / (1024**3), 1)
        zt_gb = round(total_workspace_bytes / (1024**3), 2)
        otros_bytes = max(0, used_d - total_workspace_bytes)
        disco_usado_otros_gb = round(otros_bytes / (1024**3), 1)
        porcentaje_libre = round((free_d / max(total_d, 1)) * 100, 1)
        porcentaje_zt = round((total_workspace_bytes / max(total_d, 1)) * 100, 2)
        porcentaje_otros = round((otros_bytes / max(total_d, 1)) * 100, 1)
        disco_fisico = {
            "unidad": drive_letter,
            "total_gb": disco_total_gb,
            "libre_gb": disco_libre_gb,
            "otros_gb": disco_usado_otros_gb,
            "zt_gb": zt_gb,
            "porcentaje_libre": porcentaje_libre,
            "porcentaje_zt": porcentaje_zt,
            "porcentaje_otros": porcentaje_otros,
        }
    except Exception as e:
        log.warning("No se pudo obtener uso del disco físico: %s", e)

    # Estado de Google Drive y backup
    drive_dir = Path(drive_dir_str) if drive_dir_str else None
    drive_conectado = bool(drive_dir and drive_dir.exists())
    backup_meta = None
    backup_dir = None

    if drive_conectado and drive_dir:
        backup_dir = drive_dir / BACKUP_DIR_NAME
        meta_file = backup_dir / "backup_info.json"
        if meta_file.exists():
            try:
                backup_meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                pass

    return {
        "ok": True,
        "desglose": {
            "total_mb": round(total_workspace_bytes / (1024 * 1024), 1),
            "videos_origen_mb": round(videos_origen_bytes / (1024 * 1024), 1),
            "temporales_mb": round(temporales_bytes / (1024 * 1024), 1),
            "clips_totales_mb": round(clips_totales_bytes / (1024 * 1024), 1),
            "clips_publicados_mb": round(clips_publicados_bytes / (1024 * 1024), 1),
            "total_clips_count": total_clips_count,
            "clips_publicados_count": clips_publicados_count,
        },
        "disco_fisico": disco_fisico,
        "drive": {
            "conectado": drive_conectado,
            "ruta": str(drive_dir) if drive_dir else "",
            "backup_existe": bool(backup_meta),
            "ultima_copia": (backup_meta.get("fecha_humana") or backup_meta.get("fecha")) if backup_meta else None,
            "tamano_copia_mb": backup_meta.get("tamano_mb", 0.0) if backup_meta else 0.0,
            "incluye_videos": backup_meta.get("incluye_videos", False) if backup_meta else False,
            "total_clips_respaldo": backup_meta.get("total_clips", 0) if backup_meta else 0,
        },
    }


def limpiar_almacenamiento(work_dir: Path, tipo: str) -> dict:
    """
    Ejecuta tareas selectivas de limpieza:
    - 'temporales': borra .wav, .part, .tmp y caché temporal.
    - 'videos_origen': borra los vídeos completos descargados de YouTube (fuera de /clips/).
    - 'clips_publicados': borra los MP4 de clips que ya fueron publicados (libera espacio desechable).
    - 'todo_desechable': combina temporales + vídeos de origen + clips publicados.
    """
    work_dir = Path(work_dir).resolve()
    bytes_liberados = 0
    archivos_eliminados = 0

    clips_publicados_ids = set()
    bib_file = work_dir / "biblioteca" / "biblioteca.json"
    if bib_file.exists():
        try:
            b_data = json.loads(bib_file.read_text(encoding="utf-8"))
            for c in b_data.get("clips", []):
                if c.get("estado") == "publicado" or c.get("url_remota"):
                    clips_publicados_ids.add(c.get("id"))
        except Exception:
            pass

    if not work_dir.exists():
        return {"ok": True, "bytes_liberados": 0, "archivos_eliminados": 0, "mb_liberados": 0.0}

    videos_manual_protegidos = _rutas_videos_proyectos_manuales(work_dir)

    for f in list(work_dir.rglob("*")):
        if not f.is_file():
            continue
        nombre = f.name.lower()
        es_carpeta_clips = any(p in f.parts for p in ("clips", "clips_test_reales", "clips_manuales", "thumbs_manual", "biblioteca", "miniaturas", "avatares"))
        debe_borrar = False

        if tipo in ("temporales", "cache", "todo_desechable", "limpieza_segura"):
            if (
                nombre.endswith((".part", ".tmp", ".wav", ".aac", ".m4a", ".ytdl"))
                or ".temp." in nombre
                or "_audio." in nombre
                or "cache" in f.parts
                or nombre.startswith(("tmp_", "inspect_", "frame_", "layout_"))
            ):
                try:
                    if f.resolve() not in videos_manual_protegidos:
                        debe_borrar = True
                except Exception:
                    debe_borrar = True

        if tipo in ("videos_origen", "crudos", "todo_desechable", "limpieza_segura"):
            if nombre.endswith((".mp4", ".mkv", ".webm", ".avi", ".mov", ".ts", ".m4v")) and not es_carpeta_clips:
                try:
                    if f.resolve() not in videos_manual_protegidos:
                        debe_borrar = True
                except Exception:
                    debe_borrar = True

        if tipo in ("clips_publicados",):
            if es_carpeta_clips and nombre.endswith(".mp4"):
                clip_id = f.stem
                if clip_id in clips_publicados_ids:
                    debe_borrar = True

        if debe_borrar:
            try:
                sz = f.stat().st_size
                f.unlink(missing_ok=True)
                bytes_liberados += sz
                archivos_eliminados += 1
            except Exception as e:
                log.warning("No se pudo eliminar archivo %s: %s", f, e)

    # Limpiar carpetas vacías de jobs viejos
    for d in list(work_dir.iterdir()):
        if d.is_dir() and d.name.startswith("job_"):
            try:
                if not any(d.rglob("*")):
                    shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass

    mb = round(bytes_liberados / (1024 * 1024), 1)
    log.info("Limpieza '%s' completada: %d archivos eliminados, %.1f MB liberados", tipo, archivos_eliminados, mb)
    return {
        "ok": True,
        "bytes_liberados": bytes_liberados,
        "archivos_eliminados": archivos_eliminados,
        "mb_liberados": mb,
    }


def hacer_copia_seguridad_drive(
    work_dir: Path, drive_dir_str: str, incluir_videos: bool = False
) -> dict:
    """
    Copia de seguridad estilo WhatsApp en Google Drive:
    - Respalda biblioteca.json (todos los clips, títulos, descripciones, hashtags, enlaces remotos)
    - Respalda estadísticas y configuración
    - Si incluir_videos=True, respalda los MP4 de los clips
    - Guarda backup_info.json con metadatos del respaldo
    """
    if not drive_dir_str or not Path(drive_dir_str).exists():
        return {"ok": False, "error": "La carpeta de Google Drive no está configurada o no existe"}

    work_dir = Path(work_dir).resolve()
    drive_dir = Path(drive_dir_str)
    backup_root = drive_dir / BACKUP_DIR_NAME
    backup_root.mkdir(parents=True, exist_ok=True)

    archivos_copiados = 0
    bytes_totales = 0

    # 1. Respaldar biblioteca.json
    bib_src = work_dir / "biblioteca" / "biblioteca.json"
    if bib_src.exists():
        dest = backup_root / "biblioteca.json"
        shutil.copy2(bib_src, dest)
        archivos_copiados += 1
        bytes_totales += dest.stat().st_size

    # 2. Respaldar stats.json, proyectos_manuales.json y colas_slots.json si existen
    for extra_json in ("stats.json", "proyectos_manuales.json", "colas_slots.json", "cola_videos.json"):
        src_extra = work_dir / extra_json
        if src_extra.exists():
            dest = backup_root / extra_json
            shutil.copy2(src_extra, dest)
            archivos_copiados += 1
            bytes_totales += dest.stat().st_size

    # 3. Respaldar miniaturas clave
    thumbs_src = work_dir / "biblioteca" / "thumbs"
    if thumbs_src.exists():
        thumbs_dest = backup_root / "thumbs"
        thumbs_dest.mkdir(parents=True, exist_ok=True)
        for t_file in thumbs_src.glob("*.jpg"):
            t_dest = thumbs_dest / t_file.name
            shutil.copy2(t_file, t_dest)
            archivos_copiados += 1
            bytes_totales += t_dest.stat().st_size

    # 4. Respaldar clips en vídeo si está seleccionado
    total_clips_respaldo = 0
    if incluir_videos:
        clips_dest = backup_root / "clips"
        clips_dest.mkdir(parents=True, exist_ok=True)
        for c_file in work_dir.rglob("clips/*.mp4"):
            dest_mp4 = clips_dest / c_file.name
            # Copiar solo si es nuevo o diferente tamaño
            if not dest_mp4.exists() or dest_mp4.stat().st_size != c_file.stat().st_size:
                shutil.copy2(c_file, dest_mp4)
            archivos_copiados += 1
            bytes_totales += dest_mp4.stat().st_size
            total_clips_respaldo += 1
    else:
        # Si no incluye vídeos, contar cuántos clips están indexados en la biblioteca
        if bib_src.exists():
            try:
                b_json = json.loads(bib_src.read_text(encoding="utf-8"))
                total_clips_respaldo = len(b_json.get("clips", []))
            except Exception:
                pass

    ahora = datetime.now()
    fecha_humana = ahora.strftime("%d/%m/%Y a las %I:%M %p")
    tamano_mb = round(bytes_totales / (1024 * 1024), 1)

    meta = {
        "fecha": ahora.isoformat(),
        "fecha_humana": fecha_humana,
        "tamano_bytes": bytes_totales,
        "tamano_mb": tamano_mb,
        "archivos_copiados": archivos_copiados,
        "total_clips": total_clips_respaldo,
        "incluye_videos": bool(incluir_videos),
        "version": "1.0",
    }
    (backup_root / "backup_info.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    log.info("Copia de seguridad en Google Drive completada: %s (%d archivos, %.1f MB)", fecha_humana, archivos_copiados, tamano_mb)
    return {
        "ok": True,
        "fecha_humana": fecha_humana,
        "tamano_mb": tamano_mb,
        "archivos": archivos_copiados,
        "total_clips": total_clips_respaldo,
        "incluye_videos": bool(incluir_videos),
    }


def restaurar_copia_seguridad_drive(work_dir: Path, drive_dir_str: str) -> dict:
    """
    Restaura la biblioteca y configuración desde la copia de Google Drive.
    """
    if not drive_dir_str or not Path(drive_dir_str).exists():
        return {"ok": False, "error": "La carpeta de Google Drive no está disponible"}

    backup_root = Path(drive_dir_str) / BACKUP_DIR_NAME
    if not backup_root.exists() or not (backup_root / "biblioteca.json").exists():
        return {"ok": False, "error": f"No se encontró ninguna copia de seguridad en {backup_root}"}

    work_dir = Path(work_dir).resolve()
    bib_dir = work_dir / "biblioteca"
    bib_dir.mkdir(parents=True, exist_ok=True)

    # Restaurar biblioteca.json
    shutil.copy2(backup_root / "biblioteca.json", bib_dir / "biblioteca.json")

    # Restaurar stats, proyectos manuales y colas si existen
    for extra_json in ("stats.json", "proyectos_manuales.json", "colas_slots.json", "cola_videos.json"):
        if (backup_root / extra_json).exists():
            shutil.copy2(backup_root / extra_json, work_dir / extra_json)

    # Restaurar thumbs
    backup_thumbs = backup_root / "thumbs"
    if backup_thumbs.exists():
        dest_thumbs = bib_dir / "thumbs"
        dest_thumbs.mkdir(parents=True, exist_ok=True)
        for t in backup_thumbs.glob("*.jpg"):
            shutil.copy2(t, dest_thumbs / t.name)

    # Restaurar clips de vídeo si existen
    backup_clips = backup_root / "clips"
    clips_restaurados = 0
    if backup_clips.exists():
        restored_job_clips = work_dir / "restored_clips"
        restored_job_clips.mkdir(parents=True, exist_ok=True)
        for c in backup_clips.glob("*.mp4"):
            shutil.copy2(c, restored_job_clips / c.name)
            clips_restaurados += 1

    log.info("Copia de seguridad restaurada desde Google Drive correctamente")
    return {"ok": True, "clips_restaurados": clips_restaurados}


def detectar_google_drive() -> dict:
    """
    Busca de forma inteligente si Google Drive está instalado o montado en el sistema Windows.
    Comprueba unidades virtuales típicas (G:, H:, etc.) y carpetas de usuario.
    """
    candidatos = []

    # 1. Chequear unidades virtuales típicas de Google Drive Desktop (G:, H:, I:, etc.)
    for letra in ["G", "H", "I", "D", "E", "F"]:
        for sub in ["Mi unidad", "My Drive", ""]:
            p = Path(f"{letra}:\\{sub}") if sub else Path(f"{letra}:\\")
            if p.exists() and p.is_dir():
                candidatos.append(str(p))

    # 2. Chequear carpetas de perfil de usuario
    user_home = Path.home()
    for sub in [
        "Google Drive/Mi unidad",
        "Google Drive/My Drive",
        "Google Drive",
        "My Drive",
    ]:
        p = user_home / sub
        if p.exists() and p.is_dir():
            candidatos.append(str(p))

    # 3. Eliminar duplicados preservando orden
    rutas_unicas = []
    for c in candidatos:
        if c not in rutas_unicas:
            rutas_unicas.append(c)

    if rutas_unicas:
        return {"encontrado": True, "ruta": rutas_unicas[0], "candidatos": rutas_unicas}

    # Si no se encuentra, sugerir ruta predeterminada en el perfil del usuario
    ruta_sugerida = str(user_home / "Google Drive" / "Mi unidad")
    return {"encontrado": False, "ruta": "", "sugerencia": ruta_sugerida, "candidatos": []}


def obtener_detalle_archivos(work_dir: Path) -> dict:
    """
    Devuelve listas detalladas y transparentes de todos los archivos en workspace
    para que el usuario vea exactamente qué existe y qué puede borrar selectivamente.
    """
    work_dir = Path(work_dir).resolve()
    bib_map = {}
    bib_file = work_dir / "biblioteca" / "biblioteca.json"
    if bib_file.exists():
        try:
            b_data = json.loads(bib_file.read_text(encoding="utf-8"))
            for c in b_data.get("clips", []):
                bib_map[c.get("id")] = c
        except Exception:
            pass

    videos_origen = []
    temporales = []
    clips = []

    if not work_dir.exists():
        return {"ok": True, "videos_origen": [], "temporales": [], "clips": []}

    for f in sorted(work_dir.rglob("*"), key=lambda x: x.stat().st_mtime if x.is_file() else 0, reverse=True):
        if not f.is_file():
            continue
        try:
            st = f.stat()
            sz = st.st_size
            mtime = st.st_mtime
            fecha_str = datetime.fromtimestamp(mtime).strftime("%d/%m/%Y %H:%M")
        except OSError:
            continue

        nombre = f.name
        nombre_lower = nombre.lower()
        rel_path = str(f.relative_to(work_dir)).replace("\\", "/")

        # 1. Temporales / Caché
        if (
            nombre_lower.endswith((".part", ".tmp", ".wav", ".aac", ".m4a"))
            or "cache" in f.parts
            or nombre_lower.startswith("tmp_")
        ):
            ext = f.suffix.upper().replace(".", "") or "TMP"
            tipo_desc = "Fragmento incompleto" if ".part" in nombre_lower else ("Audio temporal WAV" if ".wav" in nombre_lower else "Archivo temporal")
            temporales.append({
                "ruta": str(f),
                "ruta_rel": rel_path,
                "nombre": nombre,
                "tipo": ext,
                "tipo_desc": tipo_desc,
                "tamano_bytes": sz,
                "tamano_mb": round(sz / (1024 * 1024), 2),
                "fecha": fecha_str,
            })
            continue

        # 2. Clips generados
        if any(p in f.parts for p in ("clips", "clips_manuales")) and nombre_lower.endswith(".mp4"):
            clip_id = f.stem
            c_info = bib_map.get(clip_id, {})
            es_pub = bool(c_info.get("estado") == "publicado" or c_info.get("url_remota") or c_info.get("destinos_publicados"))
            es_fav = bool(c_info.get("estado") == "favorito")
            destinos = []
            if c_info.get("url_remota"):
                destinos.append("YouTube")
            for dest in (c_info.get("destinos_publicados") or []):
                d_str = "YouTube" if dest == "youtube" else ("Instagram" if dest == "instagram" else "Facebook")
                if d_str not in destinos:
                    destinos.append(d_str)

            clips.append({
                "id": clip_id,
                "ruta": str(f),
                "ruta_rel": rel_path,
                "nombre": nombre,
                "titulo": c_info.get("titulo") or clip_id,
                "tamano_bytes": sz,
                "tamano_mb": round(sz / (1024 * 1024), 1),
                "duracion": round(c_info.get("duracion") or 0),
                "score": round(c_info.get("score") or 0.0, 1),
                "fecha": fecha_str,
                "es_favorito": es_fav,
                "publicado": es_pub,
                "destinos": destinos,
                "thumbnail": c_info.get("thumbnail_web") or f"/workspace/biblioteca/miniaturas/{clip_id}.jpg" if (work_dir / "biblioteca" / "miniaturas" / f"{clip_id}.jpg").exists() else f"/workspace/{rel_path}".replace(".mp4", ".jpg"),
            })
            continue

        # 3. Vídeos grandes de origen (descargas de YouTube fuera de clips)
        if nombre_lower.endswith((".mp4", ".mkv", ".webm", ".avi", ".mov")) and not any(p in f.parts for p in ("clips", "clips_manuales")):
            parent_name = f.parent.name
            clips_en_job = len(list(f.parent.glob("clips/*.mp4")))
            videos_origen.append({
                "ruta": str(f),
                "ruta_rel": rel_path,
                "nombre": nombre,
                "job_id": parent_name,
                "tamano_bytes": sz,
                "tamano_mb": round(sz / (1024 * 1024), 1),
                "tamano_gb": round(sz / (1024 * 1024 * 1024), 2),
                "fecha": fecha_str,
                "clips_asociados": clips_en_job,
            })

    return {
        "ok": True,
        "videos_origen": videos_origen,
        "temporales": temporales,
        "clips": clips,
    }


def eliminar_archivos_especificos(work_dir: Path, lista_rutas: list[str]) -> dict:
    """
    Elimina selectivamente una lista de archivos elegidos por el usuario,
    garantizando que residan dentro de work_dir.
    """
    work_dir = Path(work_dir).resolve().resolve()
    bytes_liberados = 0
    eliminados = 0
    errores = []

    # Proteger sesiones de directos activas para no borrar chunks/_work en pleno análisis
    rutas_activas_live: list[Path] = []
    try:
        import live_stream_manager as _lsm_st
        ses_todas = list(getattr(_lsm_st, "_SESIONES_ACTIVAS", {}).values()) + list(getattr(_lsm_st, "_SESIONES_POR_SLOT", {}).values())
        for ses in ses_todas:
            if getattr(ses, "activo", False) and getattr(ses, "session_dir", None):
                rutas_activas_live.append(Path(ses.session_dir).resolve())
    except Exception:
        pass

    for r_str in lista_rutas:
        if not r_str:
            continue
        try:
            p = Path(r_str).resolve()
            # Validación estricta de seguridad: debe estar dentro de work_dir
            if not (p == work_dir or p.is_relative_to(work_dir)):
                errores.append(f"Ruta fuera de límites: {r_str}")
                continue
            if any(p == la or p.is_relative_to(la) for la in rutas_activas_live):
                errores.append(f"En uso por un directo activo: {p.name}")
                continue
            if p.is_file():
                sz = p.stat().st_size
                p.unlink(missing_ok=True)
                bytes_liberados += sz
                eliminados += 1
            elif p.is_dir():
                # Si se mandó a borrar una carpeta entera de proyecto
                sz_dir = int(calcular_tamano_dir(p))
                shutil.rmtree(p, ignore_errors=True)
                bytes_liberados += sz_dir
                eliminados += 1
        except Exception as e:
            errores.append(f"Error borrando {r_str}: {e}")

    # Limpiar carpetas vacías si quedaron vacías
    for d in list(work_dir.iterdir()):
        if d.is_dir() and d.name.startswith("job_"):
            try:
                if not any(d.rglob("*")):
                    shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass

    mb = round(bytes_liberados / (1024 * 1024), 1)
    log.info("Eliminación específica: %d elementos borrados, %.1f MB liberados", eliminados, mb)
    return {
        "ok": True,
        "eliminados": eliminados,
        "bytes_liberados": bytes_liberados,
        "mb_liberados": mb,
        "errores": errores,
    }


# ══════════════════════════════════════════════════════════════════
# GESTIÓN DE ARCHIVOS ORGANIZADA POR VÍDEO / PROYECTO
# ══════════════════════════════════════════════════════════════════

def obtener_archivos_agrupados_por_video(work_dir: Path) -> dict:
    """
    Agrupa todos los archivos de workspace por Vídeo / Proyecto.
    Permite al usuario examinar fuente descargada, temporales y clips generados
    para cada vídeo de forma independiente y transparente.
    """
    work_dir = Path(work_dir).resolve()
    bib_file = work_dir / "biblioteca" / "biblioteca.json"
    videos_map = {}
    clips_bib = {}

    if bib_file.exists():
        try:
            b_data = json.loads(bib_file.read_text(encoding="utf-8"))
            videos_raw = b_data.get("videos", {})
            if isinstance(videos_raw, dict):
                videos_map = videos_raw
            elif isinstance(videos_raw, list):
                for v in videos_raw:
                    videos_map[v.get("id")] = v
            for c in b_data.get("clips", []):
                clips_bib[c.get("id")] = c
        except Exception as e:
            log.warning("No se pudo parsear biblioteca.json: %s", e)

    proyectos = []
    job_folders_seen = set()
    crudos_total_bytes = 0
    crudos_total_count = 0
    temporales_total_bytes = 0
    temporales_total_count = 0
    clips_total_bytes = 0
    clips_total_count = 0
    clips_pub_total_bytes = 0
    clips_pub_total_count = 0
    clips_fav_total_count = 0

    if work_dir.exists():
        carpetas_candidatas = [
            d for d in work_dir.iterdir()
            if d.is_dir() and (d.name.startswith(("job_", "live_")) or d.name in videos_map)
        ]
        carpetas_candidatas.sort(key=lambda d: d.stat().st_mtime, reverse=True)

        for job_dir in carpetas_candidatas:
            job_name = job_dir.name
            job_folders_seen.add(job_dir.resolve())

            # Buscar a qué video de biblioteca corresponde
            video_info = None
            for v_id, v_data in videos_map.items():
                if v_id == job_name or (v_data.get("carpeta") and job_name in str(v_data.get("carpeta"))):
                    video_info = v_data
                    break

            is_live = job_name.startswith("live_")
            if is_live:
                partes_live = job_name.split("_")
                canal_live = partes_live[2] if len(partes_live) > 2 else "Directo"
                v_title = video_info.get("titulo") if video_info else f"Grabación de Directo en Vivo ({canal_live.capitalize()})"
                v_canal = video_info.get("canal") if video_info else canal_live.capitalize()
                v_id = video_info.get("id") if video_info else job_name
            else:
                v_title = video_info.get("titulo") if video_info else f"Proyecto {job_name}"
                v_id = video_info.get("id") if video_info else job_name
                v_canal = video_info.get("canal") if video_info else "YouTube"

            v_dur = video_info.get("duracion") if video_info else 0
            v_thumb = video_info.get("miniatura") if video_info else ""
            v_thumb_web = ""
            if v_thumb:
                if str(v_thumb).startswith(("http://", "https://", "data:")):
                    v_thumb_web = str(v_thumb)
                else:
                    try:
                        vt_p = Path(v_thumb)
                        if not vt_p.is_absolute():
                            vt_p = (work_dir / vt_p).resolve()
                        if vt_p.exists():
                            try:
                                rel = vt_p.resolve().relative_to(work_dir)
                                v_thumb_web = f"/workspace/{rel}".replace("\\", "/")
                            except Exception:
                                v_thumb_web = f"/workspace/biblioteca/miniaturas/{vt_p.name}".replace("\\", "/")
                    except Exception:
                        v_thumb_web = ""
            if not v_thumb_web and v_id:
                cand_v = work_dir / "biblioteca" / "miniaturas" / f"v_{v_id}.jpg"
                if cand_v.exists():
                    v_thumb_web = f"/workspace/biblioteca/miniaturas/v_{v_id}.jpg"

            try:
                mtime = job_dir.stat().st_mtime
                fecha_str = datetime.fromtimestamp(mtime).strftime("%d/%m/%Y %H:%M")
            except OSError:
                fecha_str = ""

            # 1. Archivos de vídeo fuente descargado (raíz del job o subcarpeta chunks, o en cache/{v_id})
            fuente_file = None
            fuentes_list = []
            fuente_bytes = 0
            for f in job_dir.rglob("*"):
                if f.is_file() and f.suffix.lower() in (".mp4", ".mkv", ".webm", ".avi", ".mov", ".ts", ".m4v"):
                    if "clips" not in f.parts and "clips_test_reales" not in f.parts:
                        sz_f = f.stat().st_size
                        fuente_bytes += sz_f
                        crudos_total_bytes += sz_f
                        crudos_total_count += 1
                        fuentes_list.append({
                            "ruta": str(f),
                            "nombre": f.name,
                            "tamano_mb": round(sz_f / (1024 * 1024), 1),
                            "tamano_gb": round(sz_f / (1024 * 1024 * 1024), 2),
                        })

            # También buscar si existe vídeo original descargado en workspace/cache/{v_id}
            if v_id and v_id != job_name:
                cache_v_dir = work_dir / "cache" / v_id
                if cache_v_dir.exists() and cache_v_dir.is_dir():
                    for f in cache_v_dir.glob("*"):
                        if f.is_file() and f.suffix.lower() in (".mp4", ".mkv", ".webm", ".avi", ".mov", ".ts", ".m4v"):
                            sz_f = f.stat().st_size
                            fuente_bytes += sz_f
                            crudos_total_bytes += sz_f
                            crudos_total_count += 1
                            fuentes_list.append({
                                "ruta": str(f),
                                "nombre": f.name,
                                "tamano_mb": round(sz_f / (1024 * 1024), 1),
                                "tamano_gb": round(sz_f / (1024 * 1024 * 1024), 2),
                            })

            if fuentes_list:
                if len(fuentes_list) == 1:
                    fuente_file = fuentes_list[0]
                else:
                    fuente_file = {
                        "ruta": str(job_dir),
                        "nombre": f"Grabación completa ({len(fuentes_list)} fragmentos)",
                        "tamano_mb": round(fuente_bytes / (1024 * 1024), 1),
                        "tamano_gb": round(fuente_bytes / (1024 * 1024 * 1024), 2),
                        "es_directorio": True,
                        "archivos": fuentes_list,
                    }

            # 2. Archivos temporales dentro del job
            temporales_list = []
            temp_bytes = 0
            for f in job_dir.rglob("*"):
                if not f.is_file():
                    continue
                nombre_l = f.name.lower()
                if (
                    nombre_l.endswith((".part", ".tmp", ".wav", ".aac", ".m4a"))
                    or "cache" in f.parts
                    or nombre_l.startswith(("tmp_", "inspect_", "frame_", "layout_"))
                ):
                    sz_t = f.stat().st_size
                    temp_bytes += sz_t
                    temporales_total_bytes += sz_t
                    temporales_total_count += 1
                    temporales_list.append({
                        "ruta": str(f),
                        "nombre": f.name,
                        "tipo": f.suffix.upper().replace(".", "") or "TEMP",
                        "tamano_mb": round(sz_t / (1024 * 1024), 2),
                    })

            # 3. Clips generados dentro de clips/
            clips_dir = job_dir / "clips"
            clips_list = []
            clips_bytes = 0
            pub_count = 0
            fav_count = 0

            if clips_dir.exists():
                for c_file in sorted(clips_dir.glob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True):
                    sz_c = c_file.stat().st_size
                    clips_bytes += sz_c
                    clips_total_bytes += sz_c
                    clips_total_count += 1
                    clip_id = c_file.stem
                    c_info = clips_bib.get(clip_id, {})

                    es_pub = bool(c_info.get("estado") == "publicado" or c_info.get("url_remota") or c_info.get("destinos_publicados"))
                    es_fav = bool(c_info.get("estado") == "favorito")
                    if es_pub:
                        pub_count += 1
                        clips_pub_total_count += 1
                        clips_pub_total_bytes += sz_c
                    if es_fav:
                        fav_count += 1
                        clips_fav_total_count += 1

                    destinos = []
                    if c_info.get("url_remota"):
                        destinos.append("YouTube")
                    for d_key in (c_info.get("destinos_publicados") or []):
                        d_label = "YouTube" if d_key == "youtube" else ("Instagram" if d_key == "instagram" else "Facebook")
                        if d_label not in destinos:
                            destinos.append(d_label)

                    thumb_clip = c_info.get("miniatura")
                    thumb_clip_web = ""
                    if thumb_clip:
                        if str(thumb_clip).startswith(("http://", "https://", "data:")):
                            thumb_clip_web = str(thumb_clip)
                        else:
                            try:
                                tc_p = Path(thumb_clip)
                                if not tc_p.is_absolute():
                                    tc_p = (work_dir / tc_p).resolve()
                                if tc_p.exists():
                                    try:
                                        rel = tc_p.resolve().relative_to(work_dir)
                                        thumb_clip_web = f"/workspace/{rel}".replace("\\", "/")
                                    except Exception:
                                        thumb_clip_web = f"/workspace/biblioteca/miniaturas/{tc_p.name}".replace("\\", "/")
                            except Exception:
                                thumb_clip_web = ""
                    if not thumb_clip_web:
                        cand_c = work_dir / "biblioteca" / "miniaturas" / f"{clip_id}.jpg"
                        if cand_c.exists():
                            thumb_clip_web = f"/workspace/biblioteca/miniaturas/{clip_id}.jpg"
                        else:
                            try:
                                rel_c = str(c_file.resolve().relative_to(work_dir)).replace("\\", "/")
                                thumb_clip_web = f"/workspace/{rel_c}".replace(".mp4", ".jpg")
                            except Exception:
                                thumb_clip_web = ""

                    clips_list.append({
                        "id": clip_id,
                        "ruta": str(c_file),
                        "nombre": c_file.name,
                        "titulo": c_info.get("titulo") or clip_id,
                        "tamano_mb": round(sz_c / (1024 * 1024), 1),
                        "duracion": round(c_info.get("duracion") or 0),
                        "score": round(c_info.get("score") or 0.0, 1),
                        "publicado": es_pub,
                        "destinos": destinos,
                        "es_favorito": es_fav,
                        "thumbnail": thumb_clip_web,
                    })

            total_job_bytes = fuente_bytes + temp_bytes + clips_bytes
            total_mb = round(total_job_bytes / (1024 * 1024), 1)

            if total_job_bytes > 0 or clips_list:
                proyectos.append({
                    "id": v_id,
                    "job_name": job_name,
                    "titulo": v_title,
                    "canal": v_canal,
                    "duracion_seg": v_dur,
                    "miniatura": v_thumb_web,
                    "fecha": fecha_str,
                    "carpeta": str(job_dir),
                    "tamano_total_mb": total_mb,
                    "fuente": fuente_file,
                    "fuentes_list": fuentes_list,
                    "temporales": temporales_list,
                    "clips": clips_list,
                    "es_directo": is_live,
                    "totales": {
                        "clips_count": len(clips_list),
                        "clips_publicados_count": pub_count,
                        "clips_favoritos_count": fav_count,
                        "clips_mb": round(clips_bytes / (1024 * 1024), 1),
                        "fuente_mb": round(fuente_bytes / (1024 * 1024), 1),
                        "temporales_mb": round(temp_bytes / (1024 * 1024), 1),
                    }
                })

        # 4. Clips en workspace/clips_test_reales o workspace/clips
        for clips_cand in [work_dir / "clips_test_reales", work_dir / "clips"]:
            if clips_cand.exists() and clips_cand.is_dir() and clips_cand.resolve() not in job_folders_seen:
                c_test_files = list(clips_cand.glob("*.mp4"))
                if c_test_files:
                    c_list = []
                    c_bytes = 0
                    c_pub = 0
                    c_fav = 0
                    for c_file in sorted(c_test_files, key=lambda x: x.stat().st_mtime, reverse=True):
                        sz = c_file.stat().st_size
                        c_bytes += sz
                        clips_total_bytes += sz
                        clips_total_count += 1
                        cid = c_file.stem
                        c_info = clips_bib.get(cid, {})
                        es_pub = bool(c_info.get("estado") == "publicado")
                        es_fav = bool(c_info.get("estado") == "favorito")
                        if es_pub: c_pub += 1; clips_pub_total_count += 1; clips_pub_total_bytes += sz
                        if es_fav: c_fav += 1; clips_fav_total_count += 1
                        thumb_c = c_info.get("miniatura")
                        t_web = ""
                        cand_tc = work_dir / "biblioteca" / "miniaturas" / f"{cid}.jpg"
                        if cand_tc.exists():
                            t_web = f"/workspace/biblioteca/miniaturas/{cid}.jpg"
                        elif thumb_c:
                            if str(thumb_c).startswith(("http://", "https://", "data:")):
                                t_web = str(thumb_c)
                            else:
                                try:
                                    tcp = Path(thumb_c)
                                    if not tcp.is_absolute():
                                        tcp = (work_dir / tcp).resolve()
                                    if tcp.exists():
                                        t_web = f"/workspace/{tcp.resolve().relative_to(work_dir)}".replace("\\", "/")
                                except Exception:
                                    t_web = f"/workspace/biblioteca/miniaturas/{Path(thumb_c).name}".replace("\\", "/")
                        if not t_web:
                            try:
                                rel_c = str(c_file.resolve().relative_to(work_dir)).replace("\\", "/")
                                t_web = f"/workspace/{rel_c}".replace(".mp4", ".jpg")
                            except Exception:
                                t_web = ""
                        c_list.append({
                            "id": cid,
                            "ruta": str(c_file),
                            "nombre": c_file.name,
                            "titulo": c_info.get("titulo") or cid,
                            "tamano_mb": round(sz / (1024 * 1024), 1),
                            "duracion": round(c_info.get("duracion") or 0),
                            "score": round(c_info.get("score") or 0.0, 1),
                            "publicado": es_pub,
                            "destinos": [],
                            "es_favorito": es_fav,
                            "thumbnail": t_web,
                        })
                    proyectos.append({
                        "id": clips_cand.name,
                        "job_name": clips_cand.name,
                        "titulo": "Clips de Producción y Test Recientes",
                        "canal": "ThunderClips Studio",
                        "duracion_seg": 0,
                        "miniatura": c_list[0]["thumbnail"] if c_list else "",
                        "fecha": datetime.now().strftime("%d/%m/%Y"),
                        "carpeta": str(clips_cand),
                        "tamano_total_mb": round(c_bytes / (1024 * 1024), 1),
                        "fuente": None,
                        "fuentes_list": [],
                        "temporales": [],
                        "clips": c_list,
                        "es_directo": False,
                        "totales": {
                            "clips_count": len(c_list),
                            "clips_publicados_count": c_pub,
                            "clips_favoritos_count": c_fav,
                            "clips_mb": round(c_bytes / (1024 * 1024), 1),
                            "fuente_mb": 0.0,
                            "temporales_mb": 0.0,
                        }
                    })

        # 5. Archivos de vídeo sueltos en la raíz de workspace
        loose_videos = []
        loose_v_bytes = 0
        for f in work_dir.glob("*"):
            if f.is_file() and f.suffix.lower() in (".mp4", ".ts", ".mkv", ".webm", ".avi", ".mov"):
                sz = f.stat().st_size
                loose_v_bytes += sz
                crudos_total_bytes += sz
                crudos_total_count += 1
                loose_videos.append({
                    "ruta": str(f),
                    "nombre": f.name,
                    "tamano_mb": round(sz / (1024 * 1024), 1),
                    "tamano_gb": round(sz / (1024 * 1024 * 1024), 2),
                })
        if loose_videos:
            proyectos.append({
                "id": "root_loose_videos",
                "job_name": "root_loose_videos",
                "titulo": "Grabaciones Sueltas de Streams y Archivos de Prueba",
                "canal": "Archivos en Raíz",
                "duracion_seg": 0,
                "miniatura": "",
                "fecha": datetime.now().strftime("%d/%m/%Y"),
                "carpeta": str(work_dir),
                "tamano_total_mb": round(loose_v_bytes / (1024 * 1024), 1),
                "fuente": {
                    "ruta": str(work_dir),
                    "nombre": f"{len(loose_videos)} archivos de vídeo en raíz",
                    "tamano_mb": round(loose_v_bytes / (1024 * 1024), 1),
                    "tamano_gb": round(loose_v_bytes / (1024 * 1024 * 1024), 2),
                    "es_directorio": False,
                    "archivos": loose_videos,
                },
                "fuentes_list": loose_videos,
                "temporales": [],
                "clips": [],
                "es_directo": True,
                "totales": {
                    "clips_count": 0,
                    "clips_publicados_count": 0,
                    "clips_favoritos_count": 0,
                    "clips_mb": 0.0,
                    "fuente_mb": round(loose_v_bytes / (1024 * 1024), 1),
                    "temporales_mb": 0.0,
                }
            })

    # Archivos huérfanos fuera de proyectos (ej: en workspace/cache o sueltos de imagen/audio)
    archivos_huerfanos = []
    for f in work_dir.glob("*"):
        if f.is_file() and f.name.lower().endswith((".wav", ".part", ".tmp", ".jpg")):
            sz_h = f.stat().st_size
            temporales_total_bytes += sz_h
            temporales_total_count += 1
            archivos_huerfanos.append({
                "ruta": str(f),
                "nombre": f.name,
                "tipo": f.suffix.upper().replace(".", "") or "TEMP",
                "tamano_mb": round(sz_h / (1024 * 1024), 2),
            })
    cache_dir = work_dir / "cache"
    seen_fuente_rutas = {f["ruta"] for p in proyectos for f in p.get("fuentes_list", [])}
    if cache_dir.exists():
        for f in cache_dir.rglob("*"):
            if not f.is_file():
                continue
            sz_h = f.stat().st_size
            if f.suffix.lower() in (".mp4", ".mkv", ".webm", ".avi", ".mov", ".ts", ".m4v"):
                if str(f) not in seen_fuente_rutas:
                    crudos_total_bytes += sz_h
                    crudos_total_count += 1
                    try:
                        mtime_c = datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
                    except OSError:
                        mtime_c = ""
                    proyectos.append({
                        "id": f.stem,
                        "job_name": f.parent.name,
                        "titulo": f"Descarga en Caché ({f.name})",
                        "canal": "YouTube",
                        "duracion_seg": 0,
                        "miniatura": "",
                        "fecha": mtime_c,
                        "carpeta": str(f.parent),
                        "tamano_total_mb": round(sz_h / (1024 * 1024), 1),
                        "fuente": {
                            "ruta": str(f),
                            "nombre": f.name,
                            "tamano_mb": round(sz_h / (1024 * 1024), 1),
                            "tamano_gb": round(sz_h / (1024 * 1024 * 1024), 2),
                        },
                        "fuentes_list": [{
                            "ruta": str(f),
                            "nombre": f.name,
                            "tamano_mb": round(sz_h / (1024 * 1024), 1),
                            "tamano_gb": round(sz_h / (1024 * 1024 * 1024), 2),
                        }],
                        "temporales": [],
                        "clips": [],
                        "es_directo": False,
                        "totales": {
                            "clips_count": 0,
                            "clips_publicados_count": 0,
                            "clips_favoritos_count": 0,
                            "clips_mb": 0.0,
                            "fuente_mb": round(sz_h / (1024 * 1024), 1),
                            "temporales_mb": 0.0,
                        }
                    })
            else:
                temporales_total_bytes += sz_h
                temporales_total_count += 1
                archivos_huerfanos.append({
                    "ruta": str(f),
                    "nombre": f.name,
                    "tipo": f.suffix.upper().replace(".", "") or "CACHE",
                    "tamano_mb": round(sz_h / (1024 * 1024), 2),
                })

    totales_globales = {
        "crudos_mb": round(crudos_total_bytes / (1024 * 1024), 1),
        "crudos_gb": round(crudos_total_bytes / (1024 * 1024 * 1024), 2),
        "crudos_count": crudos_total_count,
        "temporales_mb": round(temporales_total_bytes / (1024 * 1024), 1),
        "temporales_count": temporales_total_count,
        "clips_mb": round(clips_total_bytes / (1024 * 1024), 1),
        "clips_gb": round(clips_total_bytes / (1024 * 1024 * 1024), 2),
        "clips_count": clips_total_count,
        "clips_publicados_mb": round(clips_pub_total_bytes / (1024 * 1024), 1),
        "clips_publicados_count": clips_pub_total_count,
        "clips_favoritos_count": clips_fav_total_count,
    }

    return {
        "ok": True,
        "proyectos": proyectos,
        "archivos_huerfanos": archivos_huerfanos,
        "totales_globales": totales_globales,
    }


# ══════════════════════════════════════════════════════════════════
# COPIA DE SEGURIDAD EN GOOGLE DRIVE ONLINE (NUBE DIRECTA VÍA API)
# ══════════════════════════════════════════════════════════════════

DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]
DRIVE_TOKEN_PATH = Path("drive_token.json")
CLIENT_SECRET_PATH = Path("client_secret.json")


def obtener_credenciales_drive_online():
    """Obtiene o refresca las credenciales OAuth para Google Drive Online."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    creds = None
    if DRIVE_TOKEN_PATH.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(DRIVE_TOKEN_PATH), DRIVE_SCOPES)
        except Exception as e:
            log.warning("Token de Drive corrupto: %s", e)

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            DRIVE_TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
        except Exception as e:
            log.warning("No se pudo refrescar token de Drive: %s", e)
            creds = None

    return creds


def check_drive_online() -> dict:
    """Verifica si Google Drive Online está conectado y obtiene datos de la cuenta."""
    creds = obtener_credenciales_drive_online()
    if not creds or not creds.valid:
        return {
            "conectado": False,
            "client_secret_existe": CLIENT_SECRET_PATH.exists(),
            "email": None,
            "backup_info": None,
        }

    email = None
    backup_meta = None
    try:
        from googleapiclient.discovery import build
        service = build("oauth2", "v2", credentials=creds)
        user_info = service.userinfo().get().execute()
        email = user_info.get("email")

        # Buscar info de backup en Drive Online
        drive_service = build("drive", "v3", credentials=creds)
        q = "name='backup_info.json' and trashed=false"
        res = drive_service.files().list(q=q, fields="files(id, name, modifiedTime)").execute()
        files = res.get("files", [])
        if files:
            file_id = files[0]["id"]
            content = drive_service.files().get_media(fileId=file_id).execute()
            backup_meta = json.loads(content.decode("utf-8"))
    except Exception as e:
        log.warning("Error al consultar cuenta o backup en Drive Online: %s", e)

    return {
        "conectado": True,
        "email": email or "Cuenta Google Conectada",
        "client_secret_existe": True,
        "backup_info": backup_meta,
    }


def autorizar_drive_online() -> dict:
    """Abre el navegador para autorizar Google Drive Online."""
    if not CLIENT_SECRET_PATH.exists():
        return {"ok": False, "error": "No se encontró client_secret.json en la raíz del proyecto"}

    from google_auth_oauthlib.flow import InstalledAppFlow
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_PATH), DRIVE_SCOPES)
        creds = flow.run_local_server(port=0)
        DRIVE_TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
        return {"ok": True, "mensaje": "Google Drive Online autorizado con éxito"}
    except Exception as e:
        log.error("Error al autorizar Google Drive Online: %s", e)
        return {"ok": False, "error": str(e)}


def desconectar_drive_online() -> dict:
    """Elimina el token de Google Drive Online."""
    try:
        if DRIVE_TOKEN_PATH.exists():
            DRIVE_TOKEN_PATH.unlink()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def hacer_copia_seguridad_drive_online(work_dir: Path, incluir_videos: bool = False) -> dict:
    """
    Sube la copia de seguridad directamente a Google Drive en la nube usando la API v3.
    Crea la carpeta ZeroTouch_Backups en la unidad online del usuario.
    """
    creds = obtener_credenciales_drive_online()
    if not creds or not creds.valid:
        return {"ok": False, "error": "Google Drive Online no está autorizado. Inicia sesión primero."}

    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    work_dir = Path(work_dir).resolve()
    drive_service = build("drive", "v3", credentials=creds)

    # 1. Buscar o crear carpeta ZeroTouch_Backups en la nube
    folder_q = "name='ZeroTouch_Backups' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    res = drive_service.files().list(q=folder_q, fields="files(id, name)").execute()
    folders = res.get("files", [])

    if folders:
        folder_id = folders[0]["id"]
    else:
        folder_meta = {
            "name": "ZeroTouch_Backups",
            "mimeType": "application/vnd.google-apps.folder",
        }
        f_created = drive_service.files().create(body=folder_meta, fields="id").execute()
        folder_id = f_created.get("id")

    bytes_subidos = 0
    archivos_subidos = 0

    def _subir_o_actualizar_archivo(local_path: Path, nombre_destino: str, parent_id: str, mime: str = "application/json"):
        nonlocal bytes_subidos, archivos_subidos
        if not local_path.exists():
            return None
        sz = local_path.stat().st_size
        media = MediaFileUpload(str(local_path), mimetype=mime, resumable=True)
        q_f = f"name='{nombre_destino}' and '{parent_id}' in parents and trashed=false"
        existing = drive_service.files().list(q=q_f, fields="files(id)").execute().get("files", [])
        if existing:
            file_id = existing[0]["id"]
            updated = drive_service.files().update(fileId=file_id, media_body=media).execute()
        else:
            file_meta = {"name": nombre_destino, "parents": [parent_id]}
            updated = drive_service.files().create(body=file_meta, media_body=media, fields="id").execute()
        bytes_subidos += sz
        archivos_subidos += 1
        return updated.get("id")

    # 2. Subir biblioteca.json
    bib_src = work_dir / "biblioteca" / "biblioteca.json"
    _subir_o_actualizar_archivo(bib_src, "biblioteca.json", folder_id)

    # 3. Subir stats.json
    stats_src = work_dir / "stats.json"
    if stats_src.exists():
        _subir_o_actualizar_archivo(stats_src, "stats.json", folder_id)

    total_clips_contados = 0
    if bib_src.exists():
        try:
            b_json = json.loads(bib_src.read_text(encoding="utf-8"))
            total_clips_contados = len(b_json.get("clips", []))
        except Exception:
            pass

    # 4. Si se seleccionó incluir vídeos MP4, subir los clips a una subcarpeta clips en Drive
    if incluir_videos:
        clips_folder_q = f"name='clips' and '{folder_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false"
        clips_folders = drive_service.files().list(q=clips_folder_q, fields="files(id)").execute().get("files", [])
        if clips_folders:
            clips_folder_id = clips_folders[0]["id"]
        else:
            c_meta = {"name": "clips", "parents": [folder_id], "mimeType": "application/vnd.google-apps.folder"}
            clips_folder_id = drive_service.files().create(body=c_meta, fields="id").execute().get("id")

        for c_file in list(work_dir.rglob("clips/*.mp4"))[:30]:
            _subir_o_actualizar_archivo(c_file, c_file.name, clips_folder_id, mime="video/mp4")

    # 5. Guardar backup_info.json en la nube
    ahora = datetime.now()
    fecha_humana = ahora.strftime("%d/%m/%Y a las %I:%M %p")
    tamano_mb = round(bytes_subidos / (1024 * 1024), 1)

    meta_info = {
        "fecha": ahora.isoformat(),
        "fecha_humana": fecha_humana,
        "tamano_mb": tamano_mb,
        "archivos_subidos": archivos_subidos,
        "total_clips": total_clips_contados,
        "incluye_videos": bool(incluir_videos),
        "modo": "online_cloud",
    }
    tmp_meta = work_dir / "cache" / "tmp_backup_info.json"
    tmp_meta.parent.mkdir(parents=True, exist_ok=True)
    tmp_meta.write_text(json.dumps(meta_info, indent=2, ensure_ascii=False), encoding="utf-8")
    _subir_o_actualizar_archivo(tmp_meta, "backup_info.json", folder_id)

    log.info("Copia de seguridad en Google Drive Online completada: %s (%.1f MB)", fecha_humana, tamano_mb)
    return {
        "ok": True,
        "fecha_humana": fecha_humana,
        "tamano_mb": tamano_mb,
        "archivos": archivos_subidos,
        "total_clips": total_clips_contados,
        "incluye_videos": bool(incluir_videos),
        "online": True,
    }


def restaurar_copia_seguridad_drive_online(work_dir: Path) -> dict:
    """Descarga y restaura la biblioteca directamente desde Google Drive Online."""
    creds = obtener_credenciales_drive_online()
    if not creds or not creds.valid:
        return {"ok": False, "error": "Google Drive Online no está conectado"}

    from googleapiclient.discovery import build

    work_dir = Path(work_dir).resolve()
    drive_service = build("drive", "v3", credentials=creds)

    folder_q = "name='ZeroTouch_Backups' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    folders = drive_service.files().list(q=folder_q, fields="files(id)").execute().get("files", [])
    if not folders:
        return {"ok": False, "error": "No se encontró la carpeta ZeroTouch_Backups en tu Google Drive Online"}

    folder_id = folders[0]["id"]
    res = drive_service.files().list(q=f"name='biblioteca.json' and '{folder_id}' in parents and trashed=false", fields="files(id)").execute()
    files = res.get("files", [])
    if not files:
        return {"ok": False, "error": "No se encontró el archivo de biblioteca en la copia de Drive"}

    bib_id = files[0]["id"]
    content = drive_service.files().get_media(fileId=bib_id).execute()

    bib_dir = work_dir / "biblioteca"
    bib_dir.mkdir(parents=True, exist_ok=True)
    (bib_dir / "biblioteca.json").write_bytes(content)

    res_s = drive_service.files().list(q=f"name='stats.json' and '{folder_id}' in parents and trashed=false", fields="files(id)").execute()
    if res_s.get("files"):
        s_id = res_s["files"][0]["id"]
        c_stats = drive_service.files().get_media(fileId=s_id).execute()
        (work_dir / "stats.json").write_bytes(c_stats)

    clips_count = 0
    try:
        b_data = json.loads(content.decode("utf-8"))
        clips_count = len(b_data.get("clips", []))
    except Exception:
        pass

    log.info("Copia de seguridad restaurada desde Google Drive Online correctamente (%d clips)", clips_count)
    return {"ok": True, "clips_restaurados": clips_count, "online": True}

