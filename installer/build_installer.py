"""Script automatizado de construcción y empaquetado para distribución de ThunderClips.
Genera el paquete ejecutable y el instalador Setup de Windows listo para enviar a clientes.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

ROOT_DIR = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT_DIR / "dist"
BUILD_DIR = ROOT_DIR / "build"
VERSION = "0.4.6"
OUTPUT_TAG = (os.environ.get("TC_OUTPUT_TAG") or f"v{VERSION}").strip()
OUTPUT_DIR = ROOT_DIR / "installer_output" / "versiones" / OUTPUT_TAG
SPEC_FILE = ROOT_DIR / "installer" / "thunderclips.spec"
INNO_FILE = ROOT_DIR / "installer" / "setup_inno.iss"


def log(msg: str):
    print(f"[ThunderClips Builder] {msg}")


def asegurar_binarios_ffmpeg():
    """Verifica que ffmpeg.exe y ffprobe.exe estén presentes en bin/."""
    bin_dir = ROOT_DIR / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = bin_dir / "ffmpeg.exe"
    ffprobe_exe = bin_dir / "ffprobe.exe"

    if not ffmpeg_exe.exists() or not ffprobe_exe.exists():
        log("Buscando FFmpeg en el sistema...")
        # Buscar en C:\ffmpeg
        c_ffmpeg = Path("C:/ffmpeg")
        if c_ffmpeg.exists():
            for f in c_ffmpeg.rglob("ffmpeg.exe"):
                if f.is_file() and not ffmpeg_exe.exists():
                    shutil.copy2(f, ffmpeg_exe)
                    log(f"Copiado ffmpeg.exe desde {f}")
            for f in c_ffmpeg.rglob("ffprobe.exe"):
                if f.is_file() and not ffprobe_exe.exists():
                    shutil.copy2(f, ffprobe_exe)
                    log(f"Copiado ffprobe.exe desde {f}")

    if not ffmpeg_exe.exists() or not ffprobe_exe.exists():
        log("ADVERTENCIA: ffmpeg.exe o ffprobe.exe no encontrados en bin/. La aplicación requerirá FFmpeg en el PATH.")
    else:
        log("Binarios multimedia FFmpeg listos en bin/.")

    wv2_src = ROOT_DIR / "installer" / "MicrosoftEdgeWebView2Setup.exe"
    wv2_dst = bin_dir / "MicrosoftEdgeWebView2Setup.exe"
    if wv2_src.exists() and not wv2_dst.exists():
        shutil.copy2(wv2_src, wv2_dst)
        log("Copiado MicrosoftEdgeWebView2Setup.exe en bin/.")


def compilar_pyinstaller():
    """Ejecuta PyInstaller con el archivo spec optimizado."""
    log("Iniciando compilación PyInstaller...")
    python_exe = sys.executable

    cmd = [
        python_exe,
        "-m",
        "PyInstaller",
        str(SPEC_FILE),
        "--noconfirm",
        "--clean",
    ]

    res = subprocess.run(cmd, cwd=str(ROOT_DIR))
    if res.returncode != 0:
        log("ERROR: La compilación de PyInstaller falló.")
        sys.exit(res.returncode)

    app_dir = DIST_DIR / "ThunderClips"
    exe_file = app_dir / "ThunderClips.exe"
    if not exe_file.exists():
        log(f"ERROR: No se encontró el ejecutable compilado en {exe_file}")
        sys.exit(1)

    # Asegurar copia de assets estáticos y binarios si el recolector omitió alguno
    web_dest = app_dir / "web"
    if not web_dest.exists() or not (web_dest / "index.html").exists():
        shutil.copytree(ROOT_DIR / "web", web_dest, dirs_exist_ok=True)
        log("Copiada carpeta web/ al paquete.")

    bin_dest = app_dir / "bin"
    bin_dest.mkdir(parents=True, exist_ok=True)
    for exe_name in ("ffmpeg.exe", "ffprobe.exe"):
        src_bin = ROOT_DIR / "bin" / exe_name
        dst_bin = bin_dest / exe_name
        if src_bin.exists() and not dst_bin.exists():
            shutil.copy2(src_bin, dst_bin)
    log("Copiados ffmpeg.exe y ffprobe.exe a bin/ (sin duplicar en _internal ni incluir WebView2Setup).")

    # Podar caches de descubrimiento de Google API no usadas (~105 MB) manteniendo solo youtube v3, drive v3 y oauth2 v2
    docs_dir = app_dir / "_internal" / "googleapiclient" / "discovery_cache" / "documents"
    if docs_dir.exists():
        keep_docs = {"drive.v3.json", "index.json", "oauth2.v2.json", "youtube.v3.json"}
        removidos = 0
        for p_doc in docs_dir.iterdir():
            if p_doc.is_file() and p_doc.name not in keep_docs:
                try:
                    p_doc.unlink()
                    removidos += 1
                except Exception:
                    pass
        if removidos:
            log(f"Podados {removidos} esquemas discovery_cache sin uso (conservando YouTube/Drive/OAuth2).")

    assets_dest = app_dir / "assets"
    if not assets_dest.exists():
        shutil.copytree(ROOT_DIR / "assets", assets_dest, dirs_exist_ok=True)
        log("Copiada carpeta assets/ al paquete.")

    version_dest = app_dir / "version.json"
    if (ROOT_DIR / "version.json").exists():
        shutil.copy2(ROOT_DIR / "version.json", version_dest)

    yunet_src = ROOT_DIR / "face_detection_yunet_2023mar.onnx"
    yunet_dest = app_dir / "face_detection_yunet_2023mar.onnx"
    if yunet_src.exists() and not yunet_dest.exists():
        shutil.copy2(yunet_src, yunet_dest)
        log("Copiado modelo YuNet al paquete.")

    # Generar .env limpio para cliente (solo URL/Anon Key de Supabase y defaults seguros, sin secretos del admin)
    env_cliente = app_dir / ".env"
    if not env_cliente.exists():
        supa_url = ""
        supa_key = ""
        req_aprob = "true"
        host_env = ROOT_DIR / ".env"
        if host_env.exists():
            for linea in host_env.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "=" not in linea or linea.strip().startswith("#"):
                    continue
                k, v = linea.split("=", 1)
                k = k.strip()
                v = v.strip()
                if k == "SUPABASE_URL":
                    supa_url = v
                elif k == "SUPABASE_KEY":
                    supa_key = v
                elif k == "REQUERIR_APROBACION_ADMIN":
                    req_aprob = v or "true"
        lineas_env = [
            "# ThunderClips Client Config (v" + VERSION + ")",
            f"SUPABASE_URL={supa_url}",
            f"SUPABASE_KEY={supa_key}",
            f"REQUERIR_APROBACION_ADMIN={req_aprob}",
            "GEMINI_API_KEY=",
            "GEMINI_MODEL=gemini-2.5-flash",
            "WHISPER_MODEL=base",
            "WHISPER_COMPUTE=int8",
            "PERFIL_HARDWARE=auto",
            "MAX_HILOS_FFMPEG=0",
            "ZT_LANG=es",
            "ZT_WORK_DIR=workspace",
            "LIMPIAR_TEMPORALES=True",
        ]
        env_cliente.write_text("\n".join(lineas_env) + "\n", encoding="utf-8")
        log("Generado .env limpio para cliente en el paquete (sin secretos privados).")

    log(f"Compilación exitosa: {exe_file}")
    return app_dir


def buscar_inno_setup() -> Path | None:
    """Busca el compilador de Inno Setup (ISCC.exe) en rutas comunes."""
    rutas = [
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path("C:/Inno Setup 6/ISCC.exe"),
    ]
    for r in rutas:
        if r.exists():
            return r
    # Comprobar en PATH
    which_iscc = shutil.which("iscc") or shutil.which("ISCC.exe")
    if which_iscc:
        return Path(which_iscc)
    return None


def compilar_inno_setup(iscc_path: Path):
    """Compila el instalador oficial con Inno Setup."""
    log(f"Compilando instalador oficial con Inno Setup ({iscc_path})...")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [str(iscc_path), f"/O{OUTPUT_DIR}", f"/FThunderClips_Setup_{OUTPUT_TAG}", str(INNO_FILE)]
    res = subprocess.run(cmd, cwd=str(ROOT_DIR / "installer"))
    if res.returncode == 0:
        setup_exe = OUTPUT_DIR / f"ThunderClips_Setup_{OUTPUT_TAG}.exe"
        log(f"¡INSTALADOR CREADO CON ÉXITO! -> {setup_exe}")
        return setup_exe
    else:
        log("Fallo al compilar con Inno Setup.")
        return None


def crear_instalador_autonomo_powershell(app_dir: Path):
    """Crea un instalador GUI nativo de Windows (Setup.bat / PowerShell GUI) listo para distribución."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = OUTPUT_DIR / f"ThunderClips_v{VERSION}_Release.zip"
    log(f"Empaquetando archivo de distribución en {zip_path}...")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for file in app_dir.rglob("*"):
            if file.is_file():
                rel_path = file.relative_to(app_dir)
                z.write(file, arcname=str(rel_path))

    log(f"Paquete ZIP portable creado: {zip_path}")

    # Crear script instalador automático para el cliente final
    setup_bat = OUTPUT_DIR / "Instalar_ThunderClips.bat"
    zip_name = f"ThunderClips_v{VERSION}_Release.zip"
    ps_installer = f"""@echo off
title Instalador de ThunderClips v{VERSION} · AI Clip Studio
cd /d "%~dp0"

echo =======================================================
echo       ThunderClips v{VERSION} · Asistente de Instalacion
echo =======================================================
echo.
echo Instalando ThunderClips en su computadora...

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$dest = Join-Path $env:LOCALAPPDATA 'Programs\\ThunderClips';" ^
    "if (!(Test-Path $dest)) {{ New-Item -ItemType Directory -Path $dest -Force | Out-Null }};" ^
    "Write-Host 'Extrayendo archivos del sistema...' -ForegroundColor Cyan;" ^
    "$zip = Join-Path $PSScriptRoot '{zip_name}';" ^
    "Expand-Archive -Path $zip -DestinationPath $dest -Force;" ^
    "$exe = Join-Path $dest 'ThunderClips.exe';" ^
    "$ico = Join-Path $dest 'assets\\icon.ico';" ^
    "$wsh = New-Object -ComObject WScript.Shell;" ^
    "$dShortcut = Join-Path ([Environment]::GetFolderPath('Desktop')) 'ThunderClips.lnk';" ^
    "$sc = $wsh.CreateShortcut($dShortcut);" ^
    "$sc.TargetPath = $exe;" ^
    "$sc.WorkingDirectory = $dest;" ^
    "if (Test-Path $ico) {{ $sc.IconLocation = $ico }};" ^
    "$sc.Save();" ^
    "$pShortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'ThunderClips.lnk';" ^
    "$sc2 = $wsh.CreateShortcut($pShortcut);" ^
    "$sc2.TargetPath = $exe;" ^
    "$sc2.WorkingDirectory = $dest;" ^
    "if (Test-Path $ico) {{ $sc2.IconLocation = $ico }};" ^
    "$sc2.Save();" ^
    "Write-Host 'Instalacion completada con exito!' -ForegroundColor Green;" ^
    "Start-Process -FilePath $exe;"

echo.
echo =======================================================
echo       Listo! Acceso directo creado en el Escritorio.
echo =======================================================
timeout /t 3 >nul
exit
"""
    setup_bat.write_text(ps_installer, encoding="latin-1")
    log(f"Asistente instalador generado: {setup_bat}")


def compilar_instalador_nativo_exe(zip_path: Path) -> Path | None:
    """Compila un instalador GUI nativo de Windows (ThunderClips_Setup_v1.0.0.exe) autónomo con csc.exe."""
    csc_path = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    if not csc_path.exists():
        csc_path = Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe")

    if not csc_path.exists():
        log("Compilador csc.exe no encontrado para empaquetado directo.")
        return None

    cs_file = ROOT_DIR / "installer" / "SetupForm.cs"
    if not cs_file.exists():
        log("SetupForm.cs no encontrado.")
        return None

    output_exe = OUTPUT_DIR / f"ThunderClips_Setup_{OUTPUT_TAG}.exe"
    icon_file = ROOT_DIR / "assets" / "icon.ico"
    icon_png = ROOT_DIR / "assets" / "icon.png"
    wv2_setup = ROOT_DIR / "installer" / "MicrosoftEdgeWebView2Setup.exe"

    log(f"Compilando ejecutable único de instalación con csc.exe -> {output_exe}...")
    cmd = [
        str(csc_path),
        "/target:winexe",
        f"/out:{output_exe}",
        f"/win32icon:{icon_file}",
        f"/resource:{zip_path},ThunderClipsPayload",
    ]
    if icon_png.exists():
        cmd.append(f"/resource:{icon_png},ThunderClipsIcon")
    if wv2_setup.exists():
        cmd.append(f"/resource:{wv2_setup},WebView2Bootstrapper")
    wpf_dir = csc_path.parent / "WPF"
    cmd += [
        "/reference:System.dll,System.Core.dll,System.Drawing.dll,System.IO.Compression.dll,System.IO.Compression.FileSystem.dll,System.Xaml.dll,Microsoft.CSharp.dll",
        f"/reference:{wpf_dir / 'WindowsBase.dll'}",
        f"/reference:{wpf_dir / 'PresentationCore.dll'}",
        f"/reference:{wpf_dir / 'PresentationFramework.dll'}",
        str(cs_file),
    ]

    res = subprocess.run(cmd, cwd=str(ROOT_DIR))
    if res.returncode == 0 and output_exe.exists():
        log(f"¡INSTALADOR .EXE AUTÓNOMO GENERADO CON ÉXITO! ({output_exe.stat().st_size // (1024*1024)} MB)")
        return output_exe
    else:
        log("Fallo al compilar con csc.exe.")
        return None


def main():
    log("=== GENERADOR DE INSTALADOR THUNDERCLIPS ===")
    asegurar_binarios_ffmpeg()
    app_dir = compilar_pyinstaller()

    iscc = buscar_inno_setup()
    if iscc:
        compilar_inno_setup(iscc)
    else:
        log("Inno Setup no detectado en el sistema. Generando paquete autónomo y asistente nativo...")
        crear_instalador_autonomo_powershell(app_dir)
        zip_path = OUTPUT_DIR / f"ThunderClips_v{VERSION}_Release.zip"
        if zip_path.exists():
            compilar_instalador_nativo_exe(zip_path)

    log("=== PROCESO COMPLETADO ===")
    log(f"Revisa los archivos de distribución en: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
