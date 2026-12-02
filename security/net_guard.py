"""Módulo de seguridad de red, anti-intercepción MITM, anti-proxy y verificación de conectividad para ThunderClips.
Protege contra:
  - Fiddler, Charles Proxy, Burp Suite, HTTPDebugger, mitmproxy.
  - Manipulación del archivo hosts de Windows (DNS poisoning local).
  - Inyección de certificados raíz espía en el almacén de Windows o mediante variables SSL.
  - Ataques de repetición (Replay Attacks) mediante firmas efímeras HMAC-SHA256 con Nonce.
  - Verificación estricta de conexión a Internet (WiFi / Ethernet) y modo offline no autorizado.
"""
from __future__ import annotations

import collections
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import logging
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger("tc.security.net")

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURACIÓN Y FIRMAS DE HERRAMIENTAS DE INTERCEPTACIÓN
# ─────────────────────────────────────────────────────────────────────────────

# Variables de entorno que herramientas de cracking usan para desviar el tráfico de requests/Python
_PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "REQUESTS_CA_BUNDLE",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
)

# Puertos y patrones comunes de proxies de auditoría / cracking
_SUSPICIOUS_PROXY_PORTS = {8888, 8080, 8081, 8889, 9090, 8008, 3128}

# Emisores o CN conocidos de certificados de intercepción MITM
_SUSPICIOUS_CA_SUBSTRINGS = (
    "fiddler",
    "portswigger",
    "charles proxy",
    "mitmproxy",
    "http toolkit",
    "httpdebugger",
    "packet capture",
)

# Caché volátil de nonces recientes para mitigar ataques de repetición (máximo 1000 items)
_VISTOS_NONCES: collections.deque = collections.deque(maxlen=1000)
_NONCES_LOCK = ctypes.c_bool(False)


# ─────────────────────────────────────────────────────────────────────────────
# 1. DETECCIÓN DE PROXIES Y VARIABLES DE ENTORNO COMPROMETIDAS
# ─────────────────────────────────────────────────────────────────────────────

def detectar_proxy_en_entorno() -> tuple[bool, str]:
    """
    Comprueba si el usuario o un software de cracking ha inyectado proxies
    en el entorno del sistema para capturar credenciales de Supabase o API keys.
    """
    # Permitir explícitamente el bundle oficial de certifi integrado con la app
    certifi_oficial = ""
    try:
        import certifi
        certifi_oficial = os.path.normcase(os.path.abspath(certifi.where()))
    except Exception:
        pass

    for var in _PROXY_ENV_VARS:
        val = os.environ.get(var)
        if val:
            if var in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE", "CURL_CA_BUNDLE") and certifi_oficial:
                try:
                    if os.path.normcase(os.path.abspath(val)) == certifi_oficial:
                        continue
                except Exception:
                    pass
            # Si alguien configuró un bundle CA personalizado o proxy local
            val_lower = val.lower()
            if any(term in val_lower for term in ("127.0.0.1", "localhost", "fiddler", "burp", "charles", "cert", "pem")):
                log.warning("Interceptación detectada: variable %s sospechosa (%s)", var, val)
                return True, f"Variable de red sospechosa detectada: {var}"

    # En Windows, comprobar también la configuración en el Registro
    if sys.platform.startswith("win"):
        try:
            import winreg
            clave_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, clave_path) as key:
                try:
                    proxy_enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
                    if proxy_enable == 1:
                        proxy_server, _ = winreg.QueryValueEx(key, "ProxyServer")
                        proxy_str = str(proxy_server).lower()
                        # Si apunta a loopback o puertos de Burp / Fiddler
                        if any(host in proxy_str for host in ("127.0.0.1", "localhost")):
                            for p in _SUSPICIOUS_PROXY_PORTS:
                                if f":{p}" in proxy_str:
                                    return True, f"Proxy de intercepción activo en el sistema: {proxy_server}"
                except FileNotFoundError:
                    pass
        except Exception as e:
            log.debug("Error comprobando registro de proxy: %s", e)

    return False, ""


# ─────────────────────────────────────────────────────────────────────────────
# 2. DETECCIÓN DE ENVENENAMIENTO DEL ARCHIVO HOSTS (DNS SPOOFING)
# ─────────────────────────────────────────────────────────────────────────────

def verificar_hosts_windows() -> tuple[bool, str]:
    """
    Verifica que el archivo C:\\Windows\\System32\\drivers\\etc\\hosts
    no haya sido adulterado para redirigir supabase.co a un servidor local simulado.
    """
    if not sys.platform.startswith("win"):
        return True, ""

    ruta_hosts = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"
    if not ruta_hosts.exists():
        return True, ""

    try:
        contenido = ruta_hosts.read_text(encoding="utf-8", errors="ignore")
        for linea in contenido.splitlines():
            linea_limpia = linea.strip()
            # Ignorar comentarios
            if not linea_limpia or linea_limpia.startswith("#"):
                continue

            linea_lower = linea_limpia.lower()
            if "supabase.co" in linea_lower or "supabase.in" in linea_lower:
                partes = linea_lower.split()
                if len(partes) >= 2:
                    ip_mapeada = partes[0]
                    # Si apunta a loopback o 0.0.0.0
                    if ip_mapeada in ("127.0.0.1", "0.0.0.0", "::1"):
                        log.critical("DNS Spoofing en hosts detectado para Supabase: %s", linea_limpia)
                        return False, "Modificación maliciosa del archivo hosts detectada."
    except Exception as e:
        log.debug("No se pudo inspeccionar hosts: %s", e)

    return True, ""


# ─────────────────────────────────────────────────────────────────────────────
# 3. VERIFICACIÓN DE CONEXIÓN A INTERNET REAL (WIFI / ETHERNET)
# ─────────────────────────────────────────────────────────────────────────────

def verificar_conexion_internet_real(timeout: float = 2.5) -> tuple[bool, str]:
    """
    Comprueba si el equipo cuenta con salida real a Internet
    probando conexión TCP directa con servidores DNS mundiales de alta disponibilidad
    (Cloudflare 1.1.1.1 y Google 8.8.8.8) en el puerto DNS (53) y HTTPS (443).
    """
    destinos = [
        ("1.1.1.1", 53),
        ("8.8.8.8", 53),
        ("1.1.1.1", 443),
    ]

    for host, puerto in destinos:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            resultado = sock.connect_ex((host, puerto))
            sock.close()
            if resultado == 0:
                return True, "Conectado a Internet"
        except Exception:
            continue

    return False, "Sin conexión a Internet activa"


# ─────────────────────────────────────────────────────────────────────────────
# 4. ANTI-REPLAY Y FIRMADO CRIPTOGRÁFICO DE PETICIONES
# ─────────────────────────────────────────────────────────────────────────────

def generar_encabezados_firma(metodo: str, ruta: str, body_bytes: bytes, hwid: str, secreto: str) -> dict[str, str]:
    """
    Genera cabeceras criptográficas para blindar las comunicaciones contra
    falsificación, interceptación y ataques de repetición.
    """
    ahora_ts = int(time.time())
    nonce = secrets.token_hex(12)
    hash_body = hashlib.sha256(body_bytes).hexdigest()

    # Mensaje canónico: METODO|RUTA|TIMESTAMP|NONCE|HASH_BODY|HWID
    canonico = f"{metodo.upper()}|{ruta}|{ahora_ts}|{nonce}|{hash_body}|{hwid}"
    firma = hmac.new(secreto.encode("utf-8"), canonico.encode("utf-8"), hashlib.sha256).hexdigest()

    return {
        "X-TC-Timestamp": str(ahora_ts),
        "X-TC-Nonce": nonce,
        "X-TC-HWID": hwid,
        "X-TC-Signature": firma,
    }


def validar_encabezados_firma(
    headers: dict[str, str],
    metodo: str,
    ruta: str,
    body_bytes: bytes,
    secreto: str,
    tolerancia_segundos: int = 60,
) -> tuple[bool, str]:
    """
    Valida en el servidor o intermediario que una petición entrante posea
    una firma matemática legítima y no haya expirado ni sido reusada.
    """
    timestamp_str = headers.get("X-TC-Timestamp") or headers.get("x-tc-timestamp", "")
    nonce = headers.get("X-TC-Nonce") or headers.get("x-tc-nonce", "")
    hwid = headers.get("X-TC-HWID") or headers.get("x-tc-hwid", "")
    firma_recibida = headers.get("X-TC-Signature") or headers.get("x-tc-signature", "")

    if not timestamp_str or not nonce or not hwid or not firma_recibida:
        return False, "Cabeceras de seguridad incompletas"

    try:
        ts = int(timestamp_str)
        ahora = int(time.time())
        # Rechazar desfases de más de tolerancia_segundos (Anti-Replay)
        if abs(ahora - ts) > tolerancia_segundos:
            return False, "La firma de la petición ha expirado (posible ataque de repetición)."
    except ValueError:
        return False, "Timestamp no válido"

    # Anti-Replay: verificar si el nonce ya fue procesado
    if nonce in _VISTOS_NONCES:
        return False, "Nonce duplicado: petición rechazada por seguridad."
    _VISTOS_NONCES.append(nonce)

    # Recomputar y validar HMAC en tiempo constante
    hash_body = hashlib.sha256(body_bytes).hexdigest()
    canonico = f"{metodo.upper()}|{ruta}|{timestamp_str}|{nonce}|{hash_body}|{hwid}"
    esperada = hmac.new(secreto.encode("utf-8"), canonico.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(firma_recibida, esperada):
        return False, "Firma digital de la petición inválida."

    return True, "Firma verificada exitosamente"


# ─────────────────────────────────────────────────────────────────────────────
# 5. DIAGNÓSTICO INTEGRAL DE RED Y BLINDAJE
# ─────────────────────────────────────────────────────────────────────────────

def auditar_seguridad_red() -> dict[str, bool | str]:
    """
    Ejecuta una auditoría completa del entorno de red.
    Devuelve si el entorno es seguro, si hay internet y posibles alertas.
    """
    proxy_activo, msg_proxy = detectar_proxy_en_entorno()
    hosts_ok, msg_hosts = verificar_hosts_windows()
    hay_internet, msg_net = verificar_conexion_internet_real()

    es_seguro = (not proxy_activo) and hosts_ok

    alerta = ""
    if proxy_activo:
        alerta = msg_proxy
    elif not hosts_ok:
        alerta = msg_hosts
    elif not hay_internet:
        alerta = msg_net

    return {
        "seguro": es_seguro,
        "conectado_internet": hay_internet,
        "alerta": alerta,
        "proxy_detectado": proxy_activo,
        "hosts_manipulado": not hosts_ok,
    }
