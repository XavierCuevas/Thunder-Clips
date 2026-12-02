"""Sistema de seguridad, blindaje, cuentas de usuario y licencias de ThunderClips."""
from security.guards import require_license
from security.manager import LICENSE_MANAGER, OPEN_SOURCE_MODE
from security.net_guard import auditar_seguridad_red, verificar_conexion_internet_real
from security.sentinel import esta_comprometido, verificar_entorno_seguro
from security.supabase_auth import AUTH_MANAGER, SupabaseClient, hash_password, verificar_password
from security.validator import validar_codigo_otp, validar_correo, validar_hwid, validar_license_key, validar_nombre, validar_password

__all__ = [
    "LICENSE_MANAGER",
    "OPEN_SOURCE_MODE",
    "AUTH_MANAGER",
    "require_license",
    "esta_comprometido",
    "verificar_entorno_seguro",
    "auditar_seguridad_red",
    "verificar_conexion_internet_real",
    "validar_correo",
    "validar_nombre",
    "validar_password",
    "validar_hwid",
    "validar_license_key",
    "validar_codigo_otp",
    "SupabaseClient",
    "hash_password",
    "verificar_password",
]
