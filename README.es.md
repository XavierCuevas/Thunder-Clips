<div align="center">

# ⚡ ThunderClips

### Estudio Open-Source de Clips Virales con IA y Editor Manual 9:16 para Windows
**Pega un enlace o un directo en vivo. Obtén clips verticales 9:16 con subtítulos karaoke — 100% gratis, local y sin cuentas.**

**[🇺🇸 English](README.md)** · **[🇪🇸 Español](README.es.md)**

[![GitHub Stars](https://img.shields.io/github/stars/XavierCuevas/Thunder-Clips?style=for-the-badge&color=eab308)](https://github.com/XavierCuevas/Thunder-Clips/stargazers)
[![Versión](https://img.shields.io/badge/versi%C3%B3n-v0.4.6-7c3aed?style=for-the-badge)](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)
[![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011%20(64--bit)-0ea5e9?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)
[![Bilingüe](https://img.shields.io/badge/Idiomas-Espa%C3%B1ol%20%7C%20English-10b981?style=for-the-badge)](README.md)
[![Licencia: MIT](https://img.shields.io/badge/Licencia-MIT-f59e0b?style=for-the-badge)](LICENSE)

<br>

[![Descargar Instalador Windows](https://img.shields.io/badge/Descargar%20Instalador%20Windows-v0.4.6%20.exe-10b981?style=for-the-badge&logo=windows)](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)
&nbsp;
[![Apóyame en Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

*La alternativa gratuita, local y de código abierto a **OpusClip**, **Vizard.ai**, **Klap** y **CapCut Pro** — creada y compartida por **[Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)**.*

<br>

<img src="docs/screenshots/live-matrix.jpg" alt="ThunderClips · Estudio de Clips con IA y Matriz de Directos" width="100%" />

</div>

---

## 📸 Interfaz y Clips 9:16 Reales

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/clips-gallery.jpg" alt="Clips 9:16 generados con Gamer Split y Subtítulos Karaoke" width="100%" /><br>
      <strong>Clips 9:16 Generados · Gamer Split, Ganchos y Subtítulos Karaoke</strong>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/live-capture.jpg" alt="Captura de Directos en Vivo en Kick/Twitch/YouTube/TikTok" width="100%" /><br>
      <strong>Captura de Directos en Vivo · Clip Fuego 🔥 y Telemetría</strong>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/screenshots/video-slots.jpg" alt="Clipeador Multi-Slot de Vídeos con Colas" width="82%" /><br>
      <strong>Clipeador Automático Multi-Slot con Colas Independientes</strong>
    </td>
  </tr>
</table>

---

## 🎯 ¿Por qué ThunderClips?

La mayoría de clippers con IA (**OpusClip, Vizard, Klap, Munch**) cobran **$15–$50+/mes**, te obligan a subir tus vídeos a la nube, limitan minutos y ponen marcas de agua.

**ThunderClips** corre **100% en tu propio PC con Windows**, sin cuentas, sin suscripciones y sin marcas de agua forzadas:

- **🖥️ Instalador `.exe` en 1 clic (Python + FFmpeg incluidos):** Sin Docker, sin consola ni configuraciones complejas.
- **📡 Directos en Vivo en Tiempo Real + DVR Circular:** Clipea **Twitch, Kick, YouTube Live y TikTok** *mientras están en directo* con bloques continuos, **Clip Fuego 🔥** al instante y **DVR circular de 15–60 min** dentro del Editor Manual.
- **✂️ Editor Manual Completo Integrado (100% Offline, sin API Key):** Estilo CapCut + LosslessCut — visor 16:9 + teléfono 9:16 en vivo, **Zonas Seguras**, doble caja **Cámara + Juego**, **Bucle A➔B**, **Deshacer/Rehacer (`Ctrl+Z`/`Ctrl+Y`)**, detección de silencios/escenas y **Corte Rápido <1s sin pérdida**.
- **🌍 Bilingüe Nativo (`ES` y `EN`):** Cambio instantáneo **Español ↔ Inglés** en la barra lateral, Configuración y tutorial guiado de 14 pasos — además de **700+ jergas integradas** separadas por idioma (**10 países de habla hispana + Inglés US/UK de gaming y streaming**).
- **🔒 100% Privado y Open Source (MIT):** Tus vídeos, proyectos y claves nunca salen de tu PC.

---

## 🔑 API Gratuita de Google Gemini ($0.00 · Sin Tarjeta)

ThunderClips usa **tu propia clave gratuita de Google Gemini** para detectar momentos virales, ganchos y corrección opcional de subtítulos, mientras **Faster-Whisper** transcribe 100% offline en tu equipo:

1. Entra a **[aistudio.google.com/apikey](https://aistudio.google.com/apikey)** con tu cuenta de Google.
2. Pulsa **"Create API Key"** (plan gratuito de hasta ~1,500 solicitudes/día sin tarjeta de crédito).
3. Abre **ThunderClips → Configuración → API Key de Google Gemini**, pégala y guarda.

> **¿No quieres usar API Key?** El **Editor Manual** completo (encuadre 9:16, subtítulos karaoke con Whisper local, corte rápido 1s y DVR en vivo) funciona **100% gratis y offline sin Gemini**.

---

## 🚀 Descarga e Instalación

### Opción 1 — Instalador de Windows *(Recomendado · No requiere Python)*
Descarga **`ThunderClips_Setup_v0.4.6.exe`** desde **[Releases](https://github.com/XavierCuevas/Thunder-Clips/releases/latest)** y ejecútalo en Windows 10/11 (64-bit).

### Opción 2 — Ejecutar desde código fuente *(Python 3.10+)*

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

## 🐛 Feedback, Reporte de Bugs y Contacto

La app incluye un botón **Feedback / Bugs** directo en la barra lateral para reportar errores o sugerir mejoras:

- 🐛 **GitHub Issues:** [Reportar Bug o Sugerencia](https://github.com/XavierCuevas/Thunder-Clips/issues/new/choose)
- 📧 **Correo:** `xaviercuevas071@gmail.com`
- 👤 **Autor:** [Xavi6709 (XavierCuevas)](https://github.com/XavierCuevas)

---

## ⭐ Apoya el Proyecto

Si **ThunderClips** te ahorra tiempo o suscripciones:
1. **Regálale una ⭐ Star** en GitHub para que llegue a más creadores.
2. Compártelo con streamers, podcasters o editores.
3. Si quieres invitarme un café en Ko-fi:

<div align="center">

[![Apóyame en Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/xavi6709)

</div>
