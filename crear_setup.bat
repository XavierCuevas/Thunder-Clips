@echo off
title ThunderClips · Generador de Instalador
cd /d "%~dp0"

echo =======================================================
echo     ThunderClips · Asistente de Empaquetado Setup
echo =======================================================
echo.

if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" installer\build_installer.py
) else (
    python installer\build_installer.py
)

echo.
echo Presione cualquier tecla para salir...
pause >nul
