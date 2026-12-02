"""Centinela de autodefensa activa, anti-debugging y anti-interceptación para ThunderClips.
Protege el proceso contra herramientas de ingeniería inversa y depuradores en Windows.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import random
import sys
import threading
import time

_TAMPER_FLAG = False
_SENTINEL_STARTED = False


def es_modo_desarrollo() -> bool:
    """
    Indica si la aplicación se ejecuta en el entorno de desarrollo local del autor.
    Permite al desarrollador editar código, probar la app, depurar y tocar la interfaz
    sin que las defensas de producción interfieran con su flujo de trabajo.
    """
    if not getattr(sys, "frozen", False):
        return True
    return os.environ.get("TC_DEV_MODE", "").strip().lower() in ("true", "1", "yes")

# Lista de DLLs comunes de interceptación, hooks e inyección de depuradores
_HOOK_DLLS = [
    "frida-agent.dll",
    "frida-agent-64.dll",
    "frida-gadget.dll",
    "detours.dll",
    "easyhook.dll",
    "easyhook64.dll",
    "easyhook32.dll",
    "scyllahide.dll",
    "x64dbg.dll",
    "x32dbg.dll",
    "cheatengine.dll",
    "httpdebugger.dll",
    "fiddlerhook.dll",
    "mitmproxy.dll",
]

# Procesos de ingeniería inversa, depuración, desensamblado y cracking a detectar en tiempo real
_BAD_PROCESSES = {
    # Depuradores nativos y desensambladores
    "x64dbg.exe",
    "x32dbg.exe",
    "ida.exe",
    "ida64.exe",
    "ghidra.exe",
    "ollydbg.exe",
    "cheatengine.exe",
    "cheatengine-x86_64.exe",
    "scylla.exe",
    # Decompiladores .NET / Python / Java
    "dnspy.exe",
    "dnspy.console.exe",
    "ilspy.exe",
    "de4dot.exe",
    "megadumper.exe",
    # Capturadores y manipuladores de tráfico / Proxies de intercepción
    "fiddler.exe",
    "fiddlerclassic.exe",
    "fiddlereverywhere.exe",
    "charles.exe",
    "burpsuite.exe",
    "burpsuite_community.exe",
    "httpdebugger.exe",
    "httpdebuggerui.exe",
    "wireshark.exe",
    "tshark.exe",
    "dumpcap.exe",
    # Administradores de procesos avanzados con inyección de DLLs
    "processhacker.exe",
    "systeminformer.exe",
}


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _ejecutar_salida_silenciosa():
    """Provoca una terminación silenciosa con retardo aleatorio sin dejar trazas legibles."""
    def _timer():
        time.sleep(random.uniform(7.0, 22.0))
        try:
            # Terminar con código NTSTATUS STATUS_ACCESS_VIOLATION (0xC0000005)
            ctypes.windll.kernel32.ExitProcess(ctypes.c_uint(0xC0000005))
        except Exception:
            os._exit(1)

    t = threading.Thread(target=_timer, daemon=True, name="sys_cache_flush")
    t.start()


def _escanear_procesos_reverso() -> bool:
    """Escanea el árbol de procesos en busca de herramientas de ingeniería inversa."""
    if not sys.platform.startswith("win"):
        return True

    try:
        kernel32 = ctypes.windll.kernel32
        h_snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if h_snap == -1 or h_snap == 0:
            return True

        pe = _PROCESSENTRY32()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32)

        if kernel32.Process32FirstW(h_snap, ctypes.byref(pe)):
            while True:
                nombre = pe.szExeFile.lower()
                if nombre in _BAD_PROCESSES:
                    kernel32.CloseHandle(h_snap)
                    return False
                if not kernel32.Process32NextW(h_snap, ctypes.byref(pe)):
                    break

        kernel32.CloseHandle(h_snap)
    except Exception:
        pass

    return True


def _verificar_integridad_metodos() -> bool:
    """Comprueba que las funciones críticas no hayan sido reemplazadas en memoria (anti monkey-patching)."""
    try:
        from security.manager import LicenseManager, LICENSE_MANAGER
        m = getattr(LICENSE_MANAGER, "is_valid", None)
        if not m:
            return False
        # Debe ser un método vinculado a la clase original, no un lambda ni función inyectada
        if type(m).__name__ != "method" or "<lambda>" in str(m):
            return False
        if getattr(m, "__func__", None) is not LicenseManager.is_valid:
            return False

        # Verificación cruzada redundante de la clave pública (Anti Key-Substitution)
        from security.crypto import _obtener_clave_publica, _PUB_DIGEST_QWORDS
        from cryptography.hazmat.primitives import serialization
        import hashlib
        import struct
        pub = _obtener_clave_publica().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        digest = hashlib.sha256(pub).digest()
        qwords = struct.unpack("<4Q", digest)
        if qwords != _PUB_DIGEST_QWORDS:
            return False
    except Exception:
        pass
    return True


# Estructuras nativas Win32 x64 para inspección profunda de PEB y Registros de Hardware
class _PROCESS_BASIC_INFO_64(ctypes.Structure):
    _fields_ = [
        ("ExitStatus", wintypes.DWORD),
        ("Pad1", wintypes.DWORD),
        ("PebBaseAddress", ctypes.c_void_p),
        ("AffinityMask", ctypes.c_uint64),
        ("BasePriority", wintypes.LONG),
        ("Pad2", wintypes.DWORD),
        ("UniqueProcessId", ctypes.c_uint64),
        ("InheritedFromUniqueProcessId", ctypes.c_uint64),
    ]


class _CONTEXT64(ctypes.Structure):
    _align_ = 16
    _fields_ = [
        ("P1Home", ctypes.c_uint64),
        ("P2Home", ctypes.c_uint64),
        ("P3Home", ctypes.c_uint64),
        ("P4Home", ctypes.c_uint64),
        ("P5Home", ctypes.c_uint64),
        ("P6Home", ctypes.c_uint64),
        ("ContextFlags", wintypes.DWORD),
        ("MxCsr", wintypes.DWORD),
        ("SegCs", wintypes.WORD),
        ("SegDs", wintypes.WORD),
        ("SegEs", wintypes.WORD),
        ("SegFs", wintypes.WORD),
        ("SegGs", wintypes.WORD),
        ("SegSs", wintypes.WORD),
        ("EFlags", wintypes.DWORD),
        ("Dr0", ctypes.c_uint64),
        ("Dr1", ctypes.c_uint64),
        ("Dr2", ctypes.c_uint64),
        ("Dr3", ctypes.c_uint64),
        ("Dr6", ctypes.c_uint64),
        ("Dr7", ctypes.c_uint64),
    ]


def _inspeccionar_peb_directo() -> bool:
    """Inspecciona directamente el Process Environment Block (PEB) en memoria para eludir ScyllaHide."""
    try:
        ntdll = getattr(ctypes.windll, "ntdll", None)
        kernel32 = ctypes.windll.kernel32
        if not ntdll:
            return True

        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        ntdll.NtQueryInformationProcess.argtypes = [
            wintypes.HANDLE,
            wintypes.ULONG,
            ctypes.c_void_p,
            wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG),
        ]
        ntdll.NtQueryInformationProcess.restype = wintypes.LONG

        pbi = _PROCESS_BASIC_INFO_64()
        ret_len = wintypes.ULONG()
        status = ntdll.NtQueryInformationProcess(
            kernel32.GetCurrentProcess(),
            0,
            ctypes.byref(pbi),
            ctypes.sizeof(pbi),
            ctypes.byref(ret_len),
        )
        if status == 0 and pbi.PebBaseAddress:
            # Offset +0x02: BeingDebugged flag
            being_debugged = ctypes.c_ubyte.from_address(pbi.PebBaseAddress + 2).value
            # Offset +0xBC: NtGlobalFlag (0x70 indica arranque bajo depurador en Windows x64)
            nt_global_flag = ctypes.c_ulong.from_address(pbi.PebBaseAddress + 0xBC).value
            if being_debugged != 0 or (nt_global_flag & 0x70) != 0:
                return False
    except Exception:
        pass
    return True


def _inspeccionar_hardware_breakpoints() -> bool:
    """Detecta breakpoints de hardware activos en los registros de depuración DR0..DR7."""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentThread.restype = wintypes.HANDLE
        kernel32.GetThreadContext.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        kernel32.GetThreadContext.restype = wintypes.BOOL

        ctx = _CONTEXT64()
        ctx.ContextFlags = 0x00010010  # CONTEXT_DEBUG_REGISTERS
        if kernel32.GetThreadContext(kernel32.GetCurrentThread(), ctypes.byref(ctx)):
            if ctx.Dr0 != 0 or ctx.Dr1 != 0 or ctx.Dr2 != 0 or ctx.Dr3 != 0 or ctx.Dr7 != 0:
                return False
    except Exception:
        pass
    return True


def _inspeccionar_hooks_api() -> bool:
    """Escanea el prólogo de funciones clave de Windows para detectar trampolines de inyección / Frida."""
    try:
        kernel32 = ctypes.windll.kernel32
        for fn_name in ("IsDebuggerPresent", "CheckRemoteDebuggerPresent", "ExitProcess"):
            fn = getattr(kernel32, fn_name, None)
            if fn:
                addr = ctypes.cast(fn, ctypes.c_void_p).value
                if addr:
                    b0 = ctypes.c_ubyte.from_address(addr).value
                    # 0xE9 = JMP rel32, 0xCC = INT3 (breakpoint), 0xEB = JMP short
                    if b0 in (0xE9, 0xCC, 0xEB):
                        return False
    except Exception:
        pass
    return True


def verificar_entorno_seguro() -> bool:
    """Verifica si el entorno de ejecución está siendo depurado, interceptado o manipulado."""
    global _TAMPER_FLAG

    # En modo desarrollo local del autor (sin compilar a EXE), permitir libertad total de pruebas y edición
    if es_modo_desarrollo():
        return True

    if not sys.platform.startswith("win"):
        return True

    try:
        kernel32 = ctypes.windll.kernel32

        # 1. Comprobación directa de IsDebuggerPresent
        if kernel32.IsDebuggerPresent():
            _TAMPER_FLAG = True
            _ejecutar_salida_silenciosa()
            return False

        # 2. Comprobación de depurador remoto / adjunto
        is_remote = ctypes.c_bool(False)
        if kernel32.CheckRemoteDebuggerPresent(kernel32.GetCurrentProcess(), ctypes.byref(is_remote)):
            if is_remote.value:
                _TAMPER_FLAG = True
                _ejecutar_salida_silenciosa()
                return False

        # 3. Comprobación profunda de PEB (elude hooks de usuario como ScyllaHide)
        if not _inspeccionar_peb_directo():
            _TAMPER_FLAG = True
            _ejecutar_salida_silenciosa()
            return False

        # 4. Detección de Hardware Breakpoints en registros del procesador (DR0..DR7)
        if not _inspeccionar_hardware_breakpoints():
            _TAMPER_FLAG = True
            _ejecutar_salida_silenciosa()
            return False

        # 5. Detección de API Hooking y trampolines en el prólogo de funciones críticas
        if not _inspeccionar_hooks_api():
            _TAMPER_FLAG = True
            _ejecutar_salida_silenciosa()
            return False

        # 6. Comprobación de DLLs inyectadas en el espacio del proceso
        for dll_name in _HOOK_DLLS:
            handle = kernel32.GetModuleHandleW(ctypes.c_wchar_p(dll_name))
            if handle != 0:
                _TAMPER_FLAG = True
                _ejecutar_salida_silenciosa()
                return False

        # 7. Comprobación de procesos de ingeniería inversa activos en el sistema
        if not _escanear_procesos_reverso():
            _TAMPER_FLAG = True
            _ejecutar_salida_silenciosa()
            return False

        # 8. Comprobación de integridad de memoria / anti-monkey-patching
        if not _verificar_integridad_metodos():
            _TAMPER_FLAG = True
            _ejecutar_salida_silenciosa()
            return False

        # 9. Comprobación de seguridad de red y anti-intercepción MITM / hosts spoofing
        try:
            from security.net_guard import auditar_seguridad_red
            audit = auditar_seguridad_red()
            if not audit.get("seguro", True):
                _TAMPER_FLAG = True
                _ejecutar_salida_silenciosa()
                return False
        except Exception:
            pass

    except Exception:
        pass

    return not _TAMPER_FLAG


def esta_comprometido() -> bool:
    """Indica si se ha detectado manipulación o depuración activa."""
    return _TAMPER_FLAG


def iniciar_vigilancia_periodica(intervalo_segundos: float = 6.0):
    """Inicia un hilo en segundo plano que vigila periódicamente el proceso."""
    global _SENTINEL_STARTED
    if _SENTINEL_STARTED:
        return
    _SENTINEL_STARTED = True

    def _loop():
        while True:
            time.sleep(intervalo_segundos)
            if not verificar_entorno_seguro():
                break

    hilo = threading.Thread(target=_loop, daemon=True, name="tc_proc_watch")
    hilo.start()
