"""Módulo de validación estricta, sanitización anti-inyección (SQLi, PostgREST, XSS) y Rate Limiting.
Inmuniza el formulario y las consultas a la base de datos contra:
  - Inyecciones de sintaxis PostgREST (eq., in., or=, and=, etc.).
  - Inyecciones SQL y caracteres nulos.
  - XSS (Cross-Site Scripting) en campos de texto (nombre, notas).
  - DoS por envío de contraseñas u objetos gigantescos.
  - Ataques de fuerza bruta mediante limitador de tasa (Rate Limiting).
"""
from __future__ import annotations

import collections
import html
import logging
import re
import time

log = logging.getLogger("tc.security.validator")

# Regex estricto de correo electrónico
_REGEX_EMAIL = re.compile(
    r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$"
)

# Patrones prohibidos en filtros PostgREST / SQL
_CARACTERES_PROHIBIDOS_EMAIL = re.compile(r"['\",;()\\/\x00]|(\.eq\.)|(\.in\.)|(\.or\.)|(\.and\.)|(\.not\.)|(\.is\.)|(\.like\.)|(\.ilike\.)")

# Expresión regular para Hardware ID (TC-XXXX-XXXX-XXXX-XXXX)
_REGEX_HWID = re.compile(r"^TC-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$")

# Expresión regular para Claves de Licencia
_REGEX_LICENSE_KEY = re.compile(r"^TC-[A-Z0-9]{2,6}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$")

# Expresión regular para códigos OTP
_REGEX_OTP = re.compile(r"^\d{6}$")

# Estructura de Rate Limiting en memoria: { "correo:accion": [timestamp1, timestamp2, ...] }
_INTENTOS_MEMORIA: dict[str, collections.deque] = collections.defaultdict(lambda: collections.deque(maxlen=20))
_BLOQUEOS_TEMPORALES: dict[str, float] = {}


# ─────────────────────────────────────────────────────────────────────────────
# 1. SANITIZACIÓN Y VALIDACIÓN DE ENTRADAS
# ─────────────────────────────────────────────────────────────────────────────

def sanitizar_cadena_general(texto: str, max_longitud: int = 120) -> str:
    """Elimina caracteres nulos, trunca a max_longitud y escapa entidades HTML."""
    if not isinstance(texto, str):
        return ""
    limpio = texto.replace("\x00", "").strip()
    limpio = html.escape(limpio, quote=True)
    return limpio[:max_longitud]


def validar_correo(correo: str) -> tuple[bool, str, str]:
    """
    Valida y sanitiza exhaustivamente un correo electrónico.
    Protege contra inyección en PostgREST y SQL.
    Devuelve (es_valido, correo_limpio, mensaje_error).
    """
    if not correo or not isinstance(correo, str):
        return False, "", "El correo electrónico es obligatorio."

    correo_limpio = correo.replace("\x00", "").strip().lower()

    if len(correo_limpio) > 100:
        return False, "", "El correo es demasiado largo (máximo 100 caracteres)."

    if len(correo_limpio) < 5 or "@" not in correo_limpio:
        return False, "", "El formato del correo no es válido."

    # Detectar inyecciones PostgREST / SQL
    if _CARACTERES_PROHIBIDOS_EMAIL.search(correo_limpio):
        log.warning("Intento de inyección detectado en campo correo: %r", correo)
        return False, "", "El correo contiene caracteres no permitidos."

    if not _REGEX_EMAIL.match(correo_limpio):
        return False, "", "El correo no cumple el formato estándar (ejemplo: usuario@dominio.com)."

    return True, correo_limpio, ""


def validar_nombre(nombre: str) -> tuple[bool, str, str]:
    """Valida y limpia el nombre completo del usuario."""
    if not nombre or not isinstance(nombre, str):
        return False, "", "El nombre completo es obligatorio."

    nombre_limpio = sanitizar_cadena_general(nombre, max_longitud=80)

    if len(nombre_limpio) < 2:
        return False, "", "El nombre debe tener al menos 2 caracteres."

    # Permitir letras, espacios, acentos latinos y guiones
    if not re.match(r"^[a-zA-ZáéíóúÁÉÍÓÚñÑüÜ\s.\-']+$", nombre_limpio):
        return False, "", "El nombre contiene caracteres especiales no válidos."

    return True, nombre_limpio, ""


def validar_password(password: str) -> tuple[bool, str, str]:
    """Valida la robustez y seguridad de la contraseña."""
    if not password or not isinstance(password, str):
        return False, "", "La contraseña es obligatoria."

    if "\x00" in password:
        return False, "", "La contraseña contiene caracteres no permitidos."

    if len(password) < 6:
        return False, "", "La contraseña debe tener un mínimo de 6 caracteres."

    if len(password) > 128:
        return False, "", "La contraseña excede la longitud máxima de seguridad (128 caracteres)."

    return True, password, ""


def validar_hwid(hwid: str) -> bool:
    """Verifica que el formato del Hardware ID sea exactamente el esperado."""
    if not hwid or not isinstance(hwid, str):
        return False
    return bool(_REGEX_HWID.match(hwid.strip().upper()))


def validar_license_key(key: str) -> bool:
    """Verifica que la clave de licencia tenga el formato institucional válido."""
    if not key or not isinstance(key, str):
        return False
    return bool(_REGEX_LICENSE_KEY.match(key.strip().upper()))


def validar_codigo_otp(codigo: str) -> bool:
    """Verifica que el código de verificación sea numérico de 6 dígitos."""
    if not codigo or not isinstance(codigo, str):
        return False
    return bool(_REGEX_OTP.match(codigo.strip()))


# ─────────────────────────────────────────────────────────────────────────────
# 2. RATE LIMITING Y PROTECCIÓN CONTRA FUERZA BRUTA
# ─────────────────────────────────────────────────────────────────────────────

def verificar_rate_limit(identificador: str, accion: str, max_intentos: int = 5, ventana_segundos: int = 300) -> tuple[bool, int]:
    """
    Controla la frecuencia de intentos para evitar ataques de fuerza bruta.
    Si se superan max_intentos en ventana_segundos, bloquea por 15 minutos (900 seg).
    Devuelve (permitido, segundos_restantes_de_bloqueo).
    """
    clave = f"{identificador.strip().lower()}:{accion}"
    ahora = time.time()

    # Comprobar si está bajo bloqueo temporal
    if clave in _BLOQUEOS_TEMPORALES:
        bloqueado_hasta = _BLOQUEOS_TEMPORALES[clave]
        if ahora < bloqueado_hasta:
            restante = int(bloqueado_hasta - ahora)
            log.warning("Rate limit excedido para %s en acción %s (%d s restantes)", identificador, accion, restante)
            return False, restante
        else:
            del _BLOQUEOS_TEMPORALES[clave]

    # Limpiar intentos fuera de la ventana
    cola = _INTENTOS_MEMORIA[clave]
    while cola and (ahora - cola[0]) > ventana_segundos:
        cola.popleft()

    # Si se excede el límite permitido
    if len(cola) >= max_intentos:
        tiempo_bloqueo = 900  # 15 minutos
        _BLOQUEOS_TEMPORALES[clave] = ahora + tiempo_bloqueo
        log.warning("Activando bloqueo temporal de 15 min para %s en acción %s", identificador, accion)
        return False, tiempo_bloqueo

    # Registrar este intento
    cola.append(ahora)
    return True, 0


def resetear_rate_limit(identificador: str, accion: str):
    """Limpia el contador de intentos al producirse una acción exitosa (ej: login correcto)."""
    clave = f"{identificador.strip().lower()}:{accion}"
    _INTENTOS_MEMORIA.pop(clave, None)
    _BLOQUEOS_TEMPORALES.pop(clave, None)
