"""Corrección de subtítulos con Gemini (escucha el audio del clip) para entender la jerga dominicana.
Whisper da los TIEMPOS por palabra; Gemini da el TEXTO correcto; difflib los une. Solo se procesan los clips
elegidos (~1 min de audio cada uno), así que cuesta centavos."""
from __future__ import annotations

import base64
import difflib
import json
import logging
import subprocess
import unicodedata
from pathlib import Path

from analyzer import Clip, _llamar, _modelos_rutina, _prop
from config import Config
from gasto import PresupuestoAgotado

log = logging.getLogger("zt.correccion")
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SCHEMA = {"type": "OBJECT", "properties": {"texto": _prop("STRING")}, "required": ["texto"]}


def _norm(w: str) -> str:
    """Minúsculas sin acentos ni signos (pa' == pa, está == esta) para comparar palabras."""
    return "".join(ch for ch in unicodedata.normalize("NFD", w.lower()) if ch.isalnum())


def alinear(viejos: list[dict], texto: str) -> list[dict]:
    """Aplica el texto nuevo conservando los tiempos de Whisper. Palabras iguales mantienen su tiempo; las
    cambiadas o nuevas se reparten dentro del hueco que ocupaban."""
    nuevos = [t for t in texto.split() if _norm(t)]
    if not viejos:
        return []
    sm = difflib.SequenceMatcher(None, [_norm(v["w"]) for v in viejos], [_norm(t) for t in nuevos], autojunk=False)
    res: list[dict] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                res.append({"w": nuevos[j1 + k], "s": viejos[i1 + k]["s"], "e": viejos[i1 + k]["e"]})
        elif tag in ("replace", "insert"):
            palabras = nuevos[j1:j2]
            if tag == "replace":
                t0, t1 = viejos[i1]["s"], viejos[i2 - 1]["e"]
            else:
                t0 = viejos[i1 - 1]["e"] if i1 > 0 else viejos[0]["s"]
                t1 = viejos[i1]["s"] if i1 < len(viejos) else t0
            pesos = [max(1, len(_norm(p))) for p in palabras]
            # Evitar que palabras nuevas/reemplazadas se estiren a través de huecos largos de silencio
            max_span = max(0.38 * len(palabras), 0.14 * sum(pesos))
            if t1 - t0 > max_span:
                if tag == "insert" and i1 < len(viejos):
                    t0 = max(t0, t1 - max_span)
                else:
                    t1 = t0 + max_span
            t1 = max(t1, t0 + 0.15 * len(palabras))
            total, t = sum(pesos), t0
            for p, peso in zip(palabras, pesos):
                d = min(0.75, (t1 - t0) * peso / total)
                res.append({"w": p, "s": t, "e": t + d})
                t += d
        # "delete": palabras que Whisper inventó → se descartan
    for k, item in enumerate(res):
        if item["e"] - item["s"] > 0.90:
            item["s"] = max(item["s"], item["e"] - 0.90)
        if k > 0 and item["s"] < res[k - 1]["e"]:
            item["s"] = res[k - 1]["e"]
        if item["e"] <= item["s"]:
            item["e"] = item["s"] + 0.05
    return res


def _audio_mp3(video: Path, ini: float, dur: float, destino: Path) -> bytes:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", str(video), "-vn",
                    "-af", "asetpts=PTS-STARTPTS", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", str(destino)],
                   check=True, capture_output=True, timeout=120, creationflags=_NOWIN)
    datos = destino.read_bytes()
    destino.unlink(missing_ok=True)
    return datos


def _realinear_tiempos_clip_local(video: Path, clip: Clip, cfg: Config, tmp: Path) -> list[dict]:
    """Re-ancla los tiempos por palabra directamente al audio recortado del clip (elimina drift de VODs largos)."""
    if not Path(video).is_file() or clip.duration < 1.0:
        return []
    wav_tmp = tmp / f"{clip.id}_sync.wav"
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{clip.start:.2f}", "-t", f"{clip.duration:.2f}",
             "-i", str(video), "-vn", "-af", "asetpts=PTS-STARTPTS", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(wav_tmp)],
            check=True, capture_output=True, timeout=45, creationflags=_NOWIN,
        )
        if not wav_tmp.is_file() or wav_tmp.stat().st_size < 4000:
            return []
        import transcriber
        res_tr = transcriber.transcribir(
            wav_tmp, cfg, guardar_json=False, word_timestamps=True, beam_override=2, prioridad_alta=False,
        )
        palabras_loc: list[dict] = []
        for s in (res_tr.get("segments") or []):
            for w in (s.get("words") or []):
                wt = str(w.get("w") or "").strip()
                if wt:
                    palabras_loc.append({
                        "w": wt,
                        "s": round(float(w["s"]) + clip.start, 2),
                        "e": round(float(w["e"]) + clip.start, 2),
                    })
        return palabras_loc
    except Exception:
        return []
    finally:
        try:
            wav_tmp.unlink(missing_ok=True)
        except Exception:
            pass


def corregir_clip(video: Path, clip: Clip, transcript: dict, cfg: Config, tmp: Path) -> bool:
    """Devuelve True si los subtítulos del clip quedaron corregidos. Cualquier fallo deja los de Whisper."""
    viejos = [w for s in transcript["segments"] for w in s["words"]
              if w["s"] >= clip.start - 0.05 and w["e"] <= clip.end + 0.05]
    # Re-anclar tiempos por palabra al audio real del tramo recortado para eliminar drift en vídeos largos
    if getattr(cfg, "realinear_subtitulos_clip", True):
        viejos_sync = _realinear_tiempos_clip_local(video, clip, cfg, tmp)
        if len(viejos_sync) >= 3:
            viejos = viejos_sync
            clip.palabras = viejos_sync
    if len(viejos) < 3 or not cfg.gemini_api_key:
        return False
    try:
        from diccionarios import obtener_glosario_combinado, DICCIONARIOS_PAISES

        audio = _audio_mp3(video, clip.start, clip.duration, tmp / f"{clip.id}.mp3")
        lang_cfg = str(transcript.get("language") or getattr(cfg, "idioma", "es") or "es").strip().lower()
        es_ingles = lang_cfg.startswith("en")
        ctx = f"Contexto del vídeo: {cfg.contexto}. " if cfg.contexto else ""
        if es_ingles:
            paises_activos = getattr(cfg, "paises_jergas", None)
            gl_en = obtener_glosario_combinado(paises_activos, cfg.glosario, idioma="en")
            extra_glos = f"Reference English slang & proper nouns: {gl_en[:1200]}. " if gl_en else ""
            pedido = (
                f"{ctx}Listen carefully to the audio and transcribe ONLY the real spoken words in natural ENGLISH "
                "(keep casual English US/UK slang, contractions like gonna/wanna/don't, and gaming/streaming/brand terms accurate). "
                "Fix obvious Whisper phonetic mistakes and OMIT background noise or music without inventing words. "
                f"{extra_glos}"
                f"Whisper draft (timing reference only): {' '.join(w['w'] for w in viejos)}\n"
                'Return JSON ONLY: {"texto": "<clean exact English transcript>"}'
            )
        else:
            es_alofoke = bool(getattr(cfg, "modo_reality", False) or getattr(cfg, "modo_directo", "") == "alofoke")
            paises_activos = getattr(cfg, "paises_jergas", None) or []
            nombres_paises = [
                DICCIONARIOS_PAISES[c]["nombre"]
                for c in paises_activos
                if c in DICCIONARIOS_PAISES and DICCIONARIOS_PAISES[c].get("idioma", "es") == "es"
            ]
            dial_str = ", ".join(nombres_paises) if nombres_paises else "español natural"
            extra_glos = (
                f"Vocabulario de referencia: {obtener_glosario_combinado(paises_activos, cfg.glosario, idioma='es')[:1800]}. "
                if (es_alofoke or (cfg.glosario and cfg.glosario.strip())) else ""
            )
            nota_urbana = (
                "Atención a nombres de participantes, farándula y modismos locales (Alofoke, Coscu, Jota, etc.). "
                if es_alofoke else
                "Usa los términos reales de la temática o juego; si hay diálogos lejanos de NPCs del juego en otro idioma sin relación con el creador, prioriza transcribir claramente al creador y no inventes palabras sobre audio de fondo. "
            )

            pedido = (
                f"{ctx}Escucha con precisión el audio y transcribe ÚNICAMENTE las palabras reales que se dicen claramente "
                f"(puede incluir modismos de {dial_str} o habla rápida de streamers/gamers). Respeta contracciones coloquiales naturales, "
                "reconstruye la frase real coherente con lo que se escucha en el audio y el contexto, y corrige errores fonéticos de Whisper "
                "(palabras inventadas tipo 'palacía', sílabas sin sentido o palabras sueltas mal transcritas al inglés como 'COPS' cuando hablan en español). "
                "OMITE música de fondo, alertas o ruidos ininteligibles sin rellenar con relleno absurdo. "
                f"{nota_urbana}{extra_glos}"
                f"Borrador de Whisper (solo como guía temporal): {' '.join(w['w'] for w in viejos)}\n"
                'Devuelve SOLO JSON: {"texto": "<transcripción limpia y exacta>"}'
            )
        body = {"contents": [{"role": "user", "parts": [
                    {"inline_data": {"mime_type": "audio/mp3", "data": base64.b64encode(audio).decode()}},
                    {"text": pedido}]}],
                "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json",
                                     "responseSchema": SCHEMA}}
        r = None
        for modelo in _modelos_rutina(cfg):
            r = _llamar(modelo, body, cfg)
            if r is not None:
                break
        if r is None:
            log.info("Clip %s: Gemini no disponible o límite de cuota alcanzado. Usando subtítulos originales de Whisper.", clip.id)
            return False
        r_json = r.json() if hasattr(r, "json") else {}
        cands = r_json.get("candidates") if isinstance(r_json, dict) else []
        partes = (cands[0].get("content", {}).get("parts", []) if (isinstance(cands, list) and cands and isinstance(cands[0], dict)) else [])
        raw_txt = "".join(str(p.get("text", "")) for p in partes if isinstance(p, dict) and not p.get("thought")).strip()
        if not raw_txt:
            log.warning("Clip %s: Gemini devolvió candidato sin contenido en corrección; se deja Whisper", clip.id)
            return False
        texto = json.loads(raw_txt).get("texto", "").strip()
        if not texto:
            return False
        nuevos = texto.split()
        ratio_min = 0.25 if (len(viejos) <= 22 and len(nuevos) >= 2) else 0.40
        ratio_max = 2.65 if len(viejos) >= 12 else 2.25
        if not (ratio_min <= len(nuevos) / len(viejos) <= ratio_max):  # respuesta absurda → mejor no tocar nada
            log.warning("Clip %s: la corrección no es fiable (%d palabras vs %d); se deja Whisper", clip.id,
                        len(nuevos), len(viejos))
            return False
        clip.palabras = alinear(viejos, texto)
        clip.texto = texto
        cambios = sum(1 for a, b in zip(viejos, clip.palabras) if _norm(a["w"]) != _norm(b["w"]))
        log.info("Clip %s: subtítulos corregidos con Gemini (≈%d palabras distintas)", clip.id, cambios)
        return True
    except PresupuestoAgotado:
        raise
    except Exception as e:
        log.warning("Clip %s: no pude corregir con Gemini (%s); se deja Whisper", clip.id, str(e)[:120])
        return False
