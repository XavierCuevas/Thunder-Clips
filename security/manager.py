"""Gestor central de licencias y runtime de seguridad para ThunderClips.
Integra verificación criptográfica asimétrica Ed25519 offline y autenticación en la nube con Supabase.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from pathlib import Path
from typing import Any

from security.crypto import verificar_licencia
from security.fingerprint import obtener_hwid
from security.sentinel import esta_comprometido, iniciar_vigilancia_periodica, verificar_entorno_seguro

log = logging.getLogger("tc.security.manager")

# Edición Open Source (GitHub): sin cuentas, sin licencias ni bloqueos remotos.
OPEN_SOURCE_MODE: bool = True


def _obtener_ruta_licencia() -> Path:
    """Devuelve la ruta persistente de la licencia en %APPDATA% o local."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        dir_tc = Path(appdata) / "ThunderClips"
        dir_tc.mkdir(parents=True, exist_ok=True)
        ruta_appdata = dir_tc / "license.tc"
        if ruta_appdata.exists():
            return ruta_appdata

    # Comprobar si existe en el directorio local del programa
    ruta_local = Path("license.lic")
    if ruta_local.exists():
        return ruta_local

    if appdata:
        return Path(appdata) / "ThunderClips" / "license.tc"
    return Path("license.lic")


class LicenseManager:
    """Administra el estado de activación, comprobación de hardware y seguridad."""

    def __init__(self):
        self._hwid: str = obtener_hwid()
        self._is_valid: bool = bool(OPEN_SOURCE_MODE)
        self._payload: dict[str, Any] | None = (
            {"user": "Open Source", "tier": "OPEN_SOURCE", "issued_at": 0}
            if OPEN_SOURCE_MODE
            else None
        )
        self._session_secret: str | None = (
            hashlib.sha256(f"THUNDERCLIPS-OPEN-SOURCE-{self._hwid}".encode("utf-8")).hexdigest()
            if OPEN_SOURCE_MODE
            else None
        )
        self._license_file: Path = _obtener_ruta_licencia()

        if not OPEN_SOURCE_MODE:
            # Iniciar autodefensa activa en segundo plano
            iniciar_vigilancia_periodica()
            # Intentar cargar licencia guardada offline
            self.recargar()

    @property
    def hwid(self) -> str:
        return self._hwid

    def is_valid(self) -> bool:
        """Comprueba si la aplicación está activada y el entorno no está manipulado."""
        if OPEN_SOURCE_MODE:
            return True

        if esta_comprometido():
            return False

        # 1. Comprobar si hay una sesión válida en Supabase (AuthManager)
        try:
            from security.supabase_auth import AUTH_MANAGER
            if getattr(AUTH_MANAGER, "bloqueo_remoto_activo", False):
                return False
            info_auth = AUTH_MANAGER.verificar_estado_actual()
            if getattr(AUTH_MANAGER, "bloqueo_remoto_activo", False):
                return False
            if info_auth.get("baneado") or info_auth.get("inactivo") or info_auth.get("expirado") or info_auth.get("hwid_invalido"):
                return False

            if info_auth.get("autenticado"):
                # Si no había session_secret generado, derivarlo de la sesión de Supabase
                if not self._session_secret:
                    token = AUTH_MANAGER.sesion_actual.get("token", "TC_SUPA_SESSION")
                    self._session_secret = hmac.new(
                        token.encode("utf-8"),
                        self._hwid.encode("utf-8"),
                        hashlib.sha256,
                    ).hexdigest()
                return True
        except Exception as e:
            log.debug("No se pudo verificar AuthManager en is_valid: %s", e)

        # 2. Respaldo por archivo de licencia criptográfica local Ed25519
        return self._is_valid and bool(self._session_secret)

    def recargar(self) -> bool:
        """Lee el archivo de licencia del disco y valida la firma criptográfica."""
        self._is_valid = False
        self._payload = None
        self._session_secret = None

        if not verificar_entorno_seguro():
            return False

        if not self._license_file.exists():
            local_fallback = Path("license.lic")
            if local_fallback.exists():
                self._license_file = local_fallback
            else:
                return False

        try:
            contenido = self._license_file.read_text(encoding="utf-8").strip()
            es_valido, payload, secreto = verificar_licencia(contenido, self._hwid)
            if es_valido and payload and secreto:
                self._is_valid = True
                self._payload = payload
                self._session_secret = secreto
                log.info("Licencia ThunderClips verificada para usuario: %s", payload.get("user"))
                return True
        except Exception as e:
            log.warning("No se pudo leer la licencia existente: %s", e)

        return False

    def activar(self, texto_licencia: str) -> tuple[bool, str]:
        """Aplica una nueva llave de licencia introducida por el usuario."""
        if not verificar_entorno_seguro():
            return False, "Operación no permitida en este entorno."

        texto_licencia = (texto_licencia or "").strip().strip('"').strip("'")
        texto_licencia = "\n".join(line.strip() for line in texto_licencia.splitlines() if line.strip())
        if not texto_licencia:
            return False, "La clave de activación está vacía."

        es_valido, payload, secreto = verificar_licencia(texto_licencia, self._hwid)
        if not es_valido or not payload or not secreto:
            return False, "La llave de activación no es válida para este equipo."

        try:
            self._license_file.write_text(texto_licencia, encoding="utf-8")
            self._is_valid = True
            self._payload = payload
            self._session_secret = secreto
            return True, f"Activación exitosa. ¡Bienvenido, {payload.get('user', 'Usuario')}!"
        except Exception as e:
            return False, f"Error al guardar la licencia: {e}"

    def desactivar(self) -> tuple[bool, str, str]:
        """Desactiva la licencia en este equipo para permitir transferencia a otro equipo."""
        hwid = self._hwid
        token_desactivacion = f"TC-RELEASE-{hwid[3:]}-{time.strftime('%Y%m%d')}"
        try:
            if self._license_file and self._license_file.exists():
                self._license_file.unlink()
            appdata = os.environ.get("APPDATA")
            if appdata:
                ruta_appdata = Path(appdata) / "ThunderClips" / "license.tc"
                if ruta_appdata.exists():
                    ruta_appdata.unlink()
            local_lic = Path("license.lic")
            if local_lic.exists():
                local_lic.unlink()
        except Exception as e:
            return False, f"Error al desactivar la licencia: {e}", ""

        # También cerrar sesión de Supabase si estaba iniciada
        try:
            from security.supabase_auth import AUTH_MANAGER
            AUTH_MANAGER.cerrar_sesion()
        except Exception:
            pass

        self._is_valid = False
        self._payload = None
        self._session_secret = None
        return True, "Licencia desactivada correctamente en este equipo.", token_desactivacion

    def get_info(self) -> dict[str, Any]:
        """Devuelve información legible del estado de activación para la UI."""
        if OPEN_SOURCE_MODE:
            return {
                "hwid": self._hwid,
                "activated": True,
                "open_source": True,
                "user": "Open Source",
                "correo": "",
                "rol": "user",
                "tier": "OPEN_SOURCE",
                "expira_en": None,
                "supabase_conectado": False,
                "autenticado": True,
                "issued_at": 0,
            }

        auth_info = {}
        try:
            from security.supabase_auth import AUTH_MANAGER
            auth_info = AUTH_MANAGER.get_info()
        except Exception:
            pass

        usuario = auth_info.get("usuario") or (self._payload.get("user", "") if self._payload else "")
        tier = auth_info.get("licencia_tipo") or (self._payload.get("tier", "SIN_ACTIVAR") if self._payload else "SIN_ACTIVAR")

        return {
            "hwid": self._hwid,
            "activated": self.is_valid(),
            "user": usuario,
            "correo": auth_info.get("correo", ""),
            "rol": auth_info.get("rol", "guest"),
            "tier": tier,
            "expira_en": auth_info.get("expira_en"),
            "supabase_conectado": auth_info.get("supabase_conectado", False),
            "autenticado": auth_info.get("autenticado", False),
            "issued_at": self._payload.get("issued_at", 0) if self._payload else 0,
        }

    def get_session_secret(self) -> str | None:
        """Devuelve el secreto criptográfico efímero de sesión derivado de la firma maestra o auth token."""
        if not self.is_valid():
            return None
        return self._session_secret

    def get_runtime_entropy(self) -> float:
        """Deriva un multiplicador matemático indispensable para el motor de render."""
        if not self.is_valid() or not self._session_secret:
            return 0.0
        try:
            digest = hashlib.sha256(self._session_secret.encode("utf-8")).hexdigest()
            segmento = int(digest[:8], 16)
            entropy = 1.0 + ((segmento % 1000) / 100_000.0)
            return round(entropy, 6)
        except Exception:
            return 0.0


LICENSE_MANAGER = LicenseManager()
