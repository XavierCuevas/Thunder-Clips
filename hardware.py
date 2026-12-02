"""Detección de hardware del sistema y perfiles de memoria (RAM / CPU / GPU) para ShowUrbanoClips."""
from __future__ import annotations

import ctypes
import gc
import logging
import os
import sys

log = logging.getLogger("zt.hardware")


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def detectar_gpu_dedicada() -> dict:
    """Detecta si el sistema cuenta con GPU dedicada (Nvidia) o gráficos integrados."""
    gpu_info = {"tiene_nvidia": False, "nombre": "Gráficos Integrados", "vram_mb": 1024}
    if sys.platform.startswith("win"):
        try:
            import subprocess
            _NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=3, creationflags=_NOWIN)
            if res.returncode == 0 and res.stdout.strip():
                partes = res.stdout.strip().split(",")
                gpu_info["tiene_nvidia"] = True
                gpu_info["nombre"] = partes[0].strip()
                if len(partes) > 1:
                    try:
                        gpu_info["vram_mb"] = int(partes[1].strip())
                    except ValueError:
                        pass
        except Exception:
            pass
    return gpu_info


def obtener_info_ram() -> dict:
    """Devuelve {total_gb, libre_gb, usado_pct, perfil_recomendado, cpu_threads, gpu}."""
    total_gb = 8.0
    libre_gb = 4.0
    usado_pct = 50.0
    cpu_threads = os.cpu_count() or 4
    gpu = detectar_gpu_dedicada()

    if sys.platform.startswith("win"):
        try:
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_gb = round(stat.ullTotalPhys / (1024 ** 3), 1)
                libre_gb = round(stat.ullAvailPhys / (1024 ** 3), 1)
                usado_pct = round(float(stat.dwMemoryLoad), 1)
        except Exception as e:
            log.warning("No se pudo leer GlobalMemoryStatusEx: %s", e)

    es_sandbox = (
        os.environ.get("USERNAME", "").strip().lower() == "wdagutilityaccount"
        or "wdagutilityaccount" in os.environ.get("USERPROFILE", "").lower()
    )

    # Determinar recomendación analizando CPU, RAM física y GPU real
    if total_gb < 7.0 or cpu_threads <= 2:
        perfil = "bajo_consumo_4gb"
        nombre_perfil = "Gama Entrada (4 GB - 8 GB RAM)"
        whisper_rec = "tiny" if es_sandbox or cpu_threads <= 4 else "base"
        if es_sandbox:
            desc_rec = (
                f"Windows Sandbox asignó {total_gb} GB RAM y {cpu_threads} hilos virtuales (sin GPU física). "
                "Recomendamos Whisper 'tiny' (4x más rápido en CPU) o Modo Equilibrado si tu PC real es potente."
            )
        else:
            desc_rec = "Optimizado para tu hardware: modelo rápido int8, liberación agresiva de RAM y render fluido para máxima estabilidad."
    elif total_gb >= 15.0 and cpu_threads >= 8 and gpu.get("tiene_nvidia"):
        perfil = "alto_rendimiento_16gb"
        nombre_perfil = "Gama Alta / Bestia Pro (16 GB+ / GPU RTX)"
        whisper_rec = "small"
        desc_rec = "Tu equipo cuenta con alta capacidad de CPU, RAM y tarjeta gráfica Nvidia. Renders paralelos y aceleración NVENC activada."
    else:
        perfil = "estandar_8gb"
        nombre_perfil = "Gama Media / Equilibrado (8 GB - 16 GB RAM)"
        whisper_rec = "base"
        desc_rec = f"Perfil óptimo para tu procesador y memoria RAM ({total_gb} GB): velocidad balanceada y estabilidad total sin saturar Windows."

    return {
        "total_gb": total_gb,
        "libre_gb": libre_gb,
        "usado_pct": usado_pct,
        "cpu_threads": cpu_threads,
        "gpu": gpu,
        "es_sandbox": es_sandbox,
        "perfil_recomendado": perfil,
        "nombre_perfil_recomendado": nombre_perfil,
        "whisper_recomendado": whisper_rec,
        "descripcion_recomendado": desc_rec,
    }


PERFILES_CAPACIDAD = {
    "bajo_consumo_4gb": {
        "id": "bajo_consumo_4gb",
        "nombre": "Gama Entrada / Bajo Consumo (4 GB - 8 GB RAM)",
        "limite_concurrencia": "Máx. 2 Vídeos · 3 Directos (Equilibrado: 1 Vídeo + 2 Directos)",
        "puntos_computo_totales": 4,
        "coste_video_pt": 2,
        "coste_stream_pt": 1,
        "slots_videos": 1,
        "slots_streams": 2,
        "slots_videos_defecto": 1,
        "slots_streams_defecto": 2,
        "max_slots_videos": 2,
        "max_slots_streams": 3,
        "max_videos_simultaneos": 1,
        "max_directos_simultaneos": 2,
        "max_clips_defecto": 4,
        "max_clips_rango": "2 a 6 clips",
        "limite_diario_sugerido": 100,
        "max_clips_por_bloque_live": 1,
        "capacidad_clips_texto": "3-5 clips / vídeo · 1 clip viral TOP por bloque en directo",
        "whisper_model": "tiny",
        "whisper_compute": "int8",
        "whisper_beam_size": 1,
        "liberar_memoria_whisper": True,
        "max_hilos_ffmpeg": 2,
        "desc": "Estricta estabilidad térmica y de RAM. Capacidad elástica: 2 vídeos (2-0), 1 vídeo + 2 directos (1-2 equilibrado) o hasta 3 directos simultáneos (0-3).",
    },
    "estandar_8gb": {
        "id": "estandar_8gb",
        "nombre": "Gama Media / Equilibrado (8 GB - 16 GB RAM)",
        "limite_concurrencia": "Máx. 3 Vídeos · 5 Directos (Equilibrado: 2 Vídeos + 2 Directos)",
        "puntos_computo_totales": 6,
        "coste_video_pt": 2,
        "coste_stream_pt": 1,
        "slots_videos": 2,
        "slots_streams": 2,
        "slots_videos_defecto": 2,
        "slots_streams_defecto": 2,
        "max_slots_videos": 3,
        "max_slots_streams": 5,
        "max_videos_simultaneos": 2,
        "max_directos_simultaneos": 2,
        "max_clips_defecto": 6,
        "max_clips_rango": "4 a 8 clips",
        "limite_diario_sugerido": 250,
        "max_clips_por_bloque_live": 2,
        "capacidad_clips_texto": "6-10 clips / vídeo · hasta 2 clips virales por bloque en directo",
        "whisper_model": "base",
        "whisper_compute": "int8",
        "whisper_beam_size": 1,
        "liberar_memoria_whisper": False,
        "max_hilos_ffmpeg": 4,
        "desc": "Perfil óptimo balanceado. Capacidad elástica: 3 vídeos (3-0), 2 vídeos + 2 directos (2-2 equilibrado), 1 vídeo + 4 directos (1-4) o hasta 5 directos concurrentes (0-5).",
    },
    "alto_rendimiento_16gb": {
        "id": "alto_rendimiento_16gb",
        "nombre": "Gama Alta / Bestia Pro (16 GB - 32+ GB RAM / GPU RTX)",
        "limite_concurrencia": "Máx. 4 Vídeos · 8 Directos (Equilibrado: 3 Vídeos + 3 Directos)",
        "puntos_computo_totales": 10,
        "coste_video_pt": 2,
        "coste_stream_pt": 1,
        "slots_videos": 3,
        "slots_streams": 3,
        "slots_videos_defecto": 3,
        "slots_streams_defecto": 3,
        "max_slots_videos": 4,
        "max_slots_streams": 8,
        "max_videos_simultaneos": 3,
        "max_directos_simultaneos": 4,
        "max_clips_defecto": 10,
        "max_clips_rango": "8 a 15 clips",
        "limite_diario_sugerido": 500,
        "max_clips_por_bloque_live": 4,
        "capacidad_clips_texto": "12-20+ clips / vídeo · hasta 4 clips virales por bloque en directo",
        "whisper_model": "small",
        "whisper_compute": "int8",
        "whisper_beam_size": 2,
        "liberar_memoria_whisper": False,
        "max_hilos_ffmpeg": 0,
        "desc": "Máxima potencia multitarea. Capacidad elástica: 4 vídeos (4-0), 3 vídeos + 3 directos (3-3 equilibrado), 2 vídeos + 5 directos (2-5), 1 vídeo + 7 directos (1-7) o hasta 8 directos simultáneos (0-8).",
    },
}

# Tablas maestras discretas de correlación exacta de slots por plan
TABLAS_SLOTS_PLANES = {
    "bajo_consumo_4gb": {
        "max_v": 2,
        "max_s": 3,
        "presets": {
            "mas_videos": (2, 0),
            "equilibrado": (1, 2),
            "mas_directos": (0, 3),
        },
        # (videos, streams_maximos)
        "curva": [(2, 0), (1, 2), (0, 3)],
    },
    "estandar_8gb": {
        "max_v": 3,
        "max_s": 5,
        "presets": {
            "mas_videos": (3, 0),
            "equilibrado": (2, 2),
            "mas_directos": (0, 5),
        },
        "curva": [(3, 0), (2, 2), (1, 4), (0, 5)],
    },
    "alto_rendimiento_16gb": {
        "max_v": 4,
        "max_s": 8,
        "presets": {
            "mas_videos": (4, 0),
            "equilibrado": (3, 3),
            "mas_directos": (0, 8),
        },
        "curva": [(4, 0), (3, 3), (2, 5), (1, 7), (0, 8)],
    },
}


def calcular_slots_elasticos(
    perfil_id: str,
    slots_videos: int | None = None,
    slots_streams: int | None = None,
) -> dict:
    """Calcula la asignación dinámica de slots de vídeo y stream respetando la tabla de concurrencia del plan."""
    if perfil_id not in TABLAS_SLOTS_PLANES:
        perfil_id = "estandar_8gb"

    perfil = PERFILES_CAPACIDAD.get(perfil_id, PERFILES_CAPACIDAD["estandar_8gb"])
    tabla = TABLAS_SLOTS_PLANES[perfil_id]
    curva = tabla["curva"]
    max_v = tabla["max_v"]
    max_s = tabla["max_s"]

    # Caso 1: Valores no especificados -> Preset equilibrado por defecto
    if slots_videos is None and slots_streams is None:
        v, s = tabla["presets"]["equilibrado"]
    elif slots_videos is not None and slots_streams is None:
        v = max(0, min(int(slots_videos), max_v))
        # Buscar en la curva el s máximo permitido para ese v
        s = 0
        for cv, cs in curva:
            if cv == v:
                s = cs
                break
    elif slots_streams is not None and slots_videos is None:
        s = max(0, min(int(slots_streams), max_s))
        # Buscar el v máximo compatible con ese s
        v = 0
        for cv, cs in curva:
            if cs >= s:
                v = max(v, cv)
    else:
        v = max(0, min(int(slots_videos), max_v))
        s = max(0, min(int(slots_streams), max_s))
        # Verificar límite superior para ese v
        max_s_permitido = 0
        for cv, cs in curva:
            if cv == v:
                max_s_permitido = cs
                break
        if s > max_s_permitido:
            s = max_s_permitido

    presupuesto = int(perfil.get("puntos_computo_totales", 6))
    coste_v = int(perfil.get("coste_video_pt", 2))
    coste_s = int(perfil.get("coste_stream_pt", 1))
    pts_usados = (v * coste_v) + (s * coste_s)

    return {
        "perfil_id": perfil_id,
        "presupuesto_total": presupuesto,
        "coste_video": coste_v,
        "coste_stream": coste_s,
        "slots_videos": v,
        "slots_streams": s,
        "puntos_usados": pts_usados,
        "puntos_libres": max(0, presupuesto - pts_usados),
        "max_videos_posibles": max_v,
        "max_streams_posibles": max_s,
    }


def liberar_memoria():
    """Fuerza la recolección de basura para devolver RAM al sistema operativo."""
    gc.collect()
    if sys.platform.startswith("win"):
        try:
            # Reduce el conjunto de trabajo de memoria (working set trim)
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.psapi.EmptyWorkingSet(handle)
        except Exception:
            pass
