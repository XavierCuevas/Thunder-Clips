"""Decoradores y barreras de control de acceso para ThunderClips.
Evita la evasión de menús, manipulación de DOM o llamadas directas no autorizadas al API.
"""
from __future__ import annotations

import functools
import logging
from typing import Any, Callable

from security.manager import LICENSE_MANAGER, OPEN_SOURCE_MODE
from security.sentinel import esta_comprometido

log = logging.getLogger("tc.security.guards")


def require_license(func: Callable) -> Callable:
    """
    Decorador de control de acceso para métodos del API y controladores backend.
    En edición Open Source (OPEN_SOURCE_MODE=True) permite acceso libre sin cuenta ni licencia.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs) -> Any:
        if OPEN_SOURCE_MODE:
            return func(*args, **kwargs)

        if esta_comprometido():
            log.warning("Intento de acceso bajo entorno no seguro.")
            return {"ok": False, "error": "Operación cancelada por seguridad del sistema."}

        if not LICENSE_MANAGER.is_valid():
            log.warning("Llamada bloqueada al endpoint protegido: %s (Sin licencia)", func.__name__)
            return {
                "ok": False,
                "error": "Acceso denegado: Se requiere una licencia válida de ThunderClips para ejecutar esta función.",
                "necesita_activacion": True,
            }

        # Verificación de Actualización Obligatoria (Killswitch de versiones obsoletas)
        try:
            from updater import es_actualizacion_obligatoria_pendiente
            if es_actualizacion_obligatoria_pendiente():
                log.warning("Operación bloqueada en %s: Actualización obligatoria requerida.", func.__name__)
                return {
                    "ok": False,
                    "error": "Operación bloqueada: Es obligatorio actualizar ThunderClips a la versión más reciente para continuar.",
                    "actualizacion_obligatoria": True,
                }
        except Exception:
            pass

        return func(*args, **kwargs)

    return wrapper
