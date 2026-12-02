"""Sensor de hardware para ThunderClips.
Genera una huella digital inmutable y determinista del equipo en Windows.
"""
from __future__ import annotations

import ctypes
import hashlib
import logging
import sys
import winreg

log = logging.getLogger("tc.security.fingerprint")

_SALT = "ThunderClips::PerpetualArmor::Ed25519::WindowsHWID::2026"


def _obtener_machine_guid() -> str:
    """Lee el MachineGuid único de la instalación de Windows desde el registro."""
    for access in (winreg.KEY_READ | winreg.KEY_WOW64_64KEY, winreg.KEY_READ):
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                access,
            ) as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                if val:
                    return str(val).strip().lower()
        except Exception:
            continue
    return "00000000-guid-fallback-0000"


def _obtener_cpu_id() -> str:
    """Lee el identificador del procesador desde el registro de Windows."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            0,
            winreg.KEY_READ,
        ) as key:
            val, _ = winreg.QueryValueEx(key, "Identifier")
            if val:
                return str(val).strip().lower()
    except Exception:
        pass
    return "intel64-cpu-generic-id"


def _obtener_volumen_serial() -> str:
    """Obtiene el número de serie del volumen C: mediante GetVolumeInformationW."""
    try:
        vol_serial = ctypes.c_ulong()
        res = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p("C:\\"),
            None,
            0,
            ctypes.byref(vol_serial),
            None,
            None,
            None,
            0,
        )
        if res:
            return hex(vol_serial.value).lower()
    except Exception:
        pass
    return "vol-c-fallback-serial"


def obtener_hwid() -> str:
    """Devuelve el Hardware ID único del equipo en formato TC-XXXX-XXXX-XXXX-XXXX."""
    if not sys.platform.startswith("win"):
        # Entorno de pruebas no Windows
        return "TC-DEBUG-TEST-NON-WINDOWS"

    guid = _obtener_machine_guid()
    cpu = _obtener_cpu_id()
    vol = _obtener_volumen_serial()

    huella_cruda = f"{guid}|{cpu}|{vol}|{_SALT}"
    digest = hashlib.sha256(huella_cruda.encode("utf-8")).hexdigest().upper()

    # Formatear a 16 caracteres organizados en 4 bloques de 4
    return f"TC-{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


if __name__ == "__main__":
    print("HWID del equipo actual:", obtener_hwid())
