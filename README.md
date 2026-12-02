<div align="center">

# ⚡ ThunderClips

### Open-Source AI Viral Clip Studio & Manual 9:16 Editor for Windows
**Drop a video link or live stream. Get vertical 9:16 clips with karaoke subtitles — 100% free, local-first, zero accounts.**

**[🇺🇸 English](README.md)** · **[🇪🇸 Español](README.es.md)**

[![GitHub Stars](https://img.shields.io/github/stars/XavierCuevas/Thunder-Clips?style=for-the-badge&color=eab308)](https://github.com/XavierCuevas/Thunder-Clips/stargazers)
[![Version](https://img.shields.io/badge/release-v0.4.6-7c3aed?style=for-the-badge)](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)
[![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011%20(64--bit)-0ea5e9?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)
[![Bilingual](https://img.shields.io/badge/Languages-English%20%7C%20Espa%C3%B1ol-10b981?style=for-the-badge)](README.es.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-f59e0b?style=for-the-badge)](LICENSE)

<br>

[![Download Windows Installer](https://img.shields.io/badge/Download%20Windows%20Installer-v0.4.6%20.exe-10b981?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)
&nbsp;
[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

*The free, local Windows alternative to **OpusClip**, **Vizard.ai**, **Klap**, and **CapCut Pro** — built & open-sourced by **[Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)**.*

<br>

<img src="docs/screenshots/live-matrix.jpg" alt="ThunderClips · AI Viral Clip Studio & Multi-Stream Matrix" width="100%" />

</div>

---

## 📸 Interface & Real 9:16 Output

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/clips-gallery.jpg" alt="Generated 9:16 Clips with Gamer Split & Karaoke Subtitles" width="100%" /><br>
      <strong>9:16 Generated Clips · Gamer Split, Hook Titles & Karaoke Subtitles</strong>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/live-capture.jpg" alt="Real-Time Live Stream Capture on Kick/Twitch/YouTube/TikTok" width="100%" /><br>
      <strong>Real-Time Live Stream Capture · Fire Clip 🔥 & Telemetry</strong>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/screenshots/video-slots.jpg" alt="Multi-Slot Video Clipper with Queues" width="82%" /><br>
      <strong>Independent Multi-Slot AI Video Clipper & Queues</strong>
    </td>
  </tr>
</table>

---

## 🎯 Why ThunderClips?

Most AI clippers (**OpusClip, Vizard, Klap, Munch**) charge **$15–$50+/month**, force cloud uploads, cap export minutes, and lock downloads behind accounts or watermarks.

**ThunderClips** gives creators a **native Windows desktop studio** that runs **100% locally on your own hardware** with **zero subscriptions, zero logins, and zero watermarks**:

```text
  [ YouTube / Twitch / Kick / TikTok / Live / Local MP4 ]
                           │
                           ▼
   ┌───────────────────────────────────────────────────┐
   │  Local Faster-Whisper (100% Offline CPU int8)     │
   │  + Free Google Gemini API (BYOK · $0 / No Card)   │
   │  + YuNet Face Tracking & GPU Encoding (NVENC/QSV) │
   └───────────────────────────────────────────────────┘
                           │
                           ▼
  [ Ready-to-Post 9:16 Clips · Karaoke Subtitles · Manual Studio ]
```

### ⚡ What Makes ThunderClips Different

- **🖥️ 1-Click Windows `.exe` Installer (Python + FFmpeg bundled):** No Docker, no Redis, no terminal needed — install and start clipping in 30 seconds.
- **📡 True Real-Time Live Stream Clipping + Circular DVR:** Clip **Twitch, Kick, YouTube Live, and TikTok** *while the stream is live* in continuous chunks, hit **Fire Clip 🔥** to capture the last minute instantly, or use the **15–60 min rolling DVR buffer** inside the Manual Editor.
- **✂️ Full Built-In Manual Clip Editor (100% Offline, No API Key Required):** CapCut + LosslessCut workflow built right in — dual 16:9 cropper + live 9:16 phone preview, **Safe Zones** (TikTok/Reels/Shorts), drag-and-resize **Gamer (Camera + Game)** boxes, **Loop A➔B**, **Undo/Redo**, **Silence & Scene Detection**, and **<1s Lossless Cuts**.
- **🌍 First-Class Bilingual Support (`EN` & `ES`):** Instant **English ↔ Spanish** UI toggle in the sidebar, Settings, and the 14-step guided tour — plus **700+ built-in slang terms** cleanly separated by language (**English US/UK** streaming & gaming slang + **10 Spanish-speaking regions**) so Whisper and Gemini never mangle creator slang.
- **🔒 Private & Open Source (MIT):** Your videos, projects, and keys stay 100% on your PC. Inspect every line of code.

---

## ⚖️ ThunderClips vs. Paid Cloud Clippers

| Feature | **⚡ ThunderClips (MIT)** | Paid Cloud Tools *(OpusClip, Vizard, Klap)* |
|---|:---:|:---:|
| **Cost** | **100% Free ($0 forever)** | $15 – $50+ / month |
| **Account / Login / Telemetry** | **None** | Required |
| **Local Rendering (NVENC / QSV / CPU)** | **Yes — zero upload wait** | Slow cloud uploads & queues |
| **AI Auto-Clipper + Viral Hooks** | **Yes (Free Gemini API + Local Whisper)** | Credit / minute caps |
| **Manual Editor + 1s Lossless Cut** | **Yes — 100% offline, no API key** | Basic or paywalled |
| **Live Stream Capture + Circular DVR** | **Yes (Twitch, Kick, YouTube, TikTok)** | VOD / replay only |
| **Bilingual UI & Slang Engine (EN / ES)** | **Yes (700+ US/UK & LatAm/ES terms)** | Generic transcription |
| **Forced Watermark** | **Never** | Yes on free plans |

---

## 🔑 Free Google Gemini API (Zero Cost · No Credit Card)

ThunderClips uses **Bring Your Own Key (BYOK)** with **Google Gemini** for AI viral moment detection, hook titles, and optional subtitle spell-checking. Google AI Studio's free tier requires **no credit card**:

1. Visit **[aistudio.google.com/apikey](https://aistudio.google.com/apikey)** and sign in with Google.
2. Click **"Create API Key"** (free tier gives ~1,500 requests/day at `$0.00`).
3. Open **ThunderClips → Settings → Google Gemini API Key**, paste your key, and click **Save**.
4. Your key is stored **locally in your own `.env` file** and never shared with any third-party server.

> **No API Key? No problem!** The entire **Manual Clip Editor** (9:16 framing, active speaker / gamer split, local Faster-Whisper karaoke subtitles, 1s lossless cuts, and Live DVR) works **100% offline without Gemini**.

---

## 🚀 Quick Start

### Option 1 — Windows Installer *(Recommended · No Python Needed)*
1. Download **`ThunderClips_Setup_v0.4.6.exe`** from **[Latest Release](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)**.
2. Run the installer on **Windows 10 / 11 (64-bit)**.
3. Switch between **English (`EN`)** and **Español (`ES`)** anytime from the left sidebar or the guided tour.

### Option 2 — Run from Source *(Python 3.10+)*

```powershell
git clone https://github.com/XavierCuevas/Thunder-Clips.git
cd Thunder-Clips
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python web_app.py
```

---

## ⌨️ Manual Editor Shortcuts

| Shortcut | Action |
|---|---|
| `Space` | Play / Pause |
| `I` / `O` | Set Start (`Point A`) / End (`Point B`) |
| `K` | Add `[A ➔ B]` clip to project |
| `S` | Split selected clip at playhead |
| `M` | Drop Hype marker / Pin |
| `J` / `L` | Seek `-2s` / `+2s` |
| `←` / `→` | Seek `-1s` / `+1s` (`Shift` = `±0.1s`) |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo clip edits |
| `Ctrl+S` | Save project |
| `Delete` | Delete selected clip |
| `Ctrl+B` | Toggle sidebar |

---

<details>
<summary><strong>🗂️ Project Architecture, Tests & Building the Installer</strong></summary>

```text
├── web_app.py              # Desktop launcher (Edge WebView2) & Bridge API
├── main.py                 # Multi-slot async pipeline controller
├── editor.py               # 9:16 framing, YuNet face tracking, ASS karaoke & FFmpeg render
├── transcriber.py          # Local Faster-Whisper (CPU int8, EN / ES / Auto)
├── analyzer.py             # Google Gemini viral moment & hook detection
├── correccion.py           # Optional Gemini AI subtitle spell-check (EN / ES)
├── diccionarios.py         # 700+ slang terms (EN: US & UK + ES: 10 countries)
├── downloader.py           # yt-dlp + FFmpeg ingestion with quality presets & cache
├── live_stream_manager.py  # Continuous live-stream chunk capture & Fire Clip
├── manual_live_dvr.py      # Rolling circular DVR buffer for live manual clipping
├── library.py              # Local video & clip library database
├── storage_manager.py      # Safe disk audit & raw cache cleanup
├── hardware.py             # Automatic CPU/RAM/GPU (NVENC / QSV) profiling
├── web/                    # Obsidian UI (index.html, app.js, i18n.js, style.css)
└── installer/              # PyInstaller + standalone Windows Setup .exe builder
```

```powershell
# Run full headless test suite (53 automated tests)
.\venv\Scripts\python.exe test_headless_app.py

# Build standalone Windows Setup .exe
$env:TC_OUTPUT_TAG="v0.4.6"
.\venv\Scripts\python.exe installer\build_installer.py
```

</details>

---

## 🐛 Feedback, Bug Reports & Contact

ThunderClips includes a built-in **Feedback / Bugs** button right in the sidebar so you can report issues or suggest features in seconds:

- 🐛 **GitHub Issues:** [Report a Bug or Request a Feature](https://github.com/XavierCuevas/Thunder-Clips/issues/new/choose)
- 📧 **Email:** `xaviercuevas071@gmail.com`
- 👤 **Author:** [Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)

---

## ⭐ Support the Project

If **ThunderClips** saves you editing time or replaces a paid subscription:
1. **Give this repo a ⭐ Star** so more creators can find it!
2. Share it with a streamer, podcaster, or video editor.
3. Optionally buy me a coffee on Ko-fi:

<div align="center">

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

</div>

---

## 📄 License

Released under the **MIT License**. See [LICENSE](LICENSE) for details.
