"""Análisis de viralidad con Gemini (API nativa de Google AI Studio): momentos, títulos y descripciones."""
from __future__ import annotations

import bisect
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import requests

from config import Config
from gasto import GASTO

log = logging.getLogger("zt.analyzer")
API = "https://generativelanguage.googleapis.com/v1beta"


@dataclass
class Clip:
    start: float
    end: float
    score: float
    title: str
    hook: str = ""
    reason: str = ""
    titulo_pantalla: str = ""  # texto grande de los primeros segundos (solo si ayuda a retener)
    descripcion: str = ""
    hashtags: list[str] = field(default_factory=list)
    category: str = "general"  # careo, chisme, cura, romance, gala, general
    dia: str = ""  # Día del reality (ej. 'Día 1')
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    path: Path | None = None  # se rellena cuando editor.py renderiza
    palabras: list | None = None  # subtítulos corregidos con Gemini (si no, se usan los de Whisper)
    texto: str = ""  # texto hablado corregido
    modo_encuadre: str = "auto"  # auto, gamer, reaccion, charla, split_2, centrado, manual_crop
    crop_x_percent: float = 0.5
    crop_x: int | None = None
    subtitulos_activo: bool = True
    color: str = "#6366f1"

    @property
    def duration(self) -> float:
        return self.end - self.start


def _prop(tipo: str, **extra) -> dict:
    return {"type": tipo, **extra}


# Esquema: obliga a Gemini a devolver JSON válido (sin markdown ni texto extra)
SCHEMA = {
    "type": "OBJECT",
    "properties": {"clips": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "start": _prop("NUMBER"), "end": _prop("NUMBER"), "score": _prop("NUMBER"),
        "hook_score": _prop("NUMBER"), "context_score": _prop("NUMBER"),
        "climax_score": _prop("NUMBER"), "pacing_score": _prop("NUMBER"),
        "title": _prop("STRING"), "hook": _prop("STRING"), "reason": _prop("STRING"),
        "screen_title": _prop("STRING"), "description": _prop("STRING"),
        "category": _prop("STRING"),
        "hashtags": _prop("ARRAY", items=_prop("STRING")),
    }, "required": ["start", "end", "score", "title", "description"]}}},
    "required": ["clips"],
}

# Modelos de respaldo ordenados por disponibilidad vigente en Google AI Studio.
FALLBACKS = [
    "gemini-3.8-flash",
    "gemini-flash-latest",
    "gemini-3.7-flash",
    "gemini-3.5-flash",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
]

# Esquema para Pasada 2 (Juez Multimodal que ve/escucha el micro-clip real antes de aprobarlo)
JUEZ_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "aprobar": _prop("BOOLEAN"),
        "score": _prop("NUMBER"),
        "hook_score": _prop("NUMBER"),
        "context_score": _prop("NUMBER"),
        "climax_score": _prop("NUMBER"),
        "pacing_score": _prop("NUMBER"),
        "start_rel": _prop("NUMBER"),
        "end_rel": _prop("NUMBER"),
        "title": _prop("STRING"),
        "hook": _prop("STRING"),
        "reason": _prop("STRING"),
        "screen_title": _prop("STRING"),
        "description": _prop("STRING"),
        "category": _prop("STRING"),
        "hashtags": _prop("ARRAY", items=_prop("STRING")),
    },
    "required": ["aprobar", "score", "title", "description"],
}

# Esquema para Pasada 3 (Torneo comparativo Arena: elimina inflación de notas comparando finalistas entre sí)
ARENA_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "evaluaciones": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "idx": _prop("INTEGER"),
            "rank": _prop("INTEGER"),
            "descartar_vs_top": _prop("BOOLEAN"),
            "motivo": _prop("STRING"),
        }, "required": ["idx", "rank", "descartar_vs_top"]}},
    },
    "required": ["evaluaciones"],
}


CONSENSUS_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "confirmar": _prop("BOOLEAN"),
        "nota_real": _prop("NUMBER"),
        "motivo": _prop("STRING"),
    },
    "required": ["confirmar", "nota_real"],
}


_MODELO_OK: str | None = None  # el último modelo que respondió: se usa primero (evita un 404 en cada llamada)
_MODELOS_404: set[str] = set()  # modelos que devolvieron 404/no-encontrado en esta sesión
_MODELOS_CUOTA_DIA: dict[str, float] = {}  # modelo -> epoch hasta cuando se omite por cuota diaria (PerDay)
_MODELOS_CUOTA_DIA_CLAVES: dict[tuple[str, str], float] = {}  # (sufijo_clave, modelo) -> epoch cuota diaria


def _claves_gemini(cfg: Config) -> list[str]:
    """Permite 1 API Key o varias separadas por coma/espacio/salto de línea para rotar automáticamente en 429."""
    raw = str(getattr(cfg, "gemini_api_key", "") or "")
    claves = [k.strip() for k in re.split(r"[\s,;]+", raw) if k.strip()]
    vistas: list[str] = []
    for k in claves:
        if k not in vistas:
            vistas.append(k)
    return vistas


def _modelo_disponible(m: str, cfg: Config | None = None) -> bool:
    if not m or m in _MODELOS_404:
        return False
    ahora = time.time()
    if _MODELOS_CUOTA_DIA.get(m, 0.0) > ahora:
        return False
    if cfg is not None:
        claves = _claves_gemini(cfg)
        if claves and all(_MODELOS_CUOTA_DIA_CLAVES.get((k[-8:], m), 0.0) > ahora for k in claves):
            return False
    return True


def _extraer_texto_gemini(r_json: dict) -> str:
    """Extrae de forma segura el texto de la respuesta de Gemini sin lanzar KeyError si falta 'content' o 'parts'."""
    if not isinstance(r_json, dict):
        return ""
    cands = r_json.get("candidates")
    if not isinstance(cands, list) or not cands:
        return ""
    cand0 = cands[0] if isinstance(cands[0], dict) else {}
    content = cand0.get("content") if isinstance(cand0.get("content"), dict) else {}
    partes = content.get("parts") if isinstance(content.get("parts"), list) else []
    return "".join(str(p.get("text", "")) for p in partes if isinstance(p, dict) and not p.get("thought")).strip()


def _modelos(cfg: Config) -> list[str]:
    base = [cfg.gemini_model] + [m for m in FALLBACKS if m != cfg.gemini_model]
    ordenados = ([_MODELO_OK] + [m for m in base if m != _MODELO_OK]) if _MODELO_OK else base
    vivos = [m for m in ordenados if _modelo_disponible(m, cfg)]
    return vivos or [m for m in ordenados if m and m not in _MODELOS_404] or ordenados


def _modelos_calidad(cfg: Config) -> list[str]:
    """Prioriza siempre modelos completos (no-lite) para Juez Multimodal y Torneo Arena."""
    base = [cfg.gemini_model] + [m for m in FALLBACKS if m != cfg.gemini_model]
    vivos = [m for m in base if _modelo_disponible(m, cfg)]
    ordenados = vivos or [m for m in base if m and m not in _MODELOS_404] or base
    no_lite = [m for m in ordenados if "lite" not in m.lower()]
    lite = [m for m in ordenados if "lite" in m.lower()]
    return no_lite + lite


def _modelos_rutina(cfg: Config) -> list[str]:
    """Equipo de alto cupo (-lite primero) para Pasada 1, corrección y tareas masivas;
    preserva la cuota diaria limitada de los modelos completos para Juez Multimodal y Arena."""
    base = [cfg.gemini_model] + [m for m in FALLBACKS if m != cfg.gemini_model]
    ordenados = (
        [_MODELO_OK] + [m for m in base if m != _MODELO_OK]
        if (_MODELO_OK and "lite" in _MODELO_OK.lower())
        else base
    )
    vivos = [m for m in ordenados if _modelo_disponible(m, cfg)]
    elegibles = vivos or [m for m in ordenados if m and m not in _MODELOS_404] or ordenados
    lite = [m for m in elegibles if "lite" in m.lower()]
    no_lite = [m for m in elegibles if "lite" not in m.lower()]
    return lite + no_lite


class GeminiKeyError(RuntimeError):
    """Error fatal cuando la API Key de Gemini es inválida o no pertenece a AI Studio."""


def _llamar(modelo: str, body: dict, cfg: Config):
    """Devuelve la respuesta OK, o None si hay que probar otro modelo (retirado, sin cupo, timeout).
    Si hay varias API Keys configuradas, rota automáticamente entre claves antes de rendirse con este modelo.
    Lanza GeminiKeyError de inmediato si todas las claves de API son rechazadas por Google AI Studio."""
    ahora = time.time()
    if modelo in _MODELOS_404 or _MODELOS_CUOTA_DIA.get(modelo, 0.0) > ahora:
        return None
    claves = _claves_gemini(cfg)
    if not claves:
        return None
    GASTO.verificar()  # si ya se gastó el presupuesto del día, no se llama

    ultimo_key_err: GeminiKeyError | None = None
    for idx_k, clave in enumerate(claves):
        if _MODELOS_CUOTA_DIA_CLAVES.get((clave[-8:], modelo), 0.0) > time.time():
            continue
        for intento in range(1, 3):
            try:
                r = requests.post(f"{API}/models/{modelo}:generateContent", json=body, timeout=60,
                                  headers={"x-goog-api-key": clave})
            except requests.exceptions.Timeout:
                log.warning("Timeout (60s) con Gemini '%s' en intento %d/2.", modelo, intento)
                if intento >= 2:
                    break
                time.sleep(1.5)
                continue
            except requests.exceptions.RequestException as ex:
                log.warning("Error de red con Gemini '%s': %s", modelo, ex)
                break

            _r_ok = getattr(r, "ok", None)
            if _r_ok is None:
                _r_ok = 200 <= int(getattr(r, "status_code", 0) or 0) < 300
            if _r_ok:
                global _MODELO_OK
                # No fijar un modelo '-lite' como preferido global sobre modelos completos
                if "lite" not in str(modelo).lower():
                    _MODELO_OK = modelo
                try:
                    GASTO.registrar(modelo, r.json().get("usageMetadata", {}))
                except Exception:
                    pass
                return r
            err_txt = (r.text or "")[:1500]
            if r.status_code in (400, 401, 403) and any(k in err_txt for k in ("API_KEY_INVALID", "API key not valid", "CREDENTIALS", "UNAUTHENTICATED", "PERMISSION_DENIED")):
                ultimo_key_err = GeminiKeyError(f"API Key de Gemini rechazada ({r.status_code}): {err_txt[:140]}")
                break
            if r.status_code in (404, 403):  # modelo retirado o sin acceso
                _MODELOS_404.add(modelo)
                log.warning("Gemini '%s' no disponible (%s). Se omite en futuras llamadas.", modelo, r.status_code)
                return None
            if r.status_code == 429:
                err_low = err_txt.lower()
                if any(k in err_low for k in ("perday", "per_day", "requestsperday", "free_tier_requests", "daily")):
                    _MODELOS_CUOTA_DIA_CLAVES[(clave[-8:], modelo)] = time.time() + 1800.0
                    if len(claves) == 1 or idx_k == len(claves) - 1:
                        if all(_MODELOS_CUOTA_DIA_CLAVES.get((k[-8:], modelo), 0.0) > time.time() for k in claves):
                            _MODELOS_CUOTA_DIA[modelo] = time.time() + 1800.0
                    log.warning("Gemini '%s' alcanzó su cuota diaria (429 PerDay) en clave #%d; rotando sin espera.", modelo, idx_k + 1)
                    break
            if r.status_code in (429, 500, 503):  # límite por minuto / servidor ocupado
                if intento >= 2:
                    log.warning("Gemini %s persistente en '%s'. Omitiendo por ahora.", r.status_code, modelo)
                    break
                espera = 4.0 if r.status_code == 429 else 2.5
                log.warning("Gemini %s en '%s'; reintento en %.1fs…", r.status_code, modelo, espera)
                time.sleep(espera)
                continue
            r.raise_for_status()  # otros errores reales de petición
    if ultimo_key_err and len(claves) == 1:
        raise ultimo_key_err
    if ultimo_key_err and all(_MODELOS_CUOTA_DIA_CLAVES.get((k[-8:], modelo), 0.0) <= time.time() for k in claves):
        raise ultimo_key_err
    return None


def _auditar_densidad_clip(
    ini: float,
    fin: float,
    segs: list[dict],
    palabras: list[dict],
    picos_audio: list[dict] | None = None,
) -> dict:
    """Mide densidad real de diálogo y energía vocal dentro de un rango [ini, fin] para detectar clips vacíos."""
    dur = max(1.0, float(fin) - float(ini))
    pals_c = [
        w for w in (palabras or [])
        if float(w.get("e", 0.0)) >= ini - 0.15 and float(w.get("s", 0.0)) <= fin + 0.15
        and any(ch.isalpha() for ch in str(w.get("w", "")))
    ]
    if pals_c:
        n_palabras = len(pals_c)
        t_habla = sum(max(0.08, min(fin, float(w["e"])) - max(ini, float(w["s"]))) for w in pals_c)
        span_habla = max(0.0, float(pals_c[-1]["e"]) - float(pals_c[0]["s"]))
        puntos = [ini] + [max(ini, min(fin, float(w["s"]))) for w in pals_c] + [fin]
        fines_p = [ini] + [max(ini, min(fin, float(w["e"]))) for w in pals_c] + [fin]
        gaps = [max(0.0, float(puntos[k + 1]) - float(fines_p[k])) for k in range(len(puntos) - 1)]
        max_sil = max(gaps) if gaps else dur
    else:
        segs_c = [s for s in (segs or []) if float(s.get("end", 0.0)) >= ini - 0.5 and float(s.get("start", 0.0)) <= fin + 0.5]
        txt_c = " ".join(str(s.get("text", "")).strip() for s in segs_c).split()
        n_palabras = len([w for w in txt_c if any(ch.isalpha() for ch in w)])
        t_habla = sum(max(0.0, min(fin, float(s["end"])) - max(ini, float(s["start"]))) for s in segs_c)
        if segs_c:
            span_habla = max(0.0, min(fin, float(segs_c[-1]["end"])) - max(ini, float(segs_c[0]["start"])))
        else:
            span_habla = 0.0
        max_sil = max(0.0, dur - t_habla)

    pct_habla = min(1.0, t_habla / dur)
    picos_en = [
        p for p in (picos_audio or [])
        if (ini - 0.8) <= float(p.get("pico_seg", p.get("start", -99))) <= (fin + 0.8)
    ]
    picos_total = len(picos_en)
    picos_voz = sum(1 for p in picos_en if p.get("es_voz_humana", True))

    hay_telemetria = bool(segs) or (isinstance(picos_audio, list) and len(picos_audio) > 0)
    sospecha_vacio = bool(
        hay_telemetria and picos_total == 0 and (
            n_palabras < 10
            or (dur >= 14.0 and pct_habla < 0.24 and span_habla < 9.5)
            or (max_sil >= max(8.0, dur * 0.50))
        )
    )
    vacio_duro = bool(
        hay_telemetria and picos_total == 0 and dur >= 14.0 and (
            n_palabras < 7
            or (pct_habla < 0.23 and span_habla < 9.0)
            or (max_sil >= max(10.0, dur * 0.58) and n_palabras < 14)
        )
    )
    resumen = f"{n_palabras} palabras ({pct_habla * 100:.0f}% habla, span {span_habla:.1f}s) · {picos_voz} picos voz/{picos_total} total · silencio máx {max_sil:.1f}s"
    return {
        "dur": round(dur, 2),
        "n_palabras": n_palabras,
        "pct_habla": round(pct_habla, 3),
        "span_habla": round(span_habla, 2),
        "picos_voz": picos_voz,
        "picos_total": picos_total,
        "max_silencio": round(max_sil, 2),
        "sospecha_vacio": sospecha_vacio,
        "vacio_duro": vacio_duro,
        "resumen": resumen,
    }


def _analizar_senales_transcript(segs: list[dict]) -> str:
    """Detecta densidad verbal, turnos rápidos (debate/banter), preguntas detonantes y pausas de cambio de tema."""
    if not segs:
        return ""
    pistas = []
    # 1. Tramos de 30s con alta densidad verbal o intercambio rápido
    bloques: dict[int, list[dict]] = {}
    for s in segs:
        b_idx = int(float(s.get("start", 0.0)) // 30)
        bloques.setdefault(b_idx, []).append(s)

    tramos_intensos = []
    for b_idx, lista in sorted(bloques.items()):
        palabras_b = sum(len(str(x.get("text", "")).split()) for x in lista)
        exclam = sum(str(x.get("text", "")).count("!") + str(x.get("text", "")).count("?") for x in lista)
        risas = sum(1 for x in lista if any(r in str(x.get("text", "")).lower() for r in ("jaja", "haha", "jejej", "risa")))
        if len(lista) >= 7 or palabras_b >= 85 or exclam >= 3 or risas >= 1:
            t_ini = b_idx * 30
            t_fin = t_ini + 30
            etiquetas = []
            if exclam >= 3:
                etiquetas.append("tensión/preguntas/exclamaciones")
            if len(lista) >= 8:
                etiquetas.append("intercambio rápido/debate")
            if palabras_b >= 90:
                etiquetas.append("alta intensidad verbal")
            if risas >= 1:
                etiquetas.append("risas")
            tramos_intensos.append((palabras_b + exclam * 10 + len(lista) * 3, t_ini, t_fin, ", ".join(etiquetas)))

    tramos_intensos.sort(key=lambda x: -x[0])
    for _, t_i, t_f, etq in tramos_intensos[:6]:
        pistas.append(f"  * {t_i}s–{t_f}s ({t_i // 60:02d}:{t_i % 60:02d}–{t_f // 60:02d}:{t_f % 60:02d}): {etq}")

    return "\n".join(pistas)


def _resumir_caras_ventana(video_path: Path | None, a: float, b: float, paso_s: float = 15.0) -> str:
    """Muestrea keyframes ligeros (320x180) para informar a Gemini dónde hay caras/diálogos o reacciones (~2s por ventana)."""
    if not video_path or not Path(video_path).is_file():
        return ""
    dur = max(0.0, b - a)
    if dur < 5.0:
        return ""
    try:
        import editor as _ed
        det = _ed._crear_detector()
    except Exception:
        return ""

    step = max(paso_s, dur / 16.0)
    muestras = []
    try:
        for k, frame in enumerate(_ed._frames(Path(video_path), a, dur, step, 320, 180, solo_keyframes=True)):
            t_abs = a + k * step
            caras = det(frame)
            caras_reales = [c for c in caras if c[2] >= 0.04]
            n_c = len(caras_reales)
            esq = any(_ed._es_facecam_esquina(c[0], c[1], c[2]) for c in caras)
            muestras.append((t_abs, n_c, esq))
    except Exception:
        return ""

    if not muestras:
        return ""

    # Agrupar muestras en bloques de ~60s para texto compacto
    resumen = []
    bloque_sz = max(1, int(round(60.0 / step)))
    for i in range(0, len(muestras), bloque_sz):
        sub = muestras[i:i + bloque_sz]
        t0 = int(sub[0][0])
        t1 = int(min(b, sub[-1][0] + step))
        avg_c = sum(x[1] for x in sub) / len(sub)
        frac_esq = sum(1 for x in sub if x[2]) / len(sub)
        if frac_esq >= 0.45:
            desc = "plano GAMER/STREAMER (cámara pequeña fija en esquina + contenido de juego/vídeo)"
        elif avg_c >= 1.6:
            desc = "plano SPLIT / CAREO (2+ rostros visibles frente a frente: diálogo o debate)"
        elif avg_c >= 0.65:
            desc = "plano CHARLA / MONÓLOGO (1 rostro dominante en primer plano)"
        else:
            desc = "plano CINEMÁTICO / GAMEPLAY PURO (sin cámara de rostro fija; acción, tráiler o B-roll)"
        resumen.append(f"  * {t0}s–{t1}s ({t0 // 60:02d}:{t0 % 60:02d}–{t1 // 60:02d}:{t1 % 60:02d}): {desc}")
    return "\n".join(resumen[:12])


_SIGLAS_COPY = frozenset({
    "GTA", "NPC", "NPCS", "HUD", "PC", "PS5", "PS4", "XBOX", "IRL", "TTS", "AFK",
    "POV", "VIP", "DM", "HD", "4K", "IA", "AI", "RD", "USA", "UK", "TV", "DLC",
    "FPS", "RP", "CEO", "F1", "UFC", "NBA", "MLB", "KO", "GG", "XD", "LOL", "OMG",
    "WTF", "CS2", "IRL", "IRL", "VOD", "FIFA", "EA", "FC",
})


def _nombre_creador_desde_contexto(cfg: Config) -> str:
    """Extrae el nombre real del canal/streamer si está disponible en cfg.contexto."""
    ctx = str(getattr(cfg, "contexto", "") or "")
    m = re.search(r"Canal\s*/\s*Creador\s*:\s*([^\n·|]+)", ctx, re.IGNORECASE)
    if not m:
        return ""
    nom = re.sub(r"\s+", " ", m.group(1)).strip(" -–·")
    if not nom or nom.lower() in ("streamer", "creador", "canal", "desconocido", "none", "n/a"):
        return ""
    return nom[:48]


def _pulir_copys_naturales(
    title: str,
    description: str,
    screen_title: str = "",
    canal: str = "",
) -> tuple[str, str, str]:
    """Limpia tono robótico/clickbait artificial (MAYÚSCULAS gritadas, 'El streamer...', 'En este clip...') en copys."""
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    d = re.sub(r"\s+", " ", str(description or "")).strip()
    s = re.sub(r"\s+", " ", str(screen_title or "")).strip()
    canal_c = re.sub(r"\s+", " ", str(canal or "")).strip()

    def _reemplazar_meta(txt: str) -> str:
        if not txt:
            return txt
        txt = re.sub(r"^(?:en este (?:clip|v[ií]deo|directo)|in this (?:clip|video))[:,.\s]+", "", txt, flags=re.IGNORECASE)
        if canal_c:
            txt = re.sub(r"\bal\s+(?:streamer|creador(?:\s+de\s+contenido)?|jugador)\b", f"a {canal_c}", txt, flags=re.IGNORECASE)
            txt = re.sub(r"\bdel\s+(?:streamer|creador(?:\s+de\s+contenido)?|jugador)\b", f"de {canal_c}", txt, flags=re.IGNORECASE)
            txt = re.sub(r"\b(?:el\s+(?:streamer|creador(?:\s+de\s+contenido)?|jugador)|the\s+streamer)\b", canal_c, txt, flags=re.IGNORECASE)
        else:
            txt = re.sub(r"^(?:el\s+(?:streamer|creador)|the\s+streamer)\s+(?:se\s+)?", "", txt, flags=re.IGNORECASE)
        txt = txt.strip()
        if txt and txt[0].islower():
            txt = txt[0].upper() + txt[1:]
        return txt

    # Quitar signos de exclamación gritados envolviendo todo el título ("¡SALTO ÉPICO!")
    if t.startswith("¡") and t.endswith("!"):
        t = t[1:-1].strip()
    t = re.sub(r"!{2,}", "!", t)
    t = re.sub(r"\?{2,}", "?", t)

    # Si el título vino en MAYÚSCULAS sostenidas (>72% mayúsculas), pasarlo a oración natural conservando siglas y canal
    letras = [ch for ch in t if ch.isalpha()]
    if len(letras) >= 6 and (sum(1 for ch in letras if ch.isupper()) / len(letras)) >= 0.72:
        canal_tokens = {w.lower(): w for w in re.findall(r"[A-Za-zÀ-ÿ0-9]+", canal_c)} if canal_c else {}
        palabras_t = t.split()
        out_p: list[str] = []
        for idx_w, w in enumerate(palabras_t):
            core = re.sub(r"^[^\wÀ-ÿ]+|[^\wÀ-ÿ]+$", "", w)
            core_up = core.upper()
            core_lo = core.lower()
            if core_lo in canal_tokens:
                rep = canal_tokens[core_lo]
            elif core_up in _SIGLAS_COPY or (len(core) <= 4 and re.fullmatch(r"[IVX0-9]+", core_up)):
                rep = core_up
            else:
                rep = core_lo.capitalize() if idx_w == 0 else core_lo
            out_p.append(w.replace(core, rep, 1) if core else w)
        t = " ".join(out_p)

    t = _reemplazar_meta(t).rstrip(".")
    d = re.sub(r"!{2,}", "!", _reemplazar_meta(d))
    s = re.sub(r"[¡!,\.;:]+$", "", s).lstrip("¡").strip()
    return t[:90], d, s


def _instrucciones(
    cfg: Config,
    ventana: tuple | None = None,
    clips_existentes: list[dict] | None = None,
    senales_audio: str = "",
    senales_caras: str = "",
    senales_ritmo: str = "",
    transcript_lang: str = "",
    tiene_vision: bool = False,
    tiene_spk: bool = False,
    perfil_streamer: str = "mixto",
) -> str:
    ctx = (f"CONTEXTO DEL VÍDEO (úsalo para entender el tema, nombrar bien a las personas y captar la situación): {cfg.contexto}\n"
           if cfg.contexto else "")
    lang_eff = str(transcript_lang or getattr(cfg, "idioma", "es") or "es").strip().lower()
    es_ingles = lang_eff.startswith("en")
    paises = getattr(cfg, "paises_jergas", []) or []
    reg_txt = f" ({', '.join(paises)})" if paises else ""
    jerga = ("" if es_ingles else (
        f"El transcript puede incluir jerga regional{reg_txt} o errores fonéticos de Whisper. Vocabulario de referencia: "
        f"{cfg.glosario}. Interprétalo según el contexto real del hablante.\n" if cfg.glosario.strip() else ""
    ))

    senales_bloque = ""
    if senales_audio or senales_caras or senales_ritmo:
        partes_s = ["\nSEÑALES MULTIMODALES DETECTADAS EN ESTE BLOQUE (úsalas para afinar intensidad, caras y situación):"]
        if senales_audio:
            partes_s.append("• PICOS DE INTENSIDAD ACÚSTICA (+dB, gritos, risas, clímax):\n" + senales_audio)
        if senales_ritmo:
            partes_s.append("• PICOS DE RITMO VERBAL / TENSIÓN EN EL DIÁLOGO:\n" + senales_ritmo)
        if senales_caras:
            partes_s.append("• PRESENCIA VISUAL DE CARAS Y SITUACIÓN EN CÁMARA:\n" + senales_caras)
        senales_bloque = "\n".join(partes_s) + "\n"

    exclusion = ""
    if clips_existentes:
        detalles = []
        for ce in clips_existentes:
            e_ini = float(ce.get("inicio") or ce.get("start") or 0.0)
            e_dur = float(ce.get("duracion") or ce.get("duration") or 0.0)
            e_fin = float(ce.get("fin") or ce.get("end") or (e_ini + e_dur))
            tit = str(ce.get("titulo") or ce.get("title") or "Clip existente")
            if e_fin > e_ini:
                detalles.append(f"  * De {e_ini:.0f}s a {e_fin:.0f}s (min {e_ini/60:.1f} - {e_fin/60:.1f}): \"{tit}\"")
        if detalles:
            lista_clips = "\n".join(detalles[:35])
            exclusion = (
                f"\n⛔ REGLAS MUY ESTRICTAS DE NO-REPETICIÓN Y NO-CONTINUIDAD:\n"
                f"Este vídeo YA TIENE {len(detalles)} clips generados en los siguientes momentos exactos:\n"
                f"{lista_clips}\n"
                f"CONDICIONES OBLIGATORIAS:\n"
                f"1. PROHIBICIÓN TOTAL DE REPETIR O SOLAPAR: No propongas NINGÚN clip dentro de esos intervalos.\n"
                f"2. CERO CONTINUIDAD: No elijas fragmentos pegados ni continuos a los clips existentes (debe haber al menos 25 a 30 segundos de separación temporal).\n"
                f"3. NADA REPETITIVO NI REDUNDANTE: No repitas el mismo tema, chiste o argumento que ya se tocó en los clips previos. "
                f"Busca momentos TOTALMENTE FRESCOS con otra temática, otra anécdota, otro giro o debate del vídeo que aún no haya sido extraído.\n"
                f"4. TODAS LAS VARIANTES DE CALIDAD: Explora estilos y señales distintas a los clips anteriores "
                f"(si ya hay clips hablados, busca jugadas/reacciones visuales sin diálogo mediante collages y PiP CAM, "
                f"picos de tensión sonora, sustos, fails, careos, confesiones o remates breves de alto impacto).\n"
            )

    tramos_instruccion = ""
    if getattr(cfg, "tramos_tiempo", None):
        lineas_tramos = []
        for t_ini, t_fin in cfg.tramos_tiempo:
            t_ini_m = f"{int(t_ini // 60):02d}:{int(t_ini % 60):02d}"
            t_fin_m = f"{int(t_fin // 60):02d}:{int(t_fin % 60):02d}"
            lineas_tramos.append(f"  * Intervalo autorizado: De {t_ini:.0f}s ({t_ini_m}) a {t_fin:.0f}s ({t_fin_m})")
        if lineas_tramos:
            tramos_str = "\n".join(lineas_tramos)
            tramos_instruccion = (
                f"\nTRAMOS DE TIEMPO SELECCIONADOS POR EL USUARIO (OBLIGATORIO):\n"
                f"El usuario ha ordenado extraer clips ÚNICAMENTE dentro de los siguientes minutos/intervalos del vídeo:\n"
                f"{tramos_str}\n"
                f"REGLA ESTRICTA: Solo propone clips cuyos momentos ocurran DENTRO de esos intervalos autorizados. "
                f"Cualquier parte del vídeo fuera de esos tramos debe ser completamente ignorada.\n"
            )

    if ventana:
        i, n, a, b = ventana
        cantidad = (f"CALIDAD EXTREMA SOBRE CANTIDAD: este fragmento es la parte {i} de {n} del vídeo (minutos {a:.0f}–{b:.0f}). "
                    "Devuelve ÚNICAMENTE entre 0 y 3 momentos GENUINAMENTE entretenidos, memorables o virales que un espectador real querría ver y compartir. "
                    "NO clipees por clipear ni te sientas obligado a sacar 1 clip de esta ventana: si solo hay gameplay de relleno, conducción normal sin giro ni chiste, menús o NPCs, devuelve EXACTAMENTE {\"clips\": []}. "
                    "Es mucho mejor 0 clips excelentes que 1 clip vacío. No mires el resto del vídeo.\n")
    else:
        cantidad = (f"CALIDAD EXTREMA SOBRE CANTIDAD: devuelve SOLO los momentos que de verdad valgan la pena (hasta {cfg.max_clips}). "
                    "Si el vídeo tiene pocos momentos fuertes, devuelve menos; nunca metas relleno.\n")

    es_reality = (
        getattr(cfg, "modo_reality", False)
        or getattr(cfg, "modo_directo", "") == "alofoke"
        or "casa de alofoke" in (cfg.contexto or "").lower()
    )
    criterio_usuario = str(getattr(cfg, "criterio_ia", "") or "").strip()
    gustos_bib = _perfil_gustos_usuario(cfg)
    if gustos_bib:
        criterio_usuario = f"{criterio_usuario}\n{gustos_bib}".strip() if criterio_usuario else gustos_bib
    modo_directo = str(getattr(cfg, "modo_directo", "general") or "general").strip().lower()
    modo_enc = str(getattr(cfg, "modo_encuadre", "auto") or "auto").strip().lower()

    enfoque_custom = (
        f"\nINSTRUCCIÓN PRIORITARIA DEL CREADOR (CUMPLE ESTO ESTRICTAMENTE): {criterio_usuario}\n"
        if criterio_usuario else ""
    )

    # Inferencia automática de nicho desde el contexto si el usuario dejó "general"
    ctx_low = (cfg.contexto or "").lower()
    if modo_directo in ("", "general", "auto") and ctx_low:
        if any(k in ctx_low for k in ("fútbol", "futbol", "gol", "champions", "partido", "nba", "ufc", "boxeo", "deporte", "liga")):
            modo_directo = "deportes"
        elif any(k in ctx_low for k in ("gta", "valorant", "fortnite", "minecraft", "warzone", "lol", "cs2", "gameplay", "twitch")):
            modo_directo = "gaming"
        elif any(k in ctx_low for k in ("podcast", "entrevista", "charla", "episodio", "debate")):
            modo_directo = "podcast"
        elif any(k in ctx_low for k in ("reacción", "reaccion", "reaccionando")):
            modo_directo = "reaccion"
        elif any(k in ctx_low for k in ("irl", "vlog", "viaje", "calle", "en vivo")):
            modo_directo = "irl"
        elif any(k in ctx_low for k in ("tutorial", "curso", "documental", "clase", "explicación", "ciencia", "historia")):
            modo_directo = "educativo"
        elif any(k in ctx_low for k in ("concierto", "freestyle", "rap", "música", "musica", "show", "sesión")):
            modo_directo = "musica"

    # Guía editorial adaptada al plano visual y categoría de contenido
    if modo_directo == "gaming" or modo_enc in ("gamer", "streamer_pro"):
        guia_plano = (
            "\nENFOQUE DE CONTENIDO GAMING & STREAMING (GTA 6, SHOOTERS, GAMEPLAY, CLIPS):\n"
            "- Prioriza misiones épicas, persecuciones policiales, trailers/cinemáticas impactantes, fails absurdos, "
            "clutches imposibles, bugs graciosos, reacciones explosivas del streamer y humor rápido con el chat.\n"
            "- En gameplays o trailers (ej. GTA 6) con diálogos breves, apóyate en picos de audio, tensión visual/musical y cambios de escena sin exigir discursos largos.\n"
        )
    elif modo_directo == "podcast" or modo_enc == "split_2":
        guia_plano = (
            "\nENFOQUE PODCAST / ENTREVISTA / PLANO DIVIDIDO (2 PERSONAS):\n"
            "- Prioriza preguntas incómodas con su respuesta completa, choques de opinión, confesiones, cifras o anécdotas con cierre potente.\n"
            "- Nunca cortes justo cuando el segundo interlocutor va a responder o rematar.\n"
        )
    elif modo_directo == "reaccion" or modo_enc == "reaccion":
        guia_plano = (
            "\nENFOQUE VIDEO-REACCIÓN:\n"
            "- Prioriza el momento exacto en que pasa algo llamativo en el vídeo fuente seguido inmediatamente de la reacción, risa, shock o crítica del creador.\n"
        )
    elif modo_directo in ("deportes", "futbol"):
        guia_plano = (
            "\nENFOQUE DEPORTES / FÚTBOL / HIGHLIGHT DEPORTIVO:\n"
            "- Prioriza goles, atajadas milagrosas, jugadas polémicas, faltas/rojas, celebraciones eufóricas, narración al límite y análisis post-jugada con chispa.\n"
            "- Asegúrate de incluir la gestación inmediata de la jugada (3–6s previos) y la repetición o reacción de euforia posterior.\n"
        )
    elif modo_directo == "irl":
        guia_plano = (
            "\nENFOQUE IRL / VLOGS / CALLE:\n"
            "- Prioriza interacciones espontáneas con desconocidos, sustos, situaciones incómodas/cómicas en público, retos callejeros y giros inesperados de cámara.\n"
        )
    elif modo_directo == "educativo":
        guia_plano = (
            "\nENFOQUE EDUCATIVO / DOCUMENTAL / EXPLICATIVO:\n"
            "- Prioriza datos sorprendentes ('¿sabías que...?'), desmontar mitos, demostraciones prácticas paso a paso y conclusiones claras en una idea autocontenida.\n"
        )
    elif modo_directo == "musica":
        guia_plano = (
            "\nENFOQUE MÚSICA / FREESTYLE / SHOWS EN VIVO:\n"
            "- Prioriza punchlines letales, drops/cambios de beat explosivos, improvisaciones brillantes, agudos memorables y la reacción del público/jurado.\n"
            "- Respeta siempre el compás/verso completo sin cortar a mitad de frase rítmica.\n"
        )
    elif modo_enc in ("cinematic", "completo_blur"):
        guia_plano = (
            "\nENFOQUE CINEMÁTICO / VISUAL 16:9 COMPLETO:\n"
            "- Prioriza revelaciones de trama, momentos estéticos/tráilers, acción panorámica y frases contundentes que funcionen con pantalla panorámica enmarcada.\n"
        )
    elif modo_enc == "charla":
        guia_plano = (
            "\nENFOQUE CHARLA / STORYTELLING EN PRIMER PLANO:\n"
            "- Prioriza historias personales bien contadas, reflexiones virales, remates de humor y confesiones directas a cámara.\n"
        )
    else:
        guia_plano = ""
    if criterio_usuario or guia_plano:
        ctx = f"{enfoque_custom}{guia_plano}{ctx}"
    if es_reality:
        elenco_lc = str(getattr(cfg, "lacasa_elenco", "") or "").strip()
        sens_lc = str(getattr(cfg, "lacasa_sensibilidad", "alta") or "alta").strip().lower()
        hashtags_lc = str(getattr(cfg, "lacasa_hashtags", "") or "").strip() or "#LaCasaDeAlofoke #PlanetaAlofoke #Alofoke #SantiagoMatias #RD #Viral"
        extra_elenco = f"\nELENCO Y PARTICIPANTES PRIORITARIOS EN PANTALLA:\n{elenco_lc}\n" if elenco_lc else ""
        extra_sens = (
            "\nSENSIBILIDAD EXTREMA: No dejes pasar ninguna discusión breve, puya, mirada incómoda o chiste rápido relevante.\n"
            if sens_lc == "extrema" else
            ("\nSENSIBILIDAD MODERADA: Filtra solo los picos de máximo clímax, careos fuertes y momentos incontestables.\n" if sens_lc == "moderada" else "")
        )
        reality_prompt = (
            "\nMODO MAESTRO: REALITY SHOW 'LA CASA DE ALOFOKE' (24/7 EN DIRECTO):\n"
            "Este material es un reality show de convivencia continua 24 horas producido por Alofoke Media Group "
            "(con Santiago Matías / 'Alofoke' / 'Foke' como host y 'Jota' en la producción).\n"
            f"{extra_elenco}{extra_sens}"
            "Tu objetivo es seleccionar los momentos con MÁXIMO MORBO, TENSIÓN, COMEDIA VIRAL, DRAMA Y CONFLICTO que arrasan en TikTok.\n\n"
            "PATRONES EDITORIALES DE ALTO IMPACTO EN TIKTOK:\n"
            "1. MORBO, SENSUALIDAD Y LAZOS CALIENTES (categoría 'romance'):\n"
            "   - Bailes 'prendíos', perreo, coqueteos, miradas comprometedoras y desacato nocturno.\n"
            "   - Escenas en salas de vestir/vestidores de ropa (exclusivo vestidor, no baño privado), masajes en silencio o caricias.\n"
            "   - Situaciones donde hay poco diálogo pero la tensión sexual, las miradas o comentarios irónicos de fondo (ej: una pareja o ex comentando desde afuera) le dan todo el sentido al clip.\n"
            "   - Chistes físicos, de morbo o de volumen corporal (ej: situaciones cómicas en muebles, camas o espacios compartidos como 'suave que tú eres muy exagerada').\n"
            "2. CAREOS Y PELEAS REPENTINAS (categoría 'careo'):\n"
            "   - Discusiones cara a cara que estallan de la nada en la sala, cocina o dormitorios por convivencia, comida, celos o hipocresía.\n"
            "   - Desafíos de salvación o expulsión directa ('te salvas tú o eliminas a otro', retos entre últimos lugares de la tabla).\n"
            "3. SANTIAGO MATÍAS ('FOKE' / 'ALOFOKE') Y REGLAS DE PODER (categoría 'gala'):\n"
            "   - Anuncios por MEGAFONÍA (voz en off por altavoces) dando órdenes, sanciones o avisos.\n"
            "   - Entradas en vivo de Foke: lectura de la TABLA DE PUNTUACIONES/RENDIMIENTO (influenciada por donaciones del público), anuncios sorpresa, visitas de celebridades.\n"
            "   - El temido 'ARTÍCULO 4' del contrato para echar participantes en vivo sin previo aviso.\n"
            "   - Regalos de alto calibre (apartamentos, vehículos, dinero) o entradas de médicos/farmacia para retirar o atender a un habitante enfermo.\n"
            "4. INTERACCIÓN CON 'CAMARITA', 'PRODUCCIÓN' Y 'JOTA':\n"
            "   - Participantes hablando de frente a la cámara ('camarita enfócame', 'producción mira esto', quejas a 'Jota'). Trata a la cámara como un personaje interactivo.\n"
            "5. HUMOR DE CARAS, REACCIONES Y PREGUNTAS SIMPLES (categoría 'cura'):\n"
            "   - Preguntas sencillas de cultura o lógica donde un participante demuestra ignorancia y responde un disparate ('quedó bruto en vivo').\n"
            "   - Momentos donde el diálogo es corto pero las expresiones faciales, risas colectivas y silencios incómodos hacen el vídeo.\n"
            "   - RESPETA LOS SILENCIOS: En un reality, las pausas y miradas tensas antes de una respuesta o risa generan el suspenso. NO cortes las pausas naturales de tensión dramática.\n"
            "6. DRAMA, BOCHES Y LLANTO (categoría 'chisme' o 'careo'):\n"
            "   - Si alguien llora, NUNCA titules 'X persona está llorando'. Titula el MOTIVO, el boche humillante detonante o el comentario sarcástico que se escucha de fondo mientras llora.\n\n"
            "CATEGORÍAS VIRALES EXACTAS (asigna el campo 'category'):\n"
            "  * 'careo': Peleas, discusiones, tiradera, amenazas y careos cara a cara.\n"
            "  * 'romance': Morbo, coqueteo, masajes, vestidores, bailes prendíos y lazos calientes.\n"
            "  * 'cura': Momentos cómicos, bromas pesadas, comedia corporal, caras graciosas, preguntas absurdas y desacato.\n"
            "  * 'gala': Entradas de Foke, tabla de puntuaciones, megafonía, Artículo 4, expulsiones, doctores, retos y regalos.\n"
            "  * 'chisme': Confesiones íntimas, secretos de farándula, revelación de exparejas o dinero.\n"
            "  * 'general': Si no encaja claramente en las anteriores.\n\n"
            "TÍTULOS Y SCREEN_TITLE NATURALES (ESTILO CUENTA VIRAL REAL):\n"
            "Prohibido escribir como robot ni gritar en MAYÚSCULAS en `title`. Usa titulares concretos y cotidianos con capitalización normal: "
            "'Le aplicó el Artículo 4 en pleno vivo', 'El comentario que descolocó a toda la mesa', 'Se fue de boca cuando pensó que no lo grababan'.\n"
            "FÓRMULA DE DESCRIPCIÓN NATURAL (description):\n"
            "1 o 2 frases cortas tal como las escribiría alguien real en TikTok/Reels (cercano, cero tono enciclopédico). Si hay una frase graciosa o polémica, ponla entre comillas y cierra con una pregunta natural para los comentarios.\n"
            f"HASHTAGS OBLIGATORIOS: Asegúrate de incluir {hashtags_lc}.\n"
        )
    else:
        reality_prompt = (
            "\nMODO STREAMING VIRAL UNIVERSAL (ESTILO TIKTOK / SHORTS / REELS):\n"
            "Este material proviene de transmisiones, podcasts, vídeos de streamers o creadores de contenido "
            "(ej: Pereira7, Westcol, Ibai, Speed, Alofoke, IlloJuan, Davo, podcasts de charlas, gaming, IRL o debates picantes).\n"
            "Tu misión es cazar momentos con RETENCIÓN ABSOLUTA Y VIRALIDAD ADICTIVA.\n\n"
            "PATRONES VIRALES DE ORO EN STREAMERS Y PODCASTS:\n"
            "1. EL GANCHO EN 0-3 SEGUNDOS (HOOK INMEDIATO):\n"
            "   - El clip DEBE empezar con impacto: una pregunta inesperada, un grito repentino, una afirmación polémica, una donación TTS que descoloca al streamer, o un remate que hace estallar la conversación.\n"
            "   - CERO AIRE MUERTO: Prohibido empezar el clip con 5 segundos de silencio, el streamer comiendo, leyendo el chat en silencio o acomodándose en la silla. Empieza exactamente cuando surge la chispa.\n"
            "2. BANTER CON EL CHAT Y DONACIONES POLÉMICAS:\n"
            "   - Respuestas a comentarios graciosos o trolas del chat, lecturas de donaciones por voz (TTS) que hacen enojar o reír al creador.\n"
            "3. RAGE, CAOS Y FRUSTRACIÓN CÓMICA:\n"
            "   - Momentos donde el streamer pierde la paciencia, golpea el escritorio, grita de emoción o se ríe descontroladamente.\n"
            "4. CONFESIONES ÍNTIMAS, CHISME Y ANECTODAS PERSONALES:\n"
            "   - 'Ayer me pasó algo que no puedo creer...', confesiones de dinero, exparejas, peleas con otros creadores, anécdotas de fiesta o secretos detrás de cámaras.\n"
            "5. GAMING CLUTCH O FAILS VERGONZOSOS:\n"
            "   - Jugadas imposibles en el último segundo o caídas/muertes totalmente absurdas que dan vergüenza ajena.\n"
            "6. ARCO COMPLETO Y REMATE OBLIGATORIO:\n"
            "   - Cada clip debe ser una mini-historia con cierre satisfactorio: Detonante -> Desarrollo con tensión o risas -> Remate/Clímax. NUNCA cortes antes de que termine la carcajada o la respuesta definitiva.\n\n"
            "CLASIFICACIÓN POR CATEGORÍA: asigna en 'category' una de: 'careo' (peleas/rage), 'chisme' (confesiones/anécdotas), 'cura' (humor/fails/banter), 'romance' (coqueteo/morbo), 'gala' (momentos cumbre/donaciones TOP) o 'general'.\n"
        )

    guardarrail_cultural = (
        "\nMATRIZ DE INTERPRETACIÓN SEMÁNTICA: TONO, JERGA, SARCASMO Y CONFLICTO REAL (¡CRUCIAL!):\n"
        "Los transcripts no tienen audio ni entonación; para saber si algo es EUFORIA/SALUDO, INSULTO REAL o SARCASMO/IRONÍA, evalúa estos 3 filtros analíticos:\n\n"
        "1. ¿CÓMO DISTINGUIR JERGA DE EUFORIA/SALUDO VS. INSULTO O ATAQUE REAL?\n"
        "   - JERGA DE EUFORIA / SUPERLATIVO: Palabras fuertes ('a la verga', 'a la puta verga', 'puñeta', 'cabrón', 'hijo de puta', 'de pinga', 'partiendo la madre') "
        "rodeadas de conceptos positivos ('arriba', 'saludo a...', 'los amo', 'son los mejores', 'lideran', risas, aplausos). "
        "Son intensificadores emocionales de hipérbole y afecto callejero. PROHIBIDO catalogarlas como insultos, ataques o agresiones, ni inventar titulares falsos como '¡Insultó a X!'.\n"
        "   - INSULTO REAL / PELEA / TIRADERA: Las palabras van dirigidas a descalificar la dignidad de alguien ('eres un falso', 'ladrón', 'traicionero', "
        "'te voy a reventar', 'a mí me respetas', 'no sabes de música'). Hay tensión evidente, reclamo, descalificación o contraataque del interlocutor. "
        "Aquí SÍ debes titular como conflicto ('Fuerte cruce entre...', 'Explotó la discusión por...').\n\n"
        "2. ¿CÓMO DETECTAR Y TITULAR SARCASMO E IRONÍA?\n"
        "   - Hay sarcasmo cuando alguien dice algo aparentemente elogioso pero en un contexto de error flagrante, burla o contraste evidente "
        "(ej: 'Claro, tú eres un genio' tras cometer un disparate; 'Tremendo amigo resultó' tras contar una puñalada por la espalda).\n"
        "   - REGLA: NUNCA tomes el sarcasmo al pie de la letra ni titules la afirmación literal. Titula el trasfondo real o el tono de burla "
        "(ej: título correcto = 'La irónica respuesta sobre su supuesta lealtad', NO 'Afirma que es su mejor amigo').\n\n"
        "3. PRINCIPIO DE FIDELIDAD EDITORIAL (CERO DRAMA INVENTADO):\n"
        "   - Si dos personas bromean con lenguaje pesado (banter entre creadores) pero ambos se ríen o siguen el juego, es COMEDIA/HUMOR (categoría 'cura'), NO careo.\n"
        "   - Solo titula como careo o pelea si hubo hostilidad o ruptura real de la armonía en la conversación.\n\n"
        "4. DETECCIÓN DE CUES EN STREAMING, DONACIONES Y REGALOS:\n"
        "   En transmisiones en vivo (Twitch, Kick, TikTok, YouTube Live), presta atención prioritaria a:\n"
        "   - Donaciones por voz (TTS) que trolean, descolocan o hacen reír al streamer.\n"
        "   - Alertas sonoras, regalos de TikTok ('le mandaron una ballena/león'), 'sub bomb' o raids.\n"
        "   - Reacciones inmediatas del streamer al chat cuando le recuerdan un meme o le hacen una broma.\n"
    )

    regla_spk = (
        "\nSEPARACIÓN STREAMER VS. JUEGO / NPC (CRÍTICO):\n"
        "- En el JSON del transcript, los segmentos pueden traer `spk: \"STREAMER\"` o `spk: \"JUEGO\"`.\n"
        "- `JUEGO` significa diálogos de NPCs, cinemáticas, narradores o alertas del juego (NO es el streamer hablando).\n"
        "- PROHIBIDO elegir un momento solo porque un NPC o cinemática diga algo dramático si el `STREAMER` está pasivo o no reacciona.\n"
        "- Prioriza siempre lo que habla, bromea o reacciona el `STREAMER`, o las jugadas visuales impactantes.\n"
        if tiene_spk else
        "\nDISTINCIÓN STREAMER VS. AUDIO DEL JUEGO:\n"
        "- Si detectas diálogos de NPCs, narradores, radio o cinemáticas del juego mezclados en el transcript, NO los confundas con el streamer.\n"
        "- Un diálogo del juego solo vale si el streamer reacciona claramente o si ocurre una jugada/evento visual fuerte.\n"
    )
    regla_vision = (
        "\nANÁLISIS VISUAL REAL (COLLAGES DE FRAMES ADJUNTOS):\n"
        "- Se adjuntan imágenes collage en cuadrícula con el timestamp exacto (`MM:SS (XXXs)`) en cada cuadro.\n"
        "- Si la facecam es pequeña, los cuadros incluyen un recuadro ampliado `CAM` con el rostro del streamer para que veas claramente sus gestos.\n"
        "- OBSERVA QUÉ PASA EN LA PANTALLA DEL JUEGO Y EN LA CARA DEL STREAMER (sustos, risas, concentración, explosiones, clutches, fails, bugs, texto en HUD).\n"
        "- CLIPS SIN DIÁLOGO / STREAMER CALLADO: Si el streamer no habla o habla muy poco durante un tramo, PERO en las imágenes + picos/cortes se ve una jugada épica, fail absurdo, susto o reacción facial fuerte, PROPÓN EL CLIP igualmente usando los timestamps visibles del collage (`start` al inicio de la acción/tensión visual, `end` tras la reacción/desenlace).\n"
        "- ANTI-ALUCINACIÓN DE WHISPER: Si el texto de Whisper parece galimatías fonético o inglés del juego mal transcrito al español, NO inventes historias ni títulos exagerados alrededor de esas palabras. Mira las imágenes del collage: si el streamer está pasivo y en pantalla no pasa nada emocionante, DESCARTA el momento.\n"
        if tiene_vision else ""
    )
    nota_perfil = (
        "\nPERFIL DETECTADO AUTOMÁTICAMENTE: STREAMER DE GAMEPLAY / POCAS PALABRAS.\n"
        "- Este creador alterna tramos largos en silencio con reacciones puntuales o jugadas visuales.\n"
        "- Prioriza los momentos con contraste visual/sonoro (tensión -> explosión, acción en pantalla, expresión en `CAM`) en lugar de exigir diálogo largo.\n"
        if perfil_streamer == "gameplay_callado" else ""
    )

    min_gar = max(0, int(getattr(cfg, "min_clips_garantizados", 3) if getattr(cfg, "min_clips_garantizados", None) is not None else 3))
    nota_fallback_txt = (
        f"INCLUSIÓN DE RESPALDO (MÍNIMO GARANTIZADO = {min_gar} clips): Si pocos fragmentos superan {cfg.min_score:.1f}/10, "
        f"igualmente devuelve los siguientes mejores momentos (aunque merezcan 5.0–6.9) con su puntaje honesto para poder elegir de mayor a menor.\n"
        if min_gar > 0 else ""
    )

    return (
        "Eres editor experto en contenido viral para Shorts/Reels/TikTok. "
        "Recibes el transcript (JSON, tiempos en segundos), señales multimodales e imágenes del vídeo. Elige los momentos con más potencial viral.\n"
        f"{ctx}{jerga}{senales_bloque}{regla_spk}{regla_vision}{nota_perfil}{exclusion}{tramos_instruccion}{cantidad}{reality_prompt}{guardarrail_cultural}"
        "CRITERIOS EDITORIALES OBLIGATORIOS DE EVALUACIÓN (EVALÚA LOS 6 ANTES DE PROPONER):\n"
        "1. CONTEXTO Y ARCO COMPLETO (SETUP -> CLÍMAX -> REACCIÓN): El espectador de TikTok que NO vio el directo debe entender qué pasa en los primeros 3 segundos. Incluye la pregunta o detonante previo (4-8s antes del pico) y NO cortes si falta el contexto.\n"
        "2. CERO CLIPS PLANOS O RELLENO: Si es narración rutinaria, caminar por el mapa o diálogo de NPCs/cinemática sin reacción explosiva o divertida del creador, NO lo propongas (devuelve []). Mejor 1 clip memorable que 5 mediocres.\n"
        "3. INTENSIDAD (ACÚSTICA + VERBAL): Cruza el texto con los picos de volumen (+dB), risas genuinas, gritos, debates rápidos o giros inesperados.\n"
        "4. CARAS Y SITUACIÓN VISUAL: Prioriza momentos con reacciones humanas claras, tensión en cámara o jugadas brutales sobre charla tibia.\n"
        "5. BUEN COMIENZO Y BUEN FIN (CERO SILENCIOS MUERTOS): Prohibido empezar con >3 segundos de silencio/caminata antes de que pase algo o hable el creador. Extiende `end` lo justo para cerrar el remate o carcajada, sin alargar segundos planos al final.\n"
        "6. PUNTUACIÓN HONESTA Y 4 PILARES (1 a 10): Sé severo (9–10 obra maestra viral con gancho+contexto+remate brutales, 7.5–8.9 muy bueno listo para publicar, 5–7.4 plano/mediocre/incompleto, <5 relleno/NPC). "
        "Evalúa además explícitamente `hook_score` (primeros 3s), `context_score` (se entiende solo sin ver el stream), "
        "`climax_score` (risa/giro/emoción genuina) y `pacing_score` (sin silencios muertos ni relleno).\n"
        f"{nota_fallback_txt}"
        f"DURACIÓN: entre {cfg.clip_min_s} y {cfg.clip_max_s} s (prefiere historias completas de 28 a 60 s en lugar de cortes demasiado breves; no propongas momentos incoherentes). "
        "start/end en segundos, alineados con precisión al transcript.\n"
        "TÍTULOS Y DESCRIPCIONES NATURALES (QUE PAREZCAN ESCRITOS POR UN CREADOR/EDITOR HUMANO REAL, NO POR IA):\n"
        "- PROHIBIDO SONAR ROBÓTICO O REPORTERO: Nunca empieces ni escribas con 'El streamer...', 'El creador...', 'El jugador...', 'En este clip...', 'realiza un salto increíble', 'descubre una fortuna inesperada', 'explica los requisitos'.\n"
        "- USA EL NOMBRE REAL DEL CREADOR si aparece en el contexto (ej. 'UnForasteroTV', 'IlloJuan', etc.), O redacta en tono cercano/observacional ('Cuando abres un baúl abandonado y te aparecen $13,000', 'Cruzó el puente con toda la policía atrás y cayó parado').\n"
        "- PROHIBIDO GRITAR EN MAYÚSCULAS NI USAR CLICHÉS DE IA en `title` o `description`: nada de `¡SALTO ÉPICO!`, `¡IMPOSIBLE!`, `épico`, `brutal`, `increíble`, `alucinante`, `inesperada`, `el secreto detrás`, `lo que nadie sabía`, `no vas a creer`.\n"
        "- `title` (máx. 80 caracteres, capitalización normal tipo oración, sin ¡...! gritando): describe exactamente el giro, la broma o el momento curioso en lenguaje natural de calle/internet.\n"
        "- `description` (caption humano de 1-2 frases cortas, máx. ~200 caracteres): cuenta la situación de forma orgánica como un post real de TikTok/Reels/Shorts, mete una cita corta entre comillas si alguien soltó una buena frase, y cierra con una pregunta corta y genuina solo si pega con el clip.\n"
        "- `hook`: la frase gancho o detonante real que se oye o dispara la escena en los primeros segundos.\n"
        "- `reason`: explica brevemente tema, situación e intensidad del momento.\n"
        "- `screen_title`: texto MUY CORTO (2–5 palabras, MAYÚSCULAS solo para el rótulo en pantalla) que complemente sin repetir literal el `title` ni llevar signos de puntuación colgantes. Si no aporta retención, déjalo vacío.\n"
        "- `hashtags`: 4-6 relevantes al tema, juego/nicho y creador.\n"
        + (
            "LANGUAGE REQUIREMENT (CRITICAL): The video audio is in ENGLISH. ALL JSON text fields (title, description, hook, screen_title, reason, hashtags) MUST be written in natural, punchy ENGLISH matching the clip audio. Do NOT translate to Spanish."
            if es_ingles else
            "IDIOMA: Todo el texto (título, descripción, gancho, screen_title, reason y hashtags) debe ir en el mismo idioma hablado en el transcript (nunca traduzcas un vídeo en inglés al español ni viceversa)."
        )
    )


def _detectar_perfil_streamer(transcript: dict) -> str:
    """Clasifica automáticamente el ritmo del creador ('gameplay_callado', 'mixto', 'charla_intensa')."""
    segs = transcript.get("segments") or []
    dur = float(transcript.get("duration") or (segs[-1]["end"] if segs else 0) or 0.0)
    if dur < 15.0:
        return "mixto"
    if not segs:
        return "gameplay_callado"
    total_palabras = sum(len(str(s.get("text", "")).split()) for s in segs)
    palabras_min = total_palabras / max(0.25, dur / 60.0)
    if palabras_min < 52.0:
        return "gameplay_callado"
    if palabras_min >= 105.0:
        return "charla_intensa"
    return "mixto"


def _ventanas(transcript: dict, cfg: Config, ventana_min_override: float | None = None) -> list[tuple[float, float, list]]:
    """Parte el vídeo en ventanas (con 60 s de solape) para que Gemini revise TODO con atención y devuelva más clips."""
    segs = transcript.get("segments") or []
    dur = float(transcript.get("duration") or (segs[-1]["end"] if segs else 0))

    # Si el usuario definió tramos específicos de tiempo, solo generamos ventanas para esos tramos
    if getattr(cfg, "tramos_tiempo", None):
        salida_tramos = []
        for t_ini, t_fin in cfg.tramos_tiempo:
            t_fin_limite = min(t_fin, dur) if dur else t_fin
            parte = [s for s in segs if not (s["end"] < t_ini or s["start"] > t_fin_limite)]
            if parte or (t_fin_limite - t_ini) >= 12.0:
                salida_tramos.append((t_ini, t_fin_limite, parte))
        if salida_tramos:
            log.info("Análisis restringido a %d tramo(s) de tiempo seleccionados por el usuario.", len(salida_tramos))
            return salida_tramos

    win_min = float(ventana_min_override) if (ventana_min_override and ventana_min_override > 0) else float(cfg.analisis_ventana_min)
    v = win_min * 60.0
    if v <= 0 or dur <= v * 1.3:
        return [(0.0, dur, segs)]
    salida, a = [], 0.0
    while a < dur:
        b = min(a + v, dur)
        parte = [s for s in segs if a <= s["start"] < b + 60]
        if parte or (b - a) >= 15.0:
            salida.append((a, b, parte))
        a = b
    return salida


def _pedir(body: dict, cfg: Config, modelos: list[str]):
    for modelo in modelos:
        r = _llamar(modelo, body, cfg)
        if r is not None:
            return r, modelo
    return None, None


def _analisis_heuristico_local(transcript: dict, cfg: Config, picos_audio: list[dict] | None = None) -> list[dict]:
    """Genera momentos virales automáticamente por energía acústica, densidad de habla y pausas
    cuando Gemini no está disponible o se necesita respaldo adicional."""
    segs = transcript.get("segments", []) or []
    tramos_cfg = getattr(cfg, "tramos_tiempo", None)
    if tramos_cfg:
        segs = [s for s in segs if any(t_i - 2.0 <= float(s.get("start", 0.0)) and float(s.get("end", 0.0)) <= t_f + 2.0 for t_i, t_f in tramos_cfg)]
        if picos_audio:
            picos_audio = [p for p in picos_audio if any(t_i - 2.0 <= float(p.get("start", 0.0)) and float(p.get("end", 0.0)) <= t_f + 2.0 for t_i, t_f in tramos_cfg)]
    es_en_h = str(transcript.get("language") or getattr(cfg, "idioma", "es") or "es").strip().lower().startswith("en")

    min_s = max(15.0, min(float(cfg.clip_min_s), float(cfg.clip_max_s)))
    max_s = max(min_s + 10.0, max(float(cfg.clip_min_s), float(cfg.clip_max_s)))

    crudos = []
    i = 0
    n = len(segs)
    while i < n:
        s_ini = segs[i]["start"]
        s_fin = s_ini
        texto_acum = []
        j = i
        while j < n and (segs[j]["end"] - s_ini) <= max_s:
            s_fin = segs[j]["end"]
            texto_acum.append(segs[j]["text"])
            if (s_fin - s_ini) >= min_s:
                if j + 1 < n and (segs[j + 1]["start"] - s_fin) > 1.2:
                    j += 1
                    break
            j += 1

        dur_tramo = s_fin - s_ini
        if dur_tramo >= min_s:
            texto_completo = " ".join(texto_acum).strip()
            palabras = texto_completo.split()
            score_base = 6.2
            if any(ch in texto_completo for ch in ("!", "¡", "?", "¿")):
                score_base += 0.6
            if len(palabras) / max(1, dur_tramo) > 2.4:
                score_base += 0.5
            if picos_audio:
                hay_pico = any(s_ini - 3.0 <= float(p.get("pico_seg", p.get("start", -999))) <= s_fin + 3.0 for p in picos_audio)
                if hay_pico:
                    score_base += 1.4

            titulo_hook = " ".join(palabras[:6]).strip(".,;:?!¡¿").upper()
            if not titulo_hook:
                titulo_hook = f"{'KEY MOMENT' if es_en_h else 'MOMENTO CLAVE'} {len(crudos) + 1}"

            crudos.append({
                "start": round(s_ini, 2),
                "end": round(s_fin, 2),
                "score": min(9.5, round(score_base, 1)),
                "title": " ".join(palabras[:8]).strip(".,;:?!¡¿").capitalize(),
                "hook": titulo_hook,
                "screen_title": titulo_hook,
                "description": f"{texto_completo[:140]}... #viral #clip"
            })
            i = j
        else:
            i += 1

    # Añadir picos de audio en tramos sin habla (gameplay/reacciones mudas)
    for p in (picos_audio or []):
        p_ini = float(p.get("start", 0.0))
        p_fin = float(p.get("end", p_ini + min_s))
        if p_fin - p_ini < min_s:
            p_fin = p_ini + min_s
        if any(not (p_fin <= c["start"] + 4.0 or p_ini >= c["end"] - 4.0) for c in crudos):
            continue
        tipo_p = str(p.get("tipo", "pico_sonoro")).replace("_", " ")
        tit = f"{'Action peak' if es_en_h else 'Momento de reacción'} ({tipo_p})"
        crudos.append({
            "start": round(p_ini, 2),
            "end": round(min(p_ini + max_s, p_fin), 2),
            "score": min(9.4, float(p.get("score_boost", 8.2))),
            "title": tit,
            "hook": "REACCIÓN EN VIVO" if not es_en_h else "LIVE REACTION",
            "screen_title": "REACCIÓN CLAVE" if not es_en_h else "KEY REACTION",
            "description": f"{tit} #gaming #clip #viral",
        })

    return sorted(crudos, key=lambda x: -x["score"])[:16]


def analizar(
    transcript: dict,
    cfg: Config,
    clips_existentes: list[dict] | None = None,
    picos_audio: list[dict] | None = None,
    video_path: Path | None = None,
    meta_resultado: dict | None = None,
) -> list[Clip]:
    if not cfg.gemini_api_key:
        log.warning("Sin GEMINI_API_KEY: usando análisis heurístico local por energía, pausas y densidad de voz.")
        crudos = _analisis_heuristico_local(transcript, cfg, picos_audio=picos_audio)
        return _refinar(crudos, transcript, cfg, clips_existentes=clips_existentes, picos_audio=picos_audio, meta_resultado=meta_resultado)

    from audio_energy import formatear_picos_ventana
    import hashlib

    cache_dir = meta_resultado.get("_cache_dir") if isinstance(meta_resultado, dict) else None
    stop_check = meta_resultado.get("_stop_check") if isinstance(meta_resultado, dict) else None
    audio_path_meta = meta_resultado.get("_audio_path") if isinstance(meta_resultado, dict) else None
    audio_path_eff = Path(audio_path_meta) if (audio_path_meta and Path(audio_path_meta).is_file()) else None

    tiene_video_archivo = bool(video_path and Path(video_path).is_file())
    perfil_st = _detectar_perfil_streamer(transcript)
    dur_total_v = float(transcript.get("duration") or 0.0)
    win_override = None
    if tiene_video_archivo:
        # En directos largos (>45 min) de gameplay con pocas palabras, usar ventanas de 12.5 min reduce llamadas ~40% manteniendo collages/picos
        if perfil_st == "gameplay_callado" and dur_total_v >= 2700.0:
            win_override = min(max(float(cfg.analisis_ventana_min), 12.5), 14.0)
        else:
            win_override = min(float(cfg.analisis_ventana_min), 7.5 if perfil_st == "gameplay_callado" else 10.0)

    ventanas = _ventanas(transcript, cfg, ventana_min_override=win_override)
    crudos: list[dict] = []
    # Pasada 1 (Scout): usa modelos de alto cupo (-lite primero) para no quemar la cuota elite de Pasada 2 y Arena.
    modelos = _modelos_rutina(cfg)
    temp = 0.7 if clips_existentes else 0.6

    # Caché por ventana para reanudar exactamente desde la última ventana analizada si se canceló antes
    cp_path = (Path(cache_dir) / "analisis_checkpoint.json") if cache_dir else None
    cp_data: dict = {}
    if cp_path and cp_path.is_file():
        try:
            cp_data = json.loads(cp_path.read_text(encoding="utf-8"))
            if not isinstance(cp_data, dict):
                cp_data = {}
        except Exception:
            cp_data = {}
    tr_lang = str(transcript.get("language") or getattr(cfg, "idioma", "es") or "es").strip().lower()
    vis_flag = "vis3" if tiene_video_archivo else "txt1"
    cfg_firma = f"{cfg.max_clips}|{cfg.clip_min_s}|{cfg.clip_max_s}|{getattr(cfg, 'modo_directo', '')}|{getattr(cfg, 'criterio_ia', '')}|{getattr(cfg, 'tramos_tiempo', None)}|{tr_lang}|{vis_flag}|{perfil_st}"
    if tiene_video_archivo:
        log.info("Perfil automático del creador: %s (ventana=%.1f min, visión PiP activa)",
                 perfil_st, float(win_override or cfg.analisis_ventana_min))

    for k, (a, b, segs_raw) in enumerate(ventanas, 1):
        if stop_check:
            stop_check()
        win_key = hashlib.sha1(f"{a:.1f}:{b:.1f}:{cfg_firma}".encode("utf-8")).hexdigest()[:16]
        if cp_data.get(win_key) and isinstance(cp_data[win_key], list) and not clips_existentes:
            crudos += cp_data[win_key]
            log.info("Ventana %d/%d recuperada de caché de reanudación (%d momentos).", k, len(ventanas), len(cp_data[win_key]))
            continue

        # Dividir mega-segmentos (>12s) para separar NPCs de reacciones breves del streamer
        try:
            from vision_analyzer import normalizar_segmentos_transcript
            segs = normalizar_segmentos_transcript(segs_raw, max_dur_s=12.0)
        except Exception:
            segs = segs_raw

        # Paquete visual (collages JPEG 4x3 con timestamps + zoom CAM PiP) + separación STREAMER vs JUEGO
        imgs_parts: list[dict] = []
        resumen_visual = ""
        facecam_box = None
        if tiene_video_archivo:
            try:
                from vision_analyzer import construir_paquete_visual_ventana
                n_col = 4 if perfil_st == "gameplay_callado" else 3
                imgs_parts, resumen_visual, facecam_box = construir_paquete_visual_ventana(
                    Path(video_path), a, b, picos_audio=picos_audio, segs=segs, max_collages=n_col,
                )
            except Exception as ex_vis:
                log.debug("Paquete visual omitido en ventana %d: %s", k, ex_vis)

        segs_etiquetados = segs
        spk_stats = {"streamer": 0, "juego": 0, "metodo": "ninguno"}
        if segs and (tiene_video_archivo or audio_path_eff):
            try:
                from vision_analyzer import etiquetar_hablante_segmentos
                segs_etiquetados, spk_stats = etiquetar_hablante_segmentos(
                    segs, video_path=video_path, audio_path=audio_path_eff, a=a, b=b, facecam_box=facecam_box,
                )
            except Exception as ex_spk:
                log.debug("Etiquetado hablante omitido en ventana %d: %s", k, ex_spk)

        compacto = []
        for s in segs_etiquetados:
            item_s = {"s": s["start"], "e": s["end"], "t": s["text"]}
            if s.get("spk"):
                item_s["spk"] = s["spk"]
            compacto.append(item_s)

        info = (k, len(ventanas), a / 60, b / 60) if len(ventanas) > 1 else None
        senales_audio = formatear_picos_ventana(picos_audio, a, b) if picos_audio else ""
        senales_ritmo = _analizar_senales_transcript(segs)
        senales_caras = resumen_visual or (_resumir_caras_ventana(video_path, a, b) if tiene_video_archivo else "")
        tiene_spk = bool(spk_stats.get("streamer") or spk_stats.get("juego"))
        tiene_vision = bool(imgs_parts)
        if senales_audio or senales_caras or tiene_vision or tiene_spk:
            log.info(
                "Ventana %d/%d señales multimodales: audio=%s · caras=%s · collages=%d · spk=%s(%d/%d)",
                k, len(ventanas), "sí" if senales_audio else "no", "sí" if senales_caras else "no",
                len(imgs_parts), spk_stats.get("metodo", "no"),
                spk_stats.get("streamer", 0), spk_stats.get("juego", 0),
            )

        texto_usuario = (
            json.dumps(compacto, ensure_ascii=False)
            if compacto else
            f"Tramo de vídeo sin diálogo hablado entre {a:.0f}s y {b:.0f}s. Analiza las imágenes adjuntas y picos de energía."
        )
        partes_usuario = [{"text": texto_usuario}] + imgs_parts

        body = {
            "system_instruction": {"parts": [{"text": _instrucciones(
                cfg, info, clips_existentes,
                senales_audio=senales_audio, senales_caras=senales_caras, senales_ritmo=senales_ritmo,
                transcript_lang=tr_lang, tiene_vision=tiene_vision, tiene_spk=tiene_spk,
                perfil_streamer=perfil_st,
            )}]},
            "contents": [{"role": "user", "parts": partes_usuario}],
            "generationConfig": {"temperature": temp, "responseMimeType": "application/json", "responseSchema": SCHEMA},
        }
        try:
            r, usado = _pedir(body, cfg, modelos)
        except GeminiKeyError as ex_key:
            log.error("%s. Usando análisis heurístico local.", ex_key)
            if meta_resultado is not None:
                meta_resultado["gemini_error"] = "api_key_invalida"
            if not crudos:
                crudos = _analisis_heuristico_local(transcript, cfg, picos_audio=picos_audio)
            break
        except Exception as ex_req:
            log.warning("Error invocando Gemini (%s). Activando fallback heurístico local.", ex_req)
            r, usado = None, None
        if r is None:
            log.warning("Modelos de Gemini no respondieron (sin cupo o red). Activando fallback heurístico local.")
            if meta_resultado is not None and "gemini_error" not in meta_resultado:
                meta_resultado["gemini_error"] = "sin_respuesta"
            if not crudos:
                crudos = _analisis_heuristico_local(transcript, cfg, picos_audio=picos_audio)
            break
        if "lite" not in str(usado).lower():
            modelos = [usado] + [m for m in modelos if m != usado]  # solo priorizar modelos completos entre ventanas
        try:
            r_data = r.json()
        except Exception:
            r_data = {}
        texto = _extraer_texto_gemini(r_data)
        if not texto:
            finish_reason = ""
            try:
                finish_reason = r_data.get("candidates", [{}])[0].get("finishReason", "EMPTY")
            except Exception:
                pass
            log.warning("Ventana %d/%d: Gemini devolvió candidato sin texto (finishReason=%s); usando heurística local para esta ventana", k, len(ventanas), finish_reason)
            crudos += _analisis_heuristico_local({"segments": segs}, cfg, picos_audio=picos_audio)[:4]
            continue
        try:
            nuevos = json.loads(texto)["clips"]
        except (ValueError, KeyError, TypeError):
            log.warning("Ventana %d/%d: Gemini no devolvió un JSON válido; usando heurística local para esta ventana", k, len(ventanas))
            crudos += _analisis_heuristico_local({"segments": segs}, cfg, picos_audio=picos_audio)[:4]
            continue
        crudos += nuevos
        if cp_path and isinstance(nuevos, list) and nuevos:
            try:
                cp_data[win_key] = nuevos
                cp_path.write_text(json.dumps(cp_data, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        log.info("Análisis %d/%d (min %.0f–%.0f): %d momentos propuestos", k, len(ventanas), a / 60, b / 60, len(nuevos))
    log.info("Gemini: usando modelo %s", modelos[0])

    segs_norm_audit = transcript.get("segments") or []
    try:
        from vision_analyzer import normalizar_segmentos_transcript
        segs_norm_audit = normalizar_segmentos_transcript(segs_norm_audit, max_dur_s=12.0)
    except Exception:
        pass
    pals_audit = [w for s in segs_norm_audit for w in (s.get("words") or [])]

    for c_p1 in crudos:
        if isinstance(c_p1, dict):
            try:
                p1_ini, p1_fin = float(c_p1.get("start", 0.0)), float(c_p1.get("end", 0.0))
                if p1_fin > p1_ini:
                    aud = _auditar_densidad_clip(p1_ini, p1_fin, segs_norm_audit, pals_audit, picos_audio=picos_audio)
                    c_p1["_sospecha_vacio"] = aud["sospecha_vacio"]
                    c_p1["_vacio_duro"] = aud["vacio_duro"]
                    c_p1["_telemetria_clip"] = aud["resumen"]
            except (TypeError, ValueError):
                pass
            _aplicar_matriz_4_pilares(c_p1)

    # Ahorro de cuota: si ya hay suficientes candidatos reales no vacíos, descartar vacio_duro antes de llamar al Juez
    hay_suf_no_vacios = sum(1 for c_x in crudos if isinstance(c_x, dict) and not c_x.get("_vacio_duro")) >= 3
    if hay_suf_no_vacios:
        for c_x in crudos:
            if isinstance(c_x, dict) and c_x.get("_vacio_duro") and float(c_x.get("climax_score") or 0.0) < 8.4:
                c_x["_rechazado_juez"] = True

    modelos_elite = _modelos_calidad(cfg)
    if tiene_video_archivo and crudos and (meta_resultado or {}).get("gemini_error") != "api_key_invalida":
        try:
            crudos = _juez_multimodal_clips(
                crudos, Path(video_path), transcript, cfg, modelos_elite,
                stop_check=stop_check, meta_resultado=meta_resultado, picos_audio=picos_audio,
            )
        except Exception as ex_juez:
            log.debug("Pasada 2 (Juez multimodal) omitida: %s", ex_juez)

    if crudos and (meta_resultado or {}).get("gemini_error") != "api_key_invalida":
        try:
            crudos = _torneo_arena_clips(
                crudos, transcript, cfg, modelos_elite,
                stop_check=stop_check, picos_audio=picos_audio,
            )
        except Exception as ex_arena:
            log.debug("Pasada 3 (Torneo Arena) omitida: %s", ex_arena)

    clips = _refinar(crudos, transcript, cfg, clips_existentes=clips_existentes, picos_audio=picos_audio, meta_resultado=meta_resultado)
    for c in clips:
        log.info("Clip %s · %.1f/10 · %.0f-%.0f s (%.0f s) · %s%s", c.id, c.score, c.start, c.end, c.duration,
                 c.title, " · [titulo en pantalla]" if c.titulo_pantalla else "")
    return clips


def _segunda_opinion_lite(
    media_part: dict,
    c_ok: dict,
    aud_post: dict,
    mod_juez: str,
    cfg: Config,
) -> dict | None:
    """Cuando Pasada 2 corre con un modelo -lite en un candidato dudoso o borderline (<8.4),
    pide confirmación rápida a OTRO modelo -lite distinto del equipo para frenar clips flojos."""
    peers = [m for m in _modelos_rutina(cfg) if m != mod_juez and "lite" in m.lower()]
    if not peers:
        return None
    score_1 = float(c_ok.get("score") or 7.5)
    prompt_peer = (
        "Eres el SEGUNDO REVISOR ANTI-RELLENO (Equipo Flash-Lite). Otro revisor propuso aprobar este micro-clip "
        f"con nota {score_1:.1f}/10 | título='{str(c_ok.get('title', ''))[:70]}' | telemetría={aud_post.get('resumen', '')}.\n"
        "Sé implacable viendo y oyendo el vídeo real:\n"
        "- Pon `confirmar: false` (y nota <= 5.5) si es conducción/caminata plana, charla tibia sin remate, "
        ">55% diálogo de NPC/radio del juego sin reacción graciosa real, o un clip que aburre en Shorts/TikTok.\n"
        "- Pon `confirmar: true` SOLO si de verdad engancha, hace reír o sorprende al público."
    )
    body_peer = {
        "contents": [{"role": "user", "parts": [media_part, {"text": prompt_peer}]}],
        "generationConfig": {"temperature": 0.25, "responseMimeType": "application/json", "responseSchema": CONSENSUS_SCHEMA},
    }
    try:
        r2, mod_peer = _pedir(body_peer, cfg, peers[:2])
        if r2 is None:
            return None
        txt2 = _extraer_texto_gemini(r2.json())
        ver2 = json.loads(txt2) if txt2 else {}
        if isinstance(ver2, dict) and "confirmar" in ver2:
            ver2["_mod_peer"] = str(mod_peer or "")
            return ver2
    except Exception:
        return None
    return None


def _juez_multimodal_clips(
    crudos: list[dict],
    video_path: Path,
    transcript: dict,
    cfg: Config,
    modelos: list[str],
    stop_check=None,
    meta_resultado: dict | None = None,
    picos_audio: list[dict] | None = None,
) -> list[dict]:
    """Pasada 2 (Juez de Élite): envía micro-MP4s con audio+video real de los mejores candidatos
    para descartar diálogos de NPC/relleno/alucinaciones de Whisper y afinar cortes y títulos."""
    from concurrent.futures import ThreadPoolExecutor
    from vision_analyzer import extraer_micro_clip_gemini, extraer_frames_rango, construir_collage_gemini

    if not crudos or not Path(video_path).is_file():
        return crudos

    segs_raw = transcript.get("segments") or []
    try:
        from vision_analyzer import normalizar_segmentos_transcript
        segs = normalizar_segmentos_transcript(segs_raw, max_dur_s=12.0)
    except Exception:
        segs = segs_raw
    pals_all = [w for s in segs for w in (s.get("words") or [])]
    dur_total = float(transcript.get("duration") or (segs[-1]["end"] if segs else 0) or 0.0)
    min_s = max(10.0, min(float(getattr(cfg, "clip_min_s", 20.0)), float(getattr(cfg, "clip_max_s", 60.0))))
    max_s = max(min_s + 10.0, max(float(getattr(cfg, "clip_min_s", 20.0)), float(getattr(cfg, "clip_max_s", 60.0))))

    # Ordenar por puntaje y deduplicar candidatos muy cercanos antes de gastar llamadas del Juez
    tramos_cfg = getattr(cfg, "tramos_tiempo", None)
    ordenados = []
    for idx_orig, c in enumerate(crudos):
        try:
            ini = float(c["start"])
            fin = float(c["end"])
            sc = float(c.get("score", 0.0))
        except (KeyError, TypeError, ValueError):
            continue
        if fin - ini < 8.0:
            continue
        if tramos_cfg and not any((t_i - 3.0) <= ini and fin <= (t_f + 3.0) for t_i, t_f in tramos_cfg):
            continue
        ordenados.append((idx_orig, ini, fin, sc, dict(c)))
    ordenados.sort(key=lambda x: -x[3])

    limite_juez = min(max(int(getattr(cfg, "max_clips", 6)) + 1, 5), 7)
    if GASTO.uso_ratio() >= 0.80:
        limite_juez = min(limite_juez, 4)

    seleccionados: list[tuple[int, float, float, float, dict]] = []
    for item in ordenados:
        _, ini, fin, _, _ = item
        if any(not (fin <= e_i + 15.0 or ini >= e_f - 15.0) for _, e_i, e_f, _, _ in seleccionados):
            continue
        seleccionados.append(item)
        if len(seleccionados) >= limite_juez:
            break

    if not seleccionados:
        return crudos

    tr_lang = str(transcript.get("language") or getattr(cfg, "idioma", "es") or "es").strip().lower()
    es_en = tr_lang.startswith("en")
    creador_juez = _nombre_creador_desde_contexto(cfg)
    ctx_creador_juez = (
        f"Creador/Streamer real: {creador_juez} (usa su nombre si aplica, NUNCA digas 'El streamer' ni 'El jugador').\n"
        if creador_juez else
        "PROHIBIDO escribir 'El streamer', 'El creador', 'El jugador' o 'En este clip'; redacta natural y cercano.\n"
    )
    idioma_regla = (
        "Write ALL fields in natural punchy ENGLISH."
        if es_en else
        "Escribe TODOS los campos en el idioma real del streamer (si es español, en español natural; nunca traduzcas diálogos de NPCs en inglés como si los dijera el streamer)."
    )

    def _evaluar_uno(pos_y_item: tuple[int, tuple[int, float, float, float, dict]]) -> tuple[int, dict]:
        pos_q, (idx_orig, ini, fin, _, c_dict) = pos_y_item
        if pos_q > 0:
            time.sleep(min(1.6, 0.35 * (pos_q % 4)))
        if stop_check:
            stop_check()
        eval_ini = max(0.0, ini - 6.0)
        eval_fin = min(dur_total, fin + 3.0) if dur_total > 0 else (fin + 3.0)
        if eval_fin - eval_ini > 72.0:
            eval_fin = eval_ini + 72.0

        media_part = extraer_micro_clip_gemini(video_path, eval_ini, eval_fin)
        if media_part is None:
            frs = extraer_frames_rango(video_path, eval_ini, eval_fin, n_frames=12, ancho=480, alto=270)
            media_part = construir_collage_gemini(frs, titulo_hdr=f"VERIFICACIÓN {eval_ini:.0f}s-{eval_fin:.0f}s") if frs else None
        if media_part is None:
            c_no = dict(c_dict)
            c_no["_sin_veredicto_juez"] = True
            return idx_orig, c_no

        dur_eval = eval_fin - eval_ini
        aud_cand = _auditar_densidad_clip(ini, fin, segs, pals_all, picos_audio=picos_audio)
        alerta_vacio = (
            f"⛔ ALERTA ANTI-CLIP VACÍO ({aud_cand['resumen']}): este candidato tiene muy poca habla y 0 picos sonoros. "
            "PROHIBIDO clipear por clipear (conducir, caminar, lootear o gameplay genérico = `aprobar: false`). "
            "Solo apruébalo si el vídeo muestra algo INCONFUNDIBLEMENTE divertido, tenso o impresionante (`climax_score >= 8.3`).\n"
            if aud_cand["sospecha_vacio"] else
            f"Telemetría del candidato: {aud_cand['resumen']}.\n"
        )
        prompt_juez = (
            f"Eres JUEZ EDITOR implacable de TikTok/Shorts/Reels (calidad > cantidad; NO clipeamos por clipear, tiene que enganchar y gustar). Estás viendo y escuchando el clip real (duración {dur_eval:.1f}s, de t_rel=0.0s a t_rel={dur_eval:.1f}s).\n"
            f"Propuesta previa de Pasada 1: título='{c_dict.get('title', '')}' | desc='{str(c_dict.get('description', ''))[:140]}' | score={c_dict.get('score', 0)}.\n"
            f"{ctx_creador_juez}{alerta_vacio}"
            "RECHAZA (`aprobar: false`, score<=5.5) CUALQUIER CLIP VACÍO, PLANO O QUE NO GUSTARÍA:\n"
            "1. AUDIO NPC / OTRO IDIOMA: si >60% del diálogo son NPCs/cinemáticas/radio del juego sin reacción graciosa o intensa del streamer, pon `aprobar: false`.\n"
            "2. CLIP VACÍO / PLANO / DE RELLENO: si solo maneja por la ciudad, camina, dispara sin tensión ni remate o dice 4 palabras sueltas seguidas de silencio muerto, pon `aprobar: false` (no regales 7.5+).\n"
            "3. REGLAS QUIRÚRGICAS DE CUÁNDO EMPEZAR, SEGUIR O PARAR:\n"
            "   - CUÁNDO EMPEZAR (`start_rel`): arranca justo en la frase, pregunta o acción que detona la escena (NUNCA con >2.5s de silencio vacío al inicio ni a mitad de oración sin contexto).\n"
            "   - CUÁNDO SEGUIR: continúa solo si la reacción inmediata o consecuencia sigue escalando la MISMA broma, risa o jugada.\n"
            "   - CUÁNDO PARAR (`end_rel`): en cuanto termina la carcajada, el remate o el streamer cambia de tema/vuelve a conducir tranquilo, CORTA AHÍ MISMO (+0.8s). PROHIBIDO arrastrar 10–25s extra de trayecto plano.\n"
            "4. CLIPS VISUALES SIN HABLA: si está callado pero en pantalla hay jugada brutal, fail absurdo o susto inconfundible que sí gustará al público, pon `aprobar: true`.\n"
            f"5. Si apruebas (`aprobar: true`, score>=7.5 solo si un espectador real le daría LIKE): ajusta `start_rel` y `end_rel` dentro de [0.0, {dur_eval:.1f}] (entre {min_s:.0f}s y {min(max_s, dur_eval):.0f}s). "
            "Ajusta `title`, `hook`, `screen_title` (2-5 palabras máx, o vacío), `description`, `reason`, `category` y `hashtags` fieles a lo que se ve/oye. "
            "COPY NATURAL HUMANO: `title` con mayúsculas/minúsculas normales (NUNCA todo en mayúsculas ni `¡... !` gritando), sin clichés ('épico', 'imposible', 'increíble', 'brutal', 'inesperada') y `description` corta y orgánica como la escribiría un creador real.\n"
            f"6. {idioma_regla}"
        )
        body = {
            "contents": [{"role": "user", "parts": [media_part, {"text": prompt_juez}]}],
            "generationConfig": {"temperature": 0.42, "responseMimeType": "application/json", "responseSchema": JUEZ_SCHEMA},
        }
        try:
            r, mod_juez = _pedir(body, cfg, modelos)
        except Exception:
            c_no = dict(c_dict)
            c_no["_sin_veredicto_juez"] = True
            return idx_orig, c_no
        if r is None:
            c_no = dict(c_dict)
            c_no["_sin_veredicto_juez"] = True
            return idx_orig, c_no
        try:
            txt = _extraer_texto_gemini(r.json())
            veredicto = json.loads(txt) if txt else {}
        except Exception:
            c_no = dict(c_dict)
            c_no["_sin_veredicto_juez"] = True
            return idx_orig, c_no

        if not isinstance(veredicto, dict) or "aprobar" not in veredicto:
            c_no = dict(c_dict)
            c_no["_sin_veredicto_juez"] = True
            return idx_orig, c_no

        if not bool(veredicto.get("aprobar")):
            c_rej = dict(c_dict)
            c_rej["_rechazado_juez"] = True
            c_rej["score"] = min(4.9, float(veredicto.get("score") or 4.0))
            log.info("  [Juez Pasada 2] RECHAZADO '%s' (%.0f–%.0fs): %s",
                     c_dict.get("title", "")[:45], ini, fin, str(veredicto.get("reason", ""))[:80])
            return idx_orig, c_rej

        c_ok = dict(c_dict)
        c_ok["_aprobado_juez"] = True
        c_ok["_modelo_juez"] = str(mod_juez or "")
        c_ok["score"] = float(veredicto.get("score") or c_dict.get("score", 7.5))
        for k_pil in ("hook_score", "context_score", "climax_score", "pacing_score"):
            if veredicto.get(k_pil) is not None:
                c_ok[k_pil] = veredicto.get(k_pil)
        s_rel = veredicto.get("start_rel")
        e_rel = veredicto.get("end_rel")
        if isinstance(s_rel, (int, float)) and isinstance(e_rel, (int, float)):
            n_ini = max(eval_ini, eval_ini + float(s_rel))
            n_fin = min(eval_fin, eval_ini + float(e_rel))
            if (n_fin - n_ini) >= max(10.0, min_s * 0.85) and (n_fin - n_ini) <= max_s:
                c_ok["start"] = round(n_ini, 2)
                c_ok["end"] = round(n_fin, 2)
                c_ok["_juez_ajusto_bordes"] = True
        aud_post = _auditar_densidad_clip(float(c_ok["start"]), float(c_ok["end"]), segs, pals_all, picos_audio=picos_audio)
        c_ok["_sospecha_vacio"] = aud_post["sospecha_vacio"]
        c_ok["_vacio_duro"] = aud_post["vacio_duro"]
        c_ok["_telemetria_clip"] = aud_post["resumen"]
        _aplicar_matriz_4_pilares(c_ok)
        # Anti-clip vacío tras el corte del Juez: si sigue casi sin habla ni picos de audio, exigir clímax visual real
        es_lite_j = "lite" in str(mod_juez or "").lower()
        climax_j = float(c_ok.get("climax_score") or c_ok.get("score") or 0.0)
        if aud_post["vacio_duro"] and (es_lite_j or climax_j < 8.4):
            c_ok["_rechazado_juez"] = True
            c_ok["score"] = min(4.8, float(c_ok.get("score") or 4.8))
            log.info("  [Juez Pasada 2] RECHAZADO POR VACÍO '%s' (%s | climax=%.1f)",
                     c_dict.get("title", "")[:40], aud_post["resumen"], climax_j)
            return idx_orig, c_ok
        for campo in ("title", "hook", "reason", "screen_title", "description", "category", "hashtags"):
            val = veredicto.get(campo)
            if val not in (None, "", []):
                c_ok[campo] = val
        # Consenso de Equipo Lite: si juzgó un -lite en zona gris (<8.4) o con poca densidad, validar con otro -lite distinto
        if es_lite_j and (aud_post["sospecha_vacio"] or float(c_ok.get("score") or 0.0) < 8.4):
            ver2 = _segunda_opinion_lite(media_part, c_ok, aud_post, str(mod_juez or ""), cfg)
            if ver2 is not None:
                nota_2 = float(ver2.get("nota_real") or 5.0)
                if not bool(ver2.get("confirmar")) or nota_2 < 7.0:
                    c_ok["_rechazado_juez"] = True
                    c_ok["score"] = min(5.2, nota_2)
                    log.info("  [Equipo Lite Consensus] RECHAZADO '%s' (2ª opinión %s=%.1f: %s)",
                             c_ok.get("title", "")[:40], ver2.get("_mod_peer", ""), nota_2, str(ver2.get("motivo", ""))[:70])
                    return idx_orig, c_ok
                c_ok["score"] = round((float(c_ok.get("score") or 7.5) + max(1.0, min(10.0, nota_2))) / 2.0, 2)
                c_ok["_consenso_lite"] = True
                _aplicar_matriz_4_pilares(c_ok)
        t_p, d_p, s_p = _pulir_copys_naturales(
            c_ok.get("title", ""), c_ok.get("description", ""), c_ok.get("screen_title", ""), canal=creador_juez
        )
        if t_p:
            c_ok["title"] = t_p
        if d_p:
            c_ok["description"] = d_p
        c_ok["screen_title"] = s_p
        log.info("  [Juez Pasada 2] APROBADO %.1f/10 · %.0f–%.0fs · '%s'",
                 c_ok["score"], float(c_ok["start"]), float(c_ok["end"]), str(c_ok.get("title", ""))[:55])
        return idx_orig, c_ok

    evaluados: dict[int, dict] = {}
    juez_workers = 1 if (os.cpu_count() or 4) <= 4 else 2
    with ThreadPoolExecutor(max_workers=juez_workers) as pool:
        for idx_orig, res_c in pool.map(_evaluar_uno, list(enumerate(seleccionados))):
            evaluados[idx_orig] = res_c

    if meta_resultado is not None and any(not v.get("_sin_veredicto_juez") for v in evaluados.values()):
        meta_resultado["_juez_ejecutado"] = True

    juez_efectivo = bool((meta_resultado or {}).get("_juez_ejecutado"))
    salida = []
    for idx_orig, c in enumerate(crudos):
        if idx_orig in evaluados:
            ev = evaluados[idx_orig]
            if juez_efectivo and ev.get("_sin_veredicto_juez"):
                ev["score"] = round(max(1.0, float(ev.get("score", 6.0)) - 1.4), 2)
            salida.append(ev)
        else:
            c_rest = dict(c)
            if juez_efectivo:
                c_rest["_sin_veredicto_juez"] = True
                try:
                    c_rest["score"] = round(max(1.0, float(c_rest.get("score", 6.0)) - 1.4), 2)
                except (TypeError, ValueError):
                    pass
            salida.append(c_rest)
    return salida


def _aplicar_matriz_4_pilares(c: dict) -> float:
    """Combina Hook (25%), Contexto (25%), Clímax (35%) y Ritmo (15%).
    Penaliza severamente cualquier clip con un pilar flojo (<6.5) para matar clips planos o sin contexto."""
    try:
        raw_sc = float(c.get("score", 0.0))
    except (TypeError, ValueError):
        return 0.0
    pilares = []
    mapa = {}
    for k, peso in (("hook_score", 0.25), ("context_score", 0.25), ("climax_score", 0.35), ("pacing_score", 0.15)):
        val = c.get(k)
        if isinstance(val, (int, float)):
            v = max(1.0, min(10.0, float(val)))
            pilares.append((v, peso))
            mapa[k] = v
    if len(pilares) < 2:
        if c.get("_sospecha_vacio"):
            c["score"] = round(min(raw_sc, 6.8), 2)
            return float(c["score"])
        return raw_sc
    # Si el candidato tiene sospecha de clip vacío y omitió climax_score/context_score, no regalar puntuación
    if c.get("_sospecha_vacio") and "climax_score" not in mapa:
        pilares.append((5.8, 0.35))
        mapa["climax_score"] = 5.8
    suma_w = sum(p for _, p in pilares)
    comp = sum(v * p for v, p in pilares) / max(1e-6, suma_w)
    peor = min(v for v, _ in pilares)
    # Si cualquier pilar (por ej. clímax=4 o contexto=5) es flojo, topamos el score para frenar inflación de Gemini
    if peor < 6.5:
        comp = min(comp, peor + 1.1)
    # No premiar por encima de los pilares reales
    c["score"] = round(max(1.0, min(10.0, (comp * 0.75 + raw_sc * 0.25) if peor >= 6.5 else comp)), 2)
    return float(c["score"])


def _perfil_gustos_usuario(cfg: Config) -> str:
    """Extrae gustos reales del creador desde su biblioteca (favoritos, rechazados y tags de feedback)."""
    try:
        from library import Biblioteca
        wd = getattr(cfg, "work_dir", None)
        if not wd or not (Path(wd) / "biblioteca" / "biblioteca.json").is_file():
            return ""
        clips_b = Biblioteca(Path(wd)).listar()  # más nuevos primero
        if not clips_b:
            return ""
        buenos: list[str] = []
        malos: list[str] = []
        tags_ok: list[str] = []
        tags_no: list[str] = []
        for item in reversed(clips_b[:60]):
            est = str(item.get("estado") or "").lower()
            tit = str(item.get("titulo") or item.get("title") or "").strip()[:55]
            fb = item.get("feedback") if isinstance(item.get("feedback"), dict) else {}
            b_tags = [str(x).strip() for x in (fb.get("buenas") or []) if str(x).strip()]
            m_tags = [str(x).strip() for x in (fb.get("malas") or []) if str(x).strip()]
            nota = str(fb.get("nota") or "").strip()[:80]
            if est == "favorito" or (b_tags and not m_tags):
                if tit:
                    buenos.append(tit)
                tags_ok.extend(b_tags)
            elif est == "rechazado" or (m_tags and not b_tags):
                if tit:
                    malos.append(tit)
                tags_no.extend(m_tags)
            if nota and est in ("favorito", "rechazado"):
                (buenos if est == "favorito" else malos).append(f"({nota})")
        partes: list[str] = []
        if buenos:
            partes.append("ESTILO QUE SÍ FUNCIONÓ EN CLIPS ANTERIORES: " + "; ".join(buenos[-4:]))
        if tags_ok:
            partes.append("ACIERTOS DESTACADOS POR EL USUARIO: " + ", ".join(dict.fromkeys(tags_ok[-6:])))
        if malos:
            partes.append("EVITAR ESTOS PATRONES RECHAZADOS POR EL USUARIO: " + "; ".join(malos[-4:]))
        if tags_no:
            partes.append("FALLOS REPORTADOS QUE DEBES RECHAZAR: " + ", ".join(dict.fromkeys(tags_no[-6:])))
        return "\nPREFERENCIAS REALES APRENDIDAS DEL CREADOR:\n" + "\n".join(f"- {p}" for p in partes) if partes else ""
    except Exception:
        return ""


def _torneo_arena_clips(
    crudos: list[dict],
    transcript: dict,
    cfg: Config,
    modelos: list[str],
    stop_check=None,
    picos_audio: list[dict] | None = None,
) -> list[dict]:
    """Pasada 3 (Torneo Comparativo Arena): enfrenta a los finalistas entre sí en una sola llamada
    para eliminar la inflación de notas independientes y descartar clips débiles o vacíos frente al Top."""
    vivos: list[tuple[int, dict]] = []
    for i, c in enumerate(crudos):
        if c.get("_rechazado_juez"):
            continue
        try:
            if float(c.get("score", 0.0)) >= 6.5:
                vivos.append((i, c))
        except (TypeError, ValueError):
            continue
    if len(vivos) < 3:
        return crudos

    segs_raw = transcript.get("segments") or []
    try:
        from vision_analyzer import normalizar_segmentos_transcript
        segs = normalizar_segmentos_transcript(segs_raw, max_dur_s=12.0)
    except Exception:
        segs = segs_raw
    pals_all = [w for s in segs for w in (s.get("words") or [])]
    vivos.sort(key=lambda x: -float(x[1].get("score", 0.0)))
    top_vivos = vivos[:10]

    resumenes = []
    for slot_idx, (_, c) in enumerate(top_vivos):
        c_ini, c_fin = float(c.get("start", 0.0)), float(c.get("end", 0.0))
        extracto = " ".join(
            str(s.get("text") or "").strip()
            for s in segs if float(s.get("end", 0.0)) >= c_ini and float(s.get("start", 0.0)) <= c_fin
        )[:260]
        aud_a = _auditar_densidad_clip(c_ini, c_fin, segs, pals_all, picos_audio=picos_audio)
        pil_str = ""
        if any(c.get(k) is not None for k in ("hook_score", "context_score", "climax_score", "pacing_score")):
            pil_str = (
                f" | Pilares H={c.get('hook_score', '-')}/C={c.get('context_score', '-')}"
                f"/X={c.get('climax_score', '-')}/P={c.get('pacing_score', '-')}"
            )
        alerta_a = " | ⛔ CASI VACÍO" if aud_a["sospecha_vacio"] else ""
        resumenes.append(
            f"[idx={slot_idx}] ({c_ini:.0f}-{c_fin:.0f}s · dur={max(1, c_fin-c_ini):.0f}s · score={float(c.get('score', 0)):.1f}{pil_str} · {aud_a['resumen']}{alerta_a})\n"
            f"  Título: {c.get('title', '')}\n"
            f"  Hook: {c.get('hook', '')}\n"
            f"  Razón: {c.get('reason', '')}\n"
            f"  Texto: {extracto}"
        )

    if stop_check:
        stop_check()
    prompt_arena = (
        "Eres DIRECTOR DE PROGRAMACIÓN viral haciendo el corte FINAL de un torneo entre candidatos de un mismo vídeo.\n"
        "El objetivo NO es clipear por clipear, sino publicar SOLO los clips que de verdad entretengan y gusten:\n\n"
        + "\n".join(resumenes)
        + "\n\nTAREA DEL TORNEO ARENA:\n"
        "1. Ordénalos del `rank=1` (mejor absoluto) al último según cuánto gustaría a un espectador real (gancho en 3s, contexto claro, humor/tensión/emoción real y sin silencios muertos).\n"
        "2. Marca `descartar_vs_top: true` en los candidatos que sean clips vacíos (poca habla y 0 picos reales), repetitivos, confusos o relleno flojo frente a los mejores.\n"
        "NO descartes clips genuinamente buenos solo por reducir número; quédate con los mejores (hasta ~4-6 si los hay) y corta únicamente la cola floja o vacía. Devuelve JSON con `evaluaciones` para cada `idx`."
    )
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt_arena}]}],
        "generationConfig": {"temperature": 0.25, "responseMimeType": "application/json", "responseSchema": ARENA_SCHEMA},
    }
    try:
        r, _ = _pedir(body, cfg, modelos)
        if r is None:
            return crudos
        txt = _extraer_texto_gemini(r.json())
        ev_list = json.loads(txt).get("evaluaciones", []) if txt else []
        if not isinstance(ev_list, list) or not ev_list:
            return crudos
    except Exception:
        return crudos

    salida = [dict(c) for c in crudos]
    # Aplicar descartes empezando por el peor rank y evitando masacrar >50% de los finalistas válidos
    ev_validas = [
        ev for ev in ev_list
        if isinstance(ev, dict) and str(ev.get("idx", "")).lstrip("-").isdigit() and 0 <= int(ev["idx"]) < len(top_vivos)
    ]
    bajas_solicitadas = [ev for ev in ev_validas if bool(ev.get("descartar_vs_top"))]
    bajas_solicitadas.sort(key=lambda e: -int(e.get("rank") or 99))
    max_bajas = max(1, len(top_vivos) // 2)
    bajas_aplicadas = 0
    for ev in bajas_solicitadas:
        s_i = int(ev["idx"])
        orig_idx = top_vivos[s_i][0]
        rank_ev = int(ev.get("rank") or 99)
        es_vacio_c = bool(salida[orig_idx].get("_sospecha_vacio") or salida[orig_idx].get("_vacio_duro"))
        if rank_ev <= 2 and not es_vacio_c:
            continue
        if bajas_aplicadas >= max_bajas and not es_vacio_c:
            continue
        bajas_aplicadas += 1
        salida[orig_idx]["_descartado_arena"] = True
        salida[orig_idx]["score"] = round(max(1.0, float(salida[orig_idx].get("score", 6.5)) - 1.5), 2)
        log.info("  [Torneo Arena] DESCARTADO vs Top '%s': %s",
                 str(salida[orig_idx].get("title", ""))[:45], str(ev.get("motivo", ""))[:70])
    return salida


def _hashtags(tags: list, marca: str, fijos: str = "") -> list[str]:
    salida: list[str] = []
    extra = [x for x in fijos.replace(",", " ").split() if x]
    for t in list(tags or []) + extra + ([marca] if marca else []):
        limpio = "".join(ch for ch in str(t) if ch.isalnum() or ch == "_")
        tag = "#" + limpio
        if len(limpio) > 1 and tag.lower() not in [x.lower() for x in salida]:
            salida.append(tag)
    return salida[:10]


def _ajustar_buen_comienzo_y_fin(ini: float, fin: float, segs: list[dict], palabras: list[dict],
                                 s_ini: list[float], s_fin: list[float],
                                 w_ini: list[float], w_fin: list[float],
                                 clip_max_seguro: float, duracion: float,
                                 picos_audio: list[dict] | None = None,
                                 juez_ajusto: bool = False) -> tuple[float, float]:
    """Ajusta los bordes para garantizar buen comienzo (inicio de idea/frase y sin intro muerta) y buen fin (cierre completo).
    Si el Juez multimodal ya vio el vídeo y fijó bordes, evita estiramientos bruscos (>2.5s) sobre mega-segmentos."""
    def _cercano(lista: list[float], v: float, tol: float | None = None) -> float | None:
        if not lista:
            return None
        i = bisect.bisect_left(lista, v)
        c = min(lista[max(0, i - 1):i + 1], key=lambda x: abs(x - v))
        return c if tol is None or abs(c - v) <= tol else None

    segs_en_clip = [s for s in segs if float(s.get("end", 0.0)) >= ini - 1.5 and float(s.get("start", 0.0)) <= fin + 1.5]
    palabras_en_clip = sum(len(str(s.get("text", "")).split()) for s in segs_en_clip)
    if not segs_en_clip or palabras_en_clip < 3:
        ini_out = max(0.0, ini - 0.25)
        fin_out = fin + 0.35
        if duracion:
            fin_out = min(fin_out, duracion)
        fin_out = min(fin_out, ini_out + clip_max_seguro)
        return ini_out, fin_out

    # Recorte automático de intro muerta: si hay >3.2s de silencio vacío al principio sin picos sonoros, acercar al arranque real
    primer_habla = None
    pals_dentro = [w for w in palabras if w["e"] >= ini and w["s"] <= fin]
    if pals_dentro:
        primer_habla = float(pals_dentro[0]["s"])
    elif segs_en_clip:
        primer_habla = max(ini, float(segs_en_clip[0].get("start", ini)))
    if primer_habla is not None and (primer_habla - ini) > 3.2:
        hay_pico_intro = any(
            ini <= float(p.get("pico_seg", p.get("start", -99))) <= (primer_habla - 0.6)
            for p in (picos_audio or [])
        )
        if not hay_pico_intro and (fin - primer_habla) >= 12.0:
            ini = max(ini, primer_habla - 1.0)

    tol_back = 2.5 if juez_ajusto else 6.5
    tol_fwd = 2.5 if juez_ajusto else 7.0
    max_seg_ext = 2.5 if juez_ajusto else 6.0

    # 1. Buen Comienzo: priorizar inicio de oración o pregunta detonante (limitado si el Juez ya vio el clip)
    if palabras:
        # Buscar palabras que inician frase (índice 0, o tras pausa o signo terminal)
        inicios_frase: list[float] = [palabras[0]["s"]]
        for idx in range(1, len(palabras)):
            prev_w = palabras[idx - 1]
            cur_w = palabras[idx]
            prev_txt = str(prev_w.get("w", "")).strip()
            gap = float(cur_w.get("s", 0.0)) - float(prev_w.get("e", 0.0))
            if gap >= 0.45 or prev_txt.endswith((".", "?", "!", "…")):
                inicios_frase.append(float(cur_w["s"]))
        idx_f = bisect.bisect_right(inicios_frase, ini + 1.2) - 1
        if idx_f >= 0 and 0.0 <= (ini - inicios_frase[idx_f]) <= tol_back and (fin - inicios_frase[idx_f]) <= clip_max_seguro:
            ini = inicios_frase[idx_f]
        else:
            seg_ini = next((s["start"] for s in segs if s["start"] <= ini <= s["end"]), None)
            if seg_ini is not None and (ini - seg_ini) <= min(3.0, tol_back):
                ini = seg_ini
            else:
                a = _cercano(s_ini, ini, min(2.5, tol_back))
                ini = a if a is not None else (_cercano(w_ini, ini, min(3.5, tol_back)) or ini)
    else:
        seg_ini = next((s["start"] for s in segs if s["start"] <= ini <= s["end"]), None)
        if seg_ini is not None and (ini - seg_ini) <= min(2.5, tol_back):
            ini = seg_ini
        else:
            a = _cercano(s_ini, ini, min(2.5, tol_back))
            ini = a if a is not None else (_cercano(w_ini, ini, min(3.5, tol_back)) or ini)

    # 2. Buen Fin: completar frase activa SIN arrastrar mega-segmentos (>6s) del Whisper
    if palabras:
        fines_frase: list[float] = []
        for idx, cur_w in enumerate(palabras):
            cur_txt = str(cur_w.get("w", "")).strip()
            gap_sig = (float(palabras[idx + 1]["s"]) - float(cur_w["e"])) if idx + 1 < len(palabras) else 9.9
            if gap_sig >= 0.45 or cur_txt.endswith((".", "?", "!", "…")):
                fines_frase.append(float(cur_w["e"]))
        idx_e = bisect.bisect_left(fines_frase, fin - 0.6)
        if idx_e < len(fines_frase) and (fines_frase[idx_e] - fin) <= tol_fwd and (fines_frase[idx_e] - ini) <= clip_max_seguro:
            fin = fines_frase[idx_e]
        else:
            seg_fin = next((s["end"] for s in segs if s["start"] <= fin <= s["end"]), None)
            if seg_fin is not None and (seg_fin - fin) <= max_seg_ext:
                fin = seg_fin
            else:
                fin = _cercano(w_fin, fin, min(3.5, tol_fwd)) or fin
    else:
        seg_fin = next((s["end"] for s in segs if s["start"] <= fin <= s["end"]), None)
        if seg_fin is not None and (seg_fin - fin) <= max_seg_ext:
            fin = seg_fin
        else:
            b = next((s_e for s_e in s_fin if fin - 0.4 <= s_e <= fin + max_seg_ext), None)
            fin = b if b is not None else (_cercano(w_fin, fin, min(3.5, tol_fwd)) or fin)

    # Corte por pausa larga interna SOLO si el Juez multimodal no fijó bordes viendo el vídeo real
    pals_fin_c = [w for w in palabras if w["e"] >= ini and w["s"] <= fin]
    if not juez_ajusto:
        for idx_g in range(len(pals_fin_c) - 1):
            fin_w = float(pals_fin_c[idx_g]["e"])
            ini_sig = float(pals_fin_c[idx_g + 1]["s"])
            gap_int = ini_sig - fin_w
            if gap_int >= 7.5 and (fin_w - ini) >= 14.0:
                pico_en_gap = any(
                    (fin_w + 0.4) <= float(p.get("pico_seg", p.get("start", -99))) <= (ini_sig - 0.4)
                    for p in (picos_audio or [])
                )
                if not pico_en_gap:
                    fin = min(fin, fin_w + 1.0)
                    break

    # Recortar cola muerta al final del clip: si tras la última palabra hay silencio vacío sin picos sonoros, cerrar tras el remate
    pals_fin_c = [w for w in pals_fin_c if w["s"] <= fin]
    cola_max = 5.5 if juez_ajusto else 3.5
    if pals_fin_c:
        ultima_p_fin = float(pals_fin_c[-1]["e"])
        if (fin - ultima_p_fin) > cola_max:
            hay_pico_final = any(
                (ultima_p_fin + 0.6) <= float(p.get("pico_seg", p.get("start", -99))) <= fin
                for p in (picos_audio or [])
            )
            if not hay_pico_final and (ultima_p_fin + 1.2 - ini) >= 12.0:
                fin = min(fin, ultima_p_fin + 1.2)

    # Respiro limpio para no cortar primera sílaba ni el remate/carcajada final
    ini = max(0.0, ini - 0.55)
    fin = fin + 0.75
    if duracion:
        fin = min(fin, duracion)
    fin = min(fin, ini + clip_max_seguro)
    return ini, fin


def _refinar(
    crudos: list[dict],
    transcript: dict,
    cfg: Config,
    clips_existentes: list[dict] | None = None,
    picos_audio: list[dict] | None = None,
    meta_resultado: dict | None = None,
) -> list[Clip]:
    """Filtra por puntaje, ajusta bordes a frases/palabras, valida duración y aplica fallback de mínimo garantizado."""
    segs_raw = transcript["segments"]
    try:
        from vision_analyzer import normalizar_segmentos_transcript
        segs = normalizar_segmentos_transcript(segs_raw, max_dur_s=12.0)
    except Exception:
        segs = segs_raw
    palabras = [w for s in segs for w in s.get("words", [])]
    w_ini, w_fin = sorted(w["s"] for w in palabras), sorted(w["e"] for w in palabras)
    s_ini, s_fin = sorted(s["start"] for s in segs), sorted(s["end"] for s in segs)
    duracion = float(transcript.get("duration") or 0)
    clip_min_seguro = max(10.0, min(float(getattr(cfg, "clip_min_s", 20.0)), float(getattr(cfg, "clip_max_s", 60.0))))
    clip_max_seguro = max(clip_min_seguro + 10.0, max(float(getattr(cfg, "clip_min_s", 20.0)), float(getattr(cfg, "clip_max_s", 60.0))))

    raw_min_gar = getattr(cfg, "min_clips_garantizados", 3)
    min_garantizados = max(0, int(raw_min_gar if raw_min_gar is not None else 3))
    if min_garantizados > 0:
        min_garantizados = min(min_garantizados, max(1, int(cfg.max_clips)))

    # Extraer rangos de clips existentes con buffer de seguridad de 20s para evitar repeticiones o continuidad
    SEPARACION_MINIMA = 20.0
    intervalos_existentes = []
    for ce in (clips_existentes or []):
        try:
            e_ini = float(ce.get("inicio") or ce.get("start") or 0.0)
            e_dur = float(ce.get("duracion") or ce.get("duration") or 0.0)
            e_fin = float(ce.get("fin") or ce.get("end") or (e_ini + e_dur))
            if e_fin > e_ini:
                intervalos_existentes.append((e_ini, e_fin))
        except (TypeError, ValueError):
            continue

    candidatos: list[Clip] = []
    candidatos_baja_nota: list[Clip] = []
    descartes = {
        "puntaje bajo": 0, "muy corto": 0, "datos inválidos": 0,
        "solapado": 0, "solapado con clip previo": 0, "fuera de tramo": 0,
        "rechazado por juez": 0, "clip vacío / sin valor": 0,
    }

    def _construir_clip(c: dict) -> tuple[Clip | None, bool]:
        if c.get("_rechazado_juez"):
            descartes["rechazado por juez"] += 1
            return None, False
        try:
            ini, fin, score = float(c["start"]), float(c["end"]), float(c["score"])
        except (KeyError, TypeError, ValueError):
            descartes["datos inválidos"] += 1
            return None, False

        es_baja_nota = score < cfg.min_score
        if es_baja_nota and min_garantizados <= 0:
            descartes["puntaje bajo"] += 1
            return None, False

        ini, fin = _ajustar_buen_comienzo_y_fin(
            ini, fin, segs, palabras, s_ini, s_fin, w_ini, w_fin, clip_max_seguro, duracion,
            picos_audio=picos_audio, juez_ajusto=bool(c.get("_juez_ajusto_bordes")),
        )
        if fin - ini < clip_min_seguro:
            descartes["muy corto"] += 1
            return None, False

        # Guardia final anti-clip vacío sobre transcript/audio real
        if segs and isinstance(picos_audio, list):
            aud_fin = _auditar_densidad_clip(ini, fin, segs, palabras, picos_audio=picos_audio)
            climax_v = float(c.get("climax_score") or 0.0)
            es_lite_j = "lite" in str(c.get("_modelo_juez") or "").lower()
            if aud_fin["vacio_duro"] and not (c.get("_aprobado_juez") and not es_lite_j and climax_v >= 8.5):
                descartes["clip vacío / sin valor"] += 1
                return None, False

        # Criterio estricto: descartar si colisiona o está muy continuo (menos de 20s) a clips existentes
        if any(not (fin <= (ex_i - SEPARACION_MINIMA) or ini >= (ex_f + SEPARACION_MINIMA)) for ex_i, ex_f in intervalos_existentes):
            descartes["solapado con clip previo"] += 1
            return None, False

        # Criterio de tramos de tiempo seleccionados por el usuario
        if getattr(cfg, "tramos_tiempo", None):
            en_algun_tramo = any((t_ini - 3.0) <= ini and fin <= (t_fin + 3.0) for t_ini, t_fin in cfg.tramos_tiempo)
            if not en_algun_tramo:
                descartes["fuera de tramo"] += 1
                return None, False

        cat_raw = str(c.get("category", "")).strip().lower()
        if cat_raw in ("careo", "chisme", "cura", "romance", "gala", "general"):
            categoria = cat_raw
        else:
            texto_todo = f"{c.get('title', '')} {c.get('description', '')} {c.get('hook', '')}".lower()
            if any(w in texto_todo for w in ("pelea", "discusión", "careo", "tiradera", "boche", "amenaza", "grit", "enfrent", "bronca")):
                categoria = "careo"
            elif any(w in texto_todo for w in ("chisme", "secreto", "trapito", "confes", "expareja", "infiel", "dinero", "revel")):
                categoria = "chisme"
            elif any(w in texto_todo for w in ("cura", "desacato", "risa", "broma", "fiesta", "borrach", "baile", "chiste", "caída")):
                categoria = "cura"
            elif any(w in texto_todo for w in ("romance", "coquet", "cama", "beso", "celos", "pareja", "amor", "enamor")):
                categoria = "romance"
            elif any(w in texto_todo for w in ("santiago", "matias", "gala", "eliminad", "expulsad", "nominad", "salvad")):
                categoria = "gala"
            else:
                categoria = "general"

        creador_nom = _nombre_creador_desde_contexto(cfg)
        t_clean, d_clean, s_clean = _pulir_copys_naturales(
            str(c.get("title", "Clip")),
            str(c.get("description", "")),
            str(c.get("screen_title", "")),
            canal=creador_nom,
        )
        pantalla = " ".join(s_clean.upper().split()[:6]) if cfg.titulo_pantalla else ""
        clip_c = Clip(
            ini, fin, score, (t_clean or "Clip")[:90], c.get("hook", ""), c.get("reason", ""),
            titulo_pantalla=pantalla, descripcion=d_clean,
            category=categoria,
            hashtags=_hashtags(c.get("hashtags", []), cfg.marca_agua, cfg.hashtags_fijos))
        return clip_c, es_baja_nota

    for c in crudos:
        clip_c, es_baja = _construir_clip(c)
        if clip_c is None:
            continue
        if es_baja:
            candidatos_baja_nota.append(clip_c)
        else:
            candidatos.append(clip_c)

    from difflib import SequenceMatcher

    def _es_duplicado_semantico(cand: Clip, existentes: list[Clip]) -> bool:
        t_c = f"{cand.title} {cand.hook}".lower().strip()
        for e in existentes:
            if abs(cand.start - e.start) <= 90.0 and len(t_c) >= 12:
                t_e = f"{e.title} {e.hook}".lower().strip()
                if SequenceMatcher(None, t_c, t_e).ratio() >= 0.78:
                    return True
        return False

    elegidos: list[Clip] = []
    for c in sorted(candidatos, key=lambda x: -x.score):
        no_solapado = all(c.end <= (e.start - SEPARACION_MINIMA) or c.start >= (e.end + SEPARACION_MINIMA) for e in elegidos)
        if no_solapado and not _es_duplicado_semantico(c, elegidos):
            elegidos.append(c)
        else:
            descartes["solapado"] += 1
        if len(elegidos) >= cfg.max_clips:
            break

    cumplieron_min_score = len(elegidos)
    rescatados_info: list[dict] = []

    # Fallback automático: si no se alcanza el mínimo garantizado, rescatar de mayor a menor valoración
    if min_garantizados > 0 and len(elegidos) < min_garantizados:
        log.warning(
            "[FALLBACK MÍNIMO GARANTIZADO] Solo %d clips superaron la nota mínima (%.1f). "
            "Rescatando alternativas de mayor a menor puntuación para alcanzar %d clips...",
            len(elegidos), cfg.min_score, min_garantizados
        )
        for c in sorted(candidatos_baja_nota, key=lambda x: -x.score):
            no_solapado = all(c.end <= (e.start - SEPARACION_MINIMA) or c.start >= (e.end + SEPARACION_MINIMA) for e in elegidos)
            if no_solapado and not _es_duplicado_semantico(c, elegidos):
                elegidos.append(c)
                rescatados_info.append({"score": c.score, "title": c.title})
                log.info("  -> Rescatado por fallback (nota %.1f/10): %s (%.0f–%.0fs)", c.score, c.title, c.start, c.end)
            if len(elegidos) >= min_garantizados or len(elegidos) >= cfg.max_clips:
                break

        # Solo complementar con heurística local si el Juez multimodal no filtró ya los candidatos reales
        juez_activo = bool((meta_resultado or {}).get("_juez_ejecutado"))
        if len(elegidos) < min_garantizados and not juez_activo:
            respaldo_local = _analisis_heuristico_local(transcript, cfg, picos_audio=picos_audio)
            for c_raw in respaldo_local:
                clip_c, _ = _construir_clip(c_raw)
                if clip_c is None:
                    continue
                if all(clip_c.end <= (e.start - SEPARACION_MINIMA) or clip_c.start >= (e.end + SEPARACION_MINIMA) for e in elegidos):
                    elegidos.append(clip_c)
                    rescatados_info.append({"score": clip_c.score, "title": clip_c.title})
                    log.info("  -> Rescatado por energía/ritmo local (nota %.1f/10): %s (%.0f–%.0fs)",
                             clip_c.score, clip_c.title, clip_c.start, clip_c.end)
                if len(elegidos) >= min_garantizados or len(elegidos) >= cfg.max_clips:
                    break

    if meta_resultado is not None:
        meta_resultado.update({
            "fallback_usado": len(rescatados_info) > 0,
            "cumplieron_min_score": cumplieron_min_score,
            "rescatados": rescatados_info,
            "total": len(elegidos),
            "min_score": float(cfg.min_score),
            "min_garantizados": min_garantizados,
        })

    detalle = ", ".join(f"{n} {k}" for k, n in descartes.items() if n) or "ninguno"
    log.info("Gemini propuso %d momentos → %d clips (descartados: %s)", len(crudos), len(elegidos), detalle)
    return elegidos


def check_api(cfg: Config) -> bool | None:
    """True = al menos una clave válida, False = inválida, None = sin configurar."""
    claves = _claves_gemini(cfg)
    if not claves:
        return None
    for clave in claves:
        try:
            r = requests.get(f"{API}/models", headers={"x-goog-api-key": clave}, timeout=10)
            if r.ok:
                return True
        except requests.RequestException:
            continue
    return False


def texto_de(transcript: dict, ini: float, fin: float, limite: int = 2500) -> str:
    """Texto hablado dentro del clip (para regenerar títulos sin volver a transcribir)."""
    partes = [s["text"].strip() for s in transcript["segments"] if s["end"] >= ini - 0.5 and s["start"] <= fin + 0.5]
    return " ".join(partes)[:limite]


REGEN_SCHEMA = {"type": "OBJECT", "properties": {
    "title": _prop("STRING"), "description": _prop("STRING"), "hashtags": _prop("ARRAY", items=_prop("STRING"))},
    "required": ["title", "description"]}


def regenerar(entrada: dict, instruccion: str, cfg: Config) -> dict:
    """Nuevo título/descripción/hashtags para un clip ya hecho, siguiendo una instrucción opcional."""
    if not cfg.gemini_api_key:
        raise RuntimeError("Falta GEMINI_API_KEY")
    ctx = f"Contexto del vídeo: {cfg.contexto}\n" if cfg.contexto else ""
    creador = _nombre_creador_desde_contexto(cfg)
    regla_creador = (
        f"Si mencionas a quien aparece o juega, llámalo {creador} (NUNCA digas 'El streamer' ni 'El jugador'). "
        if creador else
        "PROHIBIDO escribir 'El streamer', 'El creador', 'El jugador' o 'En este clip'. "
    )
    pedido = (
        f"{ctx}Texto hablado del clip:\n{entrada.get('texto') or '(no disponible)'}\n\n"
        f"Título actual: {entrada.get('titulo', '')}\nDescripción actual: {entrada.get('descripcion', '')}\n\n"
        f"Instrucción del usuario: {instruccion or 'hazlo más natural, cercano y atrapante'}\n"
        f"{regla_creador}"
        "Escribe como un creador humano en TikTok/Reels/Shorts, CERO tono robótico de noticia o clichés ('épico', 'imposible', 'increíble', 'brutal', 'descubre'). "
        "Título en capitalización normal (máx. 80 caracteres, SIN gritar todo en mayúsculas ni signos ¡...! exagerados). "
        "Descripción corta y natural de 1-2 frases (puede incluir una cita corta entre comillas y una pregunta cercana), plus 4-6 hashtags. "
        "No inventes datos. Mismo idioma del texto.")
    body = {"contents": [{"role": "user", "parts": [{"text": pedido}]}],
            "generationConfig": {"temperature": 0.85, "responseMimeType": "application/json",
                                 "responseSchema": REGEN_SCHEMA}}
    r = None
    for modelo in _modelos_rutina(cfg):
        r = _llamar(modelo, body, cfg)
        if r is not None:
            break
    if r is None:
        raise RuntimeError("Ningún modelo de Gemini respondió")
    texto = _extraer_texto_gemini(r.json())
    if not texto:
        raise RuntimeError("Gemini devolvió una respuesta vacía")
    d = json.loads(texto)
    tit_p, desc_p, _ = _pulir_copys_naturales(
        str(d.get("title", entrada.get("titulo", ""))),
        str(d.get("description", "")),
        canal=creador,
    )
    return {"titulo": (tit_p or str(entrada.get("titulo", "")))[:90],
            "descripcion": desc_p,
            "hashtags": _hashtags(d.get("hashtags", []), cfg.marca_agua, cfg.hashtags_fijos)}
