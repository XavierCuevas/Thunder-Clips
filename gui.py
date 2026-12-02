"""GUI de ThunderClips (CustomTkinter) con identidad propia: tipografía Poppins, iconos Phosphor, sidebar,
stepper de etapas, tarjetas y pestañas de configuración. Solo dibuja; la lógica vive en main.py.
Los hilos NUNCA tocan widgets: mandan eventos a una Queue y la GUI los drena con after() cada 100 ms."""
from __future__ import annotations

import io
import json
import queue
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont, ImageTk

from config import GLOSARIO_BASE

try:  # arrastrar clips fuera de la app (hacia el navegador, WhatsApp Web, etc.)
    from tkinterdnd2 import COPY, DND_FILES, TkinterDnD
    HAY_DND = True
except Exception:  # sin la librería: los botones "Copiar ruta" y "Carpeta" siguen sirviendo
    HAY_DND = False

# ───────────────────────── Paleta Premium Obsidian / Violet ─────────────────────────
BG, SIDE, CARD, CARD2, CHIP, BORDER = "#0a0d14", "#06080e", "#111622", "#161d2c", "#0d121c", "#1f2738"
ACCENT, ACCENT_H, ACCENT_SOFT, ACCENT_L = "#7c3aed", "#6d28d9", "#1e163b", "#a78bfa"
TXT, MUTED = "#f1f5f9", "#8290a5"
OK, WARN, ERR, INFO = "#10b981", "#f59e0b", "#f87171", "#38bdf8"
OK_BG, WARN_BG, ERR_BG, INFO_BG = "#06281e", "#291b05", "#2a0d12", "#0a2238"
LED = {"idle": "#475569", "busy": WARN, "ok": OK, "error": ERR}
ESTADO_TXT = {"idle": "Sin configurar", "busy": "Trabajando…", "ok": "Listo", "error": "Error"}
COLOR_LOG = {"INFO": "#cbd5e1", "WARNING": WARN, "ERROR": ERR, "DEBUG": "#64748b"}
SERVICIOS = [("ffmpeg", "Motor FFmpeg"), ("whisper", "Faster-Whisper"),
             ("gemini", "Gemini IA"), ("drive", "Google Drive")]
ETAPAS = ["Ingesta", "Transcripción", "Análisis IA", "Render 9:16", "Completado"]
ESTADO_CLIP = {"pendiente": (WARN, WARN_BG), "favorito": (OK, OK_BG), "aprobado": (INFO, INFO_BG),
               "error": (ERR, ERR_BG), "rechazado": (ERR, ERR_BG), "completado": (OK, OK_BG)}

ASSETS = Path(__file__).with_name("assets")

# Configuración comercial modular (IA, Transcripción, Edición, Almacenamiento)
PESTANAS = {
    "IA": [
        ("robot", "Gemini API", [
            ("GEMINI_API_KEY", "API Key", "secret", "", "aistudio.google.com/apikey"),
            ("GEMINI_MODEL", "Modelo", "text", "gemini-3.5-flash-lite", "Modelo activo de Google AI Studio"),
            ("CONTEXTO_VIDEO", "Contexto del vídeo", "text", "", "Quién habla, tema y tono del contenido"),
            ("PRESUPUESTO_USD", "Tope de gasto diario (USD)", "text", "3", "Límite diario estimado para control de costos"),
        ]),
        ("microphone", "Transcripción (Whisper)", [
            ("WHISPER_MODEL", "Modelo Whisper", "opt:tiny,base,small,medium", "small", "base = más rápido · small = balance ideal"),
            ("WHISPER_COMPUTE", "Precisión de cálculo", "opt:int8,int8_float16,float16,float32", "int8", "int8 es óptimo para CPU"),
            ("ZT_LANG", "Idioma del audio", "text", "", "Vacío = autodetección automática"),
        ]),
        ("chat-text", "Vocabulario y jerga", [
            ("CORREGIR_CON_GEMINI", "Corregir subtítulos con IA", "switch", "True", "Gemini escucha cada clip y afina la jerga"),
            ("GLOSARIO", "Vocabulario clave y nombres", "text", GLOSARIO_BASE, "Separados por coma"),
        ]),
    ],
    "Clips": [
        ("sliders-horizontal", "Selección de Momentos", [
            ("MIN_SCORE", "Puntuación mínima (1-10)", "text", "6.5", "Más bajo = más clips"),
            ("MAX_CLIPS", "Máximo de clips por vídeo", "text", "15", ""),
            ("ANALISIS_VENTANA_MIN", "Ventana de análisis (min)", "text", "15", "Partes del vídeo. 0 = completo"),
            ("CLIP_MIN_S", "Duración mínima (segundos)", "text", "20", ""),
            ("CLIP_MAX_S", "Duración máxima (segundos)", "text", "75", "Corta al rematar la idea"),
        ]),
        ("image", "Composición de Plano", [
            ("SPLIT_SCREEN", "Split-screen automático para 2 personas", "switch", "True", "Divide pantalla si hablan 2 personas a la vez"),
            ("HASHTAGS_FIJOS", "Hashtags fijos", "text", "", "Se agregan a todos los clips"),
        ]),
    ],
    "Edición": [
        ("paint-brush", "Marca de Agua", [
            ("WATERMARK_TEXT", "Texto de marca de agua", "text", "", "Vacío = sin marca de agua"),
            ("WATERMARK_OPACIDAD", "Opacidad (%)", "slider:10:100", "60", "Cambia de esquina periódicamente"),
        ]),
        ("chat-text", "Subtítulos Dinámicos", [
            ("TITULO_PANTALLA", "Título gancho en pantalla", "switch", "True", "Aparece en los primeros segundos del clip"),
            ("SUB_TAMANO", "Tamaño de subtítulos", "slider:50:110", "76", ""),
            ("SUB_PALABRAS", "Palabras por bloque", "opt:2,3,4", "3", ""),
            ("FUNDIDOS", "Fundidos de entrada y salida", "switch", "True", ""),
        ]),
    ],
    "Almacenamiento": [
        ("hard-drives", "Ubicaciones", [
            ("ZT_WORK_DIR", "Carpeta de trabajo", "carpeta", "workspace", "Caché, clips y biblioteca"),
            ("DRIVE_DIR", "Carpeta Google Drive local", "carpeta", "", "Drive de escritorio sincroniza los clips automáticamente"),
            ("LIMPIAR_TEMPORALES", "Borrar vídeo original tras procesar", "switch", "True", "Ahorra espacio en disco"),
        ]),
    ],
}

# ───────────────────────── Fuentes e iconos ─────────────────────────
_FUENTES = ("Segoe UI", "Segoe UI", "Segoe UI Semibold")
_ICONOS: dict[str, str] = {}
_cache_iconos: dict = {}


def cargar_recursos() -> None:
    """Registra Poppins (si no carga, usa Segoe UI) y lee el mapa de iconos Phosphor."""
    global _FUENTES, _ICONOS
    try:
        archivos = ["Poppins-Regular.ttf", "Poppins-Medium.ttf", "Poppins-SemiBold.ttf"]
        if all(ctk.FontManager.load_font(str(ASSETS / "fonts" / f)) for f in archivos):
            _FUENTES = ("Poppins", "Poppins Medium", "Poppins SemiBold")
    except Exception:
        pass
    try:
        _ICONOS = json.loads((ASSETS / "iconos.json").read_text(encoding="utf-8"))
    except Exception:
        _ICONOS = {}


def F(size: int = 13, peso: str = "normal") -> ctk.CTkFont:
    """peso: normal | medio | bold"""
    fam = {"normal": _FUENTES[0], "medio": _FUENTES[1], "bold": _FUENTES[2]}[peso]
    return ctk.CTkFont(family=fam, size=size)


def icono(nombre: str, tam: int = 18, color: str = TXT):
    """Icono Phosphor dibujado con PIL (nítido, del color que pidas). None si no hay recursos."""
    clave = (nombre, tam, color)
    if clave in _cache_iconos:
        return _cache_iconos[clave]
    glifo = _ICONOS.get(nombre)
    img = None
    if glifo:
        try:
            esc = 3  # supersampling para bordes suaves
            fuente = ImageFont.truetype(str(ASSETS / "fonts" / "Phosphor.ttf"), tam * esc)
            lienzo = Image.new("RGBA", (tam * esc, tam * esc), (0, 0, 0, 0))
            ImageDraw.Draw(lienzo).text((tam * esc / 2, tam * esc / 2), glifo, font=fuente, fill=color, anchor="mm")
            img = ctk.CTkImage(light_image=lienzo, dark_image=lienzo, size=(tam, tam))
        except Exception:
            img = None
    _cache_iconos[clave] = img
    return img


# ───────────────────────── Componentes ─────────────────────────
def tarjeta(parent, **kw):
    return ctk.CTkFrame(parent, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER, **kw)


def boton(parent, texto: str, ico: str | None, cmd, estilo: str = "suave", ancho: int = 0, alto: int = 36):
    """estilo: primario | suave | peligro | fantasma"""
    est = {"primario": dict(fg_color=ACCENT, hover_color=ACCENT_H, text_color="white", border_width=0),
           "suave": dict(fg_color=CHIP, hover_color=CARD2, text_color=TXT, border_width=1, border_color=BORDER),
           "peligro": dict(fg_color="transparent", hover_color=ERR_BG, text_color=ERR, border_width=1, border_color=ERR),
           "fantasma": dict(fg_color="transparent", hover_color=CARD2, text_color=MUTED, border_width=0)}[estilo]
    color_ico = {"primario": "#ffffff", "suave": TXT, "peligro": ERR, "fantasma": MUTED}[estilo]
    kw = dict(text=texto, command=cmd, height=alto, corner_radius=10, font=F(12, "medio"),
              image=icono(ico, 16, color_ico) if ico else None, compound="left", **est)
    if ancho:
        kw["width"] = ancho
    return ctk.CTkButton(parent, **kw)


def pill(parent, texto: str, color: str, fondo: str):
    return ctk.CTkLabel(parent, text=f" {texto} ", text_color=color, fg_color=fondo, corner_radius=9,
                        font=F(11, "medio"), height=22)


class App(ctk.CTk):
    def __init__(self, ctrl, eventos: queue.Queue):
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        super().__init__()
        cargar_recursos()
        self.dnd = False
        if HAY_DND:
            try:
                TkinterDnD._require(self)  # carga tkdnd dentro de esta ventana de CustomTkinter
                self.dnd = True
            except Exception:
                self.dnd = False
        self.ctrl, self.eventos = ctrl, eventos
        self.activo, self._on = False, False
        self.n_clips = 0
        self.title("ThunderClips · Clip Automation")
        self.geometry("1180x800")
        self.minsize(980, 660)
        self.configure(fg_color=BG)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.after(250, self._icono_ventana)

        self._img_cache, self.vista_actual = {}, None
        self._url_ult = self._url_consultada = ""
        self._url_ok = False
        self._prev_ref = None
        self._blank = ctk.CTkImage(Image.new("RGB", (4, 4), (14, 18, 26)), size=(160, 90))
        self._barra_obj = self._barra_val = 0.0
        self._etapa = -1

        self._sidebar()
        cont = ctk.CTkFrame(self, fg_color="transparent")
        cont.grid(row=0, column=1, sticky="nsew", padx=(10, 22), pady=18)
        cont.grid_columnconfigure(0, weight=1)
        cont.grid_rowconfigure(0, weight=1)
        self._cont = cont
        self._constr = {"biblioteca": self._vista_biblioteca, "config": self._vista_config}  # se crean al visitarlas
        self.campos, self._entradas, self._defectos = {}, [], {}
        self._expandidos, self._conocidos, self._limite = set(), set(), {}
        self._refresco, self._sucia = None, False
        self._ws: dict = {}  # vídeo → {firma, card, cont}: solo se reconstruye lo que cambió
        self.vistas = {"panel": self._vista_panel(cont), "biblioteca": None, "config": None,
                       "logs": self._vista_logs(cont)}
        self._instalar_menus()
        self._cargar_recientes()
        self._ir("panel")

        self.after(100, self._drenar)
        self.after(500, self._parpadeo)
        self.after(500, self._vigilar_url)
        ctrl.verificar_servicios()
        ctrl.emitir_stats()
        self.protocol("WM_DELETE_WINDOW", self._cerrar)

    def _icono_ventana(self):
        try:  # CTk pone su icono azul a los 200 ms; lo reemplazamos por el de ZeroTouch
            self.iconbitmap(str(ASSETS / "icon.ico"))
        except Exception:
            pass

    # ───────────────────────── Sidebar ─────────────────────────
    def _sidebar(self):
        s = ctk.CTkFrame(self, fg_color=SIDE, corner_radius=0, width=250)
        s.grid(row=0, column=0, sticky="nsw")
        s.grid_propagate(False)
        logo = ctk.CTkFrame(s, fg_color="transparent")
        logo.pack(fill="x", padx=18, pady=(24, 22))
        try:
            img = Image.open(ASSETS / "icon.png")
            ctk.CTkLabel(logo, text="", image=ctk.CTkImage(img, size=(38, 38))).pack(side="left")
        except Exception:
            pass
        col = ctk.CTkFrame(logo, fg_color="transparent")
        col.pack(side="left", padx=10)
        tit_fila = ctk.CTkFrame(col, fg_color="transparent")
        tit_fila.pack(anchor="w")
        ctk.CTkLabel(tit_fila, text="ThunderClips", font=F(18, "bold"), text_color=TXT).pack(side="left")
        ctk.CTkLabel(tit_fila, text=" AI ", font=F(9, "bold"), text_color=ACCENT_L, fg_color=ACCENT_SOFT,
                     corner_radius=6, height=18).pack(side="left", padx=(6, 0))
        ctk.CTkLabel(col, text="Clip Studio Automation", font=F(10), text_color=MUTED).pack(anchor="w", pady=(1, 0))

        self.nav = {}
        for clave, texto, ico in (("panel", "Panel Principal", "squares-four"),
                                  ("biblioteca", "Clips generados", "film-strip"),
                                  ("config", "Configuración", "gear-six"),
                                  ("logs", "Logs en Vivo", "terminal-window")):
            b = ctk.CTkButton(s, text=f"  {texto}", anchor="w", height=44, corner_radius=12, font=F(13, "medio"),
                              fg_color="transparent", hover_color=CARD, text_color=MUTED,
                              image=icono(ico, 19, MUTED), compound="left", command=lambda k=clave: self._ir(k))
            b.pack(fill="x", padx=14, pady=3)
            self.nav[clave] = (b, ico)

        inf = ctk.CTkFrame(s, fg_color="transparent")
        inf.pack(side="bottom", fill="x", padx=16, pady=20)
        pil = ctk.CTkFrame(inf, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
        pil.pack(fill="x")
        fila = ctk.CTkFrame(pil, fg_color="transparent")
        fila.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(fila, text="", image=icono("shield-check", 18, ACCENT_L)).pack(side="left")
        ctk.CTkLabel(fila, text=" Modo Generador", font=F(12, "bold"), text_color=TXT).pack(side="left")
        ctk.CTkLabel(pil, text="Edición y clips locales\nProcesamiento offline", font=F(10), text_color=MUTED,
                     justify="left").pack(anchor="w", padx=14, pady=(0, 12))

        fila_led = ctk.CTkFrame(inf, fg_color="transparent")
        fila_led.pack(anchor="w", padx=6, pady=(12, 0))
        self.led_hilo = ctk.CTkLabel(fila_led, text="●", font=F(18), text_color=LED["idle"])
        self.led_hilo.pack(side="left")
        self.pill = ctk.CTkLabel(fila_led, text="En espera", font=F(12, "medio"), text_color=MUTED)
        self.pill.pack(side="left", padx=6)

    def _ir(self, nombre: str):
        self.vista_actual = nombre
        for k, (b, ico) in self.nav.items():
            activo = k == nombre
            b.configure(fg_color=ACCENT_SOFT if activo else "transparent", text_color=ACCENT_L if activo else MUTED,
                        image=icono(ico, 19, ACCENT_L if activo else MUTED))
            if not activo and self.vistas.get(k) is not None:
                self.vistas[k].place_forget()
        v = self._vista(nombre)
        if nombre == "biblioteca":
            self._refrescar_biblioteca()
        v.place(x=0, y=0, relwidth=1, relheight=1)

    def _vista(self, nombre: str):
        """Crea la vista la primera vez que se visita (arranque más rápido)."""
        if self.vistas.get(nombre) is None:
            self.vistas[nombre] = self._constr[nombre](self._cont)
            if nombre == "config":
                for e in self._entradas:
                    self._menu(e)
        return self.vistas[nombre]

    def _animar_barra(self):
        dif = self._barra_obj - self._barra_val
        if abs(dif) > 0.001:
            self._barra_val = self._barra_obj if abs(dif) < 0.004 else self._barra_val + dif * 0.25
            self.barra.set(self._barra_val)
            self.after(25, self._animar_barra)
        else:
            self._barra_val = self._barra_obj
            self.barra.set(self._barra_val)
            self._barra_corriendo = False

    def _prog(self, v: float, texto: str = ""):
        self._barra_obj = v
        if not getattr(self, "_barra_corriendo", False):
            self._barra_corriendo = True
            self.after(15, self._animar_barra)

    def _parpadeo(self):
        if self.activo:
            self._on = not self._on
            self.led_hilo.configure(text_color=OK if self._on else "#14532d")
        self.after(500, self._parpadeo)

    @staticmethod
    def _titulo(v, texto, sub):
        ctk.CTkLabel(v, text=texto, font=F(24, "bold"), text_color=TXT).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(v, text=sub, font=F(12), text_color=MUTED).grid(row=1, column=0, sticky="w", pady=(2, 16))

    # ───────────────────────── Vista: Panel Principal ─────────────────────────
    def _vista_panel(self, parent):
        v = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        v.grid_columnconfigure(0, weight=1)
        self._titulo(v, "Panel Principal", "Automatización inteligente y creación de clips verticales con IA.")

        # Estadísticas del día
        fila = ctk.CTkFrame(v, fg_color="transparent")
        fila.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        self.stat_lbl = {}
        specs = (("generados", "Clips generados hoy", "film-strip", ACCENT_L, ACCENT_SOFT),
                 ("favoritos", "Clips favoritos", "star", WARN, WARN_BG),
                 ("videos", "Vídeos en biblioteca", "video-camera", OK, OK_BG),
                 ("gasto", "Gemini hoy (estimado)", "robot", INFO, INFO_BG))
        for i, (clave, nombre, ico, color, fondo) in enumerate(specs):
            fila.grid_columnconfigure(i, weight=1, uniform="st")
            c = tarjeta(fila)
            c.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6))
            ctk.CTkLabel(c, text="", image=icono(ico, 20, color), width=42, height=42, fg_color=fondo,
                         corner_radius=12).pack(side="left", padx=(14, 10), pady=14)
            col = ctk.CTkFrame(c, fg_color="transparent")
            col.pack(side="left", pady=10)
            n = ctk.CTkLabel(col, text="$0.00" if clave == "gasto" else "0", font=F(22, "bold"), text_color=TXT)
            n.pack(anchor="w")
            sub = ctk.CTkLabel(col, text=nombre, font=F(10), text_color=MUTED)
            sub.pack(anchor="w")
            self.stat_lbl[clave] = n
            if clave == "gasto":
                self.gasto_sub = sub

        # Ingesta de vídeo (Hero Card)
        c1 = tarjeta(v)
        c1.grid(row=3, column=0, sticky="ew")
        c1.grid_columnconfigure(0, weight=1)

        c1_cab = ctk.CTkFrame(c1, fg_color="transparent")
        c1_cab.grid(row=0, column=0, columnspan=3, sticky="ew", padx=18, pady=(16, 6))
        ctk.CTkLabel(c1_cab, text="Ingesta de Vídeo", font=F(13, "bold"), text_color=TXT).pack(side="left")
        ctk.CTkLabel(c1_cab, text="· YouTube o enlace web", font=F(11), text_color=MUTED).pack(side="left", padx=(8, 0))

        fila_input = ctk.CTkFrame(c1, fg_color="transparent")
        fila_input.grid(row=1, column=0, columnspan=3, sticky="ew", padx=16, pady=(0, 16))
        fila_input.grid_columnconfigure(0, weight=1)

        self.url = ctk.CTkEntry(fila_input, height=46, corner_radius=12, fg_color=CHIP, border_color=BORDER, font=F(13),
                                placeholder_text="Pega aquí el enlace de YouTube (stream o vídeo)…")
        self.url.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.btn_iniciar = boton(fila_input, "Iniciar creación", "play", self._iniciar, "primario", alto=46)
        self.btn_iniciar.grid(row=0, column=1, padx=(0, 8))
        self.btn_stop = boton(fila_input, "", "stop", self.ctrl.detener, "peligro", ancho=46, alto=46)
        self.btn_stop.grid(row=0, column=2)
        self._refrescar_boton()

        # Vista previa del vídeo
        self.prev_card = tarjeta(v)
        self.prev_card.grid(row=4, column=0, sticky="ew", pady=(14, 0))
        self.prev_card.grid_remove()
        self.prev_img = ctk.CTkLabel(self.prev_card, text="", image=self._blank, width=160, height=90,
                                     fg_color=CHIP, corner_radius=10)
        self.prev_img.grid(row=0, column=0, padx=16, pady=16)
        col = ctk.CTkFrame(self.prev_card, fg_color="transparent")
        col.grid(row=0, column=1, sticky="w", pady=12, padx=(0, 16))
        self.prev_titulo = ctk.CTkLabel(col, text="", font=F(14, "bold"), text_color=TXT, anchor="w",
                                        justify="left", wraplength=580)
        self.prev_titulo.pack(anchor="w")
        self.prev_meta = ctk.CTkLabel(col, text="", font=F(12), text_color=MUTED, anchor="w", justify="left",
                                      wraplength=580)
        self.prev_meta.pack(anchor="w", pady=(4, 0))
        self.prev_aviso = ctk.CTkLabel(col, text="", font=F(12, "medio"), text_color=WARN, anchor="w",
                                       justify="left", wraplength=580)
        self.prev_aviso.pack(anchor="w", pady=(4, 0))
        self.btn_forzar = boton(col, "Iniciar de todos modos", "play", self._forzar, "suave", alto=32)

        # Progreso: stepper + barra
        c2 = tarjeta(v)
        c2.grid(row=5, column=0, sticky="ew", pady=14)
        cab = ctk.CTkFrame(c2, fg_color="transparent")
        cab.pack(fill="x", padx=18, pady=(16, 10))
        self.estado = ctk.CTkLabel(cab, text="En espera", font=F(14, "bold"), text_color=TXT)
        self.estado.pack(side="left")
        self.pct = ctk.CTkLabel(cab, text="0%", font=F(13, "medio"), text_color=MUTED)
        self.pct.pack(side="right")
        self.barra = ctk.CTkProgressBar(c2, height=8, corner_radius=4, progress_color=ACCENT, fg_color=CHIP)
        self.barra.set(0)
        self.barra.pack(fill="x", padx=18)
        pasos = ctk.CTkFrame(c2, fg_color="transparent")
        pasos.pack(fill="x", padx=14, pady=(12, 16))
        self.pasos = []
        for i, nombre in enumerate(ETAPAS):
            pasos.grid_columnconfigure(i, weight=1, uniform="paso")
            p = ctk.CTkLabel(pasos, text=f"{i+1}  {nombre}", font=F(11, "medio"), text_color=MUTED, fg_color=CHIP,
                             corner_radius=10, height=28)
            p.grid(row=0, column=i, sticky="ew", padx=4)
            self.pasos.append(p)

        # Servicios
        c3 = tarjeta(v)
        c3.grid(row=6, column=0, sticky="ew")
        cab = ctk.CTkFrame(c3, fg_color="transparent")
        cab.pack(fill="x", padx=18, pady=(16, 4))
        ctk.CTkLabel(cab, text="Estado de servicios", font=F(14, "bold"), text_color=TXT).pack(side="left")
        boton(cab, "Verificar", "arrow-clockwise", self.ctrl.verificar_servicios, "suave", alto=30).pack(side="right")
        grid = ctk.CTkFrame(c3, fg_color="transparent")
        grid.pack(fill="x", padx=12, pady=(4, 14))
        self.leds, self.led_txt = {}, {}
        for i, (clave, nombre) in enumerate(SERVICIOS):
            grid.grid_columnconfigure(i % 4, weight=1, uniform="chip")
            chip = ctk.CTkFrame(grid, fg_color=CHIP, corner_radius=14, border_width=1, border_color=BORDER)
            chip.grid(row=i // 4, column=i % 4, sticky="ew", padx=5, pady=5)
            punto = ctk.CTkLabel(chip, text="●", text_color=LED["idle"], font=F(20))
            punto.pack(side="left", padx=(12, 6), pady=10)
            col = ctk.CTkFrame(chip, fg_color="transparent")
            col.pack(side="left", pady=8)
            ctk.CTkLabel(col, text=nombre, font=F(12, "bold"), text_color=TXT).pack(anchor="w")
            t = ctk.CTkLabel(col, text=ESTADO_TXT["idle"], font=F(10), text_color=MUTED)
            t.pack(anchor="w")
            self.leds[clave], self.led_txt[clave] = punto, t

        # Clips recientes
        c4 = tarjeta(v)
        c4.grid(row=7, column=0, sticky="ew", pady=14)
        cab = ctk.CTkFrame(c4, fg_color="transparent")
        cab.pack(fill="x", padx=18, pady=(16, 4))
        self.lbl_clips = ctk.CTkLabel(cab, text="Clips recientes · 0", font=F(14, "bold"), text_color=TXT)
        self.lbl_clips.pack(side="left")
        boton(cab, "Previsualizar último", "play", self.ctrl.previsualizar, "suave", alto=30).pack(side="right")
        self.lista = ctk.CTkFrame(c4, fg_color="transparent")
        self.lista.pack(fill="x", padx=14, pady=(2, 14))
        self.vacio = ctk.CTkLabel(self.lista, text="Aún no hay clips.", font=F(12), text_color=MUTED)
        self.vacio.pack(anchor="w", padx=4, pady=6)
        ctk.CTkLabel(c4, text="Tip: arrastra «⠿ Arrastrar clip» al cuadro de subida de TikTok (o de cualquier web).",
                     font=F(10), text_color=MUTED).pack(anchor="w", padx=18, pady=(0, 12))
        return v

    # ───────── Arrastrar clips / TikTok manual ─────────
    def _asa(self, parent, ruta: str, fondo: str = CHIP):
        """Agarradera: arrastra desde aquí el MP4 hacia el cuadro de subida de TikTok (o cualquier red/web)."""
        marco = ctk.CTkFrame(parent, fg_color=ACCENT_SOFT, corner_radius=10, border_width=1, border_color=ACCENT_L)
        lbl = tk.Label(marco, text="⠿  Arrastrar clip" if self.dnd else "⠿  tkinterdnd2", bg=ACCENT_SOFT, fg=ACCENT_L,
                       font=(_FUENTES[1], 10), cursor="hand2" if self.dnd else "arrow", padx=10, pady=5, bd=0)
        lbl.pack()
        if self.dnd:
            lbl.drag_source_register(1, DND_FILES)  # botón izquierdo del ratón
            lbl.dnd_bind("<<DragInitCmd>>", lambda ev, r=str(ruta): (COPY, DND_FILES, (r,)))
        return marco

    def _copiar_ruta(self, ruta: str):
        self.clipboard_clear()
        self.clipboard_append(str(ruta))
        self._log("INFO", "Ruta copiada: pégala (Ctrl+V) en el cuadro «Nombre» de la ventana de subir archivo")

    def _abrir_tiktok(self, e: dict):
        """Abre TikTok Studio y deja título + descripción + hashtags en el portapapeles."""
        self._copiar(e, silencioso=True)
        webbrowser.open("https://www.tiktok.com/tiktokstudio/upload")
        self._log("INFO", "TikTok Studio abierto y descripción copiada: arrastra el clip al cuadro de subida y pega con Ctrl+V")

    # ───────── Confirmación del vídeo ─────────
    def _refrescar_boton(self):
        puede = self._url_ok and not self.activo
        self.btn_iniciar.configure(state="normal" if puede else "disabled",
                                   fg_color=ACCENT if puede else "#232a38",
                                   text_color="white" if puede else "#6b7280")
        self.btn_stop.configure(state="normal" if self.activo else "disabled")

    def _vigilar_url(self):
        """Cuando el texto se estabiliza (pegado o escrito) consulta el vídeo y muestra la vista previa."""
        actual = self.url.get().strip()
        if actual == self._url_ult and actual != self._url_consultada:
            self._url_consultada = actual
            self._url_ok = False
            self._refrescar_boton()
            if actual.startswith("http"):
                self._preview_estado("Buscando vídeo…", "", "", "magnifying-glass")
                self.ctrl.consultar_url(actual)
            else:
                self.prev_card.grid_remove()
        self._url_ult = actual
        self.after(500, self._vigilar_url)

    def _preview_estado(self, titulo: str, meta: str = "", aviso: str = "", ico: str | None = None, forzar: bool = False):
        self.prev_card.grid()
        self.prev_img.configure(image=icono(ico, 34, MUTED) if ico else self._blank, text="", width=160)
        self.prev_titulo.configure(text=titulo)
        self.prev_meta.configure(text=meta)
        self.prev_aviso.configure(text=aviso, text_color=WARN)
        if forzar:
            self.btn_forzar.pack(anchor="w", pady=(8, 0))
        else:
            self.btn_forzar.pack_forget()

    def _forzar(self):
        self._url_ok = True
        self._refrescar_boton()
        self.prev_aviso.configure(text="Continuarás sin verificar el vídeo. Pulsa Confirmar e iniciar.", text_color=WARN)

    @staticmethod
    def _fmt_dur(s: int) -> str:
        h, r = divmod(int(s), 3600)
        m, sec = divmod(r, 60)
        return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"

    def _mostrar_preview(self, info: dict):
        if "error" in info:
            self._url_ok = False
            self._preview_estado("No pude leer ese enlace", info["error"], "Revisa que sea una URL de YouTube válida.",
                                 "warning", forzar=True)
            self._refrescar_boton()
            return
        estado = "EN VIVO" if info["en_vivo"] else ("Directo finalizado" if info["fue_en_vivo"] else "Vídeo")
        meta = f"{estado}   ·   {info['canal']}   ·   {self._fmt_dur(info['duracion'])}"
        avisos = []
        if info["en_vivo"]:
            avisos.append("Está en vivo: espera a que termine para procesarlo.")
        else:
            avisos.append("¿Es este el vídeo correcto? Si sí, pulsa «Confirmar e iniciar».")
            if info.get("en_cache"):
                avisos.append("⚡ Transcripción en caché: arrancará rápido.")
            elif info["duracion"]:
                avisos.append(f"⏳ Transcribir tomará ≈ {max(1, round(info['duracion'] * 0.4 / 60))} min en este equipo.")
        if info["duracion"] > 7200:
            avisos.append("Vídeo largo (más de 2 h): el proceso puede tardar horas.")
        self._preview_estado(info["titulo"], meta, "\n".join(avisos))
        self.prev_aviso.configure(text_color=WARN if info["en_vivo"] else OK)
        if info.get("thumb_bytes"):
            try:
                img = Image.open(io.BytesIO(info["thumb_bytes"]))
                w = max(1, int(90 * img.width / img.height))
                self._prev_ref = ctk.CTkImage(light_image=img, dark_image=img, size=(w, 90))
                self.prev_img.configure(image=self._prev_ref, width=w)
            except Exception:
                pass
        self._url_ok = not info["en_vivo"]
        self._refrescar_boton()

    def _iniciar(self):
        url = self.url.get().strip()
        if not url.startswith("http") or not self._url_ok:
            return
        if self.ctrl.iniciar(url):
            self.activo = True
            self._etapa = -1
            self._pintar_pasos(0)
            self._refrescar_boton()

    def _pintar_pasos(self, activo: int, terminado: bool = False):
        for i, p in enumerate(self.pasos):
            nombre = ETAPAS[i]
            if terminado or i < activo:
                p.configure(text=f"✓  {nombre}", text_color=OK, fg_color=OK_BG)
            elif i == activo:
                p.configure(text=f"●  {nombre}", text_color="#ffffff", fg_color=ACCENT)
            else:
                p.configure(text=f"{i+1}  {nombre}", text_color=MUTED, fg_color=CHIP)

    def _agregar_clip(self, ruta: str, titulo: str = ""):
        self.n_clips = min(self.n_clips + 1, 99)
        self.lbl_clips.configure(text="Clips recientes")
        self.vacio.pack_forget()
        fila = ctk.CTkFrame(self.lista, fg_color=CHIP, corner_radius=12)
        hijos = [w for w in self.lista.winfo_children() if w is not fila and w is not self.vacio]
        fila.pack(fill="x", pady=3, before=hijos[0] if hijos else None)
        ctk.CTkLabel(fila, text=f"  {titulo or Path(ruta).name}", image=icono("video-camera", 16, ACCENT_L), compound="left",
                     font=F(12), text_color=TXT, anchor="w").pack(side="left", padx=12, pady=9)
        boton(fila, "Abrir", "play", lambda r=ruta: self.ctrl.previsualizar(r), "suave", alto=28).pack(side="right", padx=(0, 8))
        boton(fila, "Copiar ruta", "copy", lambda r=ruta: self._copiar_ruta(r), "suave", alto=28).pack(side="right", padx=(0, 6))
        self._asa(fila, ruta).pack(side="right", padx=(0, 6), pady=6)
        for extra in [w for w in self.lista.winfo_children() if w is not self.vacio][5:]:
            extra.destroy()

    def _cargar_recientes(self):
        """Al abrir la app, muestra los últimos clips de la biblioteca (para poder arrastrarlos de una vez)."""
        for e in reversed(self.ctrl.biblioteca_listar()[:5]):
            ruta = self._ruta_efectiva(e)
            if ruta:
                self._agregar_clip(ruta, e.get("titulo", ""))

    # ───────────────────────── Vista: Clips generados (vídeo → clips) ─────────────────────────
    def _vista_biblioteca(self, parent):
        v = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        v.grid_columnconfigure(0, weight=1)
        self._titulo(v, "Clips generados", "Cada vídeo es un contenedor con sus clips adentro.")
        boton(v, "Actualizar", "arrow-clockwise", self._refrescar_biblioteca, "suave", alto=32).grid(row=0, column=0, sticky="e")
        self.bib_lista = ctk.CTkFrame(v, fg_color="transparent")
        self.bib_lista.grid(row=2, column=0, sticky="ew")
        self.bib_lista.grid_columnconfigure(0, weight=1)
        return v

    def _miniatura(self, ruta: str, tam=(56, 100)):
        if not ruta or not Path(ruta).exists():
            return None
        clave = (ruta, tam, Path(ruta).stat().st_mtime)
        if clave not in self._img_cache:
            if len(self._img_cache) > 200:  # tope de memoria
                self._img_cache.clear()
            img = Image.open(ruta)
            self._img_cache[clave] = ctk.CTkImage(light_image=img, dark_image=img, size=tam)
        return self._img_cache[clave]

    @staticmethod
    def _ruta_efectiva(e: dict) -> str:
        for k in ("ruta", "ruta_drive"):
            if e.get(k) and Path(e[k]).exists():
                return e[k]
        return ""

    def _pedir_refresco(self):
        """Agrupa ráfagas de cambios en UNA reconstrucción (evita reconstruir la lista decenas de veces)."""
        self._actualizar_nav_cola()
        if self.vista_actual not in ("biblioteca", "cola") or self.vistas.get(self.vista_actual) is None:
            self._sucia = True
            return
        if self._refresco is None:
            self._refresco = self.after(300, self._refrescar_actual)

    def _refrescar_actual(self):
        self._refresco = None
        (self._refrescar_cola if self.vista_actual == "cola" else self._refrescar_biblioteca)()

    def _refrescar_biblioteca(self):
        """Reconstruye SOLO los vídeos cuyo contenido cambió; el resto se reordena sin crear widgets."""
        self._refresco, self._sucia = None, False
        grupos = self.ctrl.biblioteca_videos()[:25]  # los 25 vídeos más recientes
        if not grupos:
            for w in self.bib_lista.winfo_children():
                w.destroy()
            self._ws.clear()
            ctk.CTkLabel(self.bib_lista, text="Aún no hay clips. Genera el primero desde el Panel Principal.",
                         font=F(13), text_color=MUTED).pack(anchor="w", pady=20)
            return
        if not self._ws:  # venimos de la pantalla vacía
            for w in self.bib_lista.winfo_children():
                w.destroy()
        vistos = set()
        for i, gr in enumerate(grupos):
            vid = gr["id"]
            if vid not in self._conocidos:  # el vídeo más nuevo aparece abierto la primera vez
                self._conocidos.add(vid)
                if i == 0:
                    self._expandidos.add(vid)
            abierto = vid in self._expandidos
            firma = hash(json.dumps([gr, abierto, self._limite.get(vid, 6)], sort_keys=True, default=str))
            w = self._ws.get(vid)
            if w is None or w["firma"] != firma:
                if w:
                    w["card"].destroy()
                    if w["cont"]:
                        w["cont"].destroy()
                w = {"firma": firma, "card": self._cabecera_video(gr), "cont": self._clips_video(gr) if abierto else None, "mounted": False}
                self._ws[vid] = w
            if not w.get("mounted"):
                w["card"].pack(fill="x", pady=(10, 2))
                if w["cont"]:
                    w["cont"].pack(fill="x", padx=(26, 0))
                w["mounted"] = True
            vistos.add(vid)
        for vid in [v for v in self._ws if v not in vistos]:
            w = self._ws.pop(vid)
            w["card"].destroy()
            if w["cont"]:
                w["cont"].destroy()

    def _clips_video(self, gr: dict):
        cont = ctk.CTkFrame(self.bib_lista, fg_color="transparent")
        lim = self._limite.get(gr["id"], 6)
        for e in gr["clips"][:lim]:
            self._tarjeta_clip(cont, e)
        if len(gr["clips"]) > lim:
            boton(cont, f"Mostrar {len(gr['clips']) - lim} más", "caret-right", lambda vid=gr["id"]: self._mas_clips(vid),
                  "fantasma", alto=30).pack(anchor="w", pady=4)
        return cont

    def _mas_clips(self, vid: str):
        self._limite[vid] = self._limite.get(vid, 6) + 6
        self._refrescar_biblioteca()

    def _toggle_video(self, vid: str):
        (self._expandidos.discard if vid in self._expandidos else self._expandidos.add)(vid)
        self._refrescar_biblioteca()

    def _cabecera_video(self, gr: dict):
        """Contenedor del vídeo: miniatura, título, canal, duración y resumen de estados de sus clips."""
        abierto = gr["id"] in self._expandidos
        c = tarjeta(self.bib_lista)
        c.grid_columnconfigure(1, weight=1)
        img = self._miniatura(gr.get("miniatura", ""), (128, 72))
        ctk.CTkLabel(c, text="", image=img or icono("television", 26, MUTED), width=128, height=72, fg_color=CHIP,
                     corner_radius=10).grid(row=0, column=0, padx=14, pady=14)
        info = ctk.CTkFrame(c, fg_color="transparent")
        info.grid(row=0, column=1, sticky="ew", pady=10)
        t = ctk.CTkLabel(info, text=gr.get("titulo") or "Vídeo", font=F(14, "bold"), text_color=TXT, anchor="w",
                         justify="left", wraplength=520)
        t.pack(anchor="w")
        t.bind("<Button-1>", lambda _e, v=gr["id"]: self._toggle_video(v))
        partes = [p for p in (gr.get("canal"), self._fmt_dur(gr["duracion"]) if gr.get("duracion") else "", gr.get("creado", "")) if p]
        ctk.CTkLabel(info, text="  ·  ".join(partes), font=F(11), text_color=MUTED, anchor="w").pack(anchor="w", pady=(2, 0))
        cuenta = {}
        for e in gr["clips"]:
            cuenta[e.get("estado", "pendiente")] = cuenta.get(e.get("estado", "pendiente"), 0) + 1
        etiquetas = {"pendiente": "pendientes", "en_cola": "en cola", "publicado": "publicados", "rechazado": "rechazados",
                     "error": "con error", "aprobado": "aprobados"}
        resumen = f"{len(gr['clips'])} clips" + "".join(f"  ·  {n} {etiquetas.get(k, k)}" for k, n in cuenta.items())
        ctk.CTkLabel(info, text=resumen, font=F(11, "medio"), text_color=ACCENT_L, anchor="w").pack(anchor="w", pady=(3, 0))
        acc = ctk.CTkFrame(c, fg_color="transparent")
        acc.grid(row=0, column=2, padx=(0, 14))
        boton(acc, "Ver clips" if not abierto else "Ocultar", "caret-down" if abierto else "caret-right",
              lambda v=gr["id"]: self._toggle_video(v), "primario" if not abierto else "suave",
              alto=32).pack(side="left", padx=(0, 6))
        mas = boton(acc, "", "circle", None, "suave", ancho=40, alto=32)
        mas.configure(text="⋯", image=None, font=F(16, "bold"), command=lambda b=mas, g=gr: self._menu_video(g))
        mas.pack(side="left")
        return c

    def _menu_video(self, gr: dict):
        m = self._menu_popup()
        if gr.get("carpeta") and Path(gr["carpeta"]).exists():
            m.add_command(label="  Abrir carpeta de clips", command=lambda: self.ctrl.mostrar_en_carpeta(gr["carpeta"]))
        if gr.get("url"):
            m.add_command(label="  Abrir vídeo original", command=lambda: webbrowser.open(gr["url"]))
        m.add_separator()
        m.add_command(label="  Quitar vídeo de la biblioteca", command=lambda: self._quitar_video(gr))
        self._mostrar_menu(m)

    def _quitar_video(self, gr: dict):
        if messagebox.askyesno("Quitar vídeo", f"¿Quitar «{gr.get('titulo') or 'este vídeo'}» y sus {len(gr['clips'])} clips "
                                               "de la biblioteca?\n(No borra los archivos del disco.)"):
            self.ctrl.quitar_video(gr["id"])

    def _menu_popup(self):
        return tk.Menu(self, tearoff=0, bg=CARD2, fg=TXT, activebackground=ACCENT, activeforeground="white", bd=0,
                       relief="flat", font=(_FUENTES[0], 10))

    def _mostrar_menu(self, m):
        try:
            m.tk_popup(self.winfo_pointerx(), self.winfo_pointery())
        finally:
            m.grab_release()

    def _tarjeta_clip(self, parent, e: dict):
        """Tarjeta ligera de un clip (~12 widgets en vez de ~25): las acciones secundarias van en el menú ⋯."""
        efectiva = self._ruta_efectiva(e)
        est = e.get("estado", "pendiente")
        c = ctk.CTkFrame(parent, fg_color=CARD2, corner_radius=14)
        c.pack(fill="x", pady=4)
        c.grid_columnconfigure(1, weight=1)
        img = self._miniatura(e.get("miniatura", ""))
        ctk.CTkLabel(c, text="", image=img or icono("film-strip", 22, MUTED), width=56, height=100, fg_color=CHIP,
                     corner_radius=8).grid(row=0, column=0, padx=12, pady=12, sticky="n")
        info = ctk.CTkFrame(c, fg_color="transparent")
        info.grid(row=0, column=1, sticky="ew", pady=10, padx=(0, 12))
        cab = ctk.CTkFrame(info, fg_color="transparent")
        cab.pack(fill="x")
        col, fondo = ESTADO_CLIP.get(est, (MUTED, CHIP))
        txt_est = ("En cola · " + time.strftime("%H:%M", time.localtime(e.get("programado", 0)))) if est == "en_cola" \
            else est.replace("_", " ").capitalize()
        pill(cab, txt_est, col, fondo).pack(side="right")
        ctk.CTkLabel(cab, text=e.get("titulo", "Clip"), font=F(13, "bold"), text_color=TXT, anchor="w", justify="left",
                     wraplength=520).pack(side="left", fill="x", expand=True)
        m, s = divmod(int(e.get("inicio", 0)), 60)
        extra = "  ·  ☁ Drive" if e.get("ruta_drive") else ""
        extra += "" if efectiva else "  ·  sin archivo local"
        meta_fila = ctk.CTkFrame(info, fg_color="transparent")
        meta_fila.pack(anchor="w", pady=(2, 0))
        ctk.CTkLabel(meta_fila, text=f"★ {e.get('score', 0):.1f}", font=F(11, "bold"), text_color=WARN).pack(side="left")
        ctk.CTkLabel(meta_fila, text=f"  ·  {e.get('duracion', 0):.0f} s  ·  min {m}:{s:02d}{extra}",
                     font=F(11), text_color=MUTED).pack(side="left")
        if e.get("error"):
            ctk.CTkLabel(info, text=e["error"], font=F(11, "medio"), text_color=ERR, anchor="w", justify="left",
                         wraplength=560).pack(anchor="w")
        desc = (e.get("descripcion") or "")
        if desc:
            ctk.CTkLabel(info, text=desc if len(desc) < 190 else desc[:187] + "…", font=F(12), text_color=TXT, anchor="w",
                         justify="left", wraplength=560).pack(anchor="w", pady=(3, 0))
        if e.get("hashtags"):
            ctk.CTkLabel(info, text=" ".join(e["hashtags"]), font=F(10), text_color=ACCENT_L, anchor="w", justify="left",
                         wraplength=560).pack(anchor="w", pady=(2, 0))
        fila = ctk.CTkFrame(info, fg_color="transparent")
        fila.pack(anchor="w", pady=(8, 0))
        es_fav = est == "favorito"
        boton(fila, "★ Favorito" if es_fav else "Marcar Favorito", "star", lambda e=e: self._toggle_fav(e),
              "primario" if es_fav else "suave", alto=30).pack(side="left", padx=(0, 6))
        boton(fila, "Ver", "play", lambda e=e: self._ver_clip(e), "suave", alto=30).pack(side="left", padx=(0, 6))
        if efectiva:
            self._asa(fila, efectiva).pack(side="left", padx=(0, 6))
        mas = boton(fila, "", None, None, "suave", ancho=40, alto=30)
        mas.configure(text="⋯", font=F(16, "bold"), command=lambda e=e, r=efectiva: self._menu_clip(e, r))
        mas.pack(side="left")
        c.bind("<Button-3>", lambda _ev, e=e, r=efectiva: self._menu_clip(e, r))

    def _menu_clip(self, e: dict, efectiva: str):
        est = e.get("estado", "pendiente")
        m = self._menu_popup()
        if est in ("pendiente", "rechazado", "error"):
            m.add_command(label="  Aprobar (a la cola)", command=lambda: self._aprobar(e))
        if est in ("pendiente", "rechazado", "error", "en_cola"):
            m.add_command(label="  Publicar ahora", command=lambda: self._ahora(e))
        if est == "en_cola":
            m.add_command(label="  Cancelar de la cola", command=lambda: self._cancelar(e))
        m.add_separator()
        m.add_command(label="  Regenerar título y descripción", command=lambda: self._regenerar(e))
        m.add_command(label="  Copiar título y descripción", command=lambda: self._copiar(e))
        if efectiva:
            m.add_command(label="  Copiar ruta del archivo", command=lambda: self._copiar_ruta(efectiva))
            m.add_command(label="  Subir a TikTok (abre Studio)", command=lambda: self._abrir_tiktok(e))
            m.add_command(label="  Mostrar en carpeta", command=lambda: self.ctrl.mostrar_en_carpeta(efectiva))
        if e.get("url_remota"):
            m.add_command(label="  Abrir enlace", command=lambda: webbrowser.open(e["url_remota"]))
        m.add_command(label="  Editar enlace (Drive, YouTube…)" if e.get("url_remota") else "  Añadir enlace (Drive, YouTube…)",
                      command=lambda: self._pedir_enlace(e))
        m.add_separator()
        m.add_command(label="  Quitar de la biblioteca", command=lambda: self._quitar(e))
        self._mostrar_menu(m)

    def _toggle_fav(self, e: dict):
        nuevo = "pendiente" if e.get("estado") == "favorito" else "favorito"
        self.ctrl.bib.actualizar(e["id"], estado=nuevo)
        if nuevo == "favorito":
            self.ctrl.sumar_stat("favoritos")
        self._pedir_refresco()

    def _aprobar(self, e: dict):
        self.ctrl.encolar(e["id"])

    def _ahora(self, e: dict):
        self.ctrl.encolar(e["id"], ahora=True)

    def _cancelar(self, e: dict):
        self.ctrl.desencolar(e["id"])

    def _ver_clip(self, e: dict):
        ruta = self._ruta_efectiva(e)
        if ruta:
            Reproductor(self, ruta, e.get("titulo", "Clip"), self.ctrl.previsualizar)
        elif e.get("url_remota"):
            webbrowser.open(e["url_remota"])
        else:
            self._log("WARNING", "El archivo ya no está en este equipo. Añade el enlace (Drive/YouTube) desde el menú ⋯.")

    def _copiar(self, e: dict, silencioso: bool = False):
        texto = f"{e.get('titulo', '')}\n\n{e.get('descripcion', '')}\n\n{' '.join(e.get('hashtags', []))}"
        self.clipboard_clear()
        self.clipboard_append(texto.strip())
        if not silencioso:
            self._log("INFO", "Título y descripción copiados al portapapeles")

    def _regenerar(self, e: dict):
        instr = ctk.CTkInputDialog(text="¿Qué quieres cambiar? (opcional)\nEj: «más polémico», «menciona la cifra», «tono más serio»",
                                   title="Regenerar título y descripción").get_input()
        if instr is None:  # canceló
            return
        self.ctrl.regenerar(e["id"], instr.strip())
        self._log("INFO", "Pidiendo nuevo título y descripción a Gemini…")

    def _pedir_enlace(self, e: dict):
        url = ctk.CTkInputDialog(text="Pega el enlace del clip (Drive, YouTube, TikTok…):",
                                 title="Enlace del clip").get_input()
        if url and url.strip():
            self.ctrl.biblioteca_actualizar(e["id"], url_remota=url.strip())
            self._pedir_refresco()

    def _quitar(self, e: dict):
        self.ctrl.biblioteca_quitar(e["id"])  # solo quita la entrada; no borra el MP4
        self._pedir_refresco()

    # ───────────────────────── Vista: Cola de subida ─────────────────────────
    def _vista_cola(self, parent):
        v = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        v.grid_columnconfigure(0, weight=1)
        self._titulo(v, "Cola de subida", "Lo aprobado se publica solo, de a un clip, mientras la app y n8n estén abiertos.")
        self.cola_panel = ctk.CTkFrame(v, fg_color="transparent")
        self.cola_panel.grid(row=2, column=0, sticky="ew")
        self.cola_panel.grid_columnconfigure(0, weight=1)
        return v

    def _actualizar_nav_cola(self):
        try:
            n = self.ctrl.cola_cuenta()
            self.nav["cola"][0].configure(text="  Cola de subida" + (f"   ·   {n}" if n else ""))
        except Exception:
            pass

    def _tick_cola(self):
        """Refresca los «en X min» mientras miras la cola."""
        if self.vista_actual == "cola" and self.vistas.get("cola") is not None:
            self._refrescar_cola()
        self.after(30000, self._tick_cola)

    @staticmethod
    def _relativo(ts: float) -> str:
        d = ts - time.time()
        if d <= 60:
            return "en cualquier momento"
        m = int(d // 60)
        return f"en {m} min" if m < 60 else f"en {m // 60} h {m % 60:02d} min"

    def _refrescar_cola(self):
        self._refresco, self._sucia = None, False
        d = self.ctrl.cola()
        for w in self.cola_panel.winfo_children():
            w.destroy()
        # barra de control
        bar = tarjeta(self.cola_panel)
        bar.pack(fill="x", pady=(0, 12))
        fila = ctk.CTkFrame(bar, fg_color="transparent")
        fila.pack(fill="x", padx=16, pady=14)
        izq = ctk.CTkFrame(fila, fg_color="transparent")
        izq.pack(side="left")
        ctk.CTkLabel(izq, text=f"{len(d['en_cola'])} en cola", font=F(15, "bold"), text_color=TXT).pack(anchor="w")
        ctk.CTkLabel(izq, text=f"1 clip cada {d['intervalo']} min  ·  Destinos: {d['destinos']}", font=F(11),
                     text_color=MUTED).pack(anchor="w")
        der = ctk.CTkFrame(fila, fg_color="transparent")
        der.pack(side="right")
        sw = ctk.CTkSwitch(der, text="Pausar cola", progress_color=WARN, font=F(12, "medio"),
                           command=lambda: self.ctrl.pausar_cola(bool(sw.get())))
        if d["pausada"]:
            sw.select()
        sw.pack(side="left", padx=(0, 12))
        boton(der, "Reacomodar horarios", "arrow-clockwise", self.ctrl.reacomodar_cola, "suave", alto=32).pack(side="left", padx=(0, 6))
        boton(der, "Cancelar todo", "x", self._cancelar_todo, "peligro", alto=32).pack(side="left")
        if d["pausada"]:
            ctk.CTkLabel(self.cola_panel, text="⏸  COLA PAUSADA: no se publicará nada hasta que la reanudes.", font=F(12, "bold"),
                         text_color=WARN, fg_color=WARN_BG, corner_radius=10, height=34).pack(fill="x", pady=(0, 10))
        for e in d["publicando"]:
            self._item_cola(e, publicando=True)
        if not d["en_cola"] and not d["publicando"]:
            ctk.CTkLabel(self.cola_panel, text="No hay nada en la cola. Aprueba clips desde «Clips generados».",
                         font=F(13), text_color=MUTED).pack(anchor="w", pady=14)
        for i, e in enumerate(d["en_cola"]):
            self._item_cola(e, pos=i, total=len(d["en_cola"]))
        if d["recientes"]:
            ctk.CTkLabel(self.cola_panel, text="Resultados recientes", font=F(14, "bold"), text_color=TXT).pack(anchor="w", pady=(18, 4))
            for e in d["recientes"]:
                self._item_cola(e, reciente=True)

    def _item_cola(self, e: dict, pos: int = 0, total: int = 0, publicando: bool = False, reciente: bool = False):
        c = ctk.CTkFrame(self.cola_panel, fg_color=CARD2 if not reciente else CARD, corner_radius=14,
                         border_width=1 if pos == 0 and not (publicando or reciente) else 0, border_color=ACCENT)
        c.pack(fill="x", pady=4)
        c.grid_columnconfigure(2, weight=1)
        prog = e.get("programado", 0)
        izq = ctk.CTkFrame(c, fg_color="transparent")
        izq.grid(row=0, column=0, padx=(16, 8), pady=12)
        ctk.CTkLabel(izq, text="Ahora" if publicando else time.strftime("%H:%M", time.localtime(prog)), font=F(20, "bold"),
                     text_color=INFO if publicando else (TXT if not reciente else MUTED)).pack()
        ctk.CTkLabel(izq, text="Publicando…" if publicando else (time.strftime("%d/%m", time.localtime(prog)) if reciente
                     else self._relativo(prog)), font=F(10), text_color=MUTED).pack()
        img = self._miniatura(e.get("miniatura", ""), (36, 64))
        ctk.CTkLabel(c, text="", image=img or icono("film-strip", 18, MUTED), width=36, height=64, fg_color=CHIP,
                     corner_radius=6).grid(row=0, column=1, padx=8, pady=10)
        info = ctk.CTkFrame(c, fg_color="transparent")
        info.grid(row=0, column=2, sticky="ew", pady=10)
        ctk.CTkLabel(info, text=e.get("titulo", "Clip"), font=F(13, "bold"), text_color=TXT, anchor="w", justify="left",
                     wraplength=380).pack(anchor="w")
        sub = "  ·  ".join(p for p in (e.get("video_titulo", "")[:60], f"★ {e.get('score', 0):.1f}", f"{e.get('duracion', 0):.0f} s") if p)
        ctk.CTkLabel(info, text=sub, font=F(11), text_color=MUTED, anchor="w", justify="left", wraplength=380).pack(anchor="w")
        if reciente:
            col, fondo = ESTADO_CLIP.get(e.get("estado"), (MUTED, CHIP))
            pill(info, "Publicado" if e.get("estado") == "publicado" else "Error", col, fondo).pack(anchor="w", pady=(4, 0))
            if e.get("error"):
                ctk.CTkLabel(info, text=e["error"], font=F(11, "medio"), text_color=ERR, anchor="w", justify="left",
                             wraplength=380).pack(anchor="w")
            return
        if publicando:
            return
        acc = ctk.CTkFrame(c, fg_color="transparent")
        acc.grid(row=0, column=3, padx=12)
        if total > 1:
            boton(acc, "", "caret-up", lambda i=e["id"]: self.ctrl.mover_cola(i, -1), "suave", ancho=36, alto=30).pack(side="left", padx=2)
            boton(acc, "", "caret-down", lambda i=e["id"]: self.ctrl.mover_cola(i, 1), "suave", ancho=36, alto=30).pack(side="left", padx=2)
        boton(acc, "Ahora", "export", lambda i=e["id"]: self.ctrl.encolar(i, ahora=True), "suave", alto=30).pack(side="left", padx=2)
        boton(acc, "Cancelar", "x", lambda i=e["id"]: self.ctrl.desencolar(i), "peligro", alto=30).pack(side="left", padx=2)

    def _cancelar_todo(self):
        if messagebox.askyesno("Cancelar la cola", "¿Sacar TODOS los clips de la cola? Volverán a «pendiente» y podrás aprobarlos de nuevo."):
            self.ctrl.cancelar_cola()

    # ───────────────────────── Vista: Configuración (pestañas) ─────────────────────────
    def _vista_config(self, parent):
        v = ctk.CTkFrame(parent, fg_color="transparent")
        v.grid_columnconfigure(0, weight=1)
        v.grid_rowconfigure(2, weight=1)
        self._titulo(v, "Configuración", "Se guarda en el archivo .env y aplica desde el siguiente trabajo.")
        tabs = ctk.CTkTabview(v, fg_color="transparent", corner_radius=14, segmented_button_fg_color=CARD,
                              segmented_button_selected_color=ACCENT, segmented_button_selected_hover_color=ACCENT_H,
                              segmented_button_unselected_color=CARD, segmented_button_unselected_hover_color=CARD2,
                              text_color=TXT)
        tabs.grid(row=2, column=0, sticky="nsew")
        try:
            tabs._segmented_button.configure(font=F(13, "medio"), height=36)
        except Exception:
            pass
        env = self.ctrl.valores_config()
        self.campos, self._entradas, self._defectos = {}, [], {}
        for nombre_tab, secciones in PESTANAS.items():
            marco = ctk.CTkScrollableFrame(tabs.add(nombre_tab), fg_color="transparent")
            marco.pack(fill="both", expand=True)
            marco.grid_columnconfigure(0, weight=1)
            for fila, (ico, titulo, campos) in enumerate(secciones):
                c = tarjeta(marco)
                c.grid(row=fila, column=0, sticky="ew", pady=(4, 10), padx=2)
                c.grid_columnconfigure(0, minsize=320)  # misma alineación en todas las tarjetas
                c.grid_columnconfigure(1, weight=1)
                ctk.CTkLabel(c, text=f"  {titulo}", image=icono(ico, 18, ACCENT_L), compound="left", font=F(14, "bold"),
                             text_color=TXT).grid(row=0, column=0, columnspan=3, sticky="w", padx=18, pady=(14, 4))
                for r, campo in enumerate(campos, start=1):
                    self._crear_campo(c, r, campo, env)
                ctk.CTkFrame(c, fg_color="transparent", height=8).grid(row=len(campos) + 1, column=0)

        pie = ctk.CTkFrame(v, fg_color="transparent")
        pie.grid(row=3, column=0, sticky="w", pady=(12, 0))
        boton(pie, "Guardar cambios", "floppy-disk", self._guardar, "primario", alto=42).pack(side="left")
        boton(pie, "Guardar y probar Discord", "paper-plane-tilt", self._guardar_y_probar, "suave", alto=42).pack(
            side="left", padx=10)
        self.msg_cfg = ctk.CTkLabel(pie, text="", font=F(12, "medio"), text_color=OK)
        self.msg_cfg.pack(side="left", padx=8)
        return v

    def _crear_campo(self, c, r: int, campo: tuple, env: dict):
        clave, etiqueta, tipo, defecto, ayuda = campo
        self._defectos[clave] = defecto
        valor = env.get(clave, defecto)
        izq = ctk.CTkFrame(c, fg_color="transparent")
        izq.grid(row=r, column=0, sticky="w", padx=(18, 16), pady=7)
        ctk.CTkLabel(izq, text=etiqueta, font=F(12, "medio"), text_color=TXT, anchor="w").pack(anchor="w")
        if ayuda:
            ctk.CTkLabel(izq, text=ayuda, font=F(10), text_color=MUTED, anchor="w", justify="left",
                         wraplength=300).pack(anchor="w")
        if tipo == "accion":
            boton(c, "Detectar…", "magnifying-glass", self._detectar_meta, "suave", 0, 36).grid(row=r, column=1, sticky="w", pady=7)
            return
        if tipo == "switch":
            w = ctk.CTkSwitch(c, text="", progress_color=ACCENT)
            if str(valor).strip().lower() in ("1", "true", "yes", "si", "sí", "on"):
                w.select()
            w.grid(row=r, column=1, sticky="w", pady=7)
            self.campos[clave] = ("switch", w)
        elif tipo.startswith("opt:"):
            vals = tipo[4:].split(",")
            w = ctk.CTkOptionMenu(c, values=vals, fg_color=CHIP, button_color=ACCENT, button_hover_color=ACCENT_H,
                                  height=34, font=F(12), dropdown_font=F(12))
            w.set(valor if valor in vals else defecto)
            w.grid(row=r, column=1, sticky="w", pady=7)
            self.campos[clave] = ("opt", w)
        elif tipo.startswith("slider:"):
            _, lo, hi = tipo.split(":")
            fila = ctk.CTkFrame(c, fg_color="transparent")
            fila.grid(row=r, column=1, sticky="ew", pady=7, padx=(0, 18))
            lbl = ctk.CTkLabel(fila, text="", font=F(12, "medio"), text_color=ACCENT_L, width=44)
            sl = ctk.CTkSlider(fila, from_=int(lo), to=int(hi), number_of_steps=int(hi) - int(lo),
                               progress_color=ACCENT, button_color=ACCENT, button_hover_color=ACCENT_H,
                               command=lambda val, l=lbl: l.configure(text=str(int(val))))
            try:
                sl.set(int(float(valor)))
            except ValueError:
                sl.set(int(defecto))
            lbl.configure(text=str(int(sl.get())))
            sl.pack(side="left", fill="x", expand=True)
            lbl.pack(side="left", padx=(10, 0))
            self.campos[clave] = ("slider", sl)
        else:
            e = ctk.CTkEntry(c, height=36, corner_radius=10, fg_color=CHIP, border_color=BORDER, font=F(12),
                             show="•" if tipo == "secret" else "")
            e.insert(0, valor)
            e.grid(row=r, column=1, sticky="ew", pady=7, padx=(0, 6 if tipo in ("secret", "carpeta", "archivo") else 18))
            if tipo == "secret":
                boton(c, "", "eye", lambda ent=e: ent.configure(show="" if ent.cget("show") else "•"),
                      "fantasma", 38, 36).grid(row=r, column=2, padx=(0, 14))
            elif tipo in ("carpeta", "archivo"):
                boton(c, "Elegir", "folder-open", lambda ent=e, t=tipo: self._elegir(ent, t), "suave", 0, 36).grid(
                    row=r, column=2, padx=(0, 14))
            self.campos[clave] = ("text", e)
            self._entradas.append(e)

    @staticmethod
    def _elegir(entrada, tipo: str):
        ruta = (filedialog.askdirectory(title="Elige una carpeta") if tipo == "carpeta"
                else filedialog.askopenfilename(title="Elige el archivo"))
        if ruta:
            entrada.delete(0, "end")
            entrada.insert(0, ruta)

    def _recoger(self) -> dict:
        datos = {}
        for clave, (tipo, w) in self.campos.items():
            datos[clave] = (str(bool(w.get())) if tipo == "switch" else str(int(w.get())) if tipo == "slider"
                            else w.get().strip())
        return datos

    def _guardar(self):
        self.ctrl.guardar_config(self._recoger())
        self.msg_cfg.configure(text="✓ Guardado")
        self.after(3000, lambda: self.msg_cfg.configure(text=""))

    def _detectar_meta(self):
        token = ctk.CTkInputDialog(text="Pega un token de USUARIO de Meta (Graph API Explorer, con permisos de Páginas e Instagram):",
                                   title="Detectar Página e Instagram").get_input()
        if token and token.strip():
            self._guardar()  # guarda App ID/Secret antes de consultar
            self.ctrl.detectar_meta(token.strip())
            self._log("INFO", "Buscando tus Páginas e Instagram en Meta…")

    def _rellenar_config(self):
        """Recarga los campos desde el .env (tras detectar Meta)."""
        if not self.campos:  # la pestaña aún no se creó
            return
        env = self.ctrl.valores_config()
        for clave, (tipo, w) in self.campos.items():
            valor = env.get(clave, self._defectos.get(clave, ""))
            if tipo == "text":
                w.delete(0, "end")
                w.insert(0, valor)
            elif tipo == "switch":
                (w.select if str(valor).lower() in ("1", "true", "yes", "si", "sí", "on") else w.deselect)()
            elif tipo == "opt":
                w.set(valor)

    def _guardar_y_probar(self):
        self._guardar()
        self.ctrl.probar_discord()
        self._log("INFO", "Enviando mensaje de prueba a Discord…")

    # ───────────────────────── Vista: Logs ─────────────────────────
    def _vista_logs(self, parent):
        v = ctk.CTkFrame(parent, fg_color="transparent")
        v.grid_columnconfigure(0, weight=1)
        v.grid_rowconfigure(2, weight=1)
        self._titulo(v, "Logs en Vivo", "Registro en tiempo real de todos los módulos.")
        barra = ctk.CTkFrame(v, fg_color="transparent")
        barra.grid(row=0, column=0, sticky="e")
        self.btn_copiar = boton(barra, "Copiar log", "copy", self._copiar_consola, "suave", alto=34)
        self.btn_copiar.pack(side="left", padx=(0, 8))
        boton(barra, "Limpiar", "trash", self._limpiar, "suave", alto=34).pack(side="left")
        self.consola = ctk.CTkTextbox(v, fg_color="#080b10", text_color="#c9d1d9", corner_radius=16, border_width=1,
                                      border_color=BORDER, font=("Consolas", 12), wrap="word")
        self.consola.grid(row=2, column=0, sticky="nsew")
        for nivel, color in COLOR_LOG.items():
            self.consola.tag_config(nivel, foreground=color)
        self.consola.configure(state="disabled")
        return v

    def _copiar_consola(self):
        self.clipboard_clear()
        self.clipboard_append(self.consola.get("1.0", "end-1c"))
        self.btn_copiar.configure(text="  ✓ Copiado")
        self.after(1500, lambda: self.btn_copiar.configure(text="  Copiar log"))

    def _limpiar(self):
        self.consola.configure(state="normal")
        self.consola.delete("1.0", "end")
        self.consola.configure(state="disabled")

    def _log(self, nivel: str, msg: str):
        self._log_lote([(nivel, msg)])

    def _log_lote(self, lista: list):
        """Inserta varias líneas con UNA sola actualización de la consola (menos trabas cuando hay ráfagas)."""
        c = self.consola
        c.configure(state="normal")
        for nivel, msg in lista:
            c.insert("end", msg + "\n", nivel)
        if int(c.index("end-1c").split(".")[0]) > 3000:  # evita crecer sin límite
            c.delete("1.0", "800.0")
        c.see("end")
        c.configure(state="disabled")

    # ───────────────────────── Clic derecho y atajos ─────────────────────────
    def _instalar_menus(self):
        for w in [self.url, self.consola] + self._entradas:
            self._menu(w)

    def _menu(self, w):
        interno = getattr(w, "_entry", None) or getattr(w, "_textbox", None)
        if interno is None:
            return
        es_texto = isinstance(interno, tk.Text)
        solo_lectura = w is self.consola

        def seleccionar_todo(_e=None):
            if es_texto:
                interno.tag_add("sel", "1.0", "end-1c")
            else:
                interno.select_range(0, "end")
                interno.icursor("end")
            return "break"

        def mostrar(ev):
            interno.focus_set()
            m = tk.Menu(self, tearoff=0, bg=CARD2, fg=TXT, activebackground=ACCENT, activeforeground="white",
                        bd=0, relief="flat", font=(_FUENTES[0], 10))
            ev_estado = "disabled" if solo_lectura else "normal"
            m.add_command(label="  Cortar", state=ev_estado, command=lambda: interno.event_generate("<<Cut>>"))
            m.add_command(label="  Copiar", command=lambda: interno.event_generate("<<Copy>>"))
            m.add_command(label="  Pegar", state=ev_estado, command=lambda: interno.event_generate("<<Paste>>"))
            m.add_separator()
            m.add_command(label="  Seleccionar todo", command=seleccionar_todo)
            if solo_lectura:
                m.add_command(label="  Copiar todo el log", command=self._copiar_consola)
            try:
                m.tk_popup(ev.x_root, ev.y_root)
            finally:
                m.grab_release()

        interno.bind("<Button-3>", mostrar)
        interno.bind("<Control-a>", seleccionar_todo)
        interno.bind("<Control-A>", seleccionar_todo)

    # ───────────────────────── Eventos de los hilos ─────────────────────────
    def _drenar(self):
        logs = []
        try:
            for _ in range(200):  # tope por tick: la GUI nunca se bloquea drenando
                ev = self.eventos.get_nowait()
                if ev[0] == "log":
                    logs.append((ev[1], ev[2]))
                elif ev[0] == "led":
                    if ev[1] in self.leds:
                        self.leds[ev[1]].configure(text_color=LED[ev[2]])
                        self.led_txt[ev[1]].configure(text=ESTADO_TXT[ev[2]])
                elif ev[0] == "progress":
                    self._prog(ev[1])
                    self.pct.configure(text=f"{int(ev[1] * 100)}%")
                    self.estado.configure(text=ev[2])
                    self.pill.configure(text="Pipeline activo", text_color=OK)
                    if ev[2][:1].isdigit() and ev[2][1:2] == "/":
                        self._pintar_pasos(int(ev[2][0]) - 1)
                    elif ev[2] == "Completado":
                        self._pintar_pasos(len(ETAPAS), terminado=True)
                elif ev[0] == "clip":
                    self._agregar_clip(ev[1], ev[2] if len(ev) > 2 else "")
                elif ev[0] == "stats":
                    for k in ("generados", "favoritos", "videos", "publicados", "rechazados"):
                        if k in self.stat_lbl:
                            self.stat_lbl[k].configure(text=str(ev[1].get(k, 0)))
                elif ev[0] == "preview":
                    self._mostrar_preview(ev[1])
                elif ev[0] == "gasto":
                    self.stat_lbl["gasto"].configure(text=f"${ev[1]['hoy']:.2f}")
                    self.gasto_sub.configure(text=f"Gemini hoy · tope ${ev[1]['limite']:.2f}")
                elif ev[0] == "config":
                    self._rellenar_config()
                elif ev[0] == "biblioteca":
                    self._pedir_refresco()
                elif ev[0] == "done":
                    self.activo = False
                    self.led_hilo.configure(text_color=LED["idle"])
                    self.estado.configure(text="En espera")
                    self.pill.configure(text="En espera", text_color=MUTED)
                    self._refrescar_boton()
        except queue.Empty:
            pass
        if logs:
            self._log_lote(logs)
        self.after(100, self._drenar)

    def _cerrar(self):
        self.ctrl.detener()
        self.destroy()


class Reproductor(ctk.CTkToplevel):
    """Vista previa del clip dentro de la app (sin audio). Decodifica en un HILO aparte y la ventana solo pinta
    el último fotograma: la interfaz no se traba. Para escucharlo: «Abrir con sonido»."""

    def __init__(self, master, ruta: str, titulo: str, abrir_sistema):
        import threading
        import cv2
        super().__init__(master)
        self.cv2, self._lock = cv2, threading.Lock()
        self.title(titulo[:60])
        self.geometry("410x800")
        self.configure(fg_color=BG)
        self.cap = cv2.VideoCapture(ruta)
        self.fps = min(self.cap.get(cv2.CAP_PROP_FPS) or 25, 30)
        self._frame, self._vivo, self.pausa = None, True, False
        self.lbl = tk.Label(self, bg=BG)
        self.lbl.pack(pady=(16, 10))
        fila = ctk.CTkFrame(self, fg_color="transparent")
        fila.pack()
        self.btn = boton(fila, "Pausa", "stop", self._alternar, "suave", alto=34)
        self.btn.pack(side="left", padx=4)
        boton(fila, "Abrir con sonido", "play", lambda: abrir_sistema(ruta), "primario", alto=34).pack(side="left", padx=4)
        ctk.CTkLabel(self, text="Vista previa sin audio", font=F(11), text_color=MUTED).pack(pady=8)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)
        self.after(150, self.lift)
        threading.Thread(target=self._decodificar, daemon=True, name="reproductor").start()
        self._pintar()

    def _alternar(self):
        self.pausa = not self.pausa
        self.btn.configure(text="  Seguir" if self.pausa else "  Pausa")

    def _decodificar(self):
        cv2, cadencia = self.cv2, 1.0 / self.fps
        try:
            while self._vivo:
                t0 = time.time()
                if self.pausa:
                    time.sleep(0.05)
                    continue
                ok, frame = self.cap.read()
                if not ok:  # al terminar, vuelve a empezar
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    continue
                rgb = cv2.cvtColor(cv2.resize(frame, (360, 640), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
                with self._lock:
                    self._frame = rgb
                time.sleep(max(0.0, cadencia - (time.time() - t0)))
        finally:
            self.cap.release()

    def _pintar(self):
        if not self._vivo:
            return
        with self._lock:
            f, self._frame = self._frame, None
        if f is not None:
            self.foto = ImageTk.PhotoImage(Image.fromarray(f))  # referencia para que Tk no la borre
            self.lbl.configure(image=self.foto)
        self.after(int(1000 / self.fps), self._pintar)

    def _cerrar(self):
        self._vivo = False  # el hilo libera el vídeo al salir
        self.destroy()
