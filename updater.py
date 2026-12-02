"""Sistema de control de versiones, actualizaciones obligatorias y mantenimiento de ThunderClips.
"""
from __future__ import annotations

import json
import logging
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger("tc.updater")

APP_VERSION = "0.4.6"


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()

# URL remota oficial conectada a tu repositorio de GitHub
DEFAULT_UPDATE_URL = os.environ.get(
    "UPDATE_CHECK_URL",
    "https://raw.githubusercontent.com/rakoon-pages/updatethunder/main/version.json",
)

_CACHE_UPDATE: dict | None = None
_CACHE_TIMESTAMP: float = 0.0
_CACHE_TTL = 45.0  # 45 segundos (respuesta rápida ante nuevas releases)
_DESCARGA_UPDATE_ACTIVA: bool = False


def limpiar_cache_updater() -> None:
    """Limpia la caché en memoria de comprobación de versión."""
    global _CACHE_UPDATE, _CACHE_TIMESTAMP
    _CACHE_UPDATE = None
    _CACHE_TIMESTAMP = 0.0


def esta_descargando_actualizacion() -> bool:
    """Indica si hay una descarga o instalación de actualización en curso."""
    return bool(_DESCARGA_UPDATE_ACTIVA)


def _comparar_versiones(v_actual: str, v_remota: str) -> int:
    """
    Compara dos versiones semánticas (ej. '1.0.0' vs '1.0.1').
    Devuelve:
      -1 si v_actual < v_remota (hay actualización)
       0 si son iguales
       1 si v_actual > v_remota
    """
    try:
        partes_act = [int(p) for p in v_actual.strip().lstrip("v").split(".") if p.isdigit()]
        partes_rem = [int(p) for p in v_remota.strip().lstrip("v").split(".") if p.isdigit()]
        while len(partes_act) < 3:
            partes_act.append(0)
        while len(partes_rem) < 3:
            partes_rem.append(0)

        if partes_act < partes_rem:
            return -1
        elif partes_act > partes_rem:
            return 1
        return 0
    except Exception:
        return 0


def comprobar_actualizacion(forzar: bool = False, url_personalizada: str | None = None) -> dict:
    """
    Comprueba si existe una nueva versión remota y si es obligatoria.
    Devuelve un diccionario con el estado completo.
    """
    global _CACHE_UPDATE, _CACHE_TIMESTAMP

    ahora = time.time()
    es_url_oficial = not url_personalizada
    if es_url_oficial and not forzar and _CACHE_UPDATE is not None and (ahora - _CACHE_TIMESTAMP) < _CACHE_TTL:
        return _CACHE_UPDATE

    url = url_personalizada or DEFAULT_UPDATE_URL

    res_defecto = {
        "hay_actualizacion": False,
        "es_obligatoria": False,
        "version_actual": APP_VERSION,
        "version_remota": APP_VERSION,
        "novedades": [],
        "download_url": "",
        "fecha": "",
        "error": None,
    }

    # Si estamos en URL local o archivo de prueba
    if url.startswith("file://") or Path(url).exists():
        try:
            ruta_archivo = Path(url.replace("file://", ""))
            data = json.loads(ruta_archivo.read_text(encoding="utf-8"))
            return _procesar_datos_version(data, res_defecto)
        except Exception as e:
            res_defecto["error"] = str(e)
            return res_defecto

    try:
        sep = "&" if "?" in url else "?"
        req_url = f"{url}{sep}cb={int(ahora)}" if url.startswith(("http://", "https://")) else url
        req = urllib.request.Request(
            req_url,
            headers={
                "User-Agent": f"ThunderClips/{APP_VERSION} (Windows x86_64)",
                "Cache-Control": "no-cache, no-store, max-age=0",
                "Pragma": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=4.5, context=_ssl_context()) as resp:
            if resp.status == 200:
                body = resp.read().decode("utf-8")
                data = json.loads(body)
                res = _procesar_datos_version(data, res_defecto)
                if es_url_oficial:
                    _CACHE_UPDATE = res
                    _CACHE_TIMESTAMP = ahora
                return res
    except Exception as e:
        # Fallo de red o sin conexión: no bloquear si no hay internet a menos que ya sepamos que era obsoleta
        res_defecto["error"] = str(e)
        if es_url_oficial and (_CACHE_UPDATE is None or not (_CACHE_UPDATE.get("hay_actualizacion") and _CACHE_UPDATE.get("es_obligatoria"))):
            _CACHE_UPDATE = res_defecto
            _CACHE_TIMESTAMP = ahora
        return res_defecto

    return res_defecto


def _base_install_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _limpiar_temporales_actualizacion() -> None:
    """Elimina instaladores viejos ya aplicados y descargas .part obsoletas (>24h),
    conservando las recientes para poder reanudar si hubo corte o cancelación."""
    try:
        dir_temp = Path(tempfile.gettempdir())
        part_exe = dir_temp / "ThunderClips_Setup_Update.exe.part"
        part_meta = dir_temp / "ThunderClips_Setup_Update.exe.part.meta"
        if part_exe.exists():
            edad_part = time.time() - part_exe.stat().st_mtime
            if edad_part > 86400:
                part_exe.unlink(missing_ok=True)
                if part_meta.exists():
                    part_meta.unlink(missing_ok=True)
        update_exe = dir_temp / "ThunderClips_Setup_Update.exe"
        marker = _base_install_dir() / ".update_in_progress"
        if update_exe.exists() and not marker.exists():
            edad = time.time() - update_exe.stat().st_mtime
            if edad > 3600:
                update_exe.unlink(missing_ok=True)
    except Exception:
        pass


def _hay_actualizacion_interrumpida() -> bool:
    try:
        return (_base_install_dir() / ".update_in_progress").exists()
    except Exception:
        return False


def _procesar_datos_version(data: dict, plantilla: dict) -> dict:
    _limpiar_temporales_actualizacion()
    version_remota = data.get("version", APP_VERSION)
    min_requerida = data.get("min_version_requerida", "0.3.3")
    es_obligatoria_flag = bool(data.get("obligatoria", False))

    interrumpida = _hay_actualizacion_interrumpida()
    hay_nueva = _comparar_versiones(APP_VERSION, version_remota) < 0 or (
        interrumpida and _comparar_versiones(APP_VERSION, version_remota) <= 0
    )
    es_obsoleta = _comparar_versiones(APP_VERSION, min_requerida) < 0 or (hay_nueva and es_obligatoria_flag) or interrumpida

    novedades = list(data.get("novedades", []))
    if interrumpida:
        novedades.insert(0, "Recuperación automática: se detectó una actualización interrumpida previa; repara ahora sin perder tus datos.")

    return {
        "hay_actualizacion": hay_nueva,
        "es_obligatoria": es_obsoleta,
        "interrumpida": interrumpida,
        "version_actual": APP_VERSION,
        "version_remota": version_remota,
        "novedades": novedades,
        "download_url": data.get("download_url", ""),
        "fecha": data.get("fecha", ""),
        "error": None,
    }


def es_actualizacion_obligatoria_pendiente(solo_cache: bool = False) -> bool:
    """Devuelve True si existe una versión obligatoria pendiente de instalar."""
    if solo_cache:
        info = _CACHE_UPDATE or {}
        if info.get("error"):
            return False
        if not info:
            return False
        v_rem = str(info.get("version_remota") or APP_VERSION)
        if _comparar_versiones(APP_VERSION, v_rem) >= 0 and not info.get("interrumpida"):
            return False
        return bool(info.get("hay_actualizacion") and info.get("es_obligatoria"))
    info = comprobar_actualizacion()
    if info.get("error"):
        return False
    return bool(info.get("hay_actualizacion") and info.get("es_obligatoria"))


def _validar_exe_descargado(path: Path, esperado: int = 0) -> None:
    if not path.exists():
        raise RuntimeError("El archivo descargado no existe en disco.")
    tam = path.stat().st_size
    if esperado > 0 and tam != esperado:
        raise RuntimeError(f"Descarga incompleta ({tam} de {esperado} bytes).")
    if tam < 1_000_000:
        raise RuntimeError("El paquete descargado está incompleto o es demasiado pequeño.")
    with open(path, "rb") as f:
        cab = f.read(2)
    if cab != b"MZ":
        raise RuntimeError("El archivo descargado no es un ejecutable válido de Windows.")


def descargar_e_instalar(url: str, callback_progreso=None) -> tuple[bool, str]:
    """Descarga el instalador nuevo de forma atómica y reanudable (.part + HTTP Range) y lo ejecuta en /update."""
    global _DESCARGA_UPDATE_ACTIVA
    if not url:
        return False, "URL de descarga no proporcionada."

    dir_temp = Path(tempfile.gettempdir())
    dest_exe = dir_temp / "ThunderClips_Setup_Update.exe"
    part_exe = dir_temp / "ThunderClips_Setup_Update.exe.part"
    part_meta = dir_temp / "ThunderClips_Setup_Update.exe.part.meta"

    _DESCARGA_UPDATE_ACTIVA = True
    try:
        offset = 0
        total_esperado = 0
        if part_exe.exists() and part_meta.exists():
            try:
                meta = json.loads(part_meta.read_text(encoding="utf-8"))
                if meta.get("url") == url and part_exe.stat().st_size > 0:
                    offset = part_exe.stat().st_size
                    total_esperado = int(meta.get("total") or 0)
                else:
                    part_exe.unlink(missing_ok=True)
            except Exception:
                offset = 0
        elif part_exe.exists():
            part_exe.unlink(missing_ok=True)

        headers = {
            "User-Agent": f"ThunderClips/{APP_VERSION} (Windows x86_64)",
            "Accept-Encoding": "identity",
        }
        if offset > 0 and (total_esperado == 0 or offset < total_esperado):
            headers["Range"] = f"bytes={offset}-"

        req = urllib.request.Request(url, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=45, context=_ssl_context())
        except urllib.error.HTTPError as http_err:
            if http_err.code == 416 and "Range" in headers:
                # Archivo remoto cambió o .part ya superó el tamaño: reiniciar descarga limpia desde 0
                headers.pop("Range", None)
                part_exe.unlink(missing_ok=True)
                part_meta.unlink(missing_ok=True)
                offset = 0
                req = urllib.request.Request(url, headers=headers)
                resp = urllib.request.urlopen(req, timeout=45, context=_ssl_context())
            else:
                raise
        with resp:
            status = getattr(resp, "status", 200)
            cl = int(resp.headers.get("Content-Length", 0) or 0)
            if status == 206 and offset > 0:
                modo_abrir = "ab"
                total = offset + cl if cl > 0 else total_esperado
                descargado = offset
            else:
                modo_abrir = "wb"
                total = cl
                descargado = 0

            try:
                part_meta.write_text(json.dumps({"url": url, "total": total}), encoding="utf-8")
            except Exception:
                pass

            if total <= 0 or descargado < total:
                with open(part_exe, modo_abrir) as out_f:
                    bloque = 262144  # 256 KB buffer rápido
                    while True:
                        chunk = resp.read(bloque)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        descargado += len(chunk)
                        if callback_progreso and total > 0:
                            pct = round((descargado / total) * 100, 1)
                            callback_progreso(pct)

        try:
            _validar_exe_descargado(part_exe, esperado=total)
        except Exception:
            part_exe.unlink(missing_ok=True)
            part_meta.unlink(missing_ok=True)
            raise

        os.replace(part_exe, dest_exe)
        if part_meta.exists():
            part_meta.unlink(missing_ok=True)

        # Registrar actualización lista en %APPDATA% por si ocurre cierre abrupto antes de relanzar
        try:
            appdata = os.environ.get("APPDATA")
            if appdata:
                meta_dir = Path(appdata) / "ThunderClips"
                meta_dir.mkdir(parents=True, exist_ok=True)
                (meta_dir / "pending_update.json").write_text(
                    json.dumps({"installer": str(dest_exe), "from_version": APP_VERSION, "ts": int(time.time())}),
                    encoding="utf-8",
                )
        except Exception:
            pass

        # Lanzar instalador nuevo en modo auto-actualización sin borrar datos
        def _lanzar():
            time.sleep(0.8)
            cmd = [str(dest_exe), "/update"]
            try:
                subprocess.Popen(cmd, close_fds=True)
            except Exception:
                subprocess.Popen([str(dest_exe)], close_fds=True)
            os._exit(0)

        threading.Thread(target=_lanzar, daemon=True).start()
        return True, "Instalador verificado y descargado. Reiniciando para actualizar..."
    except Exception as e:
        _DESCARGA_UPDATE_ACTIVA = False
        log.error("Error/corte al descargar actualización (progreso parcial conservado en .part): %s", e)
        return False, f"Descarga pausada o con error (se conservará tu avance para reanudar): {e}"


def actualizar_ytdlp_local() -> tuple[bool, str]:
    """Actualiza la librería o binario yt-dlp al instante mediante pip (solo en entorno Python)."""
    if getattr(sys, "frozen", False):
        return (
            False,
            "El motor yt-dlp viene integrado en el instalador de ThunderClips. Descarga la última versión de la app si necesitas actualizarlo.",
        )
    try:
        python_exe = sys.executable
        res = subprocess.run(
            [python_exe, "-m", "pip", "install", "--upgrade", "yt-dlp"],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            return True, "Motor de descargas (yt-dlp) actualizado con éxito a la última versión."
        return False, f"Fallo al actualizar yt-dlp: {res.stderr[:200]}"
    except Exception as e:
        return False, f"Error: {e}"
