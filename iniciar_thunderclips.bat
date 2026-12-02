@echo off
title ThunderClips · AI Clip Studio
cd /d "%~dp0"

echo ===================================================
echo        ThunderClips · AI Clip Studio
echo ===================================================

REM Lanzar exclusivamente una ventana de ThunderClips sin abrir navegadores externos
if exist "venv\Scripts\python.exe" (
    start "" "venv\Scripts\python.exe" web_app.py
) else (
    start "" python web_app.py
)

exit
