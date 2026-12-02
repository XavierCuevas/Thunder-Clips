<div align="center">

# ⚡ ThunderClips
### Free & Open-Source AI Viral Clip Studio for Windows
*The local-first, 100% free open-source alternative to OpusClip, Vizard, Klap, CapCut & LosslessCut*

[![Version](https://img.shields.io/badge/version-v0.4.6-7c3aed?style=for-the-badge)](https://github.com/XavierCuevas/Thunde-Clips)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0ea5e9?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunde-Clips)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Languages](https://img.shields.io/badge/UI-ES%20%7C%20EN-10b981?style=for-the-badge)](https://github.com/XavierCuevas/Thunde-Clips)
[![License: MIT](https://img.shields.io/badge/license-MIT-f59e0b?style=for-the-badge)](LICENSE)

[![Download Windows Installer](https://img.shields.io/badge/Download%20Windows%20Installer-v0.4.6%20.exe-10b981?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunde-Clips/releases/latest)
[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

**Turn long videos and live streams into vertical 9:16 clips for TikTok, Reels & YouTube Shorts — 100% free, local-first, no accounts, no subscriptions, no forced watermarks.**  
*Convierte vídeos largos y directos en clips verticales 9:16 para TikTok, Reels y YouTube Shorts — 100% gratis, local, sin cuentas, sin suscripciones ni marcas de agua forzadas.*

Created & open-sourced by **[Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)** · Contact: `xaviercuevas071@gmail.com`

</div>

---

## 💡 About ThunderClips / Acerca de ThunderClips

Most AI clipping tools like **OpusClip**, **Vizard.ai**, **Klap**, or **Munch** charge monthly subscriptions, limit export minutes, require cloud uploads, and lock exports behind accounts or watermarks.

**ThunderClips** brings that entire workflow directly to your own Windows PC — **completely free and open source**:
- 🔒 **100% Local & Private:** Your videos, projects, and API keys never leave your computer.
- 💸 **Zero Subscriptions:** No accounts, no logins, no paywalls, and no credit limits.
- 🧠 **Powered by Google Gemini (Free Tier) + Local Faster-Whisper:** You plug in your own **free Google Gemini API key** (no credit card required), while audio transcription runs 100% offline on your CPU/GPU.
- ✂️ **Built-in Manual Clip Editor (CapCut + LosslessCut style):** Even **without** any API key, you get a complete manual vertical editor with 1s lossless cuts, live 9:16 phone preview, karaoke subtitles, and live DVR.

### How does ThunderClips compare?

| Feature | **ThunderClips (Open Source)** | Paid Cloud Clippers *(OpusClip, Vizard, Klap)* |
|---|:---:|:---:|
| **Price** | **100% Free ($0)** | $15 – $50+ / month |
| **Account / Login required** | **No** | Yes |
| **Runs locally on your PC** | **Yes (100% local)** | Cloud upload required |
| **AI Viral Clipping + Karaoke Subs** | **Yes (Free Gemini API + Local Whisper)** | Paid minutes/credits |
| **Manual Editor + 1s Lossless Cut** | **Yes (100% offline, no key needed)** | Limited / Paid |
| **Live Streams Capture (Twitch/Kick/YT/TikTok)** | **Yes (Real-time + DVR)** | Usually VOD only |
| **Forced Watermark** | **None** | Yes on free plans |
| **Source Code Inspectable** | **100% Open Source (MIT)** | Closed source |

---

## 🔑 Free Google Gemini API Setup (0 Cost · No Credit Card)

ThunderClips uses **Google Gemini** for AI viral moment detection, hook titles, and optional subtitle spell-checking — and **Google AI Studio gives you a generous free tier with NO credit card required**:

1. Go to **[aistudio.google.com/apikey](https://aistudio.google.com/apikey)** and sign in with your Google account.
2. Click **"Create API Key"** (free tier includes up to ~1,500 requests/day at `$0.00`).
3. Open **ThunderClips → Settings → Google Gemini API Key**, paste your key, and click **Save**.
4. Your key is stored **locally in your own `.env` file** — never sent anywhere except directly to Google's API.

> **Tip:** Don't want to use any API key? The **Manual Clip Editor** (trimming, 9:16 framing, active speaker / gamer split, local Whisper karaoke subtitles, 1s lossless cuts, and Live DVR) works **100% offline without Gemini**!

---

## ✨ Key Features / Características Principales

| Module / Módulo | Description / Descripción |
|---|---|
| 🎬 **AI Video Clipper** | Paste a YouTube, Twitch VOD, Kick, or TikTok link (or open a local MP4/MKV/MOV). Transcribes locally with **Faster-Whisper** and finds the best hooks & viral moments with **Google Gemini**. |
| ✂️ **Manual Clip Editor** | 100% free CapCut-style studio (no API key needed): choose download quality before starting, 16:9 framing + live 9:16 phone preview, dual **Camera + Game** boxes, **Safe Zones**, **Loop A➔B**, **Undo/Redo**, **1s Lossless Cut**, **Karaoke Subtitles**, and **Live DVR** recording. |
| 📡 **Live Streams Matrix** | Monitor and clip live streams in real time (**Twitch, Kick, YouTube Live, TikTok**) in continuous chunks + instant **Fire Clip** capture. |
| 💬 **Smart Subtitles (ES / EN)** | Local **Faster-Whisper** word-level timestamps, animated `.ass` karaoke templates (*Hormozi, MrBeast, Minimal, Urban Neon*), plus **700+ ES & EN slang terms** (US, UK, LatAm, Spain) and optional Gemini AI refinement. |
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

## 🚀 Download & Installation / Descarga e Instalación

### Option 1: Windows Installer (Recommended — No Python required)
Download **`ThunderClips_Setup_v0.4.6.exe`** from **[Releases](https://github.com/XavierCuevas/Thunde-Clips/releases/latest)** and run it on Windows 10/11 (64-bit).

### Option 2: Run from Source (Python 3.10+)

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

### 📦 Build Windows `.exe` Installer / 🧪 Run Tests

```powershell
# Run full headless test suite (53 tests)
.\venv\Scripts\python.exe test_headless_app.py

# Build standalone Windows Setup .exe
$env:TC_OUTPUT_TAG="v0.4.6"
.\venv\Scripts\python.exe installer\build_installer.py
```

---

## 🐛 Feedback, Bug Reports & Contact / Feedback y Contacto

Found a bug or have an idea for a new feature? You can report it directly from the **Feedback / Bugs** button inside the app, or reach out here:

- 🐛 **GitHub Issues:** [Open a Bug Report or Feature Request](https://github.com/XavierCuevas/Thunde-Clips/issues/new/choose)
- 📧 **Email:** `xaviercuevas071@gmail.com`
- 💻 **Author:** [Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)

---

## ☕ Support the Project / Apoya el Proyecto

ThunderClips is shared completely for **free** by **[Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)**.  
If this tool saves you hours of editing or replaces a paid monthly subscription, consider buying me a coffee on Ko-fi!  
*Si esta herramienta te ahorra horas de edición o te ahorra una suscripción mensual, ¡puedes invitarme un café en Ko-fi!*

<div align="center">

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

</div>

---

## 📄 License

Distributed under the **MIT License**. See [LICENSE](LICENSE) for more information.
