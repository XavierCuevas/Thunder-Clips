"""Módulo integral de Autenticación, Gestión de Cuentas y Licencias con Supabase para ThunderClips.
Maneja:
  - Registro de usuarios con nombre, correo, contraseña y clave de licencia.
  - Inicio de sesión con blindaje por Hardware ID (HWID anti-compartición).
  - Detección de cuentas baneadas, inactivas y expiradas (timeout).
  - Generación y validación de códigos de verificación OTP al correo para cambio de contraseña.
  - Desactivación y transferencia de equipos autorizada.
  - Heartbeat periódico para revocación o bloqueo en tiempo real.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import string
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from security.fingerprint import obtener_hwid
from security.mailer import enviar_correo_codigo
from security.net_guard import auditar_seguridad_red, verificar_conexion_internet_real
from security.validator import (
    validar_codigo_otp,
    validar_correo,
    validar_hwid,
    validar_license_key,
    validar_nombre,
    validar_password,
    verificar_rate_limit,
    resetear_rate_limit,
)

try:
    from dotenv import load_dotenv
    _rutas_env = []
    _appdata_dir = os.environ.get("APPDATA", "")
    if _appdata_dir:
        _rutas_env.append(Path(_appdata_dir) / "ThunderClips" / ".env")
    if getattr(sys, "frozen", False):
        _rutas_env.append(Path(sys.executable).resolve().parent / ".env")
    _rutas_env.append(Path(__file__).resolve().parent.parent / ".env")
    for _env_path in _rutas_env:
        if _env_path.exists():
            # Cargar en cascada sin sobrescribir para combinar claves del usuario (%APPDATA%) y credenciales base
            load_dotenv(_env_path, override=False)
except Exception:
    pass

log = logging.getLogger("tc.security.supabase")

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURACIÓN Y PERSISTENCIA DE SESIÓN LOCAL
# ─────────────────────────────────────────────────────────────────────────────

def _obtener_ruta_sesion() -> Path:
    """Devuelve la ruta persistente del token de sesión seguro."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        dir_tc = Path(appdata) / "ThunderClips"
        dir_tc.mkdir(parents=True, exist_ok=True)
        return dir_tc / "user_session.tc"
    return Path("user_session.tc")


def _obtener_config_supabase() -> dict[str, str]:
    """Obtiene la URL y llaves de Supabase desde variables de entorno."""
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip() or os.environ.get("SUPABASE_KEY", "").strip()
    return {"url": url, "key": key}


# ─────────────────────────────────────────────────────────────────────────────
# SEGURIDAD CRIPTOGRÁFICA DE CONTRASEÑAS (PBKDF2-HMAC-SHA256 CON SALT)
# ─────────────────────────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    """Genera un hash seguro con salt de 16 bytes y 100,000 iteraciones PBKDF2."""
    salt = secrets.token_bytes(16)
    kdf = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return f"pbkdf2:sha256:100000${salt.hex()}${kdf.hex()}"


def verificar_password(password: str, hashed_password: str) -> bool:
    """Verifica una contraseña contra su hash PBKDF2 con protección de tiempo constante."""
    try:
        if not hashed_password or "$" not in hashed_password:
            return False
        partes = hashed_password.split("$")
        if len(partes) != 3:
            return False
        meta, salt_hex, hash_hex = partes
        salt = bytes.fromhex(salt_hex)
        kdf = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
        return hmac.compare_digest(kdf.hex(), hash_hex)
    except Exception as e:
        log.error("Error al verificar hash de contraseña: %s", e)
        return False


def generar_codigo_otp(longitud: int = 6) -> str:
    """Genera un código numérico aleatorio seguro de 6 dígitos."""
    return "".join(secrets.choice(string.digits) for _ in range(longitud))


# ─────────────────────────────────────────────────────────────────────────────
# CLIENTE SUPABASE REST (POSTGREST)
# ─────────────────────────────────────────────────────────────────────────────

class SupabaseClient:
    """Cliente HTTP optimizado y sin dependencias externas pesadas para Supabase PostgREST."""

    def __init__(self, url: str | None = None, key: str | None = None):
        cfg = _obtener_config_supabase()
        self.url = (url or cfg["url"]).rstrip("/")
        self.key = key or cfg["key"]
        srv_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        self.es_service_role = bool(srv_key and self.key == srv_key)
        self.session = requests.Session()

    @property
    def configurado(self) -> bool:
        return bool(self.url and self.key)

    def _headers(self) -> dict[str, str]:
        return {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }

    def rpc(self, fn_name: str, params: dict | None = None) -> Any:
        """Invoca una función PostgreSQL SECURITY DEFINER en Supabase REST RPC."""
        if not self.configurado:
            raise RuntimeError("Supabase no está configurado (falta SUPABASE_URL o SUPABASE_KEY en .env)")
        url = f"{self.url}/rest/v1/rpc/{fn_name}"
        res = self.session.post(url, headers=self._headers(), json=params or {}, timeout=10)
        if not res.ok:
            raise RuntimeError(f"Error Supabase RPC {fn_name} ({res.status_code}): {res.text}")
        if not res.text or not res.text.strip():
            return None
        return res.json()

    def select(self, tabla: str, params: dict | None = None) -> list[dict]:
        """Consulta registros de una tabla en Supabase."""
        if not self.configurado:
            raise RuntimeError("Supabase no está configurado (falta SUPABASE_URL o SUPABASE_KEY en .env)")
        url = f"{self.url}/rest/v1/{tabla}"
        res = self.session.get(url, headers=self._headers(), params=params or {}, timeout=10)
        if not res.ok:
            raise RuntimeError(f"Error Supabase SELECT ({res.status_code}): {res.text}")
        return res.json()

    def insert(self, tabla: str, datos: dict | list[dict]) -> list[dict]:
        """Inserta uno o más registros en una tabla de Supabase."""
        if not self.configurado:
            raise RuntimeError("Supabase no está configurado.")
        url = f"{self.url}/rest/v1/{tabla}"
        res = self.session.post(url, headers=self._headers(), json=datos, timeout=10)
        if not res.ok:
            raise RuntimeError(f"Error Supabase INSERT ({res.status_code}): {res.text}")
        return res.json()

    def update(self, tabla: str, filtro: dict, datos: dict) -> list[dict]:
        """Actualiza registros coincidentes en Supabase."""
        if not self.configurado:
            raise RuntimeError("Supabase no está configurado.")
        url = f"{self.url}/rest/v1/{tabla}"
        res = self.session.patch(url, headers=self._headers(), params=filtro, json=datos, timeout=10)
        if not res.ok:
            raise RuntimeError(f"Error Supabase UPDATE ({res.status_code}): {res.text}")
        return res.json()

    def delete(self, tabla: str, filtro: dict) -> list[dict]:
        """Elimina registros en Supabase."""
        if not self.configurado:
            raise RuntimeError("Supabase no está configurado.")
        url = f"{self.url}/rest/v1/{tabla}"
        res = self.session.delete(url, headers=self._headers(), params=filtro, timeout=10)
        if not res.ok:
            raise RuntimeError(f"Error Supabase DELETE ({res.status_code}): {res.text}")
        return res.json()


# ─────────────────────────────────────────────────────────────────────────────
# GESTOR DE AUTENTICACIÓN Y BLINDAJE DE LICENCIAS (AuthManager)
# ─────────────────────────────────────────────────────────────────────────────

class AuthManager:
    """Administra el ciclo de vida de usuarios, licencias, blindaje HWID y sesiones."""

    def __init__(self):
        self.client = SupabaseClient()
        self.hwid: str = obtener_hwid()
        self.sesion_actual: dict[str, Any] | None = None
        self.ultimo_chequeo_remoto: float = 0
        self.ultimo_contacto_exitoso: float = time.time()
        self.bloqueo_remoto_activo: bool = False
        self._cargar_sesion_local()

    def recargar_configuracion(self):
        """Permite recargar claves si el usuario edita el .env dinámicamente."""
        self.client = SupabaseClient()

    # ─────────────────────────────────────────────────────────────────────────
    # PERSISTENCIA LOCAL DE SESIÓN
    # ─────────────────────────────────────────────────────────────────────────

    def _guardar_sesion_local(self, info_usuario: dict):
        """Guarda la sesión encriptada/firmada localmente de forma atómica."""
        try:
            ruta = _obtener_ruta_sesion()
            payload = {
                "user": info_usuario,
                "saved_at": int(time.time()),
                "hwid": self.hwid,
            }
            # Firma HMAC simple contra manipulación local
            secreto = f"{self.hwid}-TC-SECRET-KEY"
            firma = hmac.new(secreto.encode("utf-8"), json.dumps(payload, sort_keys=True).encode("utf-8"), hashlib.sha256).hexdigest()
            contenedor = {"data": payload, "sig": firma}
            tmp_ruta = ruta.with_name(ruta.name + ".tmp")
            tmp_ruta.write_text(json.dumps(contenedor, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_ruta, ruta)
            self.sesion_actual = info_usuario
            log.info("Sesión local guardada correctamente en %s", ruta)
        except Exception as e:
            log.warning("No se pudo guardar la sesión localmente: %s", e)

    def _cargar_sesion_local(self) -> bool:
        """Carga la sesión guardada y valida que corresponda a esta máquina."""
        try:
            ruta = _obtener_ruta_sesion()
            if not ruta.exists():
                log.info("No hay archivo de sesión local previa en %s", ruta)
                return False
            raw = json.loads(ruta.read_text(encoding="utf-8"))
            payload = raw.get("data", {})
            firma = raw.get("sig", "")
            secreto = f"{self.hwid}-TC-SECRET-KEY"
            esperada = hmac.new(secreto.encode("utf-8"), json.dumps(payload, sort_keys=True).encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(firma, esperada):
                log.warning("Firma de sesión local inválida. Descartando sesión (%s).", ruta)
                self.cerrar_sesion()
                return False

            if payload.get("hwid") != self.hwid:
                log.warning("La sesión local pertenece a otro equipo (%s != %s). Descartando.", payload.get("hwid"), self.hwid)
                self.cerrar_sesion()
                return False

            self.sesion_actual = payload.get("user")
            if self.sesion_actual:
                log.info("Sesión local restaurada para %s", self.sesion_actual.get("correo", "?"))
                return True
            return False
        except Exception as e:
            log.warning("Error al cargar sesión local: %s", e)
            return False

    def cerrar_sesion(self):
        """Elimina el archivo de sesión local y limpia la memoria."""
        self.sesion_actual = None
        try:
            ruta = _obtener_ruta_sesion()
            if ruta.exists():
                ruta.unlink()
        except Exception:
            pass

    # ─────────────────────────────────────────────────────────────────────────
    # LOG DE AUDITORÍA
    # ─────────────────────────────────────────────────────────────────────────

    def _registrar_log(self, correo: str, accion: str, exitoso: bool, detalles: dict | None = None):
        """Guarda un registro de auditoría en tc_logs_seguridad de Supabase."""
        try:
            if not self.client.configurado:
                return
            if self.client.es_service_role:
                registro = {
                    "correo": (correo or "").strip().lower(),
                    "accion": accion,
                    "hwid": self.hwid,
                    "exitoso": exitoso,
                    "detalles": detalles or {},
                }
                self.client.insert("tc_logs_seguridad", registro)
            else:
                self.client.rpc(
                    "tc_rpc_registrar_log",
                    {
                        "p_correo": (correo or "").strip().lower(),
                        "p_accion": accion,
                        "p_hwid": self.hwid,
                        "p_exitoso": bool(exitoso),
                        "p_detalles": detalles or {},
                    },
                )
        except Exception as e:
            log.debug("No se pudo registrar log de seguridad: %s", e)

    # ─────────────────────────────────────────────────────────────────────────
    # REGISTRO DE USUARIOS
    # ─────────────────────────────────────────────────────────────────────────

    def registrar_usuario(
        self,
        nombre: str,
        correo: str,
        password: str,
        license_key: str | None = None,
        codigo_verificacion: str | None = None,
    ) -> tuple[bool, str, dict | None]:
        """
        Registra una nueva cuenta de usuario vinculada a su HWID y opcionalmente a una clave de licencia.
        Valida opcionalmente el código OTP de verificación de correo.
        """
        # 1. Validación estricta y sanitización de entradas (Anti-Inyección / Anti-XSS)
        ok_nom, nombre, err_nom = validar_nombre(nombre)
        if not ok_nom:
            return False, err_nom, None

        ok_mail, correo, err_mail = validar_correo(correo)
        if not ok_mail:
            return False, err_mail, None

        ok_pw, password, err_pw = validar_password(password)
        if not ok_pw:
            return False, err_pw, None

        license_key = (license_key or "").strip().upper()
        if license_key and not validar_license_key(license_key):
            return False, "El formato de la clave de licencia no es válido.", None

        # 2. Rate Limiting anti-flooding
        permitido, tiempo_bloqueo = verificar_rate_limit(correo, "registro", max_intentos=4, ventana_segundos=600)
        if not permitido:
            return False, f"Demasiadas solicitudes de registro. Intenta de nuevo en {tiempo_bloqueo // 60} minutos.", None

        # 3. Comprobación de seguridad de red
        audit_red = auditar_seguridad_red()
        if not audit_red["seguro"]:
            return False, f"Conexión insegura rechazada: {audit_red['alerta']}", None

        if not self.client.configurado:
            return False, "La base de datos de autenticación no está conectada. Contacta al soporte.", None

        try:
            pw_hash = hash_password(password)
            requiere_aprobacion = os.environ.get("REQUERIR_APROBACION_ADMIN", "true").lower() in ("true", "1", "yes")
            token_sesion = secrets.token_hex(24)
            token_hash = hashlib.sha256(token_sesion.encode()).hexdigest()

            if not self.client.es_service_role:
                rpc_res = self.client.rpc(
                    "tc_rpc_registrar_usuario",
                    {
                        "p_nombre": nombre,
                        "p_correo": correo,
                        "p_password_hash": pw_hash,
                        "p_hwid": self.hwid,
                        "p_license_key": license_key,
                        "p_token_hash": token_hash,
                        "p_requiere_aprobacion": requiere_aprobacion,
                    },
                )
                if not isinstance(rpc_res, dict) or not rpc_res.get("ok"):
                    return False, (rpc_res or {}).get("mensaje", "No se pudo registrar la cuenta."), None
                estado_inicial = rpc_res.get("estado", "pendiente_aprobacion")
                if estado_inicial == "pendiente_aprobacion":
                    return (
                        True,
                        f"¡Cuenta creada, {nombre}! Quedó pendiente de activación por el administrador desde su panel maestro.",
                        {"pendiente_aprobacion": True, "correo": correo},
                    )
                info_sesion = {
                    "id": rpc_res.get("id"),
                    "nombre": nombre,
                    "correo": correo,
                    "rol": "user",
                    "estado": "activo",
                    "hwid": self.hwid,
                    "licencia_tipo": rpc_res.get("licencia_tipo", "ninguna"),
                    "expira_en": rpc_res.get("expira_en"),
                    "token": token_sesion,
                }
                self.bloqueo_remoto_activo = False
                self.ultimo_chequeo_remoto = time.time()
                self.ultimo_contacto_exitoso = self.ultimo_chequeo_remoto
                self._guardar_sesion_local(info_sesion)
                return True, f"¡Bienvenido a ThunderClips, {nombre}! Cuenta activada con éxito.", info_sesion

            # Modo service_role directo
            existentes = self.client.select("tc_usuarios", {"correo": f"eq.{correo}", "select": "id,correo"})
            if existentes:
                return False, "Ya existe una cuenta registrada con este correo electrónico. Inicia sesión.", None

            # Si se proporcionó código de verificación, validarlo
            if codigo_verificacion:
                cod_limpio = str(codigo_verificacion).strip()
                ahora_iso = datetime.now(timezone.utc).isoformat()
                cod_regs = self.client.select(
                    "tc_codigos_verificacion",
                    {
                        "correo": f"eq.{correo}",
                        "codigo": f"eq.{cod_limpio}",
                        "tipo": "eq.verificacion",
                        "usado": "eq.false",
                        "expira_en": f"gt.{ahora_iso}",
                        "order": "creado_en.desc",
                        "limit": "1",
                    },
                )
                if not cod_regs:
                    return False, "El código de verificación ingresado es incorrecto o ha expirado.", None
                try:
                    self.client.update("tc_codigos_verificacion", {"id": f"eq.{cod_regs[0]['id']}"}, {"usado": True})
                except Exception:
                    pass

            # 2. Si proporcionó licencia, validarla
            lic_id = None
            lic_tipo = "ninguna"
            expira_en_iso = None

            if license_key:
                lic_data = self.client.select("tc_licencias", {"codigo_key": f"eq.{license_key}"})
                if not lic_data:
                    return False, f"La clave de licencia '{license_key}' no existe.", None
                lic = lic_data[0]
                if lic.get("estado") != "disponible":
                    return False, f"La clave de licencia ya ha sido utilizada o no está disponible ({lic.get('estado')}).", None

                lic_id = lic["id"]
                lic_tipo = lic.get("tipo", "mensual")
                dias = int(lic.get("duracion_dias", 30))
                if dias > 0:
                    exp_dt = datetime.now(timezone.utc).timestamp() + (dias * 86400)
                    expira_en_iso = datetime.fromtimestamp(exp_dt, tz=timezone.utc).isoformat()
                else:
                    expira_en_iso = None  # Lifetime

            # 3. Hashear contraseña
            pw_hash = hash_password(password)

            # 4. Determinar estado inicial (Potestad de activación del Administrador)
            requiere_aprobacion = os.environ.get("REQUERIR_APROBACION_ADMIN", "true").lower() in ("true", "1", "yes")
            estado_inicial = "activo" if lic_id else ("pendiente_aprobacion" if requiere_aprobacion else "activo")

            # 5. Crear usuario en Supabase
            token_sesion = secrets.token_hex(24)
            nuevo_usuario = {
                "nombre": nombre,
                "correo": correo,
                "password_hash": pw_hash,
                "rol": "user",
                "estado": estado_inicial,
                "hwid_vinculado": self.hwid,
                "hwid_bloqueado": True,
                "licencia_activa_id": lic_id,
                "licencia_tipo": lic_tipo,
                "expira_en": expira_en_iso,
                "sesion_token_hash": hashlib.sha256(token_sesion.encode()).hexdigest(),
                "intentos_fallidos": 0,
            }

            creados = self.client.insert("tc_usuarios", nuevo_usuario)
            if not creados:
                return False, "No se pudo crear la cuenta de usuario.", None

            usuario_creado = creados[0]
            usuario_id = usuario_creado["id"]

            # 6. Si había licencia, marcarla como activa y asignada a este usuario y este HWID
            if lic_id:
                ahora_iso = datetime.now(timezone.utc).isoformat()
                self.client.update(
                    "tc_licencias",
                    {"id": f"eq.{lic_id}"},
                    {
                        "estado": "activa",
                        "usuario_id": usuario_id,
                        "hwid_asignado": self.hwid,
                        "activada_en": ahora_iso,
                        "expira_en": expira_en_iso,
                    },
                )

            # Si la cuenta queda pendiente de aprobación por AdminX
            if estado_inicial == "pendiente_aprobacion":
                self._registrar_log(correo, "REGISTRO_PENDIENTE_APROBACION", True, {"hwid": self.hwid})
                return (
                    True,
                    f"¡Registro completado, {nombre}! Tu cuenta está registrada y en espera de activación por el administrador (AdminX). "
                    "Te avisaremos o contacta a AdminX para que active tu acceso desde su panel maestro.",
                    {"pendiente_aprobacion": True, "correo": correo},
                )

            # Si se activó directamente con licencia
            info_sesion = {
                "id": usuario_id,
                "nombre": nombre,
                "correo": correo,
                "rol": "user",
                "estado": "activo",
                "hwid": self.hwid,
                "licencia_tipo": lic_tipo,
                "expira_en": expira_en_iso,
                "token": token_sesion,
            }
            self.bloqueo_remoto_activo = False
            self.ultimo_chequeo_remoto = time.time()
            self.ultimo_contacto_exitoso = self.ultimo_chequeo_remoto
            self._guardar_sesion_local(info_sesion)
            self._registrar_log(correo, "REGISTRO_CON_LICENCIA_EXITOSO", True, {"hwid": self.hwid, "licencia": license_key})

            return True, f"¡Bienvenido a ThunderClips, {nombre}! Cuenta activada con éxito.", info_sesion

        except Exception as e:
            log.error("Excepción en registrar_usuario: %s", e)
            return False, f"Error durante el registro: {e}", None

    # ─────────────────────────────────────────────────────────────────────────
    # INICIO DE SESIÓN Y BLINDAJE DE HWID / BANEO / TIMEOUT
    # ─────────────────────────────────────────────────────────────────────────

    def iniciar_sesion(self, correo: str, password: str) -> tuple[bool, str, dict | None]:
        """
        Inicia sesión validando credenciales, estado (baneado/inactivo),
        vencimiento (timeout) y congruencia estricta con el Hardware ID (HWID).
        """
        # 1. Validación estricta y sanitización de entradas (Anti-SQLi / Anti-PostgREST)
        ok_mail, correo, err_mail = validar_correo(correo)
        if not ok_mail:
            return False, err_mail, None

        ok_pw, password, err_pw = validar_password(password)
        if not ok_pw:
            return False, err_pw, None

        # 2. Rate Limiting anti fuerza bruta
        permitido, tiempo_bloqueo = verificar_rate_limit(correo, "login", max_intentos=5, ventana_segundos=300)
        if not permitido:
            minutos = max(1, tiempo_bloqueo // 60)
            return False, f"Demasiados intentos fallidos. Cuenta protegida: intenta nuevamente en {minutos} minutos.", None

        # 3. Comprobación de seguridad de red (Anti-Proxy / Anti-MITM)
        audit_red = auditar_seguridad_red()
        if not audit_red["seguro"]:
            return False, f"Inicio de sesión bloqueado por seguridad: {audit_red['alerta']}", None

        if not self.client.configurado:
            return False, "Servidor de autenticación no configurado. Contacta al administrador.", None

        try:
            # 1. Buscar usuario por correo
            if self.client.es_service_role:
                registros = self.client.select("tc_usuarios", {"correo": f"eq.{correo}"})
            else:
                rpc_login = self.client.rpc("tc_rpc_obtener_usuario_login", {"p_correo": correo})
                registros = [rpc_login["usuario"]] if isinstance(rpc_login, dict) and rpc_login.get("encontrado") and rpc_login.get("usuario") else []

            if not registros:
                self._registrar_log(correo, "LOGIN_FALLIDO_USUARIO_INEXISTENTE", False)
                return False, "Correo o contraseña incorrectos.", None

            usr = registros[0]

            # 2. Comprobar baneo de cuenta
            if usr.get("estado") == "baneado":
                motivo = usr.get("motivo_bloqueo") or "Tu cuenta ha sido suspendida permanentemente por el administrador."
                self._registrar_log(correo, "LOGIN_RECHAZADO_BANEO", False, {"motivo": motivo})
                return False, f"CUENTA BANEADA: {motivo}", None

            if usr.get("estado") == "inactivo":
                self._registrar_log(correo, "LOGIN_RECHAZADO_INACTIVO", False)
                return False, "Tu cuenta se encuentra desactivada. Contacta al soporte para activarla.", None

            # Comprobar si la cuenta está en espera de aprobación de AdminX
            if usr.get("estado") == "pendiente_aprobacion":
                self._registrar_log(correo, "LOGIN_RECHAZADO_PENDIENTE_APROBACION", False)
                return (
                    False,
                    "CUENTA PENDIENTE DE ACTIVACIÓN: Tu cuenta fue registrada, pero requiere que el administrador (AdminX) "
                    "la apruebe y active desde su panel maestro. Contacta a AdminX para habilitar tu acceso.",
                    None,
                )

            # 3. Comprobar contraseña
            pw_hash = usr.get("password_hash", "")
            if not verificar_password(password, pw_hash):
                intentos = int(usr.get("intentos_fallidos", 0)) + 1
                if self.client.es_service_role:
                    self.client.update("tc_usuarios", {"id": f"eq.{usr['id']}"}, {"intentos_fallidos": intentos})
                else:
                    self.client.rpc("tc_rpc_confirmar_login", {
                        "p_usuario_id": usr["id"], "p_hwid": self.hwid, "p_token_hash": "", "p_exito": False, "p_intentos": intentos
                    })
                self._registrar_log(correo, "LOGIN_PASSWORD_ERRONEA", False, {"intento": intentos})
                return False, "Correo o contraseña incorrectos.", None

            # 4. Comprobar Timeout / Expiración de suscripción
            expira_str = usr.get("expira_en")
            if expira_str:
                try:
                    exp_dt = datetime.fromisoformat(expira_str.replace("Z", "+00:00"))
                    if datetime.now(timezone.utc) > exp_dt:
                        self._registrar_log(correo, "LOGIN_RECHAZADO_EXPIRADO", False)
                        return False, f"Tu acceso o licencia expiró el {exp_dt.strftime('%d/%m/%Y')}. Contacta al administrador para renovar.", None
                except Exception as ex_dt:
                    log.warning("No se pudo parsear fecha de expiración: %s", ex_dt)

            # 5. BLINDAJE DE HARDWARE ID (HWID ANTI-COMPARTICIÓN)
            hwid_guardado = usr.get("hwid_vinculado")
            hwid_bloqueado = usr.get("hwid_bloqueado", True)

            if hwid_guardado and hwid_bloqueado and (hwid_guardado.strip().upper() != self.hwid.strip().upper()):
                self._registrar_log(
                    correo,
                    "LOGIN_RECHAZADO_HWID_MISMATCH",
                    False,
                    {"hwid_autorizado": hwid_guardado, "hwid_intento": self.hwid},
                )
                return (
                    False,
                    "EQUIPO NO RECONOCIDO: Esta cuenta ya está activada en otra computadora. "
                    "Para usar ThunderClips en este equipo, desactívala en tu computadora anterior o "
                    "contacta al administrador para transferir tu licencia.",
                    None,
                )

            # 6. Generar nuevo token de sesión y actualizar último login + HWID si estaba libre
            token_sesion = secrets.token_hex(24)
            token_hash = hashlib.sha256(token_sesion.encode()).hexdigest()
            ahora_iso = datetime.now(timezone.utc).isoformat()
            if self.client.es_service_role:
                upd = {
                    "ultimo_login": ahora_iso,
                    "intentos_fallidos": 0,
                    "sesion_token_hash": token_hash,
                }
                if not hwid_guardado:
                    upd["hwid_vinculado"] = self.hwid
                self.client.update("tc_usuarios", {"id": f"eq.{usr['id']}"}, upd)
            else:
                self.client.rpc("tc_rpc_confirmar_login", {
                    "p_usuario_id": usr["id"],
                    "p_hwid": self.hwid,
                    "p_token_hash": token_hash,
                    "p_exito": True,
                    "p_intentos": 0,
                })

            info_sesion = {
                "id": usr["id"],
                "nombre": usr.get("nombre", "Usuario"),
                "correo": usr["correo"],
                "rol": usr.get("rol", "user"),
                "estado": "activo",
                "hwid": self.hwid,
                "licencia_tipo": usr.get("licencia_tipo", "ninguna"),
                "expira_en": usr.get("expira_en"),
                "token": token_sesion,
            }

            self.bloqueo_remoto_activo = False
            self.ultimo_chequeo_remoto = time.time()
            self.ultimo_contacto_exitoso = self.ultimo_chequeo_remoto
            self._guardar_sesion_local(info_sesion)
            resetear_rate_limit(correo, "login")
            self._registrar_log(correo, "LOGIN_EXITOSO", True, {"hwid": self.hwid})

            return True, f"¡Bienvenido de nuevo, {info_sesion['nombre']}!", info_sesion

        except Exception as e:
            log.error("Excepción en iniciar_sesion: %s", e)
            return False, f"Error al conectar con el servidor: {e}", None

    # ─────────────────────────────────────────────────────────────────────────
    # VERIFICACIÓN DE CORREO ELECTRÓNICO Y CÓDIGO OTP
    # ─────────────────────────────────────────────────────────────────────────

    def solicitar_codigo_verificacion_email(self, correo: str) -> tuple[bool, str]:
        """
        Genera un código OTP de 6 dígitos con validez de 15 minutos para verificar el correo
        antes de registrar la cuenta y lo envía por correo electrónico con diseño estético neón.
        """
        ok_mail, correo, err_mail = validar_correo(correo)
        if not ok_mail:
            return False, err_mail

        permitido, tiempo_bloqueo = verificar_rate_limit(correo, "verif_email", max_intentos=4, ventana_segundos=600)
        if not permitido:
            minutos = max(1, tiempo_bloqueo // 60)
            return False, f"Demasiadas solicitudes. Espera {minutos} minutos antes de solicitar otro código."

        if not self.client.configurado:
            return False, "Servidor de autenticación no configurado."

        try:
            existentes = self.client.select("tc_usuarios", {"correo": f"eq.{correo}", "select": "id,correo"})
            if existentes:
                return False, "Ya existe una cuenta registrada con este correo electrónico. Inicia sesión directamente."

            codigo = generar_codigo_otp(6)
            exp_ts = datetime.now(timezone.utc).timestamp() + (15 * 60)
            exp_iso = datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat()

            self.client.insert(
                "tc_codigos_verificacion",
                {
                    "correo": correo,
                    "codigo": codigo,
                    "tipo": "verificacion",
                    "usado": False,
                    "expira_en": exp_iso,
                },
            )

            ok_correo, msg_correo = enviar_correo_codigo(correo, codigo, tipo="verificacion", expira_minutos=15)
            self._registrar_log(correo, "SOLICITUD_CODIGO_VERIFICACION_EMAIL", ok_correo)

            if ok_correo:
                return True, "Hemos enviado un código de seguridad de 6 dígitos a tu correo electrónico."
            if msg_correo == "SMTP_NO_CONFIGURADO":
                return (
                    True,
                    "Código registrado en el servidor, pero el envío automático por correo no está configurado. "
                    "Solicita tu código a AdminX desde su Panel Maestro.",
                )
            return False, f"No se pudo enviar el código de verificación: {msg_correo}"
        except Exception as e:
            log.error("Error al solicitar código de verificación: %s", e)
            return False, f"No se pudo generar el código: {e}"

    # ─────────────────────────────────────────────────────────────────────────
    # CAMBIO DE CONTRASEÑA Y CÓDIGO OTP AL CORREO
    # ─────────────────────────────────────────────────────────────────────────

    def solicitar_codigo_recuperacion(self, correo: str) -> tuple[bool, str]:
        """
        Genera un código OTP de 6 dígitos con validez de 15 minutos y lo envía al correo.
        Protegido contra inyecciones y flooding de spam.
        """
        ok_mail, correo, err_mail = validar_correo(correo)
        if not ok_mail:
            return False, err_mail

        # Rate Limiting: máximo 3 solicitudes cada 10 minutos
        permitido, tiempo_bloqueo = verificar_rate_limit(correo, "solicitar_codigo", max_intentos=3, ventana_segundos=600)
        if not permitido:
            minutos = max(1, tiempo_bloqueo // 60)
            return False, f"Demasiadas solicitudes. Espera {minutos} minutos antes de solicitar otro código."

        if not self.client.configurado:
            return False, "Servidor de autenticación no configurado."

        try:
            # Verificar si el usuario existe
            if self.client.es_service_role:
                registros = self.client.select("tc_usuarios", {"correo": f"eq.{correo}", "select": "id,nombre,estado"})
            else:
                rpc_login = self.client.rpc("tc_rpc_obtener_usuario_login", {"p_correo": correo})
                registros = [rpc_login["usuario"]] if isinstance(rpc_login, dict) and rpc_login.get("encontrado") and rpc_login.get("usuario") else []
            if not registros:
                # Por seguridad para no enumerar correos
                return True, "Si el correo está registrado, recibirás un código de 6 dígitos en unos momentos."

            usr = registros[0]
            if usr.get("estado") == "baneado":
                return False, "Esta cuenta ha sido suspendida. No es posible restablecer la contraseña."

            # Generar código OTP
            codigo = generar_codigo_otp(6)
            # Expiración a +15 minutos
            exp_ts = datetime.now(timezone.utc).timestamp() + (15 * 60)
            exp_iso = datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat()

            # Guardar en base de datos tc_codigos_verificacion
            if self.client.es_service_role:
                self.client.insert(
                    "tc_codigos_verificacion",
                    {
                        "correo": correo,
                        "codigo": codigo,
                        "tipo": "recuperacion",
                        "usado": False,
                        "expira_en": exp_iso,
                    },
                )
            else:
                self.client.rpc(
                    "tc_rpc_crear_codigo_otp",
                    {"p_correo": correo, "p_codigo": codigo, "p_tipo": "recuperacion", "p_expira_en": exp_iso},
                )

            # Enviar por correo vía mailer
            ok_correo, msg_correo = enviar_correo_codigo(correo, codigo, tipo="recuperacion", expira_minutos=15)
            self._registrar_log(correo, "SOLICITUD_CODIGO_RECUPERACION", ok_correo)

            if ok_correo:
                return True, "Hemos enviado un código de 6 dígitos a tu correo electrónico."
            if msg_correo == "SMTP_NO_CONFIGURADO":
                return (
                    True,
                    "Código de recuperación generado en el servidor, pero el envío automático por correo no está configurado en este equipo. "
                    "Solicita tu código de 6 dígitos a AdminX (visible en su Panel Maestro) o pídele que restablezca tu contraseña.",
                )
            return False, f"No se pudo enviar el código al correo: {msg_correo}"

        except Exception as e:
            log.error("Error al solicitar código de recuperación: %s", e)
            return False, f"No se pudo generar el código: {e}"

    def cambiar_password_con_codigo(self, correo: str, codigo: str, nueva_password: str) -> tuple[bool, str]:
        """
        Valida el código de 6 dígitos y actualiza la contraseña de la cuenta.
        Protegido contra fuerza bruta en el código de 6 dígitos.
        """
        ok_mail, correo, err_mail = validar_correo(correo)
        if not ok_mail:
            return False, err_mail

        if not validar_codigo_otp(codigo):
            return False, "El código debe ser exactamente de 6 dígitos numéricos."

        ok_pw, nueva_password, err_pw = validar_password(nueva_password)
        if not ok_pw:
            return False, err_pw

        # Rate Limiting: máximo 5 intentos de validación de código para evitar ataques de fuerza bruta al OTP
        permitido, tiempo_bloqueo = verificar_rate_limit(correo, "verificar_codigo", max_intentos=5, ventana_segundos=600)
        if not permitido:
            return False, f"Demasiados intentos fallidos con el código. Espera {tiempo_bloqueo // 60} minutos."

        if not self.client.configurado:
            return False, "Servidor de autenticación no configurado."

        try:
            nuevo_hash = hash_password(nueva_password)
            if not self.client.es_service_role:
                rpc_res = self.client.rpc(
                    "tc_rpc_cambiar_password_otp",
                    {"p_correo": correo, "p_codigo": codigo, "p_nuevo_hash": nuevo_hash},
                )
                if not isinstance(rpc_res, dict) or not rpc_res.get("ok"):
                    self._registrar_log(correo, "CODIGO_RECUPERACION_INVALIDO", False, {"codigo": codigo})
                    return False, (rpc_res or {}).get("mensaje", "El código de verificación no es válido o ya fue utilizado.")
                self._registrar_log(correo, "PASSWORD_RESTABLECIDA_CON_CODIGO", True)
                return True, "¡Contraseña actualizada con éxito! Ya puedes iniciar sesión con tu nueva contraseña."

            # Buscar el código en Supabase (service_role)
            codigos = self.client.select(
                "tc_codigos_verificacion",
                {
                    "correo": f"eq.{correo}",
                    "codigo": f"eq.{codigo}",
                    "usado": "eq.false",
                    "order": "creado_en.desc",
                    "limit": "1",
                },
            )

            if not codigos:
                self._registrar_log(correo, "CODIGO_RECUPERACION_INVALIDO", False, {"codigo": codigo})
                return False, "El código de verificación no es válido o ya fue utilizado."

            reg_cod = codigos[0]
            exp_str = reg_cod.get("expira_en", "")
            if exp_str:
                exp_dt = datetime.fromisoformat(exp_str.replace("Z", "+00:00"))
                if datetime.now(timezone.utc) > exp_dt:
                    return False, "El código ha expirado. Solicita un nuevo código."

            # Actualizar contraseña del usuario
            self.client.update(
                "tc_usuarios",
                {"correo": f"eq.{correo}"},
                {"password_hash": nuevo_hash, "intentos_fallidos": 0},
            )

            # Marcar código como usado
            self.client.update(
                "tc_codigos_verificacion",
                {"id": f"eq.{reg_cod['id']}"},
                {"usado": True},
            )

            self._registrar_log(correo, "PASSWORD_RESTABLECIDA_CON_CODIGO", True)
            return True, "¡Contraseña actualizada con éxito! Ya puedes iniciar sesión con tu nueva contraseña."

        except Exception as e:
            log.error("Error al cambiar contraseña con código: %s", e)
            return False, f"Error al actualizar la contraseña: {e}"

    # ─────────────────────────────────────────────────────────────────────────
    # DESACTIVACIÓN / TRANSFERENCIA DE EQUIPO
    # ─────────────────────────────────────────────────────────────────────────

    def desactivar_equipo_actual(self, correo: str, password: str) -> tuple[bool, str]:
        """
        Libera el Hardware ID vinculado a la cuenta para que el usuario pueda
        usar su licencia en otra computadora diferente.
        """
        correo = (correo or "").strip().lower()
        password = (password or "").strip()

        if not correo or not password:
            return False, "Debes ingresar tu correo y contraseña para confirmar la desactivación."

        if not self.client.configurado:
            # Modo offline: solo cerrar sesión local
            self.cerrar_sesion()
            return True, "Sesión local cerrada."

        try:
            if self.client.es_service_role:
                registros = self.client.select("tc_usuarios", {"correo": f"eq.{correo}"})
            else:
                rpc_login = self.client.rpc("tc_rpc_obtener_usuario_login", {"p_correo": correo})
                registros = [rpc_login["usuario"]] if isinstance(rpc_login, dict) and rpc_login.get("encontrado") and rpc_login.get("usuario") else []
            if not registros:
                return False, "Usuario no encontrado."

            usr = registros[0]
            if not verificar_password(password, usr.get("password_hash", "")):
                return False, "Contraseña incorrecta."

            if self.client.es_service_role:
                self.client.update(
                    "tc_usuarios",
                    {"id": f"eq.{usr['id']}"},
                    {"hwid_vinculado": None, "sesion_token_hash": None},
                )
                if usr.get("licencia_activa_id"):
                    self.client.update(
                        "tc_licencias",
                        {"id": f"eq.{usr['licencia_activa_id']}"},
                        {"hwid_asignado": None},
                    )
                self._registrar_log(correo, "DESVINCULAR_EQUIPO_VOLUNTARIO", True, {"hwid_liberado": self.hwid})
            else:
                self.client.rpc("tc_rpc_desvincular_hwid", {"p_usuario_id": usr["id"], "p_hwid": self.hwid})

            self.cerrar_sesion()

            return True, "Equipo desvinculado con éxito. Ahora puedes iniciar sesión en otra computadora."

        except Exception as e:
            log.error("Error al desvincular equipo: %s", e)
            return False, f"Error al desactivar equipo: {e}"

    # ─────────────────────────────────────────────────────────────────────────
    # HEARTBEAT Y VERIFICACIÓN REMOTA EN TIEMPO REAL
    # ─────────────────────────────────────────────────────────────────────────

    def verificar_estado_actual(self, forzar: bool = False) -> dict[str, Any]:
        """
        Verifica el estado de la sesión actual contra Supabase.
        Detecta si el admin baneó al usuario, desactivó la cuenta o si expiró el timeout.
        """
        ahora = time.time()
        # Verificar como máximo una vez cada 60 segundos salvo que se fuerce
        if not forzar and (ahora - self.ultimo_chequeo_remoto) < 60:
            return self.get_info()

        self.ultimo_chequeo_remoto = ahora

        if not self.sesion_actual:
            return self.get_info()

        if not self.client.configurado:
            return self.get_info()

        correo = self.sesion_actual.get("correo")
        if not correo:
            return self.get_info()

        # 0. Comprobar que la red no esté comprometida por herramientas de intercepción
        audit_red = auditar_seguridad_red()
        if not audit_red["seguro"]:
            log.critical("Vigilancia remota: Red comprometida detectada (%s). Expulsando sesión.", audit_red["alerta"])
            self.cerrar_sesion()
            return {
                "autenticado": False,
                "red_insegura": True,
                "motivo_bloqueo": f"Intercepción de tráfico detectada: {audit_red['alerta']}",
                "hwid": self.hwid,
            }

        try:
            token_actual = self.sesion_actual.get("token", "")
            token_hash = hashlib.sha256(token_actual.encode()).hexdigest() if token_actual else ""

            if self.client.es_service_role:
                registros = self.client.select("tc_usuarios", {"correo": f"eq.{correo}"})
                if not registros:
                    log.warning("Usuario ya no existe en Supabase. Expulsando sesión.")
                    self.cerrar_sesion()
                    return self.get_info()
                usr = registros[0]
                db_tok = usr.get("sesion_token_hash") or ""
                token_valido = (not db_tok or not token_hash or hmac.compare_digest(db_tok, token_hash))
            else:
                rpc_est = self.client.rpc(
                    "tc_rpc_verificar_estado",
                    {"p_correo": correo, "p_hwid": self.hwid, "p_token_hash": token_hash},
                )
                if not isinstance(rpc_est, dict) or "existe" not in rpc_est:
                    raise RuntimeError(f"Respuesta RPC inesperada al verificar estado: {rpc_est!r}")
                if rpc_est.get("existe") is False:
                    log.warning("Usuario %s ya no existe en Supabase. Expulsando sesión.", correo)
                    self.cerrar_sesion()
                    return self.get_info()
                usr = rpc_est
                token_valido = bool(rpc_est.get("token_valido", True))

            self.ultimo_contacto_exitoso = ahora

            if not token_valido:
                log.warning("Token de sesión revocado o reemplazado por otro inicio de sesión. Expulsando.")
                self.bloqueo_remoto_activo = True
                self.cerrar_sesion()
                return {
                    "autenticado": False,
                    "hwid_invalido": True,
                    "motivo_bloqueo": "Sesión invalidada: se inició sesión o se revocó el acceso desde el panel.",
                    "hwid": self.hwid,
                }

            # 1. Comprobar Baneo
            if usr.get("estado") == "baneado":
                motivo = usr.get("motivo_bloqueo") or "Cuenta suspendida."
                log.warning("Usuario %s ha sido baneado por el administrador.", correo)
                self.bloqueo_remoto_activo = True
                self.cerrar_sesion()
                return {
                    "autenticado": False,
                    "baneado": True,
                    "motivo_bloqueo": motivo,
                    "hwid": self.hwid,
                }

            # 2. Comprobar Inactivo o Pendiente de aprobación
            if usr.get("estado") in ("inactivo", "pendiente_aprobacion"):
                log.warning("Usuario %s sin activación (%s).", correo, usr.get("estado"))
                self.bloqueo_remoto_activo = True
                self.cerrar_sesion()
                return {
                    "autenticado": False,
                    "inactivo": True,
                    "motivo_bloqueo": "Tu cuenta fue desactivada o está pendiente de aprobación por el administrador.",
                    "mensaje": "Cuenta desactivada por el administrador.",
                    "hwid": self.hwid,
                }

            # 3. Comprobar Expiración / Timeout
            expira_str = usr.get("expira_en")
            if expira_str:
                exp_dt = datetime.fromisoformat(expira_str.replace("Z", "+00:00"))
                if datetime.now(timezone.utc) > exp_dt:
                    log.warning("Suscripción de %s ha expirado.", correo)
                    self.bloqueo_remoto_activo = True
                    self.cerrar_sesion()
                    return {
                        "autenticado": False,
                        "expirado": True,
                        "mensaje": "Tu suscripción ha finalizado.",
                        "hwid": self.hwid,
                    }

            # 4. Comprobar si cambió el HWID remotamente
            hwid_db = usr.get("hwid_vinculado")
            if usr.get("hwid_bloqueado", True) and hwid_db and (hwid_db.strip().upper() != self.hwid.strip().upper()):
                log.warning("HWID mismatch en heartbeat. Expulsando.")
                self.bloqueo_remoto_activo = True
                self.cerrar_sesion()
                return {
                    "autenticado": False,
                    "hwid_invalido": True,
                    "mensaje": "La cuenta fue transferida a otro equipo.",
                    "hwid": self.hwid,
                }

            # Actualizar datos de la sesión local con cambios remotos (ej. si el admin renovó la expiración)
            self.sesion_actual["nombre"] = usr.get("nombre", self.sesion_actual.get("nombre"))
            self.sesion_actual["rol"] = usr.get("rol", "user")
            self.sesion_actual["licencia_tipo"] = usr.get("licencia_tipo", "ninguna")
            self.sesion_actual["expira_en"] = usr.get("expira_en")

        except Exception as e:
            log.debug("Error en heartbeat con Supabase: %s", e)
            # Detección de desconexión intencional de WiFi/Internet: si lleva más de 15 min sin validar
            if (ahora - self.ultimo_contacto_exitoso) > 900:
                log.warning("Ventana de gracia de red expirada (%d s sin validar en línea)", int(ahora - self.ultimo_contacto_exitoso))
                self.cerrar_sesion()
                return {
                    "autenticado": False,
                    "sin_conexion": True,
                    "motivo_bloqueo": "Conexión a Internet (WiFi / Ethernet) requerida para validar la suscripción.",
                    "hwid": self.hwid,
                }

        return self.get_info()

    def get_info(self) -> dict[str, Any]:
        """Devuelve el estado consolidado de la sesión y hardware para la interfaz."""
        esta_autenticado = bool(self.sesion_actual)
        return {
            "autenticado": esta_autenticado,
            "hwid": self.hwid,
            "supabase_conectado": self.client.configurado,
            "usuario": self.sesion_actual.get("nombre", "") if esta_autenticado else "",
            "correo": self.sesion_actual.get("correo", "") if esta_autenticado else "",
            "rol": self.sesion_actual.get("rol", "user") if esta_autenticado else "guest",
            "licencia_tipo": self.sesion_actual.get("licencia_tipo", "ninguna") if esta_autenticado else "SIN_LICENCIA",
            "expira_en": self.sesion_actual.get("expira_en") if esta_autenticado else None,
        }


# Instancia única global para la aplicación
AUTH_MANAGER = AuthManager()
