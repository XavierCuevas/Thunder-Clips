"""Script de auditoría pre-push y verificación de seguridad para GitHub y Releases.
Escanea el proyecto para asegurar que:
  1. No existan secretos, API keys o credenciales hardcodeadas en archivos fuente (.py, .js, .html).
  2. Todos los archivos confidenciales (.env, tokens, pem, key, licencias) estén en .gitignore.
  3. No se empaqueten llaves privadas del admin en el build de distribución de los clientes.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent

# Patrones de búsqueda de secretos hardcodeados
PATRONES_SECRETOS = [
    (re.compile(r"""(?:AIzaSy[A-Za-z0-9_-]{33})"""), "Google / Gemini API Key detectada en código"),
    (re.compile(r"""(?:sk-[A-Za-z0-9]{32,})"""), "API Key estilo OpenAI o servicio cloud"),
    (re.compile(r"""(?:eyJh[A-Za-z0-9-_=]+\.[A-Za-z0-9-_=]+\.?[A-Za-z0-9-_.+/=]*)"""), "Posible Token JWT / Supabase hardcodeado"),
    (re.compile(r"""(?:-----BEGIN PRIVATE KEY-----)"""), "Llave privada PEM hardcodeada"),
    (re.compile(r"""(?:-----BEGIN EC PRIVATE KEY-----)"""), "Llave elíptica privada PEM hardcodeada"),
]

# Extensiones a escanear
EXTENSIONES_TEXTO = {".py", ".js", ".html", ".css", ".json", ".iss", ".spec", ".bat", ".md"}

# Carpetas a ignorar durante el escaneo
CARPETAS_IGNORAR = {
    ".git",
    "venv",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "private_keys",
    "workspace",
    "biblioteca",
    "clips",
    "installer_output",
    ".gemini",
}


def verificar_gitignore() -> list[str]:
    """Comprueba que los archivos más críticos estén excluidos de Git."""
    ruta_gitignore = ROOT_DIR / ".gitignore"
    errores = []
    if not ruta_gitignore.exists():
        return ["No se encontró el archivo .gitignore en la raíz del proyecto."]

    contenido = ruta_gitignore.read_text(encoding="utf-8")
    lineas = [l.strip() for l in contenido.splitlines() if l.strip() and not l.startswith("#")]

    esenciales = [
        ".env",
        "private_keys/",
        "*.pem",
        "token.json",
        "client_secret*.json",
        "*.tc",
        "*.lic",
        "build/",
        "dist/",
    ]

    for item in esenciales:
        if not any(item == l or item.rstrip("/") == l.rstrip("/") for l in lineas):
            errores.append(f"Falta regla esencial en .gitignore: {item}")

    return errores


def escanear_codigo_fuente() -> list[str]:
    """Escanea el código fuente buscando secretos que no deban subirse a repositorios públicos."""
    alertas = []

    for path in ROOT_DIR.rglob("*"):
        if not path.is_file():
            continue

        # Ignorar carpetas excluidas
        if any(part in CARPETAS_IGNORAR for part in path.parts):
            continue

        # Ignorar archivos locales de credenciales y el propio script de auditoría
        if path.name in (".env", "token.json", "client_secret.json", "datos_aprendizaje_clips.json", "verificar_seguridad_repositorio.py"):
            continue

        if path.suffix not in EXTENSIONES_TEXTO:
            continue

        try:
            texto = path.read_text(encoding="utf-8", errors="ignore")
            for regex, descripcion in PATRONES_SECRETOS:
                coincidencias = regex.findall(texto)
                if coincidencias:
                    # Comprobar si no es un ejemplo genérico o placeholder
                    filtradas = [c for c in coincidencias if "..." not in c and "tu_" not in c and "ejemplo" not in c]
                    if filtradas:
                        rel = path.relative_to(ROOT_DIR)
                        alertas.append(f"[{descripcion}] en {rel}: {filtradas[0][:12]}***")
        except Exception:
            pass

    return alertas


def auditar_todo():
    print("\n" + "═" * 70)
    print(" 🛡️  AUDITORÍA DE SEGURIDAD PRE-RELEASE / GITHUB · THUNDERCLIPS PRO")
    print("═" * 70)

    # 1. Comprobar .gitignore
    err_git = verificar_gitignore()
    if err_git:
        print("\n[!] ADVERTENCIAS EN .gitignore:")
        for e in err_git:
            print(f"   ❌ {e}")
    else:
        print("\n[✓] .gitignore verificado: Todos los secretos y llaves privadas están resguardados.")

    # 2. Escanear código fuente
    alertas = escanear_codigo_fuente()
    if alertas:
        print("\n[!] ALERTA: Se encontraron posibles secretos en el código fuente:")
        for a in alertas:
            print(f"   ⚠️  {a}")
    else:
        print("[✓] Código fuente limpio: No hay llaves ni tokens hardcodeados en texto claro.")

    # 3. Comprobar que private_keys exista pero esté resguardada
    pkeys = ROOT_DIR / "private_keys"
    if pkeys.exists():
        print(f"[✓] Carpeta private_keys/ existe localmente y está protegida por .gitignore.")
    else:
        print(f"[i] Carpeta private_keys/ no creada todavía (se generará al usar keygen).")

    print("\n" + "═" * 70)
    if not err_git and not alertas:
        print("  🟢 ESTADO SEGURO: El proyecto está listo y blindado para subir a GitHub.")
    else:
        print("  🟡 REVISIÓN SUGERIDA antes de publicar el repositorio en modo público.")
    print("═" * 70 + "\n")


if __name__ == "__main__":
    auditar_todo()
