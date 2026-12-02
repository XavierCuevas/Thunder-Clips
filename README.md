<div align="center">

# ⚡ ThunderClips
### Free & Open-Source AI Viral Clip Studio for Windows

[![Version](https://img.shields.io/badge/version-v0.4.6-7c3aed?style=for-the-badge)](https://github.com/XavierCuevas/Thunde-Clips)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0ea5e9?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunde-Clips)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Languages](https://img.shields.io/badge/UI-ES%20%7C%20EN-10b981?style=for-the-badge)](https://github.com/XavierCuevas/Thunde-Clips)
[![License: MIT](https://img.shields.io/badge/license-MIT-f59e0b?style=for-the-badge)](LICENSE)

[![Download Windows Installer](https://img.shields.io/badge/Download%20Windows%20Installer-v0.4.6%20.exe-10b981?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunde-Clips/releases/latest)
[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

**Turn long videos and live streams into vertical 9:16 clips for TikTok, Reels & YouTube Shorts — 100% free, local-first, no accounts, no licenses.**  
*Convierte vídeos largos y directos en clips verticales 9:16 para TikTok, Reels y YouTube Shorts — 100% gratis, local, sin cuentas ni licencias.*

Created & shared by **[Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)**

</div>

---

## ✨ Key Features / Características Principales

| Module / Módulo | Description / Descripción |
|---|---|
| 🎬 **AI Video Clipper** | Paste a YouTube, Twitch VOD, Kick, or TikTok link (or open a local MP4/MKV/MOV). Transcribes locally with **Faster-Whisper** and finds the best hooks & viral moments with your own free **Google Gemini API Key**. |
| ✂️ **Manual Clip Editor** | 100% free CapCut-style studio (no API key needed): 16:9 framing + live 9:16 phone preview, dual **Camera + Game** boxes, **Safe Zones**, **Loop A➔B**, **Undo/Redo**, **1s Lossless Cut**, **Karaoke Subtitles**, and **Live DVR** recording. |
| 📡 **Live Streams Matrix** | Monitor and clip live streams in real time (**Twitch, Kick, YouTube Live, TikTok**) in continuous chunks + instant **Fire Clip** capture. |
| 💬 **Smart Subtitles (ES / EN)** | Local **Faster-Whisper** word-level timestamps, animated `.ass` karaoke templates (*Hormozi, MrBeast, Minimal, Urban Neon*), plus **700+ ES & EN slang terms** (US, UK, LatAm, Spain) and optional Gemini AI spell-check. |
| 🌍 **Bilingual UI (ES / EN)** | Instant **Spanish ↔ English** toggle in the left sidebar, Settings, and inside the interactive 14-step guided tour. |
| 💾 **Storage & Safe Cleanup** | Visual disk breakdown separating raw downloads, temporary caches, and finished 9:16 clips—purge gigabytes safely without touching exported clips. |

---

## ⌨️ Manual Editor Shortcuts / Atajos del Editor Manual

| Shortcut | Action | Acción |
|---|---|---|
| `Space` | Play / Pause | Reproducir / Pausar |
| `I` / `O` | Set Point A (Start) / Point B (End) | Fijar Punto A (Inicio) / Punto B (Fin) |
| `K` | Add `[A ➔ B]` clip to project | Añadir clip `[A ➔ B]` al proyecto |
| `S` | Split selected clip at playhead | Dividir clip seleccionado en el cursor |
| `M` | Drop Hype marker / Pin | Clavar pin / marcador Hype |
| `J` / `L` | Seek `-2s` / `+2s` | Retroceder `-2s` / Avanzar `+2s` |
| `←` / `→` | Seek `-1s` / `+1s` (`Shift` = `±0.1s`) | Mover `-1s` / `+1s` (`Shift` = `±0.1s`) |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo clip edits | Deshacer / Rehacer cambios en clips |
| `Ctrl+S` | Save project | Guardar proyecto |
| `Delete` | Delete selected clip | Eliminar clip seleccionado |
| `Ctrl+B` | Toggle left sidebar | Ocultar / Mostrar barra lateral |

---

## 📋 Requirements / Requisitos

1. **Windows 10 / 11 (64-bit)** (Edge WebView2 runtime, included on Windows 10/11).
2. **Python 3.10+** (tested on Python 3.12).
3. **FFmpeg & FFprobe** available in `PATH` or inside `bin/`.
4. **Google Gemini API Key** *(optional — free tier, no credit card)* from [Google AI Studio](https://aistudio.google.com/apikey).
   - *Note:* The **Manual Clip Editor** works 100% offline/free without any Gemini API key.

---

## 🚀 Quick Start / Instalación Rápida

```powershell
# 1. Clone the repository / Clona el repositorio
git clone https://github.com/XavierCuevas/Thunde-Clips.git
cd Thunde-Clips

# 2. Create and activate virtual environment / Crea y activa el entorno virtual
python -m venv venv
.\venv\Scripts\Activate.ps1

# 3. Install dependencies / Instala las dependencias
pip install -r requirements.txt

# 4. Create local environment file / Crea tu .env local
Copy-Item .env.example .env

# 5. Launch ThunderClips / Inicia ThunderClips
python web_app.py
```

### 📦 Build Windows `.exe` Installer (Optional)

```powershell
$env:TC_OUTPUT_TAG="v0.4.6"
.\venv\Scripts\python.exe installer\build_installer.py
```

### 🧪 Run Headless Test Suite

```powershell
.\venv\Scripts\python.exe test_headless_app.py
```

---

## 🗂️ Project Structure / Estructura del Proyecto

```text
├── web_app.py              # Desktop launcher (Edge WebView2) & Bridge API
├── main.py                 # Multi-slot async pipeline controller
├── editor.py               # 9:16 framing, YuNet face tracking, ASS karaoke subtitles & FFmpeg render
├── transcriber.py          # Local Faster-Whisper transcription (CPU int8, ES / EN / Auto)
├── analyzer.py             # Google Gemini viral moment & hook detection
├── correccion.py           # Optional Gemini AI subtitle refinement (ES / EN)
├── diccionarios.py         # Bilingual slang dictionaries (ES: 10 countries + EN: US & UK)
├── downloader.py           # yt-dlp + FFmpeg ingestion with quality presets & local cache
├── live_stream_manager.py  # Continuous live-stream chunk capture & Fire Clip
├── manual_live_dvr.py      # Rolling circular DVR buffer for live manual clipping
├── library.py              # Local video & clip library database
├── storage_manager.py      # Safe disk audit & cleanup
├── hardware.py             # Automatic CPU/RAM/GPU (NVENC / QSV) profiling
├── web/
│   ├── index.html          # Main Obsidian desktop UI
│   ├── app.js              # Frontend state, timeline, 9:16 preview & controls
│   ├── i18n.js             # Instant ES / EN interface translation engine
│   └── style.css           # Obsidian studio styling
└── installer/              # PyInstaller + Windows Setup builder
```

---

## ☕ Support the Project / Apoya el Proyecto

ThunderClips is shared completely for **free** by **[Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)**.  
If this tool saves you hours of editing, consider buying me a coffee on Ko-fi!  
*Si esta herramienta te ahorra horas de edición, ¡puedes invitarme un café en Ko-fi!*

<div align="center">

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

</div>

---

## 📄 License

Distributed under the **MIT License**. See [LICENSE](LICENSE) for more information.
