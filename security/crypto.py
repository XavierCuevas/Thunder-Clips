"""Módulo criptográfico asimétrico Ed25519 y derivación funcional para ThunderClips.
Verifica firmas digitales y genera el secreto de sesión del motor.
Implementa síntesis dinámica fragmentada (White-Box) y defensas temporales anti-stepping.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import struct
import time

from cryptography.hazmat.primitives.asymmetric import ed25519

# ─────────────────────────────────────────────────────────────────────────────
# SÍNTESIS FRAGMENTADA DE CLAVE PÚBLICA (SIN CLAVES EN TEXTO CLARO)
# Las 32 bytes de la clave pública maestra se dividen en 4 segmentos matemáticos
# ofuscados con polinomios dinámicos y rotación XOR por índice.
# ─────────────────────────────────────────────────────────────────────────────
_S0 = (163, 213, 168, 66, 71, 16, 56, 17)
_S1 = (222, 51, 95, 100, 211, 98, 62, 105)
_S2 = (218, 252, 108, 8, 220, 45, 95, 161)
_S3 = (46, 221, 80, 190, 208, 147, 99, 17)

# Verificación de integridad de la clave pública mediante enteros de 64 bits (sin cadenas hex legibles)
_PUB_DIGEST_QWORDS = (
    0x113F5CC93BAA883D,
    0x1221AAC24442DE45,
    0xD691749039C56F82,
    0xE08DD23E929861A2,
)


def _sintetizar_bytes_clave() -> bytearray:
    """Reconstruye en pila volátil los bytes crudos de la clave pública maestra."""
    raw = bytearray(32)
    segmentos = ((_S0, 0), (_S1, 8), (_S2, 16), (_S3, 24))
    for seg, offset in segmentos:
        for i, val in enumerate(seg):
            idx = offset + i
            salt = ((idx * 31 + 0x5A) ^ (0x37 + (idx * 17))) & 0xFF
            raw[idx] = val ^ salt
    return raw


def _obtener_clave_publica() -> ed25519.Ed25519PublicKey:
    """Reconstruye efímeramente la clave pública del autor y valida su digest."""
    raw = _sintetizar_bytes_clave()
    try:
        # Validación de integridad interna
        digest = hashlib.sha256(raw).digest()
        qwords = struct.unpack("<4Q", digest)
        if qwords != _PUB_DIGEST_QWORDS:
            raise RuntimeError("PK_INTEGRITY_FAULT")
        return ed25519.Ed25519PublicKey.from_public_bytes(bytes(raw))
    finally:
        # Destrucción inmediata del búfer en memoria
        for k in range(len(raw)):
            raw[k] = 0


def verificar_licencia(token_o_bloque: str, hwid_local: str) -> tuple[bool, dict | None, str | None]:
    """
    Verifica criptográficamente que la licencia sea auténtica, pertenezca a esta máquina
    y se encuentre vigente.
    Devuelve (es_valido, datos_payload, secreto_sesion).
    """
    if not token_o_bloque or not hwid_local:
        return False, None, None

    # Centinela temporal anti-stepping (detección de pausas por depuración interactiva)
    t_inicio = time.perf_counter_ns()

    try:
        limpio = token_o_bloque.replace("--- BEGIN THUNDERCLIPS LICENSE ---", "")
        limpio = limpio.replace("--- END THUNDERCLIPS LICENSE ---", "").strip()

        paquete_bytes = base64.b64decode(limpio)
        paquete = json.loads(paquete_bytes.decode("utf-8"))

        payload_bytes = base64.b64decode(paquete["p"])
        firma_bytes = base64.b64decode(paquete["s"])

        # 1. Comprobación matemática de firma asimétrica Ed25519
        pub_key = _obtener_clave_publica()
        pub_key.verify(firma_bytes, payload_bytes)

        payload = json.loads(payload_bytes.decode("utf-8"))

        # 2. Comprobación de Hardware ID
        hwid_licencia = payload.get("hwid", "").strip().upper()
        if hwid_licencia != hwid_local.strip().upper():
            return False, None, None

        # 3. Comprobación de vigencia y protección contra alteración del reloj (Anti-Clock Rollback)
        ahora = int(time.time())
        emitido = int(payload.get("issued_at", 0))
        if emitido > 0 and ahora < (emitido - 86400):
            return False, None, None

        expira = int(payload.get("expires_at", 0))
        if expira > 0 and ahora > expira:
            return False, None, None

        # 4. Derivación del secreto de sesión (HMAC-SHA256 con semilla firmada)
        semilla = payload.get("seed", "0" * 32)
        secreto = hmac.new(
            semilla.encode("utf-8"),
            hwid_local.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        # Detección de análisis paso a paso en depurador: si la rutina tomó más de 250 ms, sospechoso
        t_delta_ns = time.perf_counter_ns() - t_inicio
        if t_delta_ns > 250_000_000:
            # Posible interrupción manual de hilo / debugger hook
            return False, None, None

        return True, payload, secreto

    except Exception:
        return False, None, None
