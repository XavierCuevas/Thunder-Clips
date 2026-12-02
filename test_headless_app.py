"""Batería de pruebas headless de ThunderClips (sin abrir la UI).

Uso:  venv\\Scripts\\python.exe test_headless_app.py
Genera vídeos sintéticos con FFmpeg en una carpeta temporal, llama a BridgeAPI como lo haría
la interfaz y comprueba resultados reales (ficheros, duración, streams). No toca tu biblioteca real.
"""
from __future__ import annotations

import json
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import web_app  # noqa: E402
from config import Config  # noqa: E402
from library import Biblioteca  # noqa: E402

RESULTADOS: list[tuple[str, str, str]] = []  # (estado, nombre, detalle)


def registrar(estado: str, nombre: str, detalle: str = "") -> None:
    RESULTADOS.append((estado, nombre, detalle))
    icono = {"OK": "[ OK ]", "FALLO": "[FAIL]", "SKIP": "[SKIP]"}[estado]
    print(f"{icono} {nombre} {('- ' + detalle) if detalle else ''}", flush=True)


def caso(nombre: str):
    def deco(fn):
        def run(*a, **k):
            try:
                fn(*a, **k)
            except SkipTest as s:
                registrar("SKIP", nombre, str(s))
            except AssertionError as e:
                registrar("FALLO", nombre, str(e) or "assert")
            except Exception as e:  # noqa: BLE001
                registrar("FALLO", nombre, f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
            else:
                registrar("OK", nombre)
        return run
    return deco


class SkipTest(Exception):
    pass


def ff(args: list[str]) -> None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True)
    assert r.returncode == 0, f"ffmpeg: {r.stderr[-300:]}"


def probe(p: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(p)],
                       capture_output=True, text=True)
    return json.loads(r.stdout or "{}")


def generar_videos(d: Path) -> dict[str, Path]:
    con_audio = d / "con_audio.mp4"
    # 14 s, audio: tono 0-3, silencio 3-6, tono 6-9, silencio 9-14
    ff(["-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=14",
        "-f", "lavfi", "-i", "aevalsrc=if(lt(mod(t\\,12)\\,3)+between(t\\,6\\,9)\\,0.5*sin(2*PI*440*t)\\,0):d=14:s=44100",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(con_audio)])
    mudo = d / "sin_audio.mp4"
    ff(["-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=8", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", "-an", str(mudo)])
    corrupto = d / "corrupto.mp4"
    corrupto.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"basura" * 200)
    return {"audio": con_audio, "mudo": mudo, "corrupto": corrupto}


def crear_api(tmp: Path) -> web_app.BridgeAPI:
    import config as _cfg
    from security import LICENSE_MANAGER as _lm
    _cfg.ENV_PATH = tmp / ".env"
    _cfg.actualizar_env_multiple = lambda pares: True
    _lm.is_valid = lambda: True  # los tests unitarios de estudio prueban con licencia activa simulada
    _lm.get_info = lambda: {"hwid": "TC-TEST-0000-0000-0000", "activated": True, "user": "Test", "tier": "lifetime"}

    cfg = Config()
    cfg.work_dir = tmp / "work"
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    ctrl = SimpleNamespace(cfg=cfg, bib=Biblioteca(cfg.work_dir), q=queue.Queue(), config_guardada={})
    ctrl.guardar_config = lambda v: ctrl.config_guardada.update(v)  # nunca escribe el .env real
    ctrl.reiniciar_stats_hoy = lambda: {"ok": True, "stats": {"generados": 0}}
    return web_app.BridgeAPI(ctrl, lambda: None)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="suc_test_"))
    print(f"Directorio de pruebas: {tmp}\n")
    try:
        vids = generar_videos(tmp)
    except AssertionError as e:
        print("No se pudieron generar los vídeos sintéticos:", e)
        return 2
    api = crear_api(tmp)
    V, M, C = str(vids["audio"]), str(vids["mudo"]), str(vids["corrupto"])

    # ---------- utilidades ----------
    @caso("sanitizar_nombre_fichero: caracteres ilegales, emojis, vacío, largo")
    def t_sanit():
        s = web_app.sanitizar_nombre_fichero
        assert not any(c in s('a\\b/c:d*e?f"g<h>i|j') for c in '\\/:*?"<>|')
        assert s("") == "clip" and s(None) == "clip" and s("   ") == "clip"
        assert len(s("x" * 500)) <= 120
        assert s("🔥 Épico ñandú") != ""
        assert s("CON") != "" and s("nul") != ""
        r = s("CON")
        assert r.upper() not in ("CON", "PRN", "AUX", "NUL"), f"nombre reservado de Windows sin proteger: {r}"
        assert not s("clip. ").endswith((".", " ")), "Windows rechaza nombres con punto/espacio final"
    t_sanit()

    @caso("tiene_pista_audio: con audio / sin audio / corrupto")
    def t_audio():
        assert web_app.tiene_pista_audio(vids["audio"]) is True
        assert web_app.tiene_pista_audio(vids["mudo"]) is False
    t_audio()

    # ---------- detección ----------
    @caso("detectar_silencios_video: encuentra los 2 silencios sintéticos")
    def t_sil():
        r = api.detectar_silencios_video({"video_path": V, "start": 0, "end": 14, "noise_db": -30, "min_dur": 0.7})
        assert r["ok"], r
        assert r["total_silencios"] >= 2, r
        assert 6 <= r["tiempo_ahorrado"] <= 9, r
    t_sil()

    @caso("detectar_silencios_video: sin audio / ruta falsa / parámetros basura")
    def t_sil2():
        r = api.detectar_silencios_video({"video_path": M})
        assert r["ok"] and r.get("sin_audio"), r
        assert api.detectar_silencios_video({"video_path": "Z:/no_existe.mp4"})["ok"] is False
        r = api.detectar_silencios_video({"video_path": V, "noise_db": "abc"})
        assert r["ok"] is False and "error" in r
        r = api.detectar_silencios_video({})
        assert r["ok"] is False
        r = api.detectar_silencios_video({"video_path": V, "start": 99999, "end": 100000})
        assert isinstance(r, dict)
    t_sil2()

    @caso("obtener_recomendaciones_ia: con audio, mudo, inexistente")
    def t_rec():
        r = api.obtener_recomendaciones_ia({"video_path": V, "duracion": 14})
        assert r["ok"], r
        for rec in r["recomendaciones"]:
            assert 0 <= rec["start"] < rec["end"] <= 14.01, f"recomendación fuera de rango: {rec}"
        r = api.obtener_recomendaciones_ia({"video_path": M, "duracion": 8})
        assert r["ok"], r
        for rec in r["recomendaciones"]:
            assert rec["end"] <= 8.01, f"recomendación fuera de duración: {rec}"
        assert api.obtener_recomendaciones_ia({"video_path": "nada.mp4"})["ok"] is False
    t_rec()

    @caso("cargar_video_editor: válido / inexistente / corrupto / vacío")
    def t_cargar():
        r = api.cargar_video_editor(V)
        assert r["ok"] and r["width"] == 1920 and 13 < r["duracion"] < 15, r
        assert api.cargar_video_editor("Z:/no.mp4")["ok"] is False
        assert api.cargar_video_editor(C)["ok"] is False
        assert api.cargar_video_editor("")["ok"] is False
    t_cargar()

    # ---------- exportación ----------
    def base(**kw):
        d = {"video_path": V, "start": 1.0, "end": 7.0, "titulo": "Test", "hook": "¿Viste ESTO? 🔥",
             "modo_encuadre": "manual_crop", "crop_x_percent": 0.5, "subtitulos_activo": False}
        d.update(kw)
        return d

    @caso("render: datos inválidos no rompen (NaN, inf, texto, negativos, fin<inicio, 0s)")
    def t_inval():
        for d in (None, {}, base(start="abc"), base(start=float("nan")), base(end=float("inf")),
                  base(start=5, end=5), base(start=7, end=1), base(start=-10, end=0.5), base(start=500, end=510),
                  base(video_path="Z:/no.mp4"), base(video_path=C)):
            r = api.renderizar_clip_manual(d)
            assert isinstance(r, dict) and r.get("ok") is False, f"debió fallar con control: {d} -> {r}"
        assert not web_app._RENDER_MUTEX.locked(), "el mutex quedó bloqueado tras un error"
    t_inval()

    @caso("render lossless: genera mp4 válido y lo registra en la biblioteca")
    def t_lossless():
        r = api.renderizar_clip_manual(base(lossless=True, titulo='Cl:ip*?"|<>'))
        assert r["ok"], r
        p = Path(r["ruta"])
        assert p.exists() and p.stat().st_size > 1000
        assert 4.5 < float(probe(p)["format"]["duration"]) < 7.5
        clips = api._ctrl.bib.listar()
        assert any(c["id"] == r["clip_id"] for c in clips), "no quedó registrado en la biblioteca"
    t_lossless()

    @caso("render lossless: clip_id con path traversal no escapa de la carpeta")
    def t_trav():
        r = api.renderizar_clip_manual(base(lossless=True, clip_id="..\\..\\evil"))
        assert r["ok"], r
        out = (api._ctrl.cfg.work_dir / "clips_manuales").resolve()
        assert Path(r["ruta"]).resolve().parent == out, f"escribió fuera: {r['ruta']}"
    t_trav()

    @caso("render lossless: clip sin audio")
    def t_lossless_mudo():
        r = api.renderizar_clip_manual(base(video_path=M, start=0, end=5, lossless=True))
        assert r["ok"], r
    t_lossless_mudo()

    @caso("render 9:16 completo (FFmpeg real) con hook y encuadre manual")
    def t_render():
        r = api.renderizar_clip_manual(base())
        if not r["ok"] and "0x80070005" in str(r.get("error", "")):
            raise SkipTest("renderizar() requiere licencia activa en este equipo (comprobación de seguridad intacta)")
        assert r["ok"], r
        info = probe(Path(r["ruta"]))
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        assert (v["width"], v["height"]) == (1080, 1920), (v["width"], v["height"])
        assert 5.5 < float(info["format"]["duration"]) < 6.6
    t_render()

    @caso("render 9:16 de vídeo SIN audio no se rompe")
    def t_render_mudo():
        r = api.renderizar_clip_manual(base(video_path=M, start=0, end=5, subtitulos_activo=True))
        if not r["ok"] and "0x80070005" in str(r.get("error", "")):
            raise SkipTest("requiere licencia activa")
        assert r["ok"], r
    t_render_mudo()

    @caso("concurrencia: 3 exportaciones simultáneas -> solo 1 corre, las otras se rechazan limpio")
    def t_conc():
        res: list[dict] = []
        bar = threading.Barrier(3)

        def hilo(i):
            bar.wait()
            res.append(api.renderizar_clip_manual(base(lossless=True, clip_id=f"conc{i}")))
        ts = [threading.Thread(target=hilo, args=(i,)) for i in range(3)]
        [t.start() for t in ts]
        [t.join(120) for t in ts]
        oks = [r for r in res if r.get("ok")]
        assert len(res) == 3, "algún hilo no terminó (posible bloqueo)"
        assert len(oks) >= 1, res
        assert not web_app._RENDER_MUTEX.locked(), "mutex bloqueado tras la prueba"
    t_conc()

    @caso("limpiar_procesos_ffmpeg: mata procesos huérfanos registrados")
    def t_zombie():
        p = subprocess.Popen(["ffmpeg", "-v", "quiet", "-f", "lavfi", "-i", "testsrc2=d=600", "-f", "null", "-"])
        web_app._PROCESOS_FFMPEG_ACTIVOS.add(p)
        time.sleep(0.5)
        web_app.limpiar_procesos_ffmpeg()
        time.sleep(0.5)
        assert p.poll() is not None, "el proceso FFmpeg sigue vivo"
    t_zombie()

    @caso("verificar_espacio_disco: ruta inexistente no revienta")
    def t_disco():
        ok, _ = web_app.verificar_espacio_disco(Path("Z:/no/existe"))
        assert isinstance(ok, bool)
    t_disco()

    # ---------- contrato frontend <-> backend ----------
    @caso("contrato: toda llamada pywebview.api.X de app.js existe en BridgeAPI (o tiene fallback)")
    def t_contrato():
        import re
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8", errors="replace")
        usados = set(re.findall(r"pywebview\.api\.(\w+)", js))
        faltan = sorted(n for n in usados if not hasattr(web_app.BridgeAPI, n))
        assert not faltan, f"el frontend llama a métodos inexistentes: {faltan}"
    t_contrato()

    # ---------- edición / estado / feedback de clips ----------
    def clip_exportado(**kw):
        r = api.renderizar_clip_manual(base(lossless=True, **kw))
        assert r["ok"], r
        return r["clip_id"]

    @caso("guardar_estado_clip + guardar_feedback_clip persisten y validan")
    def t_estado():
        cid = clip_exportado(clip_id="est1")
        assert api.guardar_estado_clip(cid, "favorito")["ok"]
        assert api._entrada_clip(cid)["estado"] == "favorito"
        assert not api.guardar_estado_clip(cid, "hackeado")["ok"]
        assert not api.guardar_estado_clip("no_existe", "aprobado")["ok"]
        assert api.guardar_feedback_clip(cid, {"buenas": ["a"], "malas": [], "nota": "x" * 5000})["ok"]
        assert len(api._entrada_clip(cid)["feedback"]["nota"]) <= 2000
        assert not api.guardar_feedback_clip(cid, "texto")["ok"]
    t_estado()

    @caso("guardar_edicion_clip: solo metadatos (sin re-render) y clip inexistente")
    def t_edit_meta():
        cid = clip_exportado(clip_id="edm1")
        r = api.guardar_edicion_clip(cid, {"titulo": "  Nuevo título  ", "descripcion": "d"})
        assert r["ok"] and r["re_renderizado"] is False, r
        assert api._entrada_clip(cid)["titulo"] == "Nuevo título"
        assert not api.guardar_edicion_clip("nope", {"titulo": "x"})["ok"]
        assert not api.guardar_edicion_clip(cid, None)["ok"]
    t_edit_meta()

    @caso("guardar_edicion_clip: cambio visual re-renderiza el MP4 desde el original")
    def t_edit_render():
        r0 = api.renderizar_clip_manual(base(clip_id="edr1"))
        if not r0["ok"] and "0x80070005" in str(r0.get("error", "")):
            raise SkipTest("requiere licencia activa")
        assert r0["ok"], r0
        antes = Path(r0["ruta"]).stat().st_mtime_ns
        r = api.guardar_edicion_clip("edr1", {"titulo_pantalla": "TITULAR NUEVO", "posicion_subtitulos": "centro", "modo_encuadre": "centrado"})
        assert r["ok"] and r["re_renderizado"], r
        assert Path(r["actualizado"]["ruta"]).stat().st_mtime_ns != antes
        assert not web_app._RENDER_MUTEX.locked()
    t_edit_render()

    @caso("guardar_edicion_clip: sin vídeo original devuelve error claro y guarda textos")
    def t_edit_sin_fuente():
        cid = clip_exportado(clip_id="edn1")
        api._ctrl.bib.actualizar(cid, ruta_fuente="Z:/borrado.mp4", video_id="inexistente")
        r = api.guardar_edicion_clip(cid, {"titulo": "T2", "modo_encuadre": "centrado"})
        assert r["ok"] is False and "original" in r["error"], r
        assert api._entrada_clip(cid)["titulo"] == "T2"
    t_edit_sin_fuente()

    @caso("recortar_clip_transcripcion: recorta y valida rangos")
    def t_recorte():
        cid = clip_exportado(clip_id="rec1")  # start=1 end=7 (6 s)
        assert not api.recortar_clip_transcripcion(cid, 2, 2.3)["ok"]
        assert not api.recortar_clip_transcripcion(cid, "a", 5)["ok"]
        assert not api.recortar_clip_transcripcion("nope", 2, 5)["ok"]
        r = api.recortar_clip_transcripcion(cid, 2.0, 5.0)
        assert r["ok"] and 2.5 <= r["duracion"] <= 3.5, r
        d = float(probe(Path(api._entrada_clip(cid)["ruta"]))["format"]["duration"])
        assert 2.5 < d < 3.6, d
    t_recorte()

    @caso("cuota/pruebas: delegan en guardar_config con valores validados")
    def t_cuota():
        assert api.set_limite_diario_clips(25, True)["ok"]
        assert api._ctrl.config_guardada["LIMITE_DIARIO_CLIPS"] == "25"
        assert not api.set_limite_diario_clips("abc")["ok"]
        assert api.toggle_modo_pruebas_subida(False)["ok"]
        assert api._ctrl.config_guardada["BLOQUEAR_SUBIDAS"] == "false"
    t_cuota()

    @caso("hardware: info del sistema y perfiles")
    def t_hw():
        r = api.obtener_info_sistema()
        assert r["ok"] and r["info"]["perfil_recomendado"], r
        assert api.aplicar_perfil_capacidad(r["info"]["perfil_recomendado"])["ok"]
        assert not api.aplicar_perfil_capacidad("inventado")["ok"]
        assert api.configurar_slots_elasticos(1, 1)["ok"]
    t_hw()
    # ---------- elementos del inspector / presets / portada ----------
    @caso("efectos del inspector: zoom + barra viral + boost + preset TikTok 60fps (FFmpeg real)")
    def t_fx():
        src = tmp / "vertical.mp4"
        ff(["-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30:d=4", "-f", "lavfi", "-i", "sine=f=440:d=4",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)])
        assert web_app.aplicar_efectos_inspector(src, 4.0) is False  # sin efectos: no toca nada
        assert web_app.aplicar_efectos_inspector(src, 4.0, zoom=125, barra=True, boost=True, preset="tiktok") is True
        info = probe(src)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        assert (v["width"], v["height"]) == (1080, 1920), (v["width"], v["height"])
        assert v["r_frame_rate"] in ("60/1", "60000/1000"), v["r_frame_rate"]
        assert any(s["codec_type"] == "audio" for s in info["streams"])
        assert not src.with_name("vertical_fx_tmp.mp4").exists(), "quedó un temporal"
    t_fx()

    @caso("efectos del inspector: vídeo mudo + barra; entrada basura no rompe ni corrompe")
    def t_fx2():
        src = tmp / "vertical_mudo.mp4"
        ff(["-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30:d=3", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an", str(src)])
        assert web_app.aplicar_efectos_inspector(src, 3.0, barra=True, boost=True) is True
        assert not any(s["codec_type"] == "audio" for s in probe(src)["streams"])
        assert web_app.aplicar_efectos_inspector(src, 3.0, zoom="abc", preset="inventado") is False
        bad = tmp / "roto.mp4"
        bad.write_bytes(b"xx" * 100)
        assert web_app.aplicar_efectos_inspector(bad, 3.0, zoom=125) is False
        assert bad.read_bytes() == b"xx" * 100, "el original se modificó"
    t_fx2()

    @caso("render completo con zoom/barra/boost/preset aplica efectos y genera portada")
    def t_fx_render():
        r = api.renderizar_clip_manual(base(clip_id="fxr1", zoom=115, barra_progreso=True, boost_audio=True, preset="reels"))
        if not r["ok"] and "0x80070005" in str(r.get("error", "")):
            raise SkipTest("requiere licencia activa")
        assert r["ok"] and r["efectos_aplicados"], r
        assert r["portada"] and Path(r["portada"]).stat().st_size > 1000, "sin portada"
        v = next(s for s in probe(Path(r["ruta"]))["streams"] if s["codec_type"] == "video")
        assert (v["width"], v["height"]) == (1080, 1920)
    t_fx_render()

    @caso("portada: elige fotograma válido y no deja temporales")
    def t_cover():
        src = tmp / "cover_src.mp4"
        ff(["-f", "lavfi", "-i", "testsrc2=s=540x960:r=30:d=4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)])
        dest = tmp / "c.jpg"
        assert web_app.generar_portada(src, dest, 4.0) and dest.stat().st_size > 500
        assert not list(tmp.glob("_cover_try_*")), "temporales sin limpiar"
        assert web_app.generar_portada(tmp / "no.mp4", tmp / "x.jpg", 4.0) is False
    t_cover()

    @caso("contrato HTML -> JS: todos los botones/eventos de index.html y app.js existen")
    def t_html_handlers():
        import re
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8", errors="replace")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8", errors="replace")
        handlers = set()
        for src in (html, js):
            for m in re.finditer(r'\bon(?:click|change|input|keydown|blur)="([^"]+)"', src):
                # Capturar solo llamadas globales (sin punto delante como .blur() o document.getElementById())
                for fn in re.findall(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", m.group(1)):
                    if fn not in ("if", "event", "confirm", "alert", "setTimeout", "parseInt", "parseFloat", "Boolean", "String", "Number", "encodeURIComponent", "decodeURIComponent"):
                        handlers.add(fn)
        faltan = [
            fn for fn in sorted(handlers)
            if not re.search(rf"\bfunction\s+{re.escape(fn)}\b|\bwindow\.{re.escape(fn)}\s*=|\b(?:const|let|var)\s+{re.escape(fn)}\s*=", js)
        ]
        assert not faltan, f"handlers en HTML/JS sin definir en app.js: {faltan}"
    t_html_handlers()

    @caso("cancelar_render_manual: corta FFmpeg en curso y libera el mutex sin dejar atrapada la app")
    def t_cancel_render():
        res_holder = []

        def correr():
            res_holder.append(api.renderizar_clip_manual(base(clip_id="canc1", start=0, end=13)))

        th = threading.Thread(target=correr)
        th.start()
        # Esperar a que adquiera el mutex
        for _ in range(40):
            if web_app._RENDER_MUTEX.locked():
                break
            time.sleep(0.05)
        r_c = api.cancelar_render_manual()
        assert r_c["ok"], r_c
        th.join(timeout=15)
        assert not th.is_alive(), "el hilo de render no terminó tras cancelar"
        assert not web_app._RENDER_MUTEX.locked(), "el mutex sigue bloqueado tras cancelar"
        assert api.estado_render_manual()["en_curso"] is False
    t_cancel_render()

    @caso("log persistente en disco + lectura desde API")
    def t_log_disco():
        import logging
        log_dir = tmp / "logs_test"
        web_app.configurar_log_en_disco(log_dir)
        logging.getLogger("zt.test").info("linea_prueba_persistente_123")
        r = api.obtener_log_reciente(50)
        assert r["ok"] and "linea_prueba_persistente_123" in r["texto"], r
    t_log_disco()

    @caso("persistencia de colas de slots y cola_videos tras reinicio")
    def t_persistencia_colas():
        from main import Controller
        # 1. Colas por slot (frontend -> disco)
        datos_slots = {
            "1": {
                "url": "https://www.youtube.com/watch?v=U6hOh9RGwl8",
                "localPath": "",
                "info": {"titulo": "Video Prueba Slot 1"},
                "config": {"max_clips": 5},
                "cola": [{"id": "c1", "url": "https://youtu.be/DpX-DwNo20I"}],
                "colaPausada": False,
            }
        }
        assert api.guardar_colas_slots(datos_slots)["ok"]
        cargado = api.cargar_colas_slots()
        assert cargado["ok"] and cargado["colas"]["1"]["url"] == "https://www.youtube.com/watch?v=U6hOh9RGwl8"
        assert len(cargado["colas"]["1"]["cola"]) == 1

        # 2. Cola global en Controller: persiste en cola_videos.json y restaura 'procesando' -> 'pendiente'
        c1 = Controller(queue.Queue())
        c1.cfg.work_dir = tmp / "work_ctrl"
        c1.cfg.work_dir.mkdir(parents=True, exist_ok=True)
        c1.cola_videos = [{"id": "v1", "url": "https://youtu.be/R37WLWx9t8s", "titulo": "T1", "estado": "procesando"}]
        c1.listar_cola_videos()
        assert (c1.cfg.work_dir / "cola_videos.json").is_file()

        c2 = Controller(queue.Queue())
        c2.cfg.work_dir = c1.cfg.work_dir
        c2._cargar_cola_videos()
        assert len(c2.cola_videos) == 1 and c2.cola_videos[0]["estado"] == "pendiente"
    t_persistencia_colas()

    @caso("slot 1 cancelado/atascado se desbloquea y ignora cierre tardío del hilo viejo")
    def t_slot_zombie():
        from main import Controller
        c = Controller(queue.Queue())
        c.cfg.work_dir = tmp / "work_slot"
        c.cfg.work_dir.mkdir(parents=True, exist_ok=True)
        ev_bloqueo = threading.Event()
        viejo_stop = threading.Event()
        viejo_stop.set()  # fue cancelado por el usuario
        hilo_viejo = threading.Thread(target=lambda: ev_bloqueo.wait(5), daemon=True)
        hilo_viejo.start()
        c._slots_activos[1] = {"hilo": hilo_viejo, "pipe": None, "stop": viejo_stop, "url": "viejo"}
        # Un cierre tardío con otro token no debe borrar un trabajo nuevo
        nuevo_stop = threading.Event()
        c._slots_activos[1] = {"hilo": hilo_viejo, "pipe": None, "stop": nuevo_stop, "url": "nuevo"}
        c.on_pipeline_done(1, False, token=viejo_stop)
        assert 1 in c._slots_activos and c._slots_activos[1]["url"] == "nuevo", "el cierre tardío borró el slot nuevo"
        ev_bloqueo.set()
    t_slot_zombie()

    @caso("proyectos manuales: guardar, listar y eliminar persisten en disco sin perderse al reiniciar")
    def t_proyectos_manuales():
        proj = {
            "id": "proj_test_1",
            "nombre": "Proyecto Persistente",
            "video_ruta": V,
            "video_titulo": "Vídeo de Prueba",
            "video_canal": "Canal Test",
            "duracion": 14.0,
            "resolucion": "1920x1080",
            "clips": [{"id": "c1", "titulo": "Clip #1", "start": 1.0, "end": 7.0}],
        }
        r_g = api.guardar_proyecto_manual(proj)
        assert r_g["ok"], r_g
        lista = api.get_proyectos_manuales()
        assert len(lista) == 1 and lista[0]["nombre"] == "Proyecto Persistente", lista
        assert api.get_carpeta_por_defecto_proyectos()["ok"]
        assert isinstance(api.get_videos_para_editor(), list)
        assert api.eliminar_proyecto_manual("proj_test_1")["ok"]
        assert api.get_proyectos_manuales() == []
    t_proyectos_manuales()

    @caso("transcribir_clip_manual: firma de transcriber.transcribir compatible (stop opcional) y manejo de audio")
    def t_transcribir_clip_manual():
        import inspect
        import transcriber
        sig = inspect.signature(transcriber.transcribir)
        assert sig.parameters["stop"].default is None, "stop debe ser opcional en transcriber.transcribir"
        # Vídeo mudo rechaza limpio
        r_m = api.transcribir_clip_manual({"video_path": M, "start": 0, "end": 4})
        assert r_m["ok"] is False and "audio" in r_m["error"].lower(), r_m
        # Vídeo con audio ejecuta sin TypeError de argumento 'stop'
        r_a = api.transcribir_clip_manual({"video_path": V, "start": 0, "end": 3})
        assert r_a["ok"] is True and isinstance(r_a.get("lineas"), list), r_a
    t_transcribir_clip_manual()

    @caso("integridad tras cortes de sesión: sin duplicados, HTML balanceado y arranque HTTP real")
    def t_integridad_arranque():
        import re
        import urllib.request
        from main import Controller
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        py_web = (ROOT / "web_app.py").read_text(encoding="utf-8")
        assert html.count("<div") == html.count("</div>"), f"DIVs desbalanceados: {html.count('<div')} vs {html.count('</div>')}"
        for fn in ("cancelarRenderManual", "renderizarFilmstrip", "carreteZoom", "_actualizarBloqueoUrlManual",
                   "iniciarDescargaUrlManual", "guardarColasSlotsEnDisco", "cargarColasSlotsDesdeDisco"):
            n = len(re.findall(rf"\bfunction\s+{fn}\b", js))
            assert n == 1, f"Función JS {fn} repetida {n} veces"
        for fn in ("cancelar_render_manual", "estado_render_manual", "iniciar_descarga_manual",
                   "aplicar_efectos_inspector", "generar_portada", "obtener_portapapeles"):
            n = len(re.findall(rf"\bdef\s+{fn}\b", py_web))
            assert n == 1, f"Def Python {fn} repetida {n} veces"

        # Simular arranque real (Controller + BridgeAPI + ThreadedHTTPServer)
        ctrl_real = Controller(queue.Queue())
        api_real = web_app.BridgeAPI(ctrl_real, lambda: None)
        init = api_real.get_init_data()
        assert isinstance(init, dict) and "biblioteca" in init and "stats" in init
        srv = web_app.ThreadedHTTPServer(("127.0.0.1", 0), web_app.RangeMediaHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            for ruta in ("/web/index.html", "/web/app.js", "/web/style.css"):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{ruta}", timeout=5) as resp:
                    assert resp.status == 200 and len(resp.read()) > 1000
            # Verificar streaming HTTP 206 Range en /api/stream_media
            from urllib.parse import quote
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/stream_media?path={quote(V)}",
                headers={"Range": "bytes=0-1023"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 206, f"Se esperaba 206 y devolvió {resp.status}"
                assert len(resp.read()) == 1024
        finally:
            srv.shutdown()
            srv.server_close()
    t_integridad_arranque()

    @caso("almacenamiento y directos: limpieza protege proyectos manuales y directos multi-stream sin duplicados")
    def t_almacenamiento_y_directos():
        import storage_manager
        import live_stream_manager
        from main import Controller
        # 1. Controller.work_dir y setter de Controller.hilo
        c = Controller.__new__(Controller)
        c.cfg = Config()
        c.cfg.work_dir = tmp / "work_storage"
        c.cfg.work_dir.mkdir(parents=True, exist_ok=True)
        c._slots_activos = {}
        c._slots_lock = threading.RLock()
        c._hilo_fuego = None
        assert c.work_dir == c.cfg.work_dir
        c.hilo = None
        assert c.hilo is None

        # 2. Limpieza de almacenamiento respeta vídeos de proyectos manuales activos y clips_manuales
        vid_protegido = c.work_dir / "descargas_manual" / "video_activo.mp4"
        vid_protegido.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(V, vid_protegido)
        vid_huérfano = c.work_dir / "job_viejo" / "crudo_viejo.mp4"
        vid_huérfano.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(V, vid_huérfano)
        clip_manual = c.work_dir / "clips_manuales" / "clip_1.mp4"
        clip_manual.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(V, clip_manual)
        (c.work_dir / "proyectos_manuales.json").write_text(
            json.dumps([{"id": "p1", "nombre": "P1", "videoPath": str(vid_protegido)}]),
            encoding="utf-8",
        )
        res_limp = storage_manager.limpiar_almacenamiento(c.work_dir, "todo_desechable")
        assert res_limp["ok"]
        assert vid_protegido.exists(), "limpiar_almacenamiento borró el vídeo fuente de un proyecto manual activo"
        assert clip_manual.exists(), "limpiar_almacenamiento borró un clip manual exportado"
        assert not vid_huérfano.exists(), "limpiar_almacenamiento no borró el vídeo crudo huérfano"

        # 3. Directos multi-stream sin duplicados en estados_todos_los_streams
        class _DummyStream:
            session_id = "live_test_1"
            url = "https://kick.com/test"
            activo = True
            stream_info = {"canal": "TestStreamer"}
            def get_estado(self):
                return {"activo": True, "finalizado": False, "tiempo_str": "00:01:00"}
        s_dummy = _DummyStream()
        live_stream_manager._SESIONES_ACTIVAS["https://kick.com/test"] = s_dummy
        live_stream_manager._SESIONES_ACTIVAS["live_test_1"] = s_dummy
        try:
            estados = live_stream_manager.estados_todos_los_streams()
            assert len(estados) == 1 and estados[0]["canal"] == "TestStreamer", estados
        finally:
            live_stream_manager._SESIONES_ACTIVAS.pop("https://kick.com/test", None)
            live_stream_manager._SESIONES_ACTIVAS.pop("live_test_1", None)
    t_almacenamiento_y_directos()

    @caso("IA multimodal: fallback mínimo garantizado (mayor a menor), buen comienzo/fin y señales acústicas")
    def t_ia_fallback_y_bordes():
        import analyzer
        import audio_energy
        cfg_t = Config()
        cfg_t.min_score = 8.0
        cfg_t.min_clips_garantizados = 3
        cfg_t.max_clips = 5
        cfg_t.clip_min_s = 12
        cfg_t.clip_max_s = 40

        transcript_t = {
            "duration": 200.0,
            "segments": [
                {
                    "start": 10.0, "end": 28.0,
                    "text": "¿Por qué hiciste eso? No me lo esperaba para nada.",
                    "words": [
                        {"w": "¿Por", "s": 10.0, "e": 10.4},
                        {"w": "qué", "s": 10.5, "e": 10.8},
                        {"w": "hiciste", "s": 10.9, "e": 11.4},
                        {"w": "eso?", "s": 11.5, "e": 12.0},
                        {"w": "No", "s": 12.6, "e": 13.0},
                        {"w": "me", "s": 13.1, "e": 13.3},
                        {"w": "esperaba", "s": 14.0, "e": 16.0},
                        {"w": "eso.", "s": 25.0, "e": 27.5},
                    ],
                },
                {"start": 60.0, "end": 82.0, "text": "Segunda parte muy intensa!", "words": [{"w": "Segunda", "s": 60.0, "e": 61.0}, {"w": "intensa!", "s": 80.0, "e": 81.8}]},
                {"start": 110.0, "end": 132.0, "text": "Tercera parte entretenida.", "words": [{"w": "Tercera", "s": 110.0, "e": 111.0}, {"w": "entretenida.", "s": 130.0, "e": 131.5}]},
                {"start": 155.0, "end": 178.0, "text": "Cuarta parte suave.", "words": [{"w": "Cuarta", "s": 155.0, "e": 156.0}, {"w": "suave.", "s": 176.0, "e": 177.5}]},
            ],
        }
        crudos_t = [
            # Propuesta que empieza a mitad de pregunta (10.9s) y termina a mitad de cierre (25.2s)
            {"start": 10.9, "end": 25.2, "score": 8.7, "title": "Momento top", "description": "desc"},
            {"start": 60.0, "end": 81.0, "score": 6.8, "title": "Alternativa A", "description": "desc"},
            {"start": 110.0, "end": 131.0, "score": 5.4, "title": "Alternativa B", "description": "desc"},
            {"start": 155.0, "end": 177.0, "score": 6.2, "title": "Alternativa C", "description": "desc"},
        ]
        meta = {}
        elegidos = analyzer._refinar(crudos_t, transcript_t, cfg_t, meta_resultado=meta)
        assert len(elegidos) == 3, f"Debió garantizar 3 clips, obtuvo {len(elegidos)}"
        assert meta.get("fallback_usado") is True
        assert meta.get("cumplieron_min_score") == 1
        # Debe ordenar alternativas de mayor a menor: 8.7, 6.8, 6.2 (excluyendo 5.4)
        scores = [round(c.score, 1) for c in elegidos]
        assert scores == [8.7, 6.8, 6.2], f"Orden incorrecto de fallback: {scores}"
        # Buen comienzo: retrocedió a la pregunta "¿Por" (10.0 - 0.55 = 9.45s) y buen fin extendió hasta "eso." (27.5 + 0.75 = 28.25s)
        assert elegidos[0].start <= 10.0, f"No retrocedió al inicio de frase: {elegidos[0].start}"
        assert elegidos[0].end >= 27.5, f"Cortó antes del cierre de frase: {elegidos[0].end}"

        # Modo estricto (min_clips_garantizados = 0): solo pasa el 8.7
        cfg_t.min_clips_garantizados = 0
        meta_strict = {}
        strict_res = analyzer._refinar(crudos_t, transcript_t, cfg_t, meta_resultado=meta_strict)
        assert len(strict_res) == 1 and not meta_strict.get("fallback_usado")

        # Señales de transcript + picos por ventana
        txt_picos = audio_energy.formatear_picos_ventana(
            [{"start": 55, "end": 80, "pico_seg": 65.0, "delta_db": 10.5, "tipo": "risa_reaccion"}], 0, 100
        )
        assert "65.0s" in txt_picos and "RISA REACCION" in txt_picos
        assert isinstance(analyzer._analizar_senales_transcript(transcript_t["segments"]), str)
    t_ia_fallback_y_bordes()

    @caso("encuadre + Anti-Content ID: corte nítido, setsar=1 en filtros y render A/V sincronizado")
    def t_encuadre_y_anti_cid():
        import analyzer
        import editor
        import ffmpeg as _ff
        # 1. _expr_x usa snap rápido en cortes duros (>= 220px) y suavizado en movimientos suaves
        expr = editor._expr_x([(0.0, 100.0), (1.0, 130.0), (2.0, 600.0)])
        assert "0.08" in expr, f"No usó snap rápido en salto de corte: {expr}"
        # 2. Todos los segmentos multi-tramo normalizan SAR y formato para concat seguro
        esc = {"izq": (0.25, 0.4), "der": (0.75, 0.4), "span_izq": 0.25, "span_der": 0.25, "pos_cara": (0.5, 0.4)}
        for seg_str in (
            editor._filtro_split_segmento("in0", "out0", esc, 1920, 1080),
            editor._filtro_streamer_pro_segmento("in0", "out0", esc, 1920, 1080),
            editor._filtro_reaccion_segmento("in0", "out0", esc, 1920, 1080),
            editor._filtro_charla_segmento("in0", "out0", "100.0", 608, 1080),
        ):
            assert "setsar=1,format=yuv420p" in seg_str, f"Falta normalización setsar/yuv420p: {seg_str}"

        # 3. Render real con anti_content_id=True en vídeo con audio: duración A/V sin desfase
        from security.manager import LICENSE_MANAGER
        LICENSE_MANAGER.get_session_secret = lambda: "0123456789abcdef0123456789abcdef"
        LICENSE_MANAGER.get_runtime_entropy = lambda: 1.0
        clip_acid = analyzer.Clip(start=0.0, end=4.0, score=9.0, title="AntiCID Test", id="acid01", modo_encuadre="centrado")
        setattr(clip_acid, "anti_content_id", True)
        cfg_acid = Config()
        cfg_acid.work_dir = tmp / "work_acid"
        out_acid = editor.renderizar(V, clip_acid, {"segments": []}, tmp / "out_acid", cfg_acid, modo_encuadre="centrado")
        assert out_acid.exists() and out_acid.stat().st_size > 10_000
        pr = _ff.probe(str(out_acid))
        v_dur = float(next(s for s in pr["streams"] if s["codec_type"] == "video")["duration"])
        a_dur = float(next(s for s in pr["streams"] if s["codec_type"] == "audio")["duration"])
        assert abs(v_dur - a_dur) < 0.25, f"Desfase A/V en Anti-Content ID: v={v_dur} vs a={a_dur}"
    t_encuadre_y_anti_cid()

    @caso("eventos y contrato UI nuevos: alerta_minimo_clips, presets destino, Anti-Content ID y tecla S")
    def t_contrato_nuevos_controles():
        import web_app
        ev_fmt = web_app.formatear_evento(("alerta_minimo_clips", {"slot_id": 2, "cumplieron_min_score": 1, "rescatados": [{"score": 6.5}], "min_garantizados": 3}))
        assert ev_fmt["tipo"] == "alerta_minimo_clips" and ev_fmt["datos"]["slot_id"] == 2
        html_txt = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js_txt = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        for elem_id in ("job-min-garantizados", "job-anti-cid", "cola-global-min-garantizados", "cola-global-anti-cid", "item-cola-min-garantizados", "item-cola-anti-cid", "inspector-clip-anticid", "inspector-clip-preset"):
            assert elem_id in html_txt, f"Falta elemento HTML {elem_id}"
        for fn_name in ("actualizarLabelMinGarantizados", "actualizarPresetClipInspector", "actualizarAntiCidClipInspector", "dividirClipEnPlayhead", "alerta_minimo_clips"):
            assert fn_name in js_txt, f"Falta función/manejador JS {fn_name}"
    t_contrato_nuevos_controles()

    @caso("edición open source: sin cuentas/licencias, sin Alofoke en nav, perfil GitHub, Ko-fi, ES/EN, jergas EN y editor manual")
    def t_seguridad_0_bypass():
        from security import LICENSE_MANAGER as _lm, OPEN_SOURCE_MODE as _oss
        import diccionarios as _dicc_oss
        html_txt = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js_txt = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        i18n_txt = (ROOT / "web" / "i18n.js").read_text(encoding="utf-8")
        assert _oss is True, "OPEN_SOURCE_MODE debe estar activo"
        assert _lm.is_valid() is True, "LICENSE_MANAGER debe validar libremente en edición Open Source"
        assert '<div class="app-layout">' in html_txt, "app-layout debe mostrarse directamente sin gate de cuenta"
        assert 'id="gate-activacion-completo"' in html_txt and 'display: none !important;' in html_txt
        assert 'nav-item-lacasa" data-tab="lacasa" onclick="cambiarPestana(\'lacasa\')" style="display: none !important;"' in html_txt
        assert 'https://github.com/XavierCuevas' in html_txt and 'Xavi6709' in html_txt
        assert 'https://ko-fi.com/xavi6709' in html_txt
        assert 'id="modal-feedback-app"' in html_txt and 'xaviercuevas071@gmail.com' in html_txt and 'abrirModalFeedbackApp' in js_txt
        assert 'i18n.js?v=67' in html_txt and 'cambiarIdiomaUI' in html_txt and 'TC_I18N' in i18n_txt
        # Jergas en inglés (US + UK) sin mezclar con español
        assert "US" in _dicc_oss.DICCIONARIOS_PAISES and "UK" in _dicc_oss.DICCIONARIOS_PAISES
        gl_en = _dicc_oss.obtener_glosario_combinado(idioma="en").lower()
        assert "no cap" in gl_en and "bruv" in gl_en and "dembow" not in gl_en
        pr_en = _dicc_oss.obtener_prompt_whisper(idioma="en").lower()
        assert "english" in pr_en and "no cap" in pr_en
        # Tutorial bilingüe + botón idioma y Editor Manual calidad-antes-de-empezar + Undo/Loop/Volumen
        assert "tituloEn:" in js_txt and "descHtmlEn:" in js_txt
        assert 'id="select-nuevo-proj-calidad"' in html_txt
        assert 'id="btn-manual-undo"' in html_txt and 'id="btn-manual-loop-ab"' in html_txt and 'id="manual-stage-volume"' in html_txt
        init_b = api.get_init_data()
        assert not init_b.get("bloqueado") and init_b.get("licencia", {}).get("activated") is True
    t_seguridad_0_bypass()

    @caso("v0.4.0: gaming GTA6, AI criterio, silences, inspector FX y UI frontal")
    def t_v040_suite():
        import subprocess
        import analyzer
        import editor
        import web_app
        import ffmpeg as _ff

        # 1. AI: criterio_ia + modo_directo + GeminiKeyError sin reintentos inutiles
        cfg_ai = Config()
        cfg_ai.modo_directo = "gaming"
        cfg_ai.modo_encuadre = "gamer"
        cfg_ai.criterio_ia = "Prioriza persecuciones de GTA 6"
        inst = analyzer._instrucciones(cfg_ai)
        assert "GTA 6" in inst and "GAMING" in inst, "criterio_ia o guia gaming no inyectados en prompt"

        class _FakeResp:
            ok = False
            status_code = 400
            text = '{"error":{"message":"API key not valid. Please pass a valid API key.","status":"INVALID_ARGUMENT"}}'
        orig_post = analyzer.requests.post
        try:
            analyzer.requests.post = lambda *a, **kw: _FakeResp()
            meta_err = {}
            cfg_ai.gemini_api_key = "AQ_INVALID_KEY"
            res_err = analyzer.analizar({"duration": 60.0, "segments": [{"start": 0.0, "end": 25.0, "text": "Hola mundo prueba uno dos tres!", "words": []}]}, cfg_ai, meta_resultado=meta_err)
            assert meta_err.get("gemini_error") == "api_key_invalida", f"Debió marcar api_key_invalida: {meta_err}"
            assert isinstance(res_err, list)
        finally:
            analyzer.requests.post = orig_post

        # 2. Gaming / GTA 6 framing: esquina/lateral valid + no-cam gameplay trailer render 1080x1920 + cam esquina render 1080x1920
        assert editor._es_facecam_esquina(0.10, 0.14, 0.09) is True
        assert editor._es_facecam_esquina(0.50, 0.50, 0.15) is False
        assert editor._es_facecam_esquina(0.12, 0.52, 0.08) is True  # webcam lateral GTA RP encima del minimapa

        from security.manager import LICENSE_MANAGER
        LICENSE_MANAGER.get_session_secret = lambda: "0123456789abcdef0123456789abcdef"
        LICENSE_MANAGER.get_runtime_entropy = lambda: 1.0

        fg_gamer_nocam = editor._filtro_streamer_pro_segmento("in0", "out0", {"pos_cara": (0.5, 0.5)}, 1920, 1080)
        assert "gbg_out0" in fg_gamer_nocam and "crop=120:90" not in fg_gamer_nocam

        cfg_g = Config()
        cfg_g.work_dir = tmp / "work_gta6"
        clip_nocam = analyzer.Clip(start=0.0, end=2.5, score=9.0, title="GTA6 Trailer", id="gta6nocam", modo_encuadre="gamer", subtitulos_activo=False)
        out_nocam = editor.renderizar(V, clip_nocam, {"segments": []}, tmp / "out_gta6", cfg_g, modo_encuadre="gamer")
        assert out_nocam.exists()
        st_nc = next(s for s in _ff.probe(str(out_nocam))["streams"] if s["codec_type"] == "video")
        assert int(st_nc["width"]) == 1080 and int(st_nc["height"]) == 1920

        # 3. Inspector FX (calidad 720p + espejo + vineta + velocidad 1.5x) + compactar silencios
        sil_vid = tmp / "silence_test.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=1080x1920:r=30:d=5.0",
            "-f", "lavfi", "-i", "sine=f=440:r=48000:d=1.5",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=2.2",
            "-f", "lavfi", "-i", "sine=f=660:r=48000:d=1.3",
            "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
            "-map", "0:v", "-map", "[a]",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(sil_vid)
        ], check=True)
        cut_ok = web_app._compactar_silencios_mp4(sil_vid, noise_db=-32, min_dur=1.2)
        assert cut_ok is True
        dur_after_cut = web_app.BridgeAPI._duracion_video(sil_vid)
        assert dur_after_cut < 3.6, f"Debió recortar el silencio de 2.2s, dur={dur_after_cut}"

        fx_ok = web_app.aplicar_efectos_inspector(
            sil_vid, dur_after_cut, zoom=110, barra=True, boost=True,
            velocidad=1.5, filtro_color="vibrant", calidad="720p", espejo=True, vineta=True
        )
        assert fx_ok is True
        st_fx = next(s for s in _ff.probe(str(sil_vid))["streams"] if s["codec_type"] == "video")
        assert int(st_fx["width"]) == 720 and int(st_fx["height"]) == 1280

        # 4. Contrato UI: banner sticky frontal, pill lateral, sin 'EN DESARROLLO' en Directos, controles IA y Modo Manual
        html_txt = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js_txt = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        assert "EN DESARROLLO" not in html_txt
        for eid in ("sidebar-update-pill", "banner-update-frontal", "job-modo-directo", "job-criterio-ia",
                    "inspector-clip-espejo", "inspector-clip-vineta", "inspector-clip-skipsilence"):
            assert eid in html_txt, f"Falta ID HTML {eid}"
        for jsn in ("detectarEscenasEnCarrete", "duplicarClipSeleccionado", "marcarClipRapidoDesdeCursor",
                    "_construirPayloadRenderManual", "actualizarEspejoClipInspector"):
            assert jsn in js_txt, f"Falta símbolo JS {jsn}"

        # 5. v0.4.1: Directos YT muxed + limpiar ?si= + _LocalHLSRelay offline loopback
        import http.server
        import re
        import socketserver
        import threading
        import live_stream_manager as lsm
        import downloader as dl_mod

        assert lsm.limpiar_url_directo("https://www.youtube.com/live/zdFy-O_wUTU?si=abc123") == "https://www.youtube.com/live/zdFy-O_wUTU"
        fake_inf = {
            "formats": [
                {"format_id": "234", "url": "https://manifest.googlevideo.com/234.m3u8", "vcodec": "none", "acodec": "mp4a.40.2"},
                {"format_id": "301", "url": "https://manifest.googlevideo.com/301.m3u8", "vcodec": "avc1.64002A", "acodec": "mp4a.40.2"},
                {"format_id": "312", "url": "https://manifest.googlevideo.com/312.m3u8", "vcodec": "avc1.64002A", "acodec": "none"},
            ]
        }
        picked_u, _ = lsm._seleccionar_mejor_hls_de_info(fake_inf)
        assert "301.m3u8" in picked_u, f"Debió preferir muxed 301 sobre video-only 312: {picked_u}"

        # Verificar reescritura M3U8 + extensiones .ts en _LocalHLSRelay usando servidor local sin red externa
        seg_bytes = Path(V).read_bytes()[:4096]
        class _FakeCDN(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path.endswith("index.m3u8"):
                    body = b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\nhttps://placeholder/playlist/index.m3u8/sq/1/file/seg.ts\n".replace(
                        b"https://placeholder", f"http://127.0.0.1:{cdn.server_address[1]}".encode()
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp2t")
                    self.end_headers()
                    self.wfile.write(seg_bytes)
        cdn = socketserver.TCPServer(("127.0.0.1", 0), _FakeCDN)
        threading.Thread(target=cdn.serve_forever, daemon=True).start()
        relay = lsm._LocalHLSRelay(f"http://127.0.0.1:{cdn.server_address[1]}/manifest/index.m3u8")
        try:
            import requests
            r_pl = requests.get(relay.local_url, timeout=5)
            assert r_pl.status_code == 200 and "#EXTM3U" in r_pl.text
            seg_line = [l.strip() for l in r_pl.text.splitlines() if l.strip() and not l.startswith("#")][0]
            assert "/proxy/seg.ts?u=" in seg_line, f"Extensión incorrecta en segmento: {seg_line}"
            r_seg = requests.get(seg_line, timeout=5)
            assert r_seg.status_code == 200 and r_seg.content == seg_bytes
        finally:
            relay.stop()
            cdn.shutdown()
            cdn.server_close()
        assert callable(dl_mod._ejecutar_ffmpeg_directo_con_respaldo)
    t_v040_suite()

    @caso("multiplataforma live: URL sanitizer (Twitch, Kick, YouTube, TikTok/@user.name) y streams FLV")
    def t_multiplataforma_live():
        import live_stream_manager as lsm
        assert lsm.limpiar_url_directo("https://www.twitch.tv/illojuan?referrer=raid") == "https://www.twitch.tv/illojuan"
        assert lsm.limpiar_url_directo("https://kick.com/westcol/videos?p=1") == "https://kick.com/westcol"
        assert lsm.limpiar_url_directo("https://www.youtube.com/live/zdFy-O_wUTU?si=abc") == "https://www.youtube.com/live/zdFy-O_wUTU"
        assert lsm.limpiar_url_directo("https://www.tiktok.com/@user.name/live?enter_from=1") == "https://www.tiktok.com/@user.name/live"
        assert lsm.limpiar_url_directo("https://www.tiktok.com/@illojuan") == "https://www.tiktok.com/@illojuan/live"
        assert lsm.limpiar_url_directo("http://127.0.0.1:58803/live.m3u8") == "http://127.0.0.1:58803/live.m3u8"
        assert lsm.limpiar_url_directo("https://www.twitch.tv/illojuan16:02:09") == "https://www.twitch.tv/illojuan"
        assert lsm.es_url_video_grabado("https://www.tiktok.com/@user.name/video/123456")
        assert lsm._es_stream_url_valida("https://pull-flv-l1.tiktokcdn.com/game/stream-123.flv")
        assert lsm._es_stream_url_valida("https://use11.playlist.ttvnw.net/v1/playlist/abc.m3u8")
        assert not lsm._es_stream_url_valida("https://google.com/no_es_stream")
    t_multiplataforma_live()

    @caso("pipeline Vídeos E2E: preparar local, transcribir mock, analizar, renderizar 9:16 y registrar en Biblioteca")
    def t_videos_pipeline_e2e():
        import main as main_mod
        import transcriber as tr_mod
        import analyzer as an_mod
        from library import Biblioteca

        vid_pipe = tmp / "video_pipe_src.mp4"
        shutil.copy2(V, vid_pipe)
        assert vid_pipe.is_file()

        q_pipe = queue.Queue()
        cfg_pipe = Config()
        cfg_pipe.work_dir = tmp / "pipe_work"
        cfg_pipe.work_dir.mkdir(parents=True, exist_ok=True)
        cfg_pipe.gemini_api_key = ""
        cfg_pipe.corregir_gemini = False
        cfg_pipe.bloquear_subidas = True
        cfg_pipe.modo_yolo = True
        cfg_pipe.modo_encuadre = "centrado"
        cfg_pipe.min_clips_garantizados = 1

        bib_pipe = Biblioteca(cfg_pipe.work_dir)
        bib_pipe.thumbs.mkdir(parents=True, exist_ok=True)
        stop_pipe = threading.Event()
        clips_cb = []

        orig_tr = tr_mod.transcribir
        orig_an = an_mod.analizar
        try:
            def _fake_tr(audio_p, cfg_arg, stop_arg, prog_cb=None, **kw):
                return {
                    "duration": 14.0,
                    "segments": [
                        {"start": 0.5, "end": 6.5, "text": "Primer momento increíble del vídeo de prueba",
                         "words": [{"w": "Primer", "s": 0.5, "e": 1.2}, {"w": "momento", "s": 1.3, "e": 2.1}, {"w": "increíble", "s": 2.2, "e": 3.5}]},
                        {"start": 7.0, "end": 13.0, "text": "Segundo tramo con alta energía en directo",
                         "words": [{"w": "Segundo", "s": 7.0, "e": 7.8}, {"w": "tramo", "s": 7.9, "e": 8.8}]},
                    ],
                }

            def _fake_an(tr_arg, cfg_arg, clips_existentes=None, picos_audio=None, video_path=None, meta_resultado=None):
                return [an_mod.Clip(start=0.5, end=4.5, score=9.2, title="Clip Video Pipeline Test", hook="¡Brutal!", titulo_pantalla="TOP MOMENT", descripcion="Desc")]

            tr_mod.transcribir = _fake_tr
            an_mod.analizar = _fake_an

            pipe = main_mod.Pipeline(
                cfg=cfg_pipe,
                q=q_pipe,
                stop=stop_pipe,
                autopilot=lambda: False,
                on_clip=lambda p, t: clips_cb.append((p, t)),
                stat=lambda s: None,
                bib=bib_pipe,
                encolar=lambda cid: None,
                info_cb=lambda u: {"titulo": "Video Prueba E2E", "canal": "CanalTest", "duracion": 14},
                slot_id=1,
            )
            pipe.run(str(vid_pipe))
        finally:
            tr_mod.transcribir = orig_tr
            an_mod.analizar = orig_an

        eventos = []
        while not q_pipe.empty():
            eventos.append(q_pipe.get_nowait())
        assert any(ev[0] == "slot_done" and ev[2] is True for ev in eventos), f"Pipeline Vídeos no terminó en éxito: {eventos}"
        assert any(ev[0] == "done" and ev[2] is True for ev in eventos), f"Falta done=True: {eventos}"
        assert len(clips_cb) == 1 and Path(clips_cb[0][0]).is_file() and Path(clips_cb[0][0]).stat().st_size > 10000
        assert len(bib_pipe.listar()) == 1, "Clip no registrado en biblioteca tras pipeline Vídeos"

        # También comprobar info + live detection en BridgeAPI para Vídeos / Descarga manual
        info_loc = api.obtener_info_video(str(vid_pipe))
        assert info_loc.get("ok") is True and info_loc.get("title")
    t_videos_pipeline_e2e()

    @caso("CapCut Manual Live DVR + Waveform + Pines Hype + Contratos UI")
    def t_capcut_live_dvr_suite():
        import http.server
        import re
        import socketserver
        import subprocess
        import manual_live_dvr as dvr_mod

        # 1. Waveform real (audio vs mudo)
        wf_ok = api.obtener_waveform_video({"video_path": V, "bins": 60})
        assert wf_ok.get("ok") is True and len(wf_ok["peaks"]) >= 30 and max(wf_ok["peaks"]) <= 1.0
        wf_mudo = api.obtener_waveform_video({"video_path": M, "bins": 60})
        assert wf_mudo.get("ok") is True and wf_mudo["peaks"] == []

        # 2. DVR completo contra stream HLS sintético servido localmente
        ts_dir = tmp / "hls_live_src"
        ts_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-y", "-i", V,
            "-c:v", "copy", "-c:a", "copy",
            "-hls_time", "2", "-hls_list_size", "0", "-hls_playlist_type", "vod",
            "-hls_segment_filename", str(ts_dir / "src_%03d.ts"),
            str(ts_dir / "live.m3u8"),
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        class _LiveSrcHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=str(ts_dir), **kw)
            def log_message(self, *a): pass

        srv_hls = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _LiveSrcHandler)
        threading.Thread(target=srv_hls.serve_forever, daemon=True).start()
        live_url = f"http://127.0.0.1:{srv_hls.server_address[1]}/live.m3u8"
        pid_test = "proj_dvr_test_1"
        try:
            r_ini = api.iniciar_dvr_manual({"proyecto_id": pid_test, "url": live_url, "ventana_mins": 30})
            assert r_ini.get("ok") is True, f"iniciar_dvr_manual falló: {r_ini}"

            # Esperar brevemente hasta que FFmpeg capture al menos 2 segmentos o termine el flujo corto
            ses = dvr_mod.obtener_sesion_dvr(pid_test)
            assert ses is not None
            deadline = time.time() + 10.0
            while time.time() < deadline:
                segs_cap = list(ses.segments_dir.glob("seg_*.ts"))
                if len(segs_cap) >= 2:
                    break
                time.sleep(0.35)
            assert len(list(ses.segments_dir.glob("seg_*.ts"))) >= 1, "DVR no capturó segmentos .ts del stream local"

            r_pin = api.marcar_dvr_manual({"proyecto_id": pid_test, "etiqueta": "Golazo Hype"})
            assert r_pin.get("ok") is True and r_pin["marcador"]["etiqueta"] == "Golazo Hype"

            r_clip = api.clip_rapido_dvr_manual({"proyecto_id": pid_test, "duracion_s": 10})
            assert r_clip.get("ok") is True and Path(r_clip["ruta"]).is_file() and r_clip["duracion"] >= 1.5
            assert r_clip["stream_url"].startswith("/api/stream_media?path=")
            assert len(r_clip.get("marcadores") or []) >= 1

            r_ref = api.refrescar_visor_dvr_manual({"proyecto_id": pid_test})
            assert r_ref.get("ok") is True and Path(r_ref["ruta"]).is_file()

            r_fin = api.detener_dvr_manual({"proyecto_id": pid_test})
            assert r_fin.get("ok") is True and r_fin.get("consolidado") is True and Path(r_fin["ruta"]).is_file()
            assert Path(r_fin["ruta"]).with_suffix(".meta.json").is_file()
            assert api.estado_dvr_manual(pid_test).get("activo") is False

            # 2b. Confirmar que el MP4 DVR consolidado carga limpio en Editor Manual y permite corte rápido lossless
            load_dvr = api.cargar_video_editor(r_fin["ruta"])
            assert load_dvr.get("ok") is True and load_dvr.get("duracion", 0) >= 2.0 and load_dvr.get("stream_url")
            fast_dvr = api.renderizar_clip_manual({
                "clip_id": "dvr_fast_01",
                "titulo": "Clip DVR Fast",
                "video_path": r_fin["ruta"],
                "start": 0.0,
                "end": 4.0,
                "lossless": True,
            })
            assert fast_dvr.get("ok") is True and Path(fast_dvr["ruta"]).is_file()
        finally:
            dvr_mod.detener_todos_dvr_manuales()
            srv_hls.shutdown()
            srv_hls.server_close()

        # 3. Contratos HTML <-> JS de CapCut DVR + Handles + Pines
        html_c = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js_c = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        assert html_c.count("<div") == html_c.count("</div>"), "DIVs desbalanceados en index.html"
        for eid in ("btn-live-dvr-manual", "manual-dvr-live-bar", "modal-dvr-manual", "carrete-waveform-canvas",
                    "carrete-markers-layer", "carrete-range-dragbar", "manual-playback-rate-select"):
            assert eid in html_c, f"Falta elemento HTML CapCut DVR: {eid}"
        for fn in ("abrirModalDvrDirectoManual", "marcarPinTimelineManual", "crearClipRapidoDvrManual",
                   "refrescarVisorDvrManual", "detenerYConsolidarDvrManual", "ampliarMargenClipSeleccionado",
                   "cambiarVelocidadVisorManual", "_setupArrastreHandlesCarrete", "_dibujarWaveformCarrete"):
            n = len(re.findall(rf"\bfunction\s+{fn}\b", js_c))
            assert n == 1, f"Función JS {fn} aparece {n} veces (esperado 1)"
    t_capcut_live_dvr_suite()

    @caso("updater v0.4.4: bloqueo total (Salir o Actualizar), backend lock y arreglos Recorte Manual")
    def t_actualizacion_obligatoria_v044():
        import http.server
        import re
        import socketserver
        import updater as up_mod

        vj = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
        assert vj.get("version") in ("0.4.5", "0.4.6") and vj.get("obligatoria") is True
        assert vj.get("min_version_requerida") in ("0.4.5", "0.4.6")
        assert up_mod.APP_VERSION == "0.4.6"

        # Simular clientes en v0.4.1, v0.4.2 y v0.4.3 consultando servidor HTTP con cache-buster ?cb=
        vistos = []
        payload_srv = json.dumps(vj).encode("utf-8")

        class _UpSrv(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                vistos.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload_srv)

        srv_up = socketserver.TCPServer(("127.0.0.1", 0), _UpSrv)
        threading.Thread(target=srv_up.serve_forever, daemon=True).start()
        orig_v = up_mod.APP_VERSION
        orig_def_url = up_mod.DEFAULT_UPDATE_URL
        try:
            url_up = f"http://127.0.0.1:{srv_up.server_address[1]}/version.json"
            for old_v in ("0.4.1", "0.4.2", "0.4.3"):
                up_mod.APP_VERSION = old_v
                r_old = up_mod.comprobar_actualizacion(forzar=True, url_personalizada=url_up)
                assert r_old.get("hay_actualizacion") is True and r_old.get("es_obligatoria") is True
            assert vistos and "cb=" in vistos[-1], f"Falta cache-buster ?cb= contra CDN: {vistos}"

            # Verificar que cuando la URL oficial devuelve obligatoria=True, el backend bloquea procesamiento (Salir o Actualizar)
            up_mod.limpiar_cache_updater()
            up_mod.DEFAULT_UPDATE_URL = url_up
            up_mod.APP_VERSION = "0.4.3"
            r_srv = up_mod.comprobar_actualizacion(forzar=True)
            assert r_srv.get("es_obligatoria") is True
            assert up_mod.es_actualizacion_obligatoria_pendiente(solo_cache=True) is True
            r_blk_render = api.renderizar_clip_manual({"video_path": V, "start": 0.0, "end": 3.0})
            assert r_blk_render.get("ok") is False and r_blk_render.get("actualizacion_obligatoria") is True
            r_blk_dl = api.iniciar_descarga_manual("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
            assert r_blk_dl.get("ok") is False and r_blk_dl.get("actualizacion_obligatoria") is True

            # Al restaurar la versión vigente de version.json y limpiar caché, el bloqueo desaparece
            up_mod.limpiar_cache_updater()
            up_mod.APP_VERSION = str(vj.get("version") or "0.4.5")
            r_cur = up_mod.comprobar_actualizacion(forzar=True)
            assert r_cur.get("hay_actualizacion") is False and r_cur.get("es_obligatoria") is False
            assert up_mod.es_actualizacion_obligatoria_pendiente(solo_cache=True) is False
        finally:
            up_mod.APP_VERSION = orig_v
            up_mod.DEFAULT_UPDATE_URL = orig_def_url
            up_mod.limpiar_cache_updater()
            srv_up.shutdown()
            srv_up.server_close()

        # Verificar render manual en modo Gamer Split con cajas personalizadas
        out_gamer = api.renderizar_clip_manual({
            "clip_id": "test_gamer_044",
            "titulo": "Gamer 044",
            "video_path": V,
            "start": 0.0,
            "end": 3.0,
            "modo_encuadre": "gamer",
            "gamer_cam": {"x": 0.04, "y": 0.06, "w": 0.26, "h": 0.42},
            "gamer_game": {"x": 0.32, "y": 0.06, "w": 0.64, "h": 0.88},
            "subtitulos_activo": False,
        })
        assert out_gamer.get("ok") is True and Path(out_gamer["ruta"]).is_file(), f"Gamer render falló: {out_gamer}"

        js_u = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        html_u = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css_u = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
        assert len(re.findall(r"\bfunction\s+iniciarVigilanciaActualizaciones\b", js_u)) == 1
        assert len(re.findall(r"\bfunction\s+salirPorActualizacionObligatoria\b", js_u)) == 1
        assert len(re.findall(r"\bfunction\s+exportarRangoABDirecto\b", js_u)) == 1
        assert "aplicarBloqueoActualizacionObligatoria(true)" in js_u
        assert f"v{up_mod.APP_VERSION}" in html_u
        assert 'id="btn-update-salir"' in html_u
        assert "#carrete-clip-inspector.carrete-clip-inspector.is-open" in css_u
        assert "body.app-update-locked" in css_u
    t_actualizacion_obligatoria_v044()

    @caso("v0.4.5: /api/init HTTP, bloqueo IA sin Gemini (Manual libre), frames rápidos, Gamer 660/1260 y UI")
    def t_fixes_v045():
        import editor as ed_mod
        import downloader as dl_mod
        import inspect
        import socketserver
        import updater as up_mod
        import web_app as wa_mod

        # 1. Bloqueo estricto de IA en BridgeAPI sin Gemini key, pero Editor Manual 100% desbloqueado
        prev_key = api._ctrl.cfg.gemini_api_key
        try:
            api._ctrl.cfg.gemini_api_key = ""
            assert api.iniciar("https://youtu.be/dQw4w9WgXcQ") is False, "BridgeAPI.iniciar debió bloquearse sin Gemini Key"
            r_mas = api.generar_mas_clips("vid_inexistente")
            assert r_mas.get("ok") is False and r_mas.get("requiere_gemini") is True, f"generar_mas_clips debió pedir Gemini: {r_mas}"
            r_man = api.renderizar_clip_manual({
                "clip_id": "manual_free_045",
                "titulo": "Manual Libre 045",
                "video_path": V,
                "start": 0.0,
                "end": 2.5,
                "modo_encuadre": "manual_crop",
                "subtitulos_activo": False,
            })
            assert r_man.get("ok") is True and Path(r_man["ruta"]).is_file(), f"Editor Manual falló sin Gemini Key: {r_man}"
        finally:
            api._ctrl.cfg.gemini_api_key = prev_key

        # 2. HTTP GET /api/init sirve el bootstrap aunque Edge WebView2 tarde en inyectar window.pywebview
        if not hasattr(api._ctrl, "stats"):
            api._ctrl.stats = {"generados": 0, "favoritos": 0, "videos": 0}
        if not hasattr(api._ctrl, "listar_cola_videos"):
            api._ctrl.listar_cola_videos = lambda: {"ok": True, "items": []}
        prev_inst = wa_mod._BRIDGE_API_INSTANCE
        wa_mod._BRIDGE_API_INSTANCE = api
        try:
            import urllib.request
            srv_web = socketserver.TCPServer(("127.0.0.1", 0), wa_mod.RangeMediaHandler)
            threading.Thread(target=srv_web.serve_forever, daemon=True).start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv_web.server_address[1]}/api/init", timeout=5) as resp:
                    assert resp.status == 200
                    body_init = json.loads(resp.read().decode("utf-8"))
                    assert body_init.get("version") == up_mod.APP_VERSION
                    assert body_init.get("licencia", {}).get("activated") is True
            finally:
                srv_web.shutdown()
                srv_web.server_close()
        finally:
            wa_mod._BRIDGE_API_INSTANCE = prev_inst

        # 3. Codec H.264 preferido sobre AV1 + Keyframes seek + Gamer Split 660/1260
        dl_src = inspect.getsource(dl_mod)
        assert "avc" in dl_src, "downloader debe preferir H.264 (avc) sobre AV1 pesado"
        frames_fast = list(ed_mod._frames(Path(V), 0.0, 2.5, paso=1.0, ancho=160, alto=90, solo_keyframes=True))
        assert len(frames_fast) >= 1, "Extracción rápida por keyframes debe devolver al menos 1 frame"
        fg = ed_mod._filtro_streamer_pro_segmento(
            "vi", "raw_v",
            {"pos_cam_esquina": (0.10, 0.20), "tam_cam_esquina": 0.08},
            1280, 720,
        )
        assert "1080:660" in fg and "1080:1260" in fg, f"Gamer Split debe usar 1080x660 + 1080x1260: {fg}"

        # 4. Anti-parpadeo de encuadre, ancla global de streamer, cache 404 Gemini y contratos UI/setup
        frames_sim = [(float(i), m) for i, m in enumerate(
            ["cinematic"] * 8 + ["charla"] * 2 + ["split_2"] * 8 + ["gamer"] * 10
        )]
        tramos_suaves = ed_mod._calcular_tramos_dinamicos(frames_sim, 28.0)
        assert len(tramos_suaves) <= 2, f"Tramos dinámicos debe limitar a <=2 encuadres: {tramos_suaves}"
        _, esc_anc = ed_mod.analizar_escena(Path(V), 0.0, 2.0, 1920, 1080, 606, cam_anchor=(0.10, 0.20, 0.08))
        assert esc_anc.get("es_cam_esquina") is True and esc_anc.get("pos_cam_esquina") is not None

        html_u = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        js_u = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        css_u = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
        cs_u = (ROOT / "installer" / "SetupForm.cs").read_text(encoding="utf-8")
        for token in ('id="ai-locked-guard-card"', 'id="tutorial-focal-overlay"', 'id="modal-lote-urls"', 'data-vfilter="automatico"', 'data-vfilter="manual"', 'value="charla"'):
            assert token in html_u, f"Falta en index.html: {token}"
        assert "function iniciarTutorialFocal" in js_u
        assert "function programarAutoTranscribirVentana" in js_u
        assert "function seleccionarPlantillaSubtitulosConfig" in js_u
        assert 'referrerpolicy="no-referrer"' in js_u
        assert "Una clave 'AQ...' puede ser rechazada" not in js_u
        js_fn_counts = __import__("collections").Counter(
            __import__("re").findall(r"(?m)^(?:async\s+)?function\s+([A-Za-z0-9_$]+)\s*\(", js_u)
        )
        js_dups = {k: v for k, v in js_fn_counts.items() if v > 1}
        assert not js_dups, f"Funciones JS duplicadas en web/app.js: {js_dups}"
        assert ".phone-notch" in css_u and "display: none !important" in css_u
        assert "TxtDiskInfo" in cs_u and "262144" in cs_u

        # 5. Recuperación limpia ante HTTP 416 al reanudar .part en updater.py y validar parámetros de silencio
        import tempfile as _tf_upd
        import urllib.error as _ue
        import updater as _upd
        d_416 = Path(_tf_upd.gettempdir())
        part_p = d_416 / "ThunderClips_Setup_Update.exe.part"
        meta_p = d_416 / "ThunderClips_Setup_Update.exe.part.meta"
        part_p.write_bytes(b"STALE_PART" * 20)
        meta_p.write_text('{"url":"https://example.com/setup.exe","total":500}', encoding="utf-8")
        pe_dummy = bytearray(b"MZ" + b"\x90" * (2 * 1024 * 1024))
        pe_dummy[60:64] = (128).to_bytes(4, "little")
        pe_dummy[128:132] = b"PE\x00\x00"
        calls_416 = []

        class _RespDummy:
            def __init__(self, data: bytes):
                self._buf = data
                self._pos = 0
                self.status = 200
                self.headers = {"Content-Length": str(len(data))}
            def read(self, n=-1):
                if self._pos >= len(self._buf):
                    return b""
                chunk = self._buf[self._pos:self._pos + (len(self._buf) if n < 0 else n)]
                self._pos += len(chunk)
                return chunk
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def _fake_urlopen_416(req, timeout=45, context=None):
            calls_416.append(dict(req.header_items()))
            if any(k.lower() == "range" for k in calls_416[-1]):
                raise _ue.HTTPError(req.full_url, 416, "Range Not Satisfiable", {}, None)
            return _RespDummy(bytes(pe_dummy))

        orig_open = _upd.urllib.request.urlopen
        orig_popen = _upd.subprocess.Popen
        _upd.urllib.request.urlopen = _fake_urlopen_416
        _upd.subprocess.Popen = lambda *a, **kw: None
        orig_exit = _upd.os._exit
        _upd.os._exit = lambda code=0: None
        try:
            ok_416, _ = _upd.descargar_e_instalar("https://example.com/setup.exe")
            time.sleep(0.05)
            assert ok_416 and len(calls_416) == 2, f"Debe reintentar sin Range tras 416: {ok_416}, {calls_416}"
        finally:
            _upd.urllib.request.urlopen = orig_open
            _upd.subprocess.Popen = orig_popen
            _upd.os._exit = orig_exit
            part_p.unlink(missing_ok=True)
            meta_p.unlink(missing_ok=True)
            (d_416 / "ThunderClips_Setup_Update.exe").unlink(missing_ok=True)

        bad_sil = api.detectar_silencios_video({"video_path": V, "noise_db": "abc"})
        assert not bad_sil.get("ok"), f"Parámetro noise_db inválido debe responder ok=False limpio: {bad_sil}"

        # 6. Directos en Vivo habilitados, MPEG-TS continuo, normalización YouTube /live, matriz 3/5/8 y espacio propio
        import live_stream_manager as _lsm
        import manual_live_dvr as _dvr
        assert _lsm.limpiar_url_directo("https://www.youtube.com/@AlofokeRadioShow") == "https://www.youtube.com/@AlofokeRadioShow/live"
        master_m3u8 = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080\n"
            "https://cdn.example.com/1080.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720\n"
            "https://cdn.example.com/720.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=854x480\n"
            "https://cdn.example.com/480.m3u8\n"
        )
        assert _lsm._elegir_variante_m3u8(master_m3u8, "https://cdn.example.com/master.m3u8", "720p").endswith("720.m3u8")
        assert _lsm._elegir_variante_m3u8(master_m3u8, "https://cdn.example.com/master.m3u8", "best").endswith("1080.m3u8")

        ses_ts = _lsm.LiveStreamSession("https://twitch.tv/streamer_test", {"chunk_mins": 5, "max_clips_bloque": 3, "max_clips_total": 10}, tmp / "work", api._ctrl.cfg)
        cmd_ts = ses_ts._build_ffmpeg_cmd("https://cdn.example.com/live.m3u8")
        assert "mpegts" in cmd_ts and any(a.endswith("chunk_%04d.ts") for a in cmd_ts)
        assert "aac_adtstoasc" not in cmd_ts, f"Live TS no debe forzar aac_adtstoasc: {cmd_ts}"
        st_lsm = ses_ts.get_estado()
        for k_tel in ("bloques_en_cola", "proxima_extraccion_s", "progreso_bloque_pct", "peso_disco_mb", "modo_ingesta", "eventos_log", "clips_recientes"):
            assert k_tel in st_lsm, f"Falta métrica live '{k_tel}' en get_estado()"
        dvr_ses = _dvr.ManualDvrSession("proj_test_live", "https://twitch.tv/streamer_test", tmp / "work", api._ctrl.cfg)
        assert "peso_disco_mb" in dvr_ses.get_estado()

        assert "DIRECTOS_PROXIMAMENTE = false" in js_u
        assert "function abrirEspacioDirecto" in js_u and "function renderizarTelemetriaEspacioDirecto" in js_u
        assert 'id="tab-envivo" class="tab-view"' in html_u and "envivo-proximamente-card" not in html_u
        for tok_mat in ('id="live-matrix-view"', 'id="live-workspace-view"', 'id="live-slot-detalle-host"', 'id="live-workspace-telemetry"'):
            assert tok_mat in html_u, f"Falta en index.html matriz/espacio directos: {tok_mat}"
        for tok_css in (".live-matrix-grid.matrix-max-3", ".live-matrix-grid.matrix-max-5", ".live-matrix-grid.matrix-max-8"):
            assert tok_css in css_u, f"Falta regla matriz simétrica en style.css: {tok_css}"

        # 7. Regresiones v0.4.5 parte2: anti_content_id, generar_mas_clips(video_id, slot_id), calidad, Whisper RAM, Streamlink y Slot 2/YT Live UI
        import inspect as _insp
        import diccionarios as _dicc
        import downloader as _dl_mod
        assert "anti_content_id" in _insp.signature(ed_mod.renderizar).parameters
        assert "slot_id" in _insp.signature(api.generar_mas_clips).parameters
        assert "calidad" in _insp.signature(api.iniciar_descarga_manual).parameters
        r_mas2 = api.generar_mas_clips("vid_inexistente", 2)
        assert isinstance(r_mas2, dict) and r_mas2.get("ok") is False

        cfg_def = __import__("config").Config()
        assert cfg_def.liberar_memoria_whisper is False
        assert "-flush_packets" in cmd_ts and callable(_lsm._tamano_archivo_fresco)
        assert callable(_lsm._resolver_con_streamlink) and callable(_lsm.descartar_sesion_slot)
        assert callable(api.descartar_slot_stream)

        pr_gen = _dicc.obtener_prompt_whisper([], "", estilo="general")
        pr_alo = _dicc.obtener_prompt_whisper(["DO"], "", estilo="alofoke")
        assert "dembow" not in pr_gen.lower() and "alofoke" not in pr_gen.lower()
        assert "alofoke" in pr_alo.lower()
        assert "height<=720" in _dl_mod._formato_por_calidad("720p")
        assert "height<=480" in _dl_mod._formato_por_calidad("480p")
        fmt_vod_larga = _dl_mod._formato_por_calidad("1080p", duracion_s=7200.0)
        assert "tbr<=4500" in fmt_vod_larga and "height<=720" in fmt_vod_larga, fmt_vod_larga
        dir_res = tmp / "res_dl"
        dir_res.mkdir(exist_ok=True)
        (dir_res / "v1.mp4").write_bytes(b"ok")
        (dir_res / "v1.temp.mp4").write_bytes(b"basura")
        (dir_res / "v1_audio.temp.mp4").write_bytes(b"basura2")
        assert _dl_mod._limpiar_residuos_descarga(dir_res, prefijo="v1", incluir_part=True) == 2
        assert (dir_res / "v1.mp4").exists() and not (dir_res / "v1.temp.mp4").exists()

        assert "u.includes('youtube.com/watch')" not in js_u
        assert "maxStreamSlotActivo" in js_u
        assert "descartar_slot_stream" in js_u
        assert "colapsarSidebarGlobal()" in js_u
        for ui_tok in ('id="cola-global-calidad"', 'id="job-calidad-descarga"', 'id="manual-url-calidad"', 'Repetir Tutorial Interactivo'):
            assert ui_tok in html_u, f"Falta control parte2 en index.html: {ui_tok}"

        # 8. Two-pass Whisper velocidad, anti falso freeze 90s en directos y cookies.txt opcional YT
        import hardware as _hw
        import transcriber as _tr_mod
        assert _hw.PERFILES_CAPACIDAD["estandar_8gb"]["whisper_beam_size"] == 1
        assert cfg_def.whisper_beam_size == 1
        sig_tr = _insp.signature(_tr_mod.transcribir).parameters
        assert "word_timestamps" in sig_tr and "beam_override" in sig_tr and "model_override" in sig_tr
        assert "capturar_preview" in _insp.signature(_lsm.obtener_info_stream).parameters
        assert "capturar_preview" in _insp.signature(_lsm._extraer_kick_canal).parameters
        assert hasattr(ses_ts, "_ultimo_dato_ts") and hasattr(ses_ts, "_log_tag")

        # Verificar que transcribir(..., word_timestamps=False) conserva segmentos cuando s.words viene vacio
        class _SegFake:
            start = 1.0
            end = 4.2
            text = "Esto es una prueba rápida"
            no_speech_prob = 0.05
            words = None

        class _InfoFake:
            language = "es"
            duration = 5.0

        class _ModFake:
            def transcribe(self, *_a, **_kw):
                return iter([_SegFake()]), _InfoFake()

        orig_get_mod = _tr_mod._get_modelo
        orig_leer_wav = _tr_mod._leer_wav
        try:
            _tr_mod._get_modelo = lambda _cfg, **_kw: _ModFake()
            _tr_mod._leer_wav = lambda _p: [0.0] * 1600
            out_p1 = _tr_mod.transcribir(
                tmp / "dummy.wav", cfg_def, threading.Event(),
                guardar_json=False, word_timestamps=False, beam_override=1,
            )
            assert len(out_p1.get("segments", [])) == 1, f"Pass-1 no debe descartar segmentos sin words: {out_p1}"
            assert out_p1["segments"][0]["text"] == "Esto es una prueba rápida"
        finally:
            _tr_mod._get_modelo = orig_get_mod
            _tr_mod._leer_wav = orig_leer_wav

        # Cookies opcionales YT y error limpio sin traceback
        import os as _os
        prev_ck = _os.environ.get("YT_COOKIES_FILE")
        ck_tmp = tmp / "yt_cookies_test.txt"
        try:
            _os.environ.pop("YT_COOKIES_FILE", None)
            assert _dl_mod._cookiefile_opcional() is None
            ck_tmp.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            _os.environ["YT_COOKIES_FILE"] = str(ck_tmp)
            assert _dl_mod._cookiefile_opcional() == str(ck_tmp)
        finally:
            if prev_ck is None:
                _os.environ.pop("YT_COOKIES_FILE", None)
            else:
                _os.environ["YT_COOKIES_FILE"] = prev_ck

        msg_bot = _dl_mod._mensaje_error_descarga_limpio(RuntimeError("ERROR: [youtube] X: Sign in to confirm you're not a bot"))
        assert "cookies.txt" in msg_bot and "MP4" in msg_bot and "Traceback" not in msg_bot
        assert "cfg-yt-cookies-file" in html_u and "seleccionarCookiesYT" in js_u
        assert callable(api.seleccionar_archivo_cookies_yt) and callable(api.limpiar_archivo_cookies_yt)

        # Verificar encuadre webcam intermedia (cy=0.555 no cae al minimapa inferior y=692) y metadatos limpios
        seg_illo = ed_mod._filtro_streamer_pro_segmento(
            "0:v", "raw_v",
            {"pos_cam_esquina": (0.097, 0.555), "tam_cam_esquina": 0.052},
            1920, 1080,
        )
        assert ":0:692" not in seg_illo, f"Webcam cy=0.555 no debe recortar minimapa abajo (y=692): {seg_illo}"
        t_m, h_m, pant_m, d_m = _lsm._generar_metadatos_contextuales(
            "IlloJuan", "twitch", 0.0, 30.0,
            [{"start": 1.0, "end": 5.0, "text": "Esto es increíble, de verdad que no puede ser,"}]
        )
        assert not pant_m.endswith(",!") and "," not in pant_m[-2:], f"HUD con puntuación colgante: {pant_m}"
        assert "descHtml" in js_u and "14 · Idioma (ES / EN)" in js_u

        # Prioridad Whisper para directos frente a vídeos largos (>180s) y protección de sesión live activa
        orden_llamadas = []

        class _ModSliceFake:
            def transcribe(self, arr, **_kw):
                dur_a = len(arr) / 16000.0
                if dur_a < 10.0:
                    orden_llamadas.append("LIVE")
                else:
                    orden_llamadas.append(f"VOD_{len(arr)}")
                    time.sleep(0.15)
                seg = _SegFake()
                seg.start = 1.0
                seg.end = 3.0
                inf = _InfoFake()
                inf.duration = dur_a
                return iter([seg]), inf

        orig_get_mod2 = _tr_mod._get_modelo
        orig_leer_wav2 = _tr_mod._leer_wav
        try:
            _tr_mod._get_modelo = lambda _cfg, **_kw: _ModSliceFake()
            _tr_mod._leer_wav = lambda p: ([0.0] * (200 * 16000)) if "vod" in str(p) else ([0.0] * (5 * 16000))
            res_vod = {}
            res_live = {}
            th_v = threading.Thread(target=lambda: res_vod.update(_tr_mod.transcribir(tmp / "vod.wav", cfg_def, threading.Event(), guardar_json=False, word_timestamps=False, prioridad_alta=False)))
            th_v.start()
            time.sleep(0.05)
            th_l = threading.Thread(target=lambda: res_live.update(_tr_mod.transcribir(tmp / "live.wav", cfg_def, threading.Event(), guardar_json=False, word_timestamps=False, prioridad_alta=True)))
            th_l.start()
            th_v.join(timeout=5)
            th_l.join(timeout=5)
            assert len(orden_llamadas) == 3 and orden_llamadas[1] == "LIVE", f"Live debe colarse antes del 2do tramo del VOD: {orden_llamadas}"
            assert res_vod["segments"][1]["start"] >= 151.0, f"Offset del 2do tramo incorrecto: {res_vod['segments']}"
        finally:
            _tr_mod._get_modelo = orig_get_mod2
            _tr_mod._leer_wav = orig_leer_wav2

        import storage_manager as _sm_mod
        ses_ts.chunks_dir.mkdir(parents=True, exist_ok=True)
        prot_f = ses_ts.chunks_dir / "_tmp_activo.mp4"
        prot_f.write_bytes(b"123456")
        ses_ts.activo = True
        _lsm._SESIONES_ACTIVAS["__test_prot__"] = ses_ts
        try:
            _sm_mod.eliminar_archivos_especificos(ses_ts.work_dir, [str(prot_f)])
            assert prot_f.exists(), "No se debe borrar un temporal de una sesión live activa"
        finally:
            _lsm._SESIONES_ACTIVAS.pop("__test_prot__", None)
            ses_ts.activo = False

        # Idioma ES / EN / Auto sin contaminar streams ni forzar jerga hispana en inglés
        kwargs_capturados = []

        class _ModLangFake:
            def transcribe(self, _arr, **kw):
                kwargs_capturados.append(dict(kw))
                inf = _InfoFake()
                inf.language = kw.get("language") or "en"
                inf.duration = 5.0
                return iter([_SegFake()]), inf

        orig_get_mod3 = _tr_mod._get_modelo
        orig_leer_wav3 = _tr_mod._leer_wav
        try:
            _tr_mod._get_modelo = lambda _cfg, **_kw: _ModLangFake()
            _tr_mod._leer_wav = lambda _p: [0.0] * 1600
            import copy as _cp
            cfg_en = _cp.copy(cfg_def)
            cfg_en.idioma = "en"
            cfg_en.glosario = ""
            _tr_mod.transcribir(tmp / "en.wav", cfg_en, threading.Event(), guardar_json=False, word_timestamps=False)
            assert kwargs_capturados[-1].get("language") == "en"
            _pr_en_kw = str(kwargs_capturados[-1].get("initial_prompt") or "").lower()
            assert "dembow" not in _pr_en_kw and "klk" not in _pr_en_kw and "español" not in _pr_en_kw and "alofoke" not in _pr_en_kw, f"No debe inyectar jerga española en inglés: {kwargs_capturados[-1]}"
            assert "english" in _pr_en_kw, f"Debe incluir jergas/prompt en inglés: {kwargs_capturados[-1]}"
            cfg_auto = _cp.copy(cfg_def)
            cfg_auto.idioma = "auto"
            cfg_auto.glosario = ""
            _tr_mod.transcribir(tmp / "auto.wav", cfg_auto, threading.Event(), guardar_json=False, word_timestamps=False)
            assert kwargs_capturados[-1].get("language") is None
            assert "initial_prompt" not in kwargs_capturados[-1]
        finally:
            _tr_mod._get_modelo = orig_get_mod3
            _tr_mod._leer_wav = orig_leer_wav3

        s_en = _lsm.LiveStreamSession("https://www.twitch.tv/ishowspeed", {"idioma": "en"}, tmp, cfg_def)
        s_es = _lsm.LiveStreamSession("https://www.twitch.tv/rubius", {"idioma": "es"}, tmp, cfg_def)
        assert s_en.cfg is not cfg_def and s_en.cfg.idioma == "en" and s_es.cfg.idioma == "es"
        t_en, _, _, d_en = _lsm._generar_metadatos_contextuales("IShowSpeed", "twitch", 0.0, 20.0, [], idioma="en")
        assert "Live" in t_en and "livestream" in d_en
        t_en2, _, _, d_en2 = _lsm._generar_metadatos_contextuales("IShowSpeed", "twitch", 0.0, 20.0, [{"start": 1.0, "end": 5.0, "text": "No way that just happened right now!"}], idioma="en")
        assert "No way" in t_en2 and "Streaming live" in d_en2

        # Miniaturas auto-sanadas (sin 404 caché eterna) + interfaz multi-monitor e idioma
        clip_th = tmp / "clip_rec_th.jpg"
        clip_th.write_bytes(b"\xff\xd8\xff\xe0" + (b"x" * 200))
        saneado = web_app.sanear_biblioteca([{"id": "missing1234", "titulo": "Prueba Thumb", "miniatura": str(tmp / "no_existe.jpg"), "clips": [{"id": "c1", "miniatura": str(clip_th)}]}])
        assert saneado and "?v=" in saneado[0]["miniatura"] and "clip_rec_th.jpg" in saneado[0]["miniatura"], f"No recuperó miniatura desde clip: {saneado}"
        assert "sincronizarLayoutMonitor" in js_u and "cfg-idioma" in html_u and "job-idioma" in html_u and "select-live-idioma" in html_u
        assert "4 Puntos CP" in html_u and "data-clip-fallback" in js_u
        css_u = Path("web/style.css").read_text(encoding="utf-8")
        assert "bottom: 10px;" in css_u and "min-width: 1800px" in css_u
    t_fixes_v045()

    @caso("v0.4.5: Optimización PyAV/NumPy/WAV + La Casa de Alofoke 24/7 end-to-end")
    def t_opt_y_lacasa_247():
        import wave, struct, math, subprocess
        import numpy as np
        import audio_energy
        import editor
        import transcriber as _tr_opt
        import live_stream_manager as _lsm
        from config import Config

        # A) Vectorized audio_energy + WAV in-place scaling
        wav_test = tmp / "pico_test.wav"
        sr = 16000
        dur_s = 6
        with wave.open(str(wav_test), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            muestras = []
            for i in range(sr * dur_s):
                t = i / sr
                amp = 22000 if 2.0 <= t <= 3.5 else 450
                muestras.append(int(amp * math.sin(2.0 * math.pi * 440.0 * t)))
            wf.writeframes(struct.pack("<" + "h" * len(muestras), *muestras))
        arr_wav = _tr_opt._leer_wav(wav_test)
        assert arr_wav.dtype == np.float32 and len(arr_wav) == sr * dur_s
        assert 0.5 < float(np.max(np.abs(arr_wav))) <= 1.0
        picos = audio_energy.analizar_picos_energia(wav_test, float(dur_s), umbral_spike_db=6.5)
        assert picos and any(p["start"] <= 3.5 and p["end"] >= 2.0 for p in picos), f"Picos inesperados: {picos}"

        # B) Fast PyAV _frames(solo_keyframes=True) on synthetic MP4
        mp4_kf = tmp / "kf_test.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=4:size=320x180:rate=15",
            "-g", "15", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4_kf)
        ], check=True)
        fr_kf = list(editor._frames(mp4_kf, 0.0, 3.8, 0.5, 160, 90, solo_keyframes=True))
        assert len(fr_kf) >= 2 and fr_kf[0].shape == (90, 160, 3), f"PyAV keyframes inválidos: {len(fr_kf)}"
        ts_off = tmp / "kf_offset.ts"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=duration=6:size=160x90:rate=15",
            "-g", "15", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-output_ts_offset", "300", str(ts_off)
        ], check=True)
        fr_ts = list(editor._frames(ts_off, 0.0, 5.5, 1.0, 160, 90, solo_keyframes=True))
        assert len(fr_ts) >= 4 and float(np.max(np.abs(fr_ts[-1].astype(np.float32) - fr_ts[0].astype(np.float32)))) > 5.0, "PyAV seek TS con offset quedó congelado en frame 0"

        # C) Config LACASA_* + LiveStreamSession(modo_reality=True)
        cfg_lc = Config()
        for attr in ("lacasa_url", "lacasa_split", "lacasa_titulares", "lacasa_subtitulos",
                     "lacasa_dur_min", "lacasa_dur_max", "lacasa_sensibilidad",
                     "lacasa_elenco", "lacasa_jerga", "lacasa_hashtags"):
            assert hasattr(cfg_lc, attr), f"Falta Config.{attr}"

        s_lc = _lsm.LiveStreamSession(
            "https://youtu.be/Dxi1CRQMQZo",
            {
                "modo_directo": "alofoke",
                "modo_reality": True,
                "lacasa_sensibilidad": "extrema",
                "lacasa_elenco": "Foke, Vitaly, Jota",
                "lacasa_jerga": "Artículo 4, camarita, desacato",
                "lacasa_hashtags": "#LaCasaDeAlofoke #RD",
                "clip_min_s": 22,
                "clip_max_s": 70,
            },
            tmp,
            cfg_lc,
        )
        s_lc.stream_info = {"canal": "Alofoke Radio Show", "titulo": "La Casa de Alofoke Día 4 EN VIVO"}
        assert s_lc.modo_reality is True and s_lc.modo_directo == "alofoke"
        assert s_lc.umbral_spike_db == 5.0 and "Foke" in s_lc.cfg.contexto and "Artículo 4" in s_lc.cfg.glosario
        es_lc, m_real, dia_v = s_lc._meta_lacasa_live()
        assert es_lc is True and m_real is True and dia_v == "Día 4", (es_lc, m_real, dia_v)
        est_lc = s_lc.get_estado()
        assert est_lc.get("modo_reality") is True and est_lc.get("es_lacasa") is True
        s_lc.actualizar_opciones({"lacasa_sensibilidad": "moderada"})
        assert s_lc.umbral_spike_db == 8.2, s_lc.umbral_spike_db

        # D) Verificar web/app.js y web/index.html con link fijo Dxi1CRQMQZo, embed preview, anti-neón y telemetría 24/7
        html_lc = Path("web/index.html").read_text(encoding="utf-8")
        js_lc = Path("web/app.js").read_text(encoding="utf-8")
        css_lc = Path("web/style.css").read_text(encoding="utf-8")
        assert cfg_lc.lacasa_url == "https://youtu.be/Dxi1CRQMQZo"
        assert "youtu.be/Dxi1CRQMQZo" in html_lc and "youtube.com/embed/Dxi1CRQMQZo" in html_lc
        assert "lacasa-live-bar" in html_lc and "album-meta-dot-dur" in html_lc
        assert "urlGuardada.includes('Dxi1CRQMQZo')" not in js_lc
        assert "ytId !== 'Dxi1CRQMQZo'" not in js_lc
        assert "sincronizarEstadoLaCasaEnVivo" in js_lc and "clip_fuego_stream_vivo" in js_lc
        assert "_posicionarDropdownSeguro" in js_lc and "clip-card-origin-pos" in js_lc
        assert "minmax(215px, 1fr)" in css_lc and "align-self: flex-start" in css_lc
        pts_v, esc_v = editor.analizar_escena(mp4_kf, 50.0, 52.0, 320, 180, 100)
        assert pts_v and esc_v["n"] == 0
    t_opt_y_lacasa_247()

    @caso("v0.4.5: Aislamiento estricto La Casa + Standby programado + Encuadre debate/chroma + Corrección en vivo + Cola")
    def t_parche_calidad_y_rutado():
        import re
        from unittest.mock import patch
        import live_stream_manager as _lsm
        import web_app as _wa
        import correccion as _corr
        import editor
        from analyzer import Clip
        from library import Biblioteca

        # 1) Aislamiento estricto La Casa: un VOD de Clipeador normal con "La Casa de Alofoke" en el título NO entra a La Casa
        wd_iso = tmp / "iso_lacasa"
        wd_iso.mkdir(parents=True, exist_ok=True)
        from main import Controller, Pipeline
        cfg_norm = Config(work_dir=wd_iso, gemini_api_key="AIzaDummyKey_0000000000000000000000000")
        cfg_norm.modo_reality = False
        ctrl = Controller(queue.Queue())
        ctrl.cfg = cfg_norm
        bib_iso = Biblioteca(wd_iso)
        p_norm = Pipeline(
            cfg_norm, queue.Queue(), threading.Event(), lambda: False, lambda p, t: None,
            lambda s: None, bib_iso, lambda cid: None,
            info_cb=lambda u: {"titulo": "CAMARA OCULTA PARTICIPANTES LA CASA DE ALOFOKE (DEBATE)", "canal": "Alofoke", "duracion": 1200},
        )
        p_norm._registrar_video(
            "https://www.youtube.com/watch?v=KjecauqpYG0",
            "KjecauqpYG0",
            wd_iso / "job_k",
            {"duration": 1200},
        )
        v_reg = p_norm.bib._leer()["videos"]["KjecauqpYG0"]
        assert v_reg["es_lacasa"] is False and v_reg["modo_reality"] is False, v_reg

        # Misma verificación para directo normal (no modo_directo='alofoke', no modo_reality)
        s_norm = _lsm.LiveStreamSession("https://youtu.be/KjecauqpYG0", {"modo_directo": "auto", "modo_reality": False}, tmp, cfg_norm)
        s_norm.stream_info = {"canal": "Alofoke Radio Show", "titulo": "La Casa de Alofoke debate"}
        assert s_norm._meta_lacasa_live()[0] is False

        # Validación Node de esVideoLaCasa en web/app.js (incluso sobre registros heredados con es_lacasa=True, modo_reality=False)
        js_txt = Path("web/app.js").read_text(encoding="utf-8")
        m_fn = re.search(r"function esVideoLaCasa\(v\)\s*\{.*?\n\}", js_txt, re.S)
        assert m_fn, "Falta esVideoLaCasa"
        js_chk = (
            m_fn.group(0) + "\nconst assert = require('assert');\n"
            "assert.strictEqual(esVideoLaCasa({es_lacasa: true, modo_reality: false, titulo: 'CAMARA OCULTA LA CASA DE ALOFOKE'}), false);\n"
            "assert.strictEqual(esVideoLaCasa({es_lacasa: false, modo_reality: false, titulo: 'LA CASA DE ALOFOKE'}), false);\n"
            "assert.strictEqual(esVideoLaCasa({es_lacasa: true, modo_reality: true, titulo: 'Día 1'}), true);\n"
            "assert.strictEqual(esVideoLaCasa({modo_reality: true}), true);\n"
        )
        rc_js = subprocess.run(["node", "-e", js_chk], capture_output=True, text=True, check=False)
        assert rc_js.returncode == 0, rc_js.stderr

        # 2) Encuadre: debate multi-persona NO activa esquina gamer; chroma Peereira7 SÍ activa esquina gamer
        assert editor._es_mesa_debate_multipers([(0.18, 0.36, 0.07), (0.50, 0.37, 0.07), (0.85, 0.36, 0.08)]) is True
        assert editor._es_facecam_esquina(0.69, 0.28, 0.045) is True
        assert editor._es_facecam_esquina(0.85, 0.26, 0.044) is True

        # Split multi-cámara sin mezclar ángulos + renderizado real sintético
        tramos_sp = editor._construir_split_tramos([
            (0.0, (0.20, 0.40), (0.78, 0.42), 0.26, 0.26),
            (2.0, (0.21, 0.40), (0.79, 0.42), 0.26, 0.26),
            (5.0, (0.14, 0.38), (0.62, 0.44), 0.25, 0.48),
            (8.0, (0.15, 0.38), (0.63, 0.44), 0.25, 0.48),
        ], dur=11.0)
        assert len(tramos_sp) == 2, tramos_sp
        fg_sp = editor._filtro_split({"split_tramos": tramos_sp, "izq": (0.2, 0.4), "der": (0.78, 0.4)}, 1280, 720, "NUL", "")
        assert "concat=n=2" in fg_sp and "vstack=inputs=2" in fg_sp

        def _mk_vid(dest: Path, dur: float = 4.0) -> Path:
            ff(["-f", "lavfi", "-i", f"color=c=gray:s=1280x720:r=10:d={dur}", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", str(dur), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(dest)])
            return dest

        # Verificar que analizar_escena nunca devuelve 'gamer' cuando hay mesa multi-persona aunque uno esté al borde
        vid_deb = _mk_vid(tmp / "debate_mp4.mp4", dur=6.0)
        with patch.object(editor, "_crear_detector", return_value=lambda fr: [(0.18, 0.35, 0.07), (0.52, 0.36, 0.07), (0.86, 0.36, 0.08)]):
            _, esc_deb = editor.analizar_escena(vid_deb, 0.0, 5.5, 1280, 720, 404, paso=1.0)
        assert all(t.get("modo") != "gamer" for t in (esc_deb.get("tramos_dinamicos") or [])), esc_deb
        assert esc_deb.get("n_cam_esquina", 0) == 0, esc_deb

        # 3) Standby programado en backend (Dxi1CRQMQZo aún sin iniciar)
        api = _wa.BridgeAPI(ctrl, lambda: None)
        ctrl.cfg.gemini_api_key = "AIzaDummyKey_0000000000000000000000000"
        with patch.object(_lsm, "obtener_info_stream", return_value={"ok": True, "en_vivo": False, "programado": True, "mensaje": "Inicia Nov 23"}):
            res_arm = api.iniciar_espera_lacasa("https://youtu.be/Dxi1CRQMQZo", {"modo_directo": "alofoke"})
            assert res_arm.get("ok") and res_arm.get("en_espera")
            st_esp = api.estado_espera_lacasa()
            assert st_esp.get("activo") is True and "Dxi1CRQMQZo" in st_esp.get("url", "")
            api.detener_espera_lacasa()
            assert api.estado_espera_lacasa().get("activo") is False

        # 4) Corrección de subtítulos en vivo + ratio tolerante para streamers rápidos
        class _RespMock:
            def __init__(self, txt):
                self._t = txt
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps({"texto": self._t})}]}}]}

        aud_clip = _mk_vid(tmp / "clip_corr.mp4", dur=4.0)
        clip_test = Clip(start=0.5, end=3.5, score=8.8, title="Atraco", hook="", titulo_pantalla="ATRACO",
                         palabras=[{"w": "La", "s": 0.6, "e": 0.8}, {"w": "palacía", "s": 0.9, "e": 1.4}, {"w": "COPS", "s": 1.5, "e": 2.0}])
        tr_test = {"language": "es", "segments": [{"words": clip_test.palabras}]}
        with patch.object(_corr, "_llamar", return_value=_RespMock("La policía nos está rodeando ahora")):
            ok_c = _corr.corregir_clip(aud_clip, clip_test, tr_test, cfg_norm, tmp)
        assert ok_c is True and "policía" in clip_test.texto, (ok_c, clip_test.texto)

        # Verificar que LiveStreamSession._renderizar_y_registrar_clip invoca correccion.corregir_clip en directo
        import transcriber as _tr_mod
        s_live_corr = _lsm.LiveStreamSession("https://twitch.tv/peereira7", {"modo_directo": "auto", "modo_reality": False}, tmp, cfg_norm)
        s_live_corr.stream_info = {"canal": "Peereira7", "titulo": "GTA V"}
        s_live_corr.clips_dir = tmp / "clips_live"
        s_live_corr.clips_dir.mkdir(parents=True, exist_ok=True)
        out_live_clip = s_live_corr.clips_dir / "fake.mp4"
        out_live_clip.write_bytes(b"0" * 1024)
        llamadas_corr = []
        with patch.object(_tr_mod, "transcribir", return_value={"language": "es", "segments": [{"words": clip_test.palabras}]}), \
             patch.object(_corr, "corregir_clip", side_effect=lambda *a, **k: (llamadas_corr.append(True), True)[1]), \
             patch.object(editor, "renderizar", return_value=out_live_clip), \
             patch.object(editor, "miniatura", return_value=False):
            s_live_corr._renderizar_y_registrar_clip(aud_clip, clip_test, tr_test)
        assert len(llamadas_corr) == 1, "LiveStreamSession debe llamar correccion.corregir_clip cuando corregir_gemini=True"

        # 5) Cola en frontend: !motivo no debe auto-pausar colaPausada
        assert "|| !motivo);" not in js_txt
        assert "slot.colaPausada = false;" in js_txt
    t_parche_calidad_y_rutado()

    @caso("Renderización cancelable sin fallback CPU + superposiciones/unir MP4 + UI TikTok & URL manual")
    def t_tiktok_modal_y_cancelacion_render():
        import web_app as _wa
        import editor
        import queue as _q
        from analyzer import Clip
        from config import Config
        from main import Controller
        from unittest.mock import patch
        from types import SimpleNamespace

        def _mk_vid_r(dest: Path, dur: float = 2.0) -> Path:
            ff(["-f", "lavfi", "-i", f"color=c=navy:s=1280x720:r=10:d={dur}", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", str(dur), "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(dest)])
            return dest

        # 1) editor.renderizar: si se cancela el pipeline durante HW encode, NO debe lanzar fallback CPU (solo 1 Popen)
        vid_src = _mk_vid_r(tmp / "src_cancel.mp4", dur=2.5)
        clip_c = Clip(start=0.2, end=2.0, score=9.0, title="TestCancel", hook="", titulo_pantalla="", subtitulos_activo=False)
        cancel_ev = threading.Event()
        pipe_mock = SimpleNamespace(stop=cancel_ev, _proc_lock=threading.Lock(), subproceso_actual=None, pausado=False)
        spawned_cmds = []

        class _FakeProc:
            def __init__(self, cmd_arg, **kw):
                spawned_cmds.append(cmd_arg)
                self.pid = 99999
                self.returncode = None
                import io
                self.stderr = io.BytesIO(b"")
            def poll(self):
                cancel_ev.set()
                self.returncode = 1
                return 1
            def terminate(self):
                self.returncode = 1
            def kill(self):
                self.returncode = 1

        cfg_r = Config(work_dir=tmp)
        fake_hw = ["-c:v", "h264_nvenc", "-preset", "fast", "-pix_fmt", "yuv420p"]
        _orig_popen = editor.subprocess.Popen

        def _selective_popen(cmd_arg, *p_args, **kw):
            cmd_str = " ".join(str(a) for a in cmd_arg) if isinstance(cmd_arg, (list, tuple)) else str(cmd_arg)
            if "h264_nvenc" in cmd_str or "libx264" in cmd_str:
                return _FakeProc(cmd_arg, **kw)
            return _orig_popen(cmd_arg, *p_args, **kw)

        cancel_raised = False
        try:
            with patch.object(editor, "_codificador", return_value=fake_hw), \
                 patch.object(editor.subprocess, "Popen", side_effect=_selective_popen):
                editor.renderizar(vid_src, clip_c, {"segments": []}, tmp / "out_cancel", cfg_r, modo_encuadre="manual_crop", pipeline=pipe_mock)
        except RuntimeError as ex:
            cancel_raised = "cancelado" in str(ex).lower()
        assert cancel_raised, "editor.renderizar debe abortar con RuntimeError('Render cancelado')"
        assert len(spawned_cmds) == 1, f"Nunca debe reintentar fallback CPU tras cancelar (spawns={len(spawned_cmds)})"

        # 2) BridgeAPI: aislamiento por token + cancelar_render_manual + seleccionar_imagen_overlay
        ctrl_loc = Controller(_q.Queue())
        ctrl_loc.cfg = cfg_r
        api = _wa.BridgeAPI(ctrl_loc, lambda: None)
        assert callable(getattr(api, "seleccionar_imagen_overlay", None))
        tok_sim = threading.Event()
        _wa._RENDER_ACTIVE_TOKENS.add(tok_sim)
        try:
            res_c = api.cancelar_render_manual()
            assert res_c.get("ok") is True and tok_sim.is_set() is True, res_c
        finally:
            _wa._RENDER_ACTIVE_TOKENS.discard(tok_sim)
        st_m = api.estado_render_manual()
        assert st_m.get("ok") is True and st_m.get("en_curso") is False, st_m

        # 3) _aplicar_superposiciones_mp4 y _unir_clips_finales_mp4 reales con FFmpeg
        base_916 = tmp / "base_916.mp4"
        extra_916 = tmp / "extra_916.mp4"
        ff(["-f", "lavfi", "-i", "color=c=black:s=540x960:r=10:d=1.5", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1.5", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(base_916)])
        ff(["-f", "lavfi", "-i", "color=c=darkred:s=540x960:r=10:d=1.5", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1.5", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(extra_916)])
        ok_ov = _wa._aplicar_superposiciones_mp4(base_916, 1.5, [{"tipo": "texto", "texto": "Test", "x_pct": 50, "y_pct": 30, "color": "#ffffff"}])
        assert ok_ov is True and base_916.stat().st_size > 1000
        dur_antes = _wa.BridgeAPI._duracion_video(base_916)
        ok_jn = _wa._unir_clips_finales_mp4(base_916, [{"tipo": "biblioteca", "titulo": "Extra", "ruta": str(extra_916)}], vid_src, cfg_r)
        dur_desp = _wa.BridgeAPI._duracion_video(base_916)
        assert ok_jn is True and dur_desp >= dur_antes + 1.0, (ok_jn, dur_antes, dur_desp)

        # 4) Verificación HTML/CSS/JS: modal flotante TikTok, botones anti-bot modal URL, CapCut TikTok vertical, orden clips en vivo vs encuadres, fase_live & calibración webcam multi-rostro
        html_txt = Path("web/index.html").read_text(encoding="utf-8")
        css_txt = Path("web/style.css").read_text(encoding="utf-8")
        js_txt = Path("web/app.js").read_text(encoding="utf-8")
        assert 'id="modal-config-clip-tiktok"' in html_txt
        assert 'inspector-cards-grid' not in html_txt.split('id="carrete-clip-inspector"')[1][:900]
        assert html_txt.index('live-recent-clips-section') < html_txt.index('framing-guide-section')
        assert 'colapsarDrawerCapcut()' in html_txt and 'toggleExpandirCapcutPreview()' in html_txt
        assert 'Empezar' in html_txt and 'abrirYoutubeDesdeModalManual' in js_txt and 'cargarCookiesDesdeModalManual' in js_txt
        assert 'live-box-fase-' in js_txt and 'detenerSlotStream(' in js_txt
        assert 'flex-direction: column' in css_txt.split('.capcut-studio-main-body')[1][:140]
        assert 'z-index: 20050;' in css_txt.split('.capcut-studio-overlay')[1][:120]
        assert 'flex-wrap: wrap;' in css_txt.split('.clip-card-actions')[2][:120]
        assert 'abrirConfigClipTiktok(clip.id)' in js_txt.split('strip.addEventListener(\'click\'')[1][:160]
        assert 'style.css?v=67' in html_txt and 'app.js?v=67' in html_txt
        assert 'id="lacasa-manual-30m-bar"' in html_txt and 'id="modal-lacasa-aviso-sin-grabacion"' in html_txt and 'id="manual-cfg-es-lacasa"' in html_txt
        assert 'id="cfg-lacasa-chunk-mins"' in html_txt and 'id="cfg-lacasa-anti-cid"' in html_txt and 'id="cfg-lacasa-buffer-mins"' in html_txt
        assert 'abrirEditorManualDesdeLaCasa' in js_txt and 'alternarPregrabacionLaCasa' in js_txt and 'seleccionarRangoRecienteManual' in js_txt
        assert 'id="btn-lacasa-sync-drive"' in html_txt and 'id="btn-lacasa-drive-minicfg"' in html_txt and 'id="lacasa-drive-minicfg-popover"' in html_txt and 'id="cfg-lacasa-drive-auto"' in html_txt and 'id="cfg-lacasa-drive-borrar"' in html_txt and 'id="lacasa-drive-progress-card"' in html_txt and 'id="btn-ver-logs-app"' in html_txt and 'id="modal-logs-app"' in html_txt
        assert 'aplicarPermisosPerfilApp' in js_txt and 'subirLaCasaADriveWeb' in js_txt and 'guardarMiniConfigDriveLaCasa' in js_txt
        wa_txt = Path("web_app.py").read_text(encoding="utf-8")
        assert 'id="btn-generar-mas"' in html_txt and 'id="btn-reanalizar-vision"' not in html_txt
        assert 'id="cola-global-modo-directo"' in html_txt
        assert 'id="tk-ia-progress-pill"' in html_txt and 'presets.json' in wa_txt
        assert '".html", ".css", ".js"' in wa_txt and "no-store, no-cache, must-revalidate" in wa_txt
        for fn in ('abrirConfigClipTiktok', 'cerrarConfigClipTiktok', '_esperarBackendRenderLibre', 'colapsarDrawerCapcut', 'toggleExpandirCapcutPreview', 'unirClipAlActualTiktok', 'agregarSuperposicionTextoTiktok', 'agregarSuperposicionImagenTiktok'):
            assert f'function {fn}(' in js_txt, f"Falta {fn} en web/app.js"

        # 4b) Editor Manual: capa de transformación, carrete de 2 columnas,
        # inserción desde la línea blanca y sin controles de UI dentro del vídeo.
        assert 'id="ce-transform-layer"' in html_txt and 'id="ce-transform-box"' in html_txt
        assert 'id="ce-lane-col"' in html_txt and 'id="ce-snap-v"' in html_txt
        assert 'Sin subtítulos en este momento' not in js_txt
        assert 'const rango = _ceRangoInsercion(4);' in js_txt
        for fn in ('_ceActualizarCajaTransformacion', '_ceIniciarDragTransformacion',
                   '_ceRangoInsercion', 'ceSincronizarColumnaPistas',
                   'ceDuplicarElementoSeleccionado', '_ceSourceTimeARel'):
            assert f'function {fn}(' in js_txt, f"Falta {fn} en web/app.js"
        assert 'object-fit: cover' in css_txt and 'ce-lane-col-lbl' in css_txt

        # 4c) Flujo CapCut: preview sin play accidental, 3 estados del menú
        # inferior, subtítulos agrupados en frases y playhead por transform.
        assert 'id="ce-menu-ctx"' in html_txt and 'ceVolverRaizDesdeContextual()' in html_txt
        assert 'onclick="togglePlayPauseTiktok()"></video>' not in html_txt
        assert 'id="tk-tap-play-btn"' in html_txt and 'pointer-events: none' in css_txt
        assert "ph.style.transform = `translateX(${pxPlayhead.toFixed(1)}px)`" in js_txt
        assert 'const _ceAccionesContextuales' in js_txt
        for fn in ('ceMostrarBarraContextual', 'ceVolverRaizDesdeContextual',
                   'ceLimpiarSeleccionEditor', '_ceAgruparSubtitulosEnFrases',
                   'ceSeleccionarPreviewElemento', 'ceSeleccionarSubtituloPreview',
                   'ceAplicarFraseSubtitulo', 'ceSeleccionarOverlayPanel',
                   '_ceAudioSegmentos', '_ceMoverPlayheadPixeles'):
            assert f'function {fn}(' in js_txt, f"Falta {fn} en web/app.js"

        # 4d) Pulido del carrete: pistas neutras, hitboxes amplios, imán temporal,
        # zona segura, waveform, zoom visible y barra inferior espaciosa.
        assert 'id="ce-snap-time"' in html_txt and 'id="ce-safezone-overlay"' in html_txt
        assert 'id="ce-waveform-canvas"' in html_txt and 'id="ce-zoom-lbl"' in html_txt
        assert 'ceFitTimeline()' in html_txt and 'ceToggleSafeZone()' in html_txt
        assert 'ceIniciarScrubPlayhead(event)' in html_txt
        assert '#modal-config-clip-tiktok .ce-track-sticker {' in css_txt
        assert 'background: #0A0A0D !important;' in css_txt
        assert 'min-width: 78px;' in css_txt and 'height: 62px;' in css_txt
        assert 'padding: 14px 24px 18px;' in css_txt
        assert 'const CE_DRAG_THRESHOLD = 4;' in js_txt and 'const CE_SNAP_PX = 8;' in js_txt
        for fn in ('_ceSnapTiempo', '_ceMostrarGuiaSnap', '_ceOcultarGuiaSnap',
                   'ceZoomTimeline', 'ceFitTimeline', 'ceToggleSafeZone',
                   'ceIniciarScrubPlayhead', '_ceDibujarWaveformEditor'):
            assert f'function {fn}(' in js_txt, f"Falta {fn} en web/app.js"

        # 4e) Rediseño visual SOLO de la extracción manual (A/B): capa matte dark
        # con scope #manual-vista-editor, tarjetas en 3 filas y footer de una línea.
        assert 'MATTE DARK STUDIO' in css_txt
        assert '#manual-vista-editor .manual-clip-card {' in css_txt
        assert 'grid-template-columns: minmax(0, 1fr) auto !important;' in css_txt
        assert '#manual-vista-editor .clip-card-meta { display: contents !important; }' in css_txt
        assert '#manual-vista-editor .carrete-action-buttons > button:nth-child(5) > span::after { content: \'I\'; }' in css_txt
        assert '#manual-vista-editor .carrete-footer-shortcuts {' in css_txt
        assert 'body.in-project-editor #tab-manual.tab-view' in css_txt
        assert '#manual-vista-editor #btn-manual-playpause.btn-transport-play {' in css_txt

        # 4f) Fix layout/responsive: wrapper sidebar+main SIEMPRE horizontal,
        # barras compactas y footer sin leyenda de atajos.
        assert 'body.in-project-editor .app-layout {' in css_txt
        assert 'flex-direction: row !important;' in css_txt
        assert 'body.in-project-editor #app-main-content.main-content {' in css_txt
        assert 'body.in-project-editor .sidebar {' in css_txt
        assert '#manual-vista-editor .carrete-time-badges,' in css_txt
        assert 'display: contents !important;' in css_txt
        assert '#manual-vista-editor #manual-autosave-indicator { display: none !important; }' in css_txt
        assert '#manual-vista-editor .carrete-footer-shortcuts { display: none !important; }' in css_txt
        assert '@media (max-width: 1366px)' in css_txt

        # 4g) Editor flotante: Guardar/Renderizar separados, cambios pendientes y encuadres IA.
        assert 'id="tk-btn-save"' in html_txt and 'id="tk-btn-render-cta"' in html_txt
        assert '<span>Guardar</span>' in html_txt and '<span>Renderizar</span>' in html_txt
        assert 'Renderizar 9:16' not in html_txt.split('id="tk-btn-render-cta"')[1][:300]
        assert 'id="tk-unsaved-dot"' in html_txt
        assert 'id="btn-mode-hablante-ia"' in html_txt and 'id="btn-mode-podcast-2"' in html_txt
        assert 'value="charla">9:16 Hablante Activo (IA)' in html_txt
        assert 'value="split_2">2 Podcast' in html_txt
        assert 'id="hablante-controls-wrap"' in html_txt
        assert '#modal-config-clip-tiktok .ce-save-btn,' in css_txt
        assert 'gap: 10px;' in css_txt and 'align-items: center;' in css_txt
        assert 'background: #FE2C55;' in css_txt and 'background: #E02448;' in css_txt
        assert '.crop-mode-btn.span-2' in css_txt
        assert 'let hasUnsavedChanges = false;' in js_txt
        assert 'function _marcarCambiosSinGuardarTk()' in js_txt
        assert 'function _limpiarCambiosSinGuardarTk()' in js_txt
        assert 'async function guardarManualSinRenderizar()' in js_txt
        assert 'Guardado ✓' in js_txt
        assert 'async function cerrarConfigClipTiktok(silencioso = false, forzar = false)' in js_txt
        assert 'Guardar y salir' in js_txt and 'Salir sin guardar' in js_txt
        assert "respuesta === 'descartar'" in js_txt
        assert "['charla', 'Hablante Activo (IA)'], ['split_2', '2 Podcast']" in js_txt
        assert 'if (clip.encuadre_ia) payload.encuadre_ia = clip.encuadre_ia;' in js_txt
        assert 'setattr(clip, "encuadre_ia", datos["encuadre_ia"])' in wa_txt

        # 4h) Hablante Activo (IA): keyframes reales compartidos por preview y render.
        ed_txt = Path("editor.py").read_text(encoding="utf-8")
        assert 'sensible_charla: bool = False' in ed_txt
        assert 'def analizar_encuadre_ia_manual(' in ed_txt
        assert 'def analizar_encuadre_ia_manual(self, datos: dict)' in wa_txt
        assert 'encuadre IA recalculado antes de renderizar' in wa_txt
        assert 'clip.encuadre_ia' in ed_txt and 'usando %d keyframes IA guardados' in ed_txt
        assert 'function _solicitarAnalisisEncuadreIA(' in js_txt
        assert 'function _ceCropXActivo(' in js_txt
        assert 'sx = (vw - sw) * _ceCropXActivo(c, vid);' in js_txt
        assert 'function _tkKeyframeXEnTiempo(' in js_txt
        assert 'function onCambioSelectModoEncuadre(val)' in js_txt
        assert "_aplicarEncuadreIAEnClip(val, manualClip)" in js_txt
        assert 'yaAnalizado' in js_txt and 'relevo(s) de hablante detectado(s)' in js_txt

        # 4i) 2 Podcast IA: cajas 9:8 compartidas por preview y render (sin estirar al hablante).
        assert 'def _caja_split_9a8(' in ed_txt and 'escena["cajas_ia"]' in ed_txt
        assert 'force_original_aspect_ratio=increase:flags=lanczos,crop=1080:960' in ed_txt
        assert 'function _ceCajasPodcastIA(' in js_txt and '_ceCajasPodcastIA(_tkClipActivo(), vw, vh)' in js_txt
        assert "c.modo_encuadre === 'split_2'" in js_txt

        # 4j) Seguimiento del hablante en 9:16 (charla + auto) compartido por preview y render.
        assert 'sensible_charla = (not es_gaming)' in ed_txt
        assert 'modo_pref in ("auto", "dinamico", "charla")' in ed_txt
        assert 'ia.get("modo") in ("charla", "auto")' in ed_txt
        assert 'modo_clip in ("charla", "auto")' in ed_txt
        assert 'if ia.get("modo") == "auto":' in ed_txt
        assert 'modo_clip = "charla"' in ed_txt
        assert 'if modo_encuadre in ("charla", "auto", "split_2"):' in wa_txt
        assert "modoC !== 'charla' && modoC !== 'auto'" in js_txt
        assert 'const modoC = (c && c.modo_encuadre) || _manualModoEncuadre;' in js_txt
        assert "_manualModoEncuadre === 'charla' || _manualModoEncuadre === 'auto'" in js_txt
        assert '_ceCropXActivo(_tkClipActivo(), vid)' in js_txt
        assert "modo === 'charla' || modo === 'auto' || modo === 'split_2'" in js_txt
        assert 'const cropXActivo = (c.modo_encuadre === \'charla\' || c.modo_encuadre === \'auto\')' in js_txt
        # Regresión: el selector de encuadre DEBE analizar 'auto' (antes lo excluía y
        # borraba los keyframes, dejando un 9:16 manual sin seguimiento).
        assert "val === 'charla' || val === 'auto' || val === 'split_2'" in js_txt
        assert 'function _aplicarEncuadreIAEnClip(modo, clipObjetivo)' in js_txt
        assert "modo === 'auto') headerLabel.textContent = 'AUTO IA (HABLANTE)'" in js_txt
        # Regresión real detectada con el vídeo del usuario: `or` con un parche
        # de boca (array NumPy) lanzaba ValueError y abortaba el análisis IA,
        # dejando el 9:16 sin keyframes. Debe compararse contra None explícitamente.
        assert 'parches_boca_prev.get(clave_slot - 1) or' not in ed_txt
        assert 'prev_p = parches_boca_prev.get(clave_slot - 1)' in ed_txt
        assert 'if prev_p is None:\n                            prev_p = parches_boca_prev.get(clave_slot + 1)' in ed_txt
        # Regresión real detectada en el log del usuario: los análisis terminaban OK
        # (98 keyframes) pero se descartaban porque un contador global (`req`) los
        # invalidaba al analizar varios clips seguidos. Debe haber un token por
        # clip+modo y persistirse aunque el editor flotante esté abierto.
        assert '_tkAnalisisIAReq' not in js_txt
        assert 'const _tkAnalisisIAEnCurso = new Map()' in js_txt
        assert 'if (_tkAnalisisIAEnCurso.get(clave) !== token) return;' in js_txt
        assert 'if (_tkAnalisisIAEnCurso.has(_tkClaveAnalisisIA(c, modo))) return;' in js_txt
        assert 'await _guardarProyectoManualActualBase(true);' in js_txt

        # 4k) Menú contextual del carrete y del editor flotante (acciones típicas de editor).
        for _ctx_id in ('ctx-btn-clip-editar', 'ctx-btn-clip-duplicar', 'ctx-btn-clip-dividir',
                        'ctx-btn-clip-copiar', 'ctx-btn-clip-pegar', 'ctx-btn-clip-eliminar',
                        'ctx-btn-clip-deshacer', 'ctx-btn-clip-rehacer'):
            assert f'id="{_ctx_id}"' in html_txt, f"Falta {_ctx_id} en el menú contextual"
        assert '.ctx-item.ctx-peligro' in css_txt
        for _ctx_fn in ('_ctxDetectarZona', '_ctxClipObjetivo'):
            assert f'function {_ctx_fn}(' in js_txt
        assert 'let ctxClipPortapapeles = null;' in js_txt
        for _ctx_acc in ('clip_editar', 'clip_duplicar', 'clip_dividir', 'clip_copiar',
                         'clip_pegar', 'clip_eliminar', 'clip_deshacer', 'clip_rehacer'):
            assert f"accion === '{_ctx_acc}'" in js_txt, f"Falta acción {_ctx_acc}"
        assert "strip.dataset.clipId = clip.id;" in js_txt and "card.dataset.clipId = clip.id;" in js_txt

        # 5) Calibración 2+ personas en cámara del streamer (webcam ancha sin cortar al compañero) + telemetría/score en directos
        vid_2cam = _mk_vid_r(tmp / "cam_2p.mp4", dur=3.5)
        with patch.object(editor, "_crear_detector", return_value=lambda fr: [(0.11, 0.28, 0.055), (0.25, 0.29, 0.055)]):
            _, esc_2p = editor.analizar_escena(vid_2cam, 0.0, 3.0, 1280, 720, 404, paso=0.75, forzar_gaming=True)
        assert esc_2p.get("es_cam_esquina") is True, esc_2p
        assert float(esc_2p.get("cam_span_x") or 0.0) > 0.20, esc_2p
        assert esc_2p.get("n_dos", 0) == 0, esc_2p
        fg_2p = editor._filtro_streamer_pro_segmento("0:v", "outv", esc_2p, 1280, 720)
        import re as _re_w
        m_cw = _re_w.search(r"\[v_cam_outv\]crop=(\d+):", fg_2p)
        assert m_cw and int(m_cw.group(1)) >= int(1280 * 0.28), (m_cw.group(1) if m_cw else fg_2p)

        with patch.object(editor, "_crear_detector", return_value=lambda fr: [(0.20, 0.30, 0.08), (0.70, 0.30, 0.08)]):
            _clip_ia = type("C", (), {"start": 0.0, "end": 3.0})()
            ia_res = editor.analizar_encuadre_ia_manual(vid_2cam, _clip_ia, paso=0.75)
        assert len(ia_res["keyframes"]) >= 2 and ia_res["keyframes"][0][0] == 0.0
        assert len(ia_res["cajas"]) == 2 and ia_res["n_keyframes"] == len(ia_res["keyframes"])
        c0, c1 = ia_res["cajas"][0], ia_res["cajas"][1]
        for _c in (c0, c1):
            _ratio = (_c["w"] * 1280) / (_c["h"] * 720)
            assert abs(_ratio - 9 / 8) < 0.03, (_c, _ratio)
            assert 0 <= _c["x"] <= 1 and 0 <= _c["y"] <= 1
            assert _c["x"] + _c["w"] <= 1.001 and _c["y"] + _c["h"] <= 1.001
        _grafo_ia = editor._filtro_split_segmento("0:v", "outv", {"cajas_ia": [c0, c1]}, 1280, 720)
        assert "force_original_aspect_ratio=increase" in _grafo_ia and "crop=1080:960" in _grafo_ia

        import live_stream_manager as _lsm2
        s_live2 = _lsm2.LiveStreamSession("https://twitch.tv/illojuan", {"modo_directo": "general"}, tmp, cfg_r)
        st_l2 = s_live2.get_estado()
        assert "fase_live" in st_l2 and "en_proceso_live" in st_l2, st_l2

        class _MockRespLow:
            status_code = 200
            def raise_for_status(self): pass
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps({"clips": [
                    {"start": 1.0, "end": 22.0, "score": 5.2, "title": "Malo", "hook": "", "screen_title": "X", "description": "d"},
                    {"start": 25.0, "end": 48.0, "score": 8.4, "title": "Bueno", "hook": "H", "screen_title": "Y", "description": "d"},
                ]})}]}}]}

        import requests as _req
        s_live2.cfg.gemini_api_key = "AIzaDummyKey_0000000000000000000000000"
        with patch.object(_req, "post", return_value=_MockRespLow()):
            ok_g, clips_g = s_live2._llamar_gemini_live([{"start": 0.0, "end": 50.0, "text": "a " * 30}], 60.0)
        assert ok_g is True and [c.title for c in clips_g] == ["Bueno"], [c.title for c in clips_g]
    t_tiktok_modal_y_cancelacion_render()

    @caso("v0.4.5: Gemini Vision por collages 4x3, separación STREAMER/JUEGO y clips sin diálogo")
    def t_vision_collages_y_streamer_vs_juego():
        import base64
        import cv2
        import numpy as np
        import subprocess
        import analyzer
        import audio_energy
        import vision_analyzer
        from unittest.mock import patch

        # 1. Crear vídeo sintético de 14s (0-7s boca activa en esquina + cambio visual, 7-14s boca quieta)
        vid_vis = tmp / "vision_test.mp4"
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        raw_avi = tmp / "vision_raw.avi"
        vw = cv2.VideoWriter(str(raw_avi), fourcc, 10.0, (640, 360))
        for f_i in range(140):
            img = np.zeros((360, 640, 3), dtype=np.uint8)
            if f_i < 70:
                img[:, :] = (40, 80, 180) if (f_i // 10) % 2 == 0 else (30, 160, 60)
                # Facecam esquina (cx~0.14, cy~0.194, cw~0.156): boca alternando blanco/negro (activo)
                cv2.rectangle(img, (40, 20), (140, 120), (200, 180, 170), -1)
                if f_i % 2 == 0:
                    cv2.rectangle(img, (65, 85), (115, 112), (10, 10, 10), -1)
                else:
                    cv2.rectangle(img, (65, 85), (115, 112), (250, 250, 250), -1)
            else:
                img[:, :] = (60, 60, 70)
                # Boca completamente estática (ej. diálogo de NPC/juego)
                cv2.rectangle(img, (40, 20), (140, 120), (200, 180, 170), -1)
                cv2.rectangle(img, (65, 85), (115, 112), (90, 90, 90), -1)
            vw.write(img)
        vw.release()
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(raw_avi), "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
             "-t", "14", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(vid_vis)],
            check=True,
        )

        # 2. Extracción de frames + collage 4x3 con timestamps
        frames_vis = vision_analyzer.extraer_frames_rango(vid_vis, 0.0, 14.0, n_frames=12)
        assert len(frames_vis) >= 6, f"Frames insuficientes: {len(frames_vis)}"
        collage = vision_analyzer.construir_collage_gemini(frames_vis, titulo_hdr="PRUEBA VISION")
        assert collage and collage["inlineData"]["mimeType"] == "image/jpeg"
        raw_jpg = base64.b64decode(collage["inlineData"]["data"])
        dec_img = cv2.imdecode(np.frombuffer(raw_jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert dec_img is not None and dec_img.shape[0] > 300 and dec_img.shape[1] >= 900

        # 3. detectar_cortes_ventana funciona sin NameError (import re)
        cortes = audio_energy.detectar_cortes_ventana(vid_vis, 0.0, 14.0, umbral=0.25)
        assert isinstance(cortes, list)

        # 4. Separación STREAMER vs JUEGO usando actividad labial en facecam
        segs_spk = [
            {"start": 0.5, "end": 2.5, "text": "Qué locura acaba de pasar"},
            {"start": 3.5, "end": 5.5, "text": "Mira esa jugada"},
            {"start": 8.0, "end": 10.5, "text": "Warning incoming mission objective"},
            {"start": 11.0, "end": 13.2, "text": "Proceed to the extraction point"},
        ]
        segs_tag, spk_info = vision_analyzer.etiquetar_hablante_segmentos(
            segs_spk, video_path=vid_vis, a=0.0, b=14.0,
            facecam_box={"cx": 0.14, "cy": 0.194, "cw": 0.156},
        )
        assert spk_info["streamer"] >= 1 and spk_info["juego"] >= 1, (spk_info, segs_tag)
        assert segs_tag[0].get("spk") == "STREAMER" and segs_tag[-1].get("spk") == "JUEGO", segs_tag

        # 5. _ventanas conserva tramos silenciosos y _ajustar_buen_comienzo_y_fin no arrastra clips mudos
        cfg_v = Config()
        cfg_v.analisis_ventana_min = 5
        tr_sil = {"duration": 900.0, "segments": [{"start": 10.0, "end": 14.0, "text": "Inicio corto"}]}
        vents = analyzer._ventanas(tr_sil, cfg_v)
        assert len(vents) == 3, f"Debió conservar las 3 ventanas (incl. mudas): {len(vents)}"

        ini_mudo, fin_mudo = analyzer._ajustar_buen_comienzo_y_fin(
            180.0, 215.0, tr_sil["segments"], [{"s": 10.0, "e": 14.0, "w": "Inicio"}],
            [10.0], [14.0], [10.0], [14.0], 60.0, 900.0,
        )
        assert 179.0 <= ini_mudo <= 180.5 and 214.5 <= fin_mudo <= 216.0, (ini_mudo, fin_mudo)

        # 6. analyzer.analizar envía inlineData (collage) a Gemini incluso en vídeo con poco/cero texto
        cfg_v.gemini_api_key = "AIzaDummyVision_0000000000000000000000"
        cfg_v.min_score = 7.0
        cfg_v.clip_min_s = 10
        cfg_v.clip_max_s = 35
        capturados = []

        class _FakeVisResp:
            ok = True
            status_code = 200
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps({"clips": [{
                    "start": 1.0, "end": 12.5, "score": 8.9, "title": "Jugada épica sin hablar",
                    "hook": "REACCIÓN VISUAL", "screen_title": "CLUTCH EN VIVO",
                    "description": "Se ve la acción directa en pantalla. ¿Qué opinas?",
                    "category": "general", "hashtags": ["#gaming"],
                }]})}]}}]}

        def _fake_post(url, json=None, **kw):
            capturados.append(json)
            return _FakeVisResp()

        with patch.object(analyzer.requests, "post", side_effect=_fake_post):
            clips_vis = analyzer.analizar(
                {"duration": 14.0, "language": "es", "segments": []},
                cfg_v, video_path=vid_vis,
            )
        assert capturados, "No se llamó a Gemini con el tramo sin diálogo"
        parts_env = capturados[0]["contents"][0]["parts"]
        assert any("inlineData" in p for p in parts_env), f"No adjuntó collage visual: {parts_env}"
        assert len(clips_vis) == 1 and clips_vis[0].title == "Jugada épica sin hablar", clips_vis

        # 7. Refuerzos v0.4.5: subdivisión de mega-segmentos, perfil automático y collage PiP CAM
        mega_seg = [{
            "start": 0.0, "end": 30.0,
            "text": "Primera frase del juego. Segunda frase del streamer!",
            "words": [
                {"w": "Primera", "s": 0.0, "e": 0.5},
                {"w": "frase", "s": 0.6, "e": 1.0},
                {"w": "del", "s": 1.1, "e": 1.4},
                {"w": "juego.", "s": 1.5, "e": 2.0},
                {"w": "Segunda", "s": 15.0, "e": 15.6},
                {"w": "frase", "s": 15.7, "e": 16.1},
                {"w": "del", "s": 16.2, "e": 16.5},
                {"w": "streamer!", "s": 16.6, "e": 17.2},
            ],
        }]
        norm_s = vision_analyzer.normalizar_segmentos_transcript(mega_seg, max_dur_s=12.0)
        assert len(norm_s) == 2 and norm_s[1]["start"] >= 14.5, norm_s

        assert analyzer._detectar_perfil_streamer({"duration": 600.0, "segments": [{"start": 10.0, "end": 15.0, "text": "Hola que tal"}]}) == "gameplay_callado"
        assert analyzer._detectar_perfil_streamer({"duration": 60.0, "segments": [{"start": 0.0, "end": 55.0, "text": "palabra " * 120}]}) == "charla_intensa"

        fr_hi = vision_analyzer.extraer_frames_rango(vid_vis, 0.0, 14.0, n_frames=6, ancho=640, alto=360)
        col_pip = vision_analyzer.construir_collage_gemini(fr_hi, facecam_box={"cx": 0.14, "cy": 0.194, "cw": 0.036})
        assert col_pip and col_pip["inlineData"]["mimeType"] == "image/jpeg"

        # 8. Pasada 2 (Juez Multimodal MP4): aprueba lo real, afina título/bordes y bloquea rescate de rechazos
        micro = vision_analyzer.extraer_micro_clip_gemini(vid_vis, 0.0, 12.0)
        assert micro and micro["inlineData"]["mimeType"] == "video/mp4"
        assert len(base64.b64decode(micro["inlineData"]["data"])) > 1000

        def _fake_juez(url, json=None, **kw):
            parts_j = json["contents"][0]["parts"]
            assert any(p.get("inlineData", {}).get("mimeType") in ("video/mp4", "image/jpeg") for p in parts_j)
            prompt_txt = next(p["text"] for p in parts_j if "text" in p)
            es_bueno = "Real" in prompt_txt
            class _RJ:
                ok = True
                status_code = 200
                def json(self_r):
                    import json as _jj
                    if es_bueno:
                        return {"candidates": [{"content": {"parts": [{"text": _jj.dumps({
                            "aprobar": True, "score": 9.1, "start_rel": 1.0, "end_rel": 11.5,
                            "title": "Reacción real verificada en vídeo", "description": "Verificado en audio y video. ¿Opinas?",
                        })}]}}]}
                    return {"candidates": [{"content": {"parts": [{"text": _jj.dumps({
                        "aprobar": False, "score": 3.5, "title": "NPC hablando", "description": "Relleno del juego", "reason": "Solo NPC",
                    })}]}}]}
            return _RJ()

        cfg_j = Config()
        cfg_j.gemini_api_key = "AIzaDummyJudge_00000000000000000000000"
        cfg_j.clip_min_s = 8
        cfg_j.clip_max_s = 35
        cfg_j.min_score = 7.0
        cfg_j.min_clips_garantizados = 3
        crudos_j = [
            {"start": 1.0, "end": 12.0, "score": 8.5, "title": "Momento Real", "description": "d"},
            {"start": 1.0, "end": 12.0, "score": 8.0, "title": "Relleno NPC", "description": "d"},  # solapa, probamos sin solape:
        ]
        crudos_j[1] = {"start": 3.0, "end": 13.5, "score": 8.2, "title": "Relleno NPC", "description": "d"}
        crudos_j[0] = {"start": 0.5, "end": 11.0, "score": 8.5, "title": "Momento Real", "description": "d"}
        # Separados >=15s en duración simulada para el Juez:
        vid_juez = tmp / "vision_38s.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-stream_loop", "2", "-i", str(vid_vis), "-t", "38", "-c", "copy", str(vid_juez)],
            check=True,
        )
        meta_j = {}
        with patch.object(analyzer.requests, "post", side_effect=_fake_juez):
            crudos_post = analyzer._juez_multimodal_clips(
                [
                    {"start": 0.5, "end": 11.5, "score": 8.5, "title": "Momento Real", "description": "d"},
                    {"start": 25.0, "end": 36.0, "score": 8.2, "title": "Relleno NPC", "description": "d"},
                ],
                vid_juez, {"duration": 38.0, "language": "es", "segments": []}, cfg_j, ["gemini-3.8-flash"], meta_resultado=meta_j
            )
        assert meta_j.get("_juez_ejecutado") is True
        assert crudos_post[0]["title"] == "Reacción real verificada en vídeo" and crudos_post[1].get("_rechazado_juez") is True
        elegidos_j = analyzer._refinar(crudos_post, {"duration": 38.0, "segments": []}, cfg_j, meta_resultado=meta_j)
        assert len(elegidos_j) == 1 and elegidos_j[0].title == "Reacción real verificada en vídeo", elegidos_j
    t_vision_collages_y_streamer_vs_juego()

    @caso("Herramientas universales: anti-alucinación Whisper, migración modelo, split_50_50 HUD, dedup semántica, nichos, presets y re-análisis visual")
    def t_herramientas_universales_calidad():
        import os
        import subprocess
        import transcriber
        import editor
        import analyzer
        import web_app
        from unittest.mock import patch

        # 1) Anti-alucinación Whisper (créditos fantasma, bucles y tags de música)
        assert transcriber._es_alucinacion_whisper("Subtítulos realizados por la comunidad de Amara.org") is True
        assert transcriber._es_alucinacion_whisper("♪ [Música] ♪") is True
        assert transcriber._es_alucinacion_whisper("si si si si si si si") is True
        assert transcriber._es_alucinacion_whisper("eso estuvo brutal hermano vamos") is False

        # 2) Migración automática de modelos Gemini obsoletos y defaults de calidad (aislado de .env local)
        c_mig = Config(gemini_model="gemini-2.5-flash")
        assert c_mig.gemini_model == "gemini-3.8-flash", c_mig.gemini_model
        with patch.dict(os.environ, {}, clear=True):
            c_def = Config()
            assert c_def.min_score == 7.5 and c_def.min_clips_garantizados == 1 and c_def.max_clips == 6 and c_def.limite_diario_clips == 250, (
                c_def.min_score, c_def.min_clips_garantizados, c_def.max_clips, c_def.limite_diario_clips
            )

        # 3) HUD split_50_50 posicionado arriba (y=120) y filtro cinematic sin deformar aspecto
        ass_split = tmp / "hud_split50.ass"
        editor.generar_ass(
            [{"word": "hola", "start": 0.5, "end": 1.0}], 0.0, 10.0, ass_split,
            titulo="PRUEBA SPLIT", cfg=Config(), split=True, split_50_50=True,
        )
        txt_ass = ass_split.read_text(encoding="utf-8")
        assert ",8,70,70,120,1" in txt_ass, txt_ass
        filt_cin = editor._filtro_cinematic_segmento(320, 240)
        assert "force_original_aspect_ratio=decrease" in filt_cin and "overlay=(W-w)/2:(H-h)/2" in filt_cin, filt_cin

        # 4) Nuevos nichos (deportes, irl, educativo, musica) e inferencia automática desde contexto
        cfg_n = Config(modo_directo="general", contexto="Resumen Champions League golazo final")
        inst_dep = analyzer._instrucciones(cfg_n, transcript_lang="es")
        assert "DEPORTES / FÚTBOL" in inst_dep
        for n_id, kw in (("irl", "IRL / VLOGS"), ("educativo", "EDUCATIVO / DOCUMENTAL"), ("musica", "MÚSICA / FREESTYLE")):
            cfg_k = Config(modo_directo=n_id, contexto="")
            assert kw in analyzer._instrucciones(cfg_k, transcript_lang="es"), n_id

        # 5) Deduplicación semántica dentro de 90s aunque no se solapen en segundos
        cfg_dedup = Config(min_score=7.0, min_clips_garantizados=0, max_clips=5, clip_min_s=10, clip_max_s=60)
        tr_d = {"duration": 200.0, "segments": []}
        cr_d = [
            {"start": 5.0, "end": 22.0, "score": 9.1, "title": "La caída épica en directo", "hook": "No te lo vas a creer"},
            {"start": 45.0, "end": 62.0, "score": 8.4, "title": "La caída épica en directo!", "hook": "No te lo vas a creer"},
            {"start": 140.0, "end": 160.0, "score": 8.2, "title": "Confesión inesperada del invitado", "hook": "Esto cambió todo"},
        ]
        eleg_d = analyzer._refinar(cr_d, tr_d, cfg_dedup)
        assert len(eleg_d) == 2 and round(eleg_d[0].start) == 5 and round(eleg_d[1].start) == 140, eleg_d

        # 6) Presets guardados en work_dir + obtener_recomendaciones_ia con vídeo mudo con cortes visuales
        vid_mudo = tmp / "mudo_cortes.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x180:r=10:d=12",
            "-f", "lavfi", "-i", "color=c=white:s=320x180:r=10:d=12",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", str(vid_mudo)
        ], check=True)
        api_h = web_app.BridgeAPI.__new__(web_app.BridgeAPI)
        api_h._win = None
        api_h._ctrl = SimpleNamespace(cfg=Config(work_dir=tmp / "wd_test"), bib=None)
        api_h._ctrl.cfg.work_dir.mkdir(parents=True, exist_ok=True)
        gp_res = api_h.guardar_preset("mi_test", {"min_score": 7.8})
        assert gp_res.get("ok") and (api_h._ctrl.cfg.work_dir / "presets.json").is_file()
        rec_res = api_h.obtener_recomendaciones_ia({"video_path": str(vid_mudo), "duracion": 24.0, "tipo": "deportes"})
        assert rec_res.get("ok") and rec_res.get("total", 0) >= 1
        assert any(r.get("tipo") in ("corte_escena", "accion_visual") for r in rec_res["recomendaciones"]), rec_res

        # 7) generar_mas_clips limpia analisis_checkpoint.json antiguo e invoca iniciar(mas_clips=True) con exploración multi-variante
        cp_dir = api_h._ctrl.cfg.work_dir / "cache" / "vid_fx"
        cp_dir.mkdir(parents=True, exist_ok=True)
        cp_f = cp_dir / "analisis_checkpoint.json"
        cp_f.write_text('{"old": []}', encoding="utf-8")
        llamadas = []
        api_h._ctrl.iniciar = lambda url, mas_clips=False, opciones=None, slot_id=None: (llamadas.append((url, mas_clips, slot_id)) or True)
        api_h._ctrl.bib = SimpleNamespace(
            videos_con_clips=lambda: [{"id": "vid_fx", "url": "https://twitch.tv/videos/123"}],
            _leer=lambda: {"videos": {}},
        )
        with patch.object(api_h, "_error_si_update_obligatorio", return_value=None), \
             patch.object(api_h, "_validar_gemini_para_ia", return_value=(True, "")):
            r_mas = api_h.generar_mas_clips("vid_fx", slot_id=1)
        assert r_mas.get("ok") is True and not cp_f.exists()
        assert llamadas == [("https://twitch.tv/videos/123", True, 1)], llamadas
        inst_vars = analyzer._instrucciones(
            Config(), clips_existentes=[{"start": 10, "end": 40, "title": "Clip previo"}], transcript_lang="es"
        )
        assert "TODAS LAS VARIANTES DE CALIDAD" in inst_vars
    t_herramientas_universales_calidad()

    @caso("Comportamiento real 9:16 manual: aislamiento gaming global, movimiento real del crop, caché disco ±1.5s y 3 análisis JS concurrentes")
    def t_comportamiento_real_encuadre_ia_manual():
        import json
        import numpy as np
        import subprocess
        import cv2
        import editor
        from analyzer import Clip
        from unittest.mock import patch

        # 1) Vídeo mitad izquierda ROJA, mitad derecha AZUL para verificar desplazamiento real del crop en render
        vid_rb = tmp / "rojo_azul_4s.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=red:s=320x360:r=10:d=4",
            "-f", "lavfi", "-i", "color=c=blue:s=320x360:r=10:d=4",
            "-filter_complex", "[0:v][1:v]hstack=inputs=2[v]",
            "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", str(vid_rb)
        ], check=True)

        # Config global en gaming NO debe impedir encuadre_ia cuando el clip manual pide charla
        cfg_g = Config(work_dir=tmp / "wd_ia_real", modo_directo="gaming", modo_encuadre="gamer")
        cfg_g.work_dir.mkdir(parents=True, exist_ok=True)
        out_ia = tmp / "out_ia_real"
        out_ia.mkdir(parents=True, exist_ok=True)
        clip_m = Clip(
            start=0.0, end=4.0, score=9.0, title="Test Crop Move", hook="",
            id="ia_mov01", modo_encuadre="charla", subtitulos_activo=False,
        )
        setattr(clip_m, "mostrar_titulo_pantalla", False)
        setattr(clip_m, "encuadre_ia", {
            "modo": "charla",
            "keyframes": [[0.0, 0.0], [1.6, 0.0], [2.4, 436.0], [4.0, 436.0]],
            "cajas": [{"x": 0.0, "y": 0.1, "w": 0.4, "h": 0.8}, {"x": 0.6, "y": 0.1, "w": 0.4, "h": 0.8}],
        })
        mp4_out = editor.renderizar(vid_rb, clip_m, {"segments": []}, out_ia, cfg_g, modo_encuadre="charla")
        assert mp4_out.is_file() and mp4_out.stat().st_size > 2000

        cap = cv2.VideoCapture(str(mp4_out))
        try:
            cap.set(cv2.CAP_PROP_POS_MSEC, 500)
            ok0, f0 = cap.read()
            cap.set(cv2.CAP_PROP_POS_MSEC, 3500)
            ok1, f1 = cap.read()
            assert ok0 and ok1
            # BGR en OpenCV: t=0.5s debe ser dominante ROJO (ch 2 >> ch 0); t=3.5s debe ser AZUL (ch 0 >> ch 2)
            assert float(f0[:, :, 2].mean()) > float(f0[:, :, 0].mean()) + 50, f0.mean(axis=(0, 1))
            assert float(f1[:, :, 0].mean()) > float(f1[:, :, 2].mean()) + 50, f1.mean(axis=(0, 1))
        finally:
            cap.release()

        # 2) Caché en disco de analizar_encuadre_ia_manual (reutiliza si cambia +-0.4s)
        cache_ia = tmp / "cache_ia_manual"
        c_p1 = SimpleNamespace(id="c_cache", start=0.2, end=3.8, duration=3.6)
        c_p2 = SimpleNamespace(id="c_cache", start=0.6, end=3.4, duration=2.8)
        with patch.object(editor, "analizar_escena", wraps=editor.analizar_escena) as spy_esc:
            r1 = editor.analizar_encuadre_ia_manual(vid_rb, c_p1, cache_dir=cache_ia)
            r2 = editor.analizar_encuadre_ia_manual(vid_rb, c_p2, cache_dir=cache_ia)
        assert spy_esc.call_count == 1, f"Se esperaba 1 cálculo real y 1 hit caché, hubo {spy_esc.call_count}"
        assert r1["n_keyframes"] >= 2 and r2.get("desde_cache") is True and r2["duracion"] == 2.8

        # 3) Simulación real en Node.js con 3 análisis concurrentes desordenados + auto-reparación de atascados
        js_src = Path("web/app.js").read_text(encoding="utf-8")
        idx_ini = js_src.index("const _tkAnalisisIAEnCurso = new Map();")
        idx_fin = js_src.index("window._solicitarAnalisisEncuadreIA = _solicitarAnalisisEncuadreIA;")
        bloque_js = js_src[idx_ini:idx_fin]
        test_js = f"""
const assert = require('assert');
const _elementos = {{}};
const document = {{
  getElementById: (id) => {{
    if (!_elementos[id]) _elementos[id] = {{ style: {{}}, querySelector: () => ({{ textContent: '' }}) }};
    return _elementos[id];
  }}
}};
let _manualVideoData = {{ ruta: 'C:/fake/video.mp4' }};
let _manualProyectoActual = null;
let _guardados = 0;
async function _guardarProyectoManualActualBase() {{ _guardados++; }}
function refrescarPreviewVisualTiktok() {{}}
function mostrarToast() {{}}
let _manualClipsProyecto = [
  {{ id: 'c1', start: 0, end: 20, modo_encuadre: 'charla' }},
  {{ id: 'c2', start: 25, end: 50, modo_encuadre: 'charla' }},
  {{ id: 'c3', start: 55, end: 80, modo_encuadre: 'charla' }},
  {{ id: 'c_roto', start: 85, end: 110, modo_encuadre: 'charla', encuadre_ia: {{ modo: 'charla', keyframes: [], analizando: true }} }},
];
function _tkClipActivo() {{ return _manualClipsProyecto[0]; }}
const window = {{
  pywebview: {{
    api: {{
      analizar_encuadre_ia_manual: ({{ clip_id }}) => new Promise((resolve) => {{
        const delays = {{ c3: 15, c1: 45, c2: 25 }};
        setTimeout(() => resolve({{
          ok: true,
          keyframes: [[0, Number(clip_id.slice(1)) * 100], [10, Number(clip_id.slice(1)) * 100 + 50]],
          cajas: [{{ x: 0.1, y: 0.1, w: 0.3, h: 0.6 }}, {{ x: 0.6, y: 0.1, w: 0.3, h: 0.6 }}],
          src_w: 1920, src_h: 1080, crop_w: 606, duracion: 20
        }}), delays[clip_id] || 10);
      }})
    }}
  }}
}};
{bloque_js}
(async () => {{
  const rotos = _repararEncuadresIAAtascados(_manualClipsProyecto);
  assert.strictEqual(rotos.length, 1);
  assert.strictEqual(rotos[0].id, 'c_roto');
  assert.strictEqual(rotos[0].encuadre_ia.analizando, false);
  await Promise.all([
    _solicitarAnalisisEncuadreIA(_manualClipsProyecto[0], 'charla'),
    _solicitarAnalisisEncuadreIA(_manualClipsProyecto[1], 'charla'),
    _solicitarAnalisisEncuadreIA(_manualClipsProyecto[2], 'charla'),
  ]);
  for (let i = 0; i < 3; i++) {{
    const cl = _manualClipsProyecto[i];
    assert(cl.encuadre_ia && cl.encuadre_ia.keyframes.length === 2, 'Faltan keyframes en ' + cl.id);
    assert.strictEqual(cl.encuadre_ia.keyframes[0][1], (i + 1) * 100);
  }}
  assert.strictEqual(_guardados, 3);
  assert.strictEqual(_tkAnalisisIAEnCurso.size, 0);
  console.log('NODE_CONCURRENT_IA_OK');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        res_node = subprocess.run(["node", "-e", test_js], capture_output=True, text=True, check=True)
        assert "NODE_CONCURRENT_IA_OK" in res_node.stdout, res_node.stdout
    t_comportamiento_real_encuadre_ia_manual()

    @caso("Sincronía A/V 0-delay (PTS), karaoke anti-estiramiento, recorte de intro muerta y penalización sin Juez")
    def t_calidad_sync_y_juez_estricto():
        import json
        import numpy as np
        import subprocess
        import correccion
        import editor
        import analyzer
        from analyzer import Clip
        from unittest.mock import patch

        # 1) Render real desde t=4.2s comprobando con ffprobe que video y audio arrancan sincronizados en PTS (~0.00s)
        vid_long = tmp / "sync_src.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=navy:s=640x360:r=24:d=9",
            "-f", "lavfi", "-i", "sine=f=440:r=44100:d=9",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "120",
            "-c:a", "aac", str(vid_long),
        ], check=True)
        out_sync = tmp / "out_sync"
        out_sync.mkdir(parents=True, exist_ok=True)
        c_sync = Clip(start=4.2, end=7.5, score=9.0, title="Sync", id="sync_01", modo_encuadre="centrado", subtitulos_activo=False)
        mp4_sync = editor.renderizar(vid_long, c_sync, {"segments": []}, out_sync, Config(work_dir=tmp / "wd_sync"), modo_encuadre="centrado")
        probe_s = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "json", str(mp4_sync)
        ], text=True))
        starts = {s["codec_type"]: float(s.get("start_time") or 0.0) for s in probe_s.get("streams", [])}
        assert abs(starts["video"] - starts["audio"]) < 0.08, starts

        # 1b) Contenedor con desfase real de cabecera (+0.45s video vs audio, típico HLS/TS remuxado) mantiene 0-delay en flash/beep
        src_skew_b = tmp / "src_skew_base.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=8",
            "-f", "lavfi", "-i", "aevalsrc=if(between(t\\,5.0\\,5.25)\\,0.8*sin(2*PI*1000*t)\\,0.01*sin(2*PI*60*t)):s=48000:d=8",
            "-vf", "drawbox=x=0:y=0:w=640:h=360:color=white:t=fill:enable='between(t,5.0,5.25)'",
            "-g", "90", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src_skew_b),
        ], check=True)
        vid_skew = tmp / "skew_hls.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-itsoffset", "0.45", "-ss", "2.45", "-i", str(src_skew_b),
            "-ss", "2.00", "-i", str(src_skew_b),
            "-map", "0:v", "-map", "1:a", "-t", "5.0", "-c", "copy", str(vid_skew),
        ], check=True)
        c_sk = Clip(start=1.2, end=4.5, score=9.0, title="SkewSync", id="skew_01", modo_encuadre="centrado", subtitulos_activo=False)
        mp4_sk = editor.renderizar(vid_skew, c_sk, {"segments": []}, out_sync, Config(work_dir=tmp / "wd_sync"), modo_encuadre="centrado")
        pcm_sk = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(mp4_sk), "-ac", "1", "-ar", "1000", "-f", "s16le", "-"])
        arr_sk = np.frombuffer(pcm_sk, dtype=np.int16)
        thr_sk = max(500, int(np.max(np.abs(arr_sk)) * 0.45))
        t_aud_sk = int(np.argmax(np.abs(arr_sk) > thr_sk)) / 1000.0
        vr_sk = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(mp4_sk), "-vf", "scale=16:16", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        fr_sk = np.frombuffer(vr_sk, dtype=np.uint8).reshape(-1, 256).mean(axis=1)
        t_vid_sk = int(np.argmax(fr_sk > 150)) / 30.0
        assert abs(t_aud_sk - t_vid_sk) <= 0.06, f"Desync A/V en contenedor asimétrico: vid={t_vid_sk:.3f}s aud={t_aud_sk:.3f}s"

        # 2) Anti-estiramiento en correccion.alinear() y karaoke en generar_ass()
        viejos_g = [
            {"w": "mira", "s": 1.0, "e": 1.3},
            {"w": "eso", "s": 7.0, "e": 7.4},
        ]
        al = correccion.alinear(viejos_g, "mira hermano eso")
        assert len(al) == 3
        assert (al[1]["e"] - al[1]["s"]) <= 0.90, al
        ass_k = tmp / "karaoke_gap.ass"
        editor.generar_ass(al, 0.0, 9.0, ass_k, cfg=Config())
        diag_lines = [l for l in ass_k.read_text(encoding="utf-8").splitlines() if l.startswith("Dialogue: 0,")]
        # Pausa > 0.45s entre "mira hermano" (~1.3-2.0) y "eso" (7.0) debe separar en líneas distintas
        assert len(diag_lines) == 2, diag_lines

        # 3) Recorte automático de intro muerta (>3.2s vacío antes del habla) y penalización si faltó veredicto del Juez
        pals_late = [
            {"w": "ahora", "s": 12.0, "e": 12.3},
            {"w": "sí", "s": 12.35, "e": 12.6},
            {"w": "vamos", "s": 12.65, "e": 13.0},
            {"w": "fuerte.", "s": 13.05, "e": 13.5},
        ]
        segs_late = [{"start": 12.0, "end": 13.5, "text": "ahora sí vamos fuerte."}]
        ini_a, fin_a = analyzer._ajustar_buen_comienzo_y_fin(
            1.0, 28.0, segs_late, pals_late, [12.0], [13.5],
            [w["s"] for w in pals_late], [w["e"] for w in pals_late], 60.0, 40.0, picos_audio=[]
        )
        assert ini_a >= 9.5, f"No recortó intro muerta de 11s: ini_a={ini_a}"

        with patch.object(analyzer, "_pedir", return_value=(None, None)), \
             patch("vision_analyzer.extraer_micro_clip_gemini", return_value={"inlineData": {"mimeType": "video/mp4", "data": "AAAA"}}):
            # Si 1 pasa veredicto y otro falla red, el sin-veredicto pierde 1.4 puntos cuando _juez_ejecutado es True
            class _R_Ok:
                def json(self):
                    return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                        "aprobar": True, "score": 8.2, "title": "Aprobado real", "description": "desc"
                    })}]}}]}
            calls_j = {"n": 0}
            def _mix_juez(body, cfg, modelos):
                calls_j["n"] += 1
                return (_R_Ok(), "gemini-3.8-flash") if calls_j["n"] == 1 else (None, None)
            with patch.object(analyzer, "_pedir", side_effect=_mix_juez):
                meta_m = {}
                post = analyzer._juez_multimodal_clips(
                    [
                        {"start": 1.0, "end": 16.0, "score": 8.0, "title": "Cand 1", "description": "d"},
                        {"start": 40.0, "end": 55.0, "score": 8.6, "title": "Cand Sin Veredicto", "description": "d"},
                    ],
                    vid_long, {"duration": 70.0, "segments": []}, Config(clip_min_s=10, clip_max_s=45), ["gemini-3.8-flash"], meta_resultado=meta_m
                )
        assert meta_m.get("_juez_ejecutado") is True
        # El segundo candidato (score 8.0) no obtuvo veredicto por fallo de red y debe perder 1.4 puntos (6.6 < 7.5)
        c_sv = [x for x in post if x.get("_sin_veredicto_juez")][0]
        assert c_sv["title"] == "Cand 1" and float(c_sv["score"]) < 7.5, c_sv

        # 4) Fábrica Multimodal: prosodia vocal vs graves, matriz 4 pilares anti-plano, aprendizaje biblioteca, cola muerta y Torneo Arena
        import numpy as np
        import audio_energy
        from library import Biblioteca

        # 4a) Firma espectral/prosódica distingue voz excitada (600+1400 Hz modulada) vs sub-bajo juego (80 Hz continuo)
        sr_a = 16000
        t_a = np.linspace(0.0, 0.5, int(sr_a * 0.5), endpoint=False, dtype=np.float32)
        env_risa = (0.5 + 0.5 * np.sin(2.0 * np.pi * 6.0 * t_a)).astype(np.float32)
        sig_voz = ((np.sin(2.0 * np.pi * 700.0 * t_a) + 0.6 * np.sin(2.0 * np.pi * 1400.0 * t_a)) * env_risa * 12000.0)
        sig_bass = (np.sin(2.0 * np.pi * 80.0 * t_a) * 14000.0).astype(np.float32)
        f_voz = audio_energy._caracteristicas_bloque_audio(sig_voz, sr_a)
        f_bass = audio_energy._caracteristicas_bloque_audio(sig_bass, sr_a)
        assert f_voz["es_voz_humana"] is True and f_voz["ratio_vocal"] > 0.7 and f_voz["prosodia"] > 0.25, f_voz
        assert f_bass["ratio_vocal"] < 0.25 and f_bass["es_voz_humana"] is False, f_bass

        # 4b) Matriz de 4 pilares penaliza un clip plano aunque los otros pilares sean 8.5
        c_plano = {"score": 8.6, "hook_score": 8.5, "context_score": 8.0, "climax_score": 4.2, "pacing_score": 8.0}
        sc_p = analyzer._aplicar_matriz_4_pilares(c_plano)
        assert sc_p <= 5.4, sc_p

        # 4c) Aprendizaje automático de gustos desde Biblioteca (favoritos/rechazados/feedback)
        wd_learn = tmp / "wd_learn"
        bib_l = Biblioteca(wd_learn)
        bib_l.guardar_video({"id": "v_l", "titulo": "VOD", "url": "https://kick.com/x"})
        bib_l.agregar({"id": "cl_ok", "video_id": "v_l", "titulo": "Broma brutal en la tienda", "estado": "favorito", "feedback": {"buenas": ["Gancho fuerte"], "malas": [], "nota": "Buen remate"}})
        bib_l.agregar({"id": "cl_no", "video_id": "v_l", "titulo": "Caminando en silencio 40s", "estado": "rechazado", "feedback": {"buenas": [], "malas": ["Plano"], "nota": "Solo NPCs"}})
        gustos_txt = analyzer._perfil_gustos_usuario(Config(work_dir=wd_learn))
        assert "Broma brutal en la tienda" in gustos_txt and "Caminando en silencio 40s" in gustos_txt and "Solo NPCs" in gustos_txt, gustos_txt

        # 4d) Cola muerta recorta silencio final >3.5s sin picos + Torneo Arena descarta el más débil vs Top
        pals_cola = [
            {"w": "eso", "s": 12.0, "e": 12.6},
            {"w": "no", "s": 13.0, "e": 13.5},
            {"w": "me", "s": 18.0, "e": 18.6},
            {"w": "lo", "s": 22.0, "e": 22.5},
            {"w": "creo.", "s": 25.2, "e": 26.0},
        ]
        segs_cola = [{"start": 12.0, "end": 26.0, "text": "eso no me lo creo."}]
        _, fin_trim = analyzer._ajustar_buen_comienzo_y_fin(
            12.0, 45.0, segs_cola, pals_cola, [12.0], [26.0],
            [w["s"] for w in pals_cola], [w["e"] for w in pals_cola], 60.0, 60.0, picos_audio=[]
        )
        assert fin_trim <= 28.5, fin_trim

        class _R_Arena:
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                    "evaluaciones": [
                        {"idx": 0, "rank": 1, "descartar_vs_top": False, "motivo": "Gancho y risa"},
                        {"idx": 1, "rank": 2, "descartar_vs_top": False, "motivo": "Buen remate"},
                        {"idx": 2, "rank": 3, "descartar_vs_top": True, "motivo": "Plano frente al Top"},
                    ]
                })}]}}]}
        cands_arena = [
            {"start": 10.0, "end": 40.0, "score": 8.9, "title": "Top 1"},
            {"start": 60.0, "end": 90.0, "score": 8.4, "title": "Top 2"},
            {"start": 120.0, "end": 150.0, "score": 7.8, "title": "Relleno 3"},
        ]
        with patch.object(analyzer, "_pedir", return_value=(_R_Arena(), "gemini-3.8-flash")):
            res_arena = analyzer._torneo_arena_clips(cands_arena, {"segments": []}, Config(), ["gemini-3.8-flash"])
        assert res_arena[2].get("_descartado_arena") is True and res_arena[2]["score"] < 7.5, res_arena

        # 4e) Pulido natural de títulos/descripciones (sin MAYÚSCULAS gritadas ni "El streamer...")
        cfg_ctx = Config(contexto="Canal / Creador: UnForasteroTV · Título del vídeo: GTA 6")
        assert analyzer._nombre_creador_desde_contexto(cfg_ctx) == "UnForasteroTV"
        t_nat, d_nat, s_nat = analyzer._pulir_copys_naturales(
            "¡SALTO EN GTA SOBRE EL PUENTE!",
            "En este clip, El streamer escapa de la policía y al streamer le sale perfecto.",
            "¡PUENTE DE GTA!",
            canal="UnForasteroTV",
        )
        assert t_nat == "Salto en GTA sobre el puente", t_nat
        assert d_nat.startswith("UnForasteroTV escapa") and "a UnForasteroTV le sale" in d_nat and "El streamer" not in d_nat, d_nat
        assert s_nat == "PUENTE DE GTA", s_nat

        # 4f) Anti-clip vacío, límite de mega-segmentos en corte del Juez, modelos de calidad y protección Arena
        m_cal = analyzer._modelos_calidad(Config(gemini_model="gemini-3.8-flash"))
        assert m_cal[0] == "gemini-3.8-flash" and "lite" not in m_cal[0].lower(), m_cal

        # Mega-segmento Whisper (3158.4 -> 3203.1) NO debe estirar un corte verificado del Juez (3152 -> 3179) a 3203s
        seg_mega = [{"start": 3158.4, "end": 3203.1, "text": "Coge este puente ahora. Luego sigue otra historia larga."}]
        tr_mega = {"duration": 3300.0, "segments": seg_mega}
        c_puente = [{"start": 3152.0, "end": 3179.0, "score": 8.6, "title": "Calculando mal el puente", "_aprobado_juez": True, "_juez_ajusto_bordes": True}]
        out_puente = analyzer._refinar(c_puente, tr_mega, Config(min_score=7.5, clip_min_s=15, clip_max_s=60))
        assert len(out_puente) == 1 and out_puente[0].end <= 3183.0, out_puente[0]

        # Clip casi vacío (4 palabras y 0 picos sonoros en 21s) se marca vacio_duro y se descarta aunque Pasada 1 infle nota
        pals_vacio = [
            {"w": "eso", "s": 100.5, "e": 101.0},
            {"w": "es", "s": 101.1, "e": 101.5},
            {"w": "loco", "s": 101.6, "e": 102.2},
            {"w": "amigo", "s": 102.3, "e": 102.9},
        ]
        tr_vac = {"duration": 200.0, "segments": [{"start": 100.5, "end": 102.9, "text": "eso es loco amigo", "words": pals_vacio}]}
        aud_vac = analyzer._auditar_densidad_clip(100.0, 121.4, tr_vac["segments"], pals_vacio, picos_audio=[])
        assert aud_vac["sospecha_vacio"] is True and aud_vac["vacio_duro"] is True, aud_vac
        out_vac = analyzer._refinar(
            [{"start": 100.0, "end": 121.4, "score": 9.2, "title": "Conduciendo vacío"}],
            tr_vac, Config(min_score=7.5, min_clips_garantizados=0, clip_min_s=15, clip_max_s=60),
            picos_audio=[],
        )
        assert len(out_vac) == 0, out_vac

        # Torneo Arena no puede masacrar >50% de 6 finalistas válidos si Gemini pide descartar 5 de 6
        class _R_Masacre:
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                    "evaluaciones": [
                        {"idx": i, "rank": i + 1, "descartar_vs_top": (i >= 1), "motivo": "Comparado"}
                        for i in range(6)
                    ]
                })}]}}]}
        cands_6 = [{"start": 10.0 + i * 80, "end": 40.0 + i * 80, "score": 8.6 - i * 0.1, "title": f"Clip {i}"} for i in range(6)]
        with patch.object(analyzer, "_pedir", return_value=(_R_Masacre(), "gemini-3.8-flash")):
            res_6 = analyzer._torneo_arena_clips(cands_6, {"segments": []}, Config(), ["gemini-3.8-flash"])
        descartados_6 = sum(1 for x in res_6 if x.get("_descartado_arena"))
        assert descartados_6 <= 3 and res_6[1].get("_descartado_arena") is not True, (descartados_6, res_6)

        # 4g) Skip instantáneo en cuota diaria (429 PerDay) + preservación de remate del Juez tras pausa intermedia de gameplay
        assert "gemini-3-flash-preview" in analyzer.FALLBACKS
        class _R_PerDay:
            ok = False
            status_code = 429
            text = '{"error":{"message":"Quota exceeded for generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, metric: PerDay"}}'
        analyzer._MODELOS_CUOTA_DIA.clear()
        analyzer._MODELOS_CUOTA_DIA_CLAVES.clear()
        with patch.object(analyzer.requests, "post", return_value=_R_PerDay()) as mock_post, \
             patch.object(analyzer.time, "sleep") as mock_sleep:
            r_pd = analyzer._llamar("gemini-3.8-flash", {"contents": []}, Config(gemini_api_key="test_key_solo_001"))
        assert r_pd is None and mock_post.call_count == 1 and mock_sleep.call_count == 0
        assert "gemini-3.8-flash" not in analyzer._modelos(Config(gemini_model="gemini-3.8-flash", gemini_api_key="test_key_solo_001"))
        analyzer._MODELOS_CUOTA_DIA.clear()
        analyzer._MODELOS_CUOTA_DIA_CLAVES.clear()

        pals_gas = [
            {"w": "pero", "s": 2157.0, "e": 2157.5},
            {"w": "si", "s": 2176.0, "e": 2176.5},
            {"w": "tiré", "s": 2192.0, "e": 2192.6},
            {"w": "gasolina", "s": 2192.7, "e": 2193.5},
            {"w": "mal.", "s": 2201.5, "e": 2202.2},
        ]
        tr_gas = {"duration": 2300.0, "segments": [{"start": 2150.0, "end": 2203.0, "text": "pero si tiré gasolina mal.", "words": pals_gas}]}
        out_gas = analyzer._refinar(
            [{"start": 2149.0, "end": 2210.0, "score": 8.4, "title": "Lío con la gasolina", "_aprobado_juez": True, "_juez_ajusto_bordes": True}],
            tr_gas, Config(min_score=7.5, clip_min_s=15, clip_max_s=65),
        )
        assert len(out_gas) == 1 and out_gas[0].end >= 2201.5, out_gas[0]

        # 4h) Multi-API-Key rotación automática + La Casa de Alofoke con misma fábrica (sin clip ciego ini=30 dur=45 + Juez + pulido natural)
        import live_stream_manager as _lsm_hc
        class _R_MultiKey:
            def __init__(self, status, data=None, text=""):
                self.status_code = status
                self.ok = (200 <= status < 300)
                self._data = data or {}
                self.text = text
            def json(self):
                return self._data

        cfg_mk = Config(gemini_api_key="AIzaKeyUno_11111111, AIzaKeyDos_22222222")
        assert len(analyzer._claves_gemini(cfg_mk)) == 2
        analyzer._MODELOS_CUOTA_DIA.clear()
        analyzer._MODELOS_CUOTA_DIA_CLAVES.clear()
        def _fake_mk(url, json=None, headers=None, **kw):
            k_h = (headers or {}).get("x-goog-api-key", "")
            if "KeyUno" in k_h:
                return _R_MultiKey(429, text='{"error":{"message":"Quota exceeded PerDay limit: 20"}}')
            return _R_MultiKey(200, data={"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
        with patch.object(analyzer.requests, "post", side_effect=_fake_mk):
            r_mk = analyzer._llamar("gemini-3.8-flash", {"contents": []}, cfg_mk)
        assert r_mk is not None and r_mk.ok is True
        assert "gemini-3.8-flash" in analyzer._modelos(cfg_mk)  # clave #2 sigue viva para ese modelo
        analyzer._MODELOS_CUOTA_DIA.clear()
        analyzer._MODELOS_CUOTA_DIA_CLAVES.clear()

        s_alofoke = _lsm_hc.LiveStreamSession("https://youtu.be/Dxi1CRQMQZo", {"modo_directo": "alofoke", "modo_reality": True}, tmp, cfg_mk)
        s_alofoke.stream_info = {"canal": "Alofokeradioshow"}
        assert s_alofoke._heuristic_clips([], 120.0) == []  # nunca inventa clip ciego 30-75s
        c_lc_raw = _lsm_hc.Clip(
            start=10.0, end=42.0, score=8.6, title="¡CAREO CON ALOFOKE!",
            hook="No me faltes el respeto", titulo_pantalla="¡ARTÍCULO 4!",
            descripcion="En este clip, El streamer discute duro en vivo.",
        )
        out_lc = s_alofoke._validar_y_refinar_live_clips(
            [c_lc_raw], tmp / "no_existe_vid.mp4", 120.0,
            [{"start": 10.0, "end": 42.0, "text": "No me faltes el respeto hermano porque te aplico el artículo cuatro ahora mismo en vivo."}],
            picos_energia=[], usar_juez=False,
        )
        assert len(out_lc) == 1 and out_lc[0].title == "Careo con alofoke" and "El streamer" not in out_lc[0].descripcion, out_lc

        # 4i) Equipo alrededor del modelo de alto cupo (-lite): _modelos_rutina, Consenso Lite y lote 1-llamada en directos
        assert "gemini-3.1-flash-lite-preview" in analyzer.FALLBACKS
        cfg_eq = Config(gemini_model="gemini-3.8-flash", gemini_api_key="AIzaEquipoTest_999999")
        m_rut = analyzer._modelos_rutina(cfg_eq)
        m_cal_eq = analyzer._modelos_calidad(cfg_eq)
        assert "lite" in m_rut[0].lower() and m_cal_eq[0] == "gemini-3.8-flash", (m_rut, m_cal_eq)

        # Consenso de Equipo Lite: si 1er revisor -lite aprueba borderline (7.8) y el 2º -lite rechaza, el clip muere
        class _R_LiteUno:
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                    "aprobar": True, "score": 7.8, "hook_score": 7.6, "context_score": 7.8,
                    "climax_score": 7.9, "pacing_score": 7.7, "start_rel": 2.0, "end_rel": 28.0,
                    "title": "Clip dudoso de pasillo", "description": "Paseando por el mapa.",
                })}]}}]}
        class _R_LiteDosNo:
            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps({
                    "confirmar": False, "nota_real": 4.9, "motivo": "Relleno plano",
                })}]}}]}
        modelos_pedir_visto: list[list[str]] = []
        def _fake_pedir_consenso(body, cfg_p, lista_m, **kw):
            modelos_pedir_visto.append(list(lista_m))
            if len(modelos_pedir_visto) == 1:
                return _R_LiteUno(), "gemini-flash-lite-latest"
            return _R_LiteDosNo(), lista_m[0]

        dummy_vid = tmp / "eq_vid.mp4"
        dummy_vid.write_bytes(b"mp4")
        import vision_analyzer as _va_hc
        with patch.object(_va_hc, "extraer_micro_clip_gemini", return_value={"inline_data": {"mime_type": "video/mp4", "data": "AA=="}}), \
             patch.object(analyzer, "_pedir", side_effect=_fake_pedir_consenso):
            res_cons = analyzer._juez_multimodal_clips(
                [{"start": 10.0, "end": 42.0, "score": 7.9, "title": "Candidato"}],
                dummy_vid,
                {"duration": 120.0, "segments": [{"start": 10.0, "end": 42.0, "text": "texto de prueba suficiente para auditar el clip sin vacio duro"}]},
                cfg_eq, ["gemini-flash-lite-latest"],
            )
        assert len(modelos_pedir_visto) == 2
        assert "gemini-flash-lite-latest" not in modelos_pedir_visto[1] and "lite" in modelos_pedir_visto[1][0].lower()
        assert res_cons[0].get("_rechazado_juez") is True, res_cons[0]

        # Lote de picos en directos: 3 picos en 1 sola llamada Scout (-lite)
        ll_calls = []
        def _fake_scout_lote(segms, dur_total, **kw):
            ll_calls.append(len(segms))
            return True, [
                _lsm_hc.Clip(start=35.0, end=70.0, score=8.9, title="Chisme explosivo en la sala"),
                _lsm_hc.Clip(start=140.0, end=178.0, score=8.4, title="Careo tenso en la cocina"),
            ]
        lote_3 = [
            ({"delta_db": 9.0, "es_voz_humana": True}, 20.0, 76.0, [{"start": 35.0, "end": 70.0, "text": "uno", "words": []}], "texto uno"),
            ({"delta_db": 8.0, "es_voz_humana": True}, 125.0, 181.0, [{"start": 140.0, "end": 178.0, "text": "dos", "words": []}], "texto dos"),
            ({"delta_db": 7.8, "es_voz_humana": True}, 210.0, 266.0, [{"start": 215.0, "end": 250.0, "text": "tres", "words": []}], "texto tres"),
        ]
        with patch.object(s_alofoke, "_llamar_gemini_live", side_effect=_fake_scout_lote):
            clips_lote, uso_g = s_alofoke._evaluar_lote_picos_live(lote_3, 300.0, objetivo_clips=2)
        assert uso_g is True and len(ll_calls) == 1 and ll_calls[0] == 3 and len(clips_lote) == 2

        # 4j) Multitud (>=4 caras) no activa split_2 doble raro + miniatura de split_2 sin raya verde/neón
        import cv2
        caras_crowd = [
            (0.20, 0.35, 0.08), (0.36, 0.36, 0.08), (0.54, 0.34, 0.08), (0.72, 0.37, 0.08), (0.85, 0.35, 0.08)
        ]
        with patch.object(editor, "_crear_detector", return_value=lambda fr: caras_crowd), \
             patch.object(editor, "_frames", return_value=[np.zeros((360, 640, 3), dtype=np.uint8) for _ in range(4)]):
            _, esc_crowd = editor.analizar_escena(dummy_vid, 0.0, 4.0, 1920, 1080, 606, paso=1.0)
        assert esc_crowd["n_dos"] == 0 and esc_crowd["frac_multitud"] >= 0.9, esc_crowd
        assert "0x38bdf8" not in editor._filtro_split_segmento("0:v", "raw_v", {"izq": (0.25, 0.4), "der": (0.75, 0.4)}, 1920, 1080)
        # Renderizar split_2 manual con cajas reales y verificar que la miniatura no tenga franja verde/neón
        c_sp = Clip(start=0.5, end=3.5, score=8.8, title="SplitCheck", id="split_check_01", modo_encuadre="split_2", subtitulos_activo=False)
        mp4_sp = editor.renderizar(src_skew_b, c_sp, {"segments": []}, out_sync, Config(work_dir=tmp / "wd_sync"), modo_encuadre="split_2")
        assert mp4_sp.exists()
        # Probar explícitamente con cajas manuales para generar split_2 real y extraer miniatura
        c_sp.encuadre_ia = {"modo": "split_2", "cajas": [{"x": 0.05, "y": 0.1, "w": 0.4, "h": 0.7}, {"x": 0.55, "y": 0.1, "w": 0.4, "h": 0.7}]}
        c_sp.id = "split_check_02"
        mp4_sp2 = editor.renderizar(src_skew_b, c_sp, {"segments": []}, out_sync, Config(work_dir=tmp / "wd_sync"), modo_encuadre="split_2")
        thumb_sp2 = tmp / "thumb_sp2.jpg"
        assert editor.miniatura(mp4_sp2, thumb_sp2)
        im_sp2 = cv2.imread(str(thumb_sp2))
        b_sp, g_sp, r_sp = im_sp2[:, :, 0].astype(float), im_sp2[:, :, 1].astype(float), im_sp2[:, :, 2].astype(float)
        assert float((g_sp - (r_sp + b_sp) / 2.0).mean(axis=1).max()) < 20.0

        # 4k) Elenco La Casa 3 oficial + normalización de días + PerDay largo (>500 chars) + sin raya púrpura neón
        cfg_s3 = Config()
        assert "Monchy Cadena" in cfg_s3.lacasa_elenco and "Ronny Alca" in cfg_s3.lacasa_elenco and "El Tal Bororo" in cfg_s3.lacasa_elenco
        assert _lsm_hc._normalizar_dia_reality("dia 01") == "Día 1" and _lsm_hc._normalizar_dia_reality("GRAN PREMIER DIA 2") == "Día 2"
        g_flt = editor._filtro_streamer_pro_segmento("0:v", "raw_v", {"pos_cam_esquina": (0.12, 0.18), "tam_cam_esquina": 0.08}, 1920, 1080)
        assert "0x7c3aed" not in g_flt and "0xa855f7" not in g_flt
        class _R_LongPerDay:
            ok = False
            status_code = 429
            text = ('{"error":{"code":429,"message":"' + ("x" * 480) + '","details":[{"violations":[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}')
        analyzer._MODELOS_CUOTA_DIA.clear()
        analyzer._MODELOS_CUOTA_DIA_CLAVES.clear()
        with patch.object(analyzer.requests, "post", return_value=_R_LongPerDay()) as mp_lpd, \
             patch.object(analyzer.time, "sleep") as ms_lpd:
            assert analyzer._llamar("gemini-3.5-flash", {"contents": []}, Config(gemini_api_key="test_key_lpd_001")) is None
        assert mp_lpd.call_count == 1 and ms_lpd.call_count == 0
        analyzer._MODELOS_CUOTA_DIA.clear()
        analyzer._MODELOS_CUOTA_DIA_CLAVES.clear()

        # 4l) MPEG-TS con start_time=64s (Kick/HLS) + pre_seek no negro + reality sin gamer + CSS .tab-view-lacasa badge
        ts_hi = tmp / "kick_hi_offset.ts"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=16",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=16",
            "-output_ts_offset", "64",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-f", "mpegts", str(ts_hi),
        ], check=True)
        c_hi = Clip(start=11.0, end=14.0, score=8.4, title="KickSeek", id="kick_hi_01", modo_encuadre="centrado", subtitulos_activo=False)
        mp4_hi = editor.renderizar(ts_hi, c_hi, {"segments": []}, out_sync, Config(work_dir=tmp / "wd_sync"), modo_encuadre="centrado")
        thumb_hi = tmp / "thumb_hi.jpg"
        assert editor.miniatura(mp4_hi, thumb_hi)
        im_hi = cv2.imread(str(thumb_hi))
        assert im_hi is not None and float(im_hi.mean()) > 20.0, f"Miniatura/clip negro en TS con offset alto: {None if im_hi is None else im_hi.mean()}"
        caras_corner = [(0.12, 0.18, 0.08)]
        with patch.object(editor, "_crear_detector", return_value=lambda fr: caras_corner), \
             patch.object(editor, "_frames", return_value=[np.zeros((360, 640, 3), dtype=np.uint8) for _ in range(4)]):
            _, esc_nogamer = editor.analizar_escena(dummy_vid, 0.0, 4.0, 1920, 1080, 606, paso=1.0, permitir_gamer=False)
        assert not esc_nogamer["es_cam_esquina"] and all(t["modo"] != "gamer" for t in esc_nogamer["tramos_dinamicos"]), esc_nogamer
        css_l = Path("web/style.css").read_text(encoding="utf-8")
        lc_rule = css_l.split(".tab-view-lacasa .clip-score-badge {")[1].split("}")[0]
        assert "bottom: auto;" in lc_rule, lc_rule
        st_rule = css_l.split(".clip-subida-status-badge {")[1].split("}")[0]
        assert "top: 8px;" in st_rule and "bottom: auto;" in st_rule, st_rule

        # 4m) La Casa bloquea gaming aunque cfg pida gamer + 2 personas juntas no se parten en split_2 + recientes arriba
        c_nog = Clip(start=0.5, end=3.5, score=8.6, title="RealityNoGamer", id="reality_no_gamer_01", modo_encuadre="gamer", subtitulos_activo=False)
        cfg_nog = Config(work_dir=tmp / "wd_sync", modo_reality=True, modo_directo="alofoke", modo_encuadre="gamer")
        editor.renderizar(src_skew_b, c_nog, {"segments": []}, out_sync, cfg_nog, modo_encuadre="gamer")
        assert c_nog.modo_encuadre not in ("gamer", "streamer_pro"), c_nog.modo_encuadre
        caras_juntas = [(0.42, 0.36, 0.08), (0.60, 0.37, 0.08)]
        with patch.object(editor, "_crear_detector", return_value=lambda fr: caras_juntas), \
             patch.object(editor, "_frames", return_value=[np.zeros((360, 640, 3), dtype=np.uint8) for _ in range(4)]):
            pts_j, esc_j = editor.analizar_escena(dummy_vid, 0.0, 4.0, 1920, 1080, 606, paso=1.0, forzar_gaming=False, permitir_gamer=False)
        assert esc_j["n_dos"] == 0 and pts_j, (esc_j, pts_j)
        js_lc_txt = Path("web/app.js").read_text(encoding="utf-8")
        assert "return numB - numA;" in js_lc_txt and "tb.localeCompare(ta)" in js_lc_txt

        # 4n) Permisos por rol en BridgeAPI + Mini-TikTok Web sin paneles admin
        import web_app
        p_dueno = web_app.BridgeAPI._resolver_permisos_perfil(rol_override="dueno")
        p_admin = web_app.BridgeAPI._resolver_permisos_perfil(rol_override="admin", correo_override="sin_override@x.test")
        p_user = web_app.BridgeAPI._resolver_permisos_perfil(rol_override="user", correo_override="sin_override@x.test")
        assert p_dueno["subir_drive_web"] is True and p_dueno["ver_logs_app"] is True, p_dueno
        assert p_admin["es_admin"] is True and p_admin["ver_logs_app"] is True and p_admin["subir_drive_web"] is False, p_admin
        assert p_user["es_admin"] is False and p_user["ver_logs_app"] is False and p_user["subir_drive_web"] is False, p_user
        api_fake = web_app.BridgeAPI(type("C", (), {"cfg": Config(work_dir=tmp)})(), lambda: None)
        with patch.object(web_app.AUTH_MANAGER, "get_info", return_value={"autenticado": True, "rol": "user", "correo": "cliente@x.test"}):
            den = api_fake.subir_lacasa_drive_web()
        assert den.get("ok") is False and "Dueño" in str(den.get("error", "")), den
        assert web_app.BridgeAPI._nombre_mp4_drive({"id": "c1", "score": 9.4, "titulo": "Se armó: día 2!"}) == "9.4 - Se armó día 2!.mp4"
        # Subida confirmada a Drive Nube (REST sin googleapiclient/unittest) borra MP4 local y conserva previos
        import library as _lib_mod
        import requests as _reqs
        wd_drive = tmp / "wd_drive_del"
        bib_drive = _lib_mod.Biblioteca(wd_drive / "bib.json")
        mp4_lc = wd_drive / "lc_clip_del.mp4"
        mp4_lc.parent.mkdir(parents=True, exist_ok=True)
        mp4_lc.write_bytes(b"0" * 160_000)
        bib_drive.guardar_video({"id": "v_lc", "titulo": "La Casa de Alofoke 3", "modo_reality": True, "es_lacasa": True})
        bib_drive.agregar({"id": "lc_clip_del", "video_id": "v_lc", "ruta": str(mp4_lc), "score": 9.1, "titulo": "Pelea final", "es_lacasa": True})
        mp4_normal = wd_drive / "normal_menciona_alofoke.mp4"
        mp4_normal.write_bytes(b"0" * 160_000)
        bib_drive.guardar_video({"id": "v_norm", "titulo": "TheGrefg Alofoke hotel", "modo_reality": False})
        bib_drive.agregar({"id": "norm_1", "video_id": "v_norm", "ruta": str(mp4_normal), "score": 9.9, "titulo": "Directo a Alofoke"})
        ctrl_drv = type("C", (), {"cfg": Config(work_dir=wd_drive), "bib": bib_drive})()
        api_drv = web_app.BridgeAPI(ctrl_drv, lambda: None)
        idx_subidos = []
        class _R:
            def __init__(self, code=200, j=None, headers=None, text=""):
                self.status_code = code
                self._j = j or {}
                self.headers = headers or {}
                self.text = text
            def json(self):
                return self._j
        def _fake_req(method, url, **kw):
            if method == "GET" and "alt=media" in url:
                return _R(200, {"clips": [{"id": "old_1", "drive_file_id": "old_vid_id", "score": 8.0, "titulo": "Antiguo"}]})
            if method == "GET":
                return _R(200, {"files": [{"id": "old_meta_id", "name": "clips_meta.json"}, {"id": "old_vid_id", "name": "8.0 - Antiguo.mp4"}]})
            if method == "POST" and "uploadType=resumable" in url:
                return _R(200, {}, {"Location": "https://upload.drive.fake/session1"})
            if method == "PATCH" and "uploadType=media" in url:
                idx_subidos.append(json.loads(kw["data"].decode("utf-8")))
                return _R(200, {"id": "old_meta_id"})
            return _R(200, {})
        def _fake_put(url, **kw):
            return _R(200, {"id": "new_drv_id"})
        fake_creds = type("Creds", (), {"token": "tok_ok", "expired": False})()
        with patch.object(web_app.AUTH_MANAGER, "get_info", return_value={"autenticado": True, "rol": "dueno", "correo": "dueno@x.test"}), \
             patch.object(api_drv, "_obtener_credenciales_drive_hub", return_value=fake_creds), \
             patch.object(_reqs, "request", side_effect=_fake_req), \
             patch.object(_reqs, "put", side_effect=_fake_put):
            r_up = api_drv.subir_lacasa_drive_web()
            assert r_up.get("ok") is True and r_up.get("iniciado") is True, r_up
            api_drv._lacasa_drive_sync_thread.join(timeout=10)
        st_drv = api_drv.estado_sync_lacasa_drive()
        assert st_drv.get("ok") is True and st_drv.get("eliminados") == 1 and st_drv.get("clip_pct") == 100, st_drv
        assert not mp4_lc.exists(), "El clip subido a Drive debe borrarse del PC"
        assert mp4_normal.exists(), "Clip normal (modo_reality=False) nunca debe subirse ni borrarse"
        assert idx_subidos and len(idx_subidos[0]["clips"]) == 2, idx_subidos
        # Auto-sync en segundo plano: nunca corre para 'user' ni sin token guardado, y sí sube al existir token
        mp4_auto = wd_drive / "lc_auto_clip.mp4"
        mp4_auto.write_bytes(b"0" * 160_000)
        import os as _os
        t_viejo = time.time() - 30.0
        _os.utime(mp4_auto, (t_viejo, t_viejo))
        bib_drive.agregar({"id": "lc_auto_clip", "video_id": "v_lc", "ruta": str(mp4_auto), "score": 9.3, "titulo": "Auto Clip", "es_lacasa": True})
        with patch.object(web_app.AUTH_MANAGER, "get_info", return_value={"autenticado": True, "rol": "user", "correo": "cliente@x.test"}):
            assert api_drv._intentar_auto_sync_lacasa_drive() is False
        with patch.object(web_app.AUTH_MANAGER, "get_info", return_value={"autenticado": True, "rol": "dueno", "correo": "dueno@x.test"}):
            assert api_drv._intentar_auto_sync_lacasa_drive() is False, "Sin drive_hub_token.json no debe auto-dispararse"
            (wd_drive / "drive_hub_token.json").write_text("{}", encoding="utf-8")
            with patch.object(api_drv, "_obtener_credenciales_drive_hub", return_value=fake_creds), \
                 patch.object(_reqs, "request", side_effect=_fake_req), \
                 patch.object(_reqs, "put", side_effect=_fake_put):
                assert api_drv._intentar_auto_sync_lacasa_drive() is True
                api_drv._lacasa_drive_sync_thread.join(timeout=10)
        assert not mp4_auto.exists(), "Auto-sync de La Casa debe subir y borrar el clip nuevo del PC"
        # Mini-config Drive (Dueño): desactivar borrar_local conserva el MP4 y desactivar subir_auto bloquea auto-sync
        mp4_keep = wd_drive / "lc_keep_clip.mp4"
        mp4_keep.write_bytes(b"0" * 160_000)
        _os.utime(mp4_keep, (t_viejo, t_viejo))
        bib_drive.agregar({"id": "lc_keep_clip", "video_id": "v_lc", "ruta": str(mp4_keep), "score": 9.5, "titulo": "Keep Clip", "es_lacasa": True})
        with patch.object(web_app.AUTH_MANAGER, "get_info", return_value={"autenticado": True, "rol": "user", "correo": "cliente@x.test"}):
            r_cfg_den = api_drv.configurar_lacasa_drive_web(False, False)
            assert r_cfg_den.get("ok") is False, r_cfg_den
        # Verificar flujo real con Config aislado (sin ensuciar .env del proyecto)
        guardado_drv = []
        with patch.object(web_app.AUTH_MANAGER, "get_info", return_value={"autenticado": True, "rol": "dueno", "correo": "dueno@x.test"}):
            with patch.object(api_drv._ctrl, "guardar_config", create=True, side_effect=lambda p: guardado_drv.append(p)):
                r_cfg_ok = api_drv.configurar_lacasa_drive_web(False, False)
                assert r_cfg_ok.get("ok") is True and guardado_drv and guardado_drv[0]["LACASA_DRIVE_AUTO"] == "False" and guardado_drv[0]["LACASA_DRIVE_BORRAR_LOCAL"] == "False", (r_cfg_ok, guardado_drv)
            api_drv._ctrl.cfg.lacasa_drive_auto = False
            assert api_drv._intentar_auto_sync_lacasa_drive() is False, "Con lacasa_drive_auto=False no debe auto-dispararse"
            api_drv._ctrl.cfg.lacasa_drive_auto = True
            api_drv._ctrl.cfg.lacasa_drive_borrar_local = False
            with patch.object(api_drv, "_obtener_credenciales_drive_hub", return_value=fake_creds), \
                 patch.object(_reqs, "request", side_effect=_fake_req), \
                 patch.object(_reqs, "put", side_effect=_fake_put):
                assert api_drv._intentar_auto_sync_lacasa_drive() is True
                api_drv._lacasa_drive_sync_thread.join(timeout=10)
            assert mp4_keep.exists(), "Con lacasa_drive_borrar_local=False el MP4 local debe conservarse"
            assert api_drv._intentar_auto_sync_lacasa_drive() is False, "Clip ya marcado como subido no debe re-disparar auto-sync en bucle"
            api_drv._ctrl.cfg.lacasa_drive_borrar_local = True
            api_drv._ctrl.cfg.lacasa_drive_auto = True

        # 4o) Estudio Manual 30m en La Casa: aviso sin grabación, reutilización de crudo 24/7 y compilación + registro La Casa
        import live_stream_manager as _lsm_30m
        api_lc = web_app.BridgeAPI(type("C", (), {"cfg": Config(work_dir=tmp / "wd_lc30"), "bib": _lib_mod.Biblioteca(tmp / "wd_lc30")})(), lambda: None)
        st_vacio = api_lc.estado_buffer_lacasa()
        assert st_vacio.get("listo_editar") is False and st_vacio.get("grabado_s") == 0.0, st_vacio
        r_no = api_lc.preparar_editor_lacasa_30m()
        assert r_no.get("ok") is False and r_no.get("sin_grabacion") is True, r_no
        ses_lc = _lsm_30m.LiveStreamSession("https://youtu.be/Dxi1CRQMQZo", {"modo_reality": True, "modo_directo": "alofoke", "buffer_crudo_mins": 30}, tmp / "wd_lc30", api_lc._ctrl.cfg)
        ses_lc.activo = True
        ses_lc.tiempo_inicio = time.time() - 12.0
        ses_lc.chunks_dir.mkdir(parents=True, exist_ok=True)
        # Convertir a .ts válido para que concat copy funcione limpio
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src_skew_b), "-c", "copy", "-f", "mpegts", str(ses_lc.chunks_dir / "chunk_0000.ts")], check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src_skew_b), "-c", "copy", "-f", "mpegts", str(ses_lc.chunks_dir / "chunk_0001.ts")], check=True)
        with _lsm_30m._SESION_LOCK:
            _lsm_30m._SESIONES_ACTIVAS["test_lc30"] = ses_lc
        try:
            st_lleno = api_lc.estado_buffer_lacasa()
            assert st_lleno.get("clipeo_activo") is True and st_lleno.get("listo_editar") is True and st_lleno.get("grabado_s", 0) >= 5.0, st_lleno
            pin_lc = api_lc.marcar_pin_lacasa("Careo test")
            assert pin_lc.get("ok") is True and pin_lc["marcador"]["etiqueta"] == "Careo test", pin_lc
            prep_lc = api_lc.preparar_editor_lacasa_30m(30)
            assert prep_lc.get("ok") is True and Path(prep_lc["ruta"]).is_file() and prep_lc.get("es_lacasa") is True, prep_lc
            assert len(prep_lc.get("marcadores") or []) == 1, prep_lc
        finally:
            with _lsm_30m._SESION_LOCK:
                _lsm_30m._SESIONES_ACTIVAS.pop("test_lc30", None)
        api_lc._registrar_clip_manual(src_skew_b, "lc_man_clip01", "Clip Manual La Casa", 0.5, 3.5, out_sync, "HOOK LC", "charla", es_lacasa=True, dia="Día 7")
        vids_lc_man = [v for v in api_lc._ctrl.bib.videos_con_clips() if v.get("es_lacasa")]
        assert vids_lc_man and vids_lc_man[0].get("dia") == "Día 7", vids_lc_man
        vh_html = Path("vercel_hub/index.html").read_text(encoding="utf-8")
        vh_js = Path("vercel_hub/app.js").read_text(encoding="utf-8")
        assert 'vid.onended' in vh_js and 'actualizarBadgesTikTokActual' in vh_js
        assert 'href="styles.css"' in vh_html and 'src="app.js"' in vh_html
        assert "Panel de Administración" not in vh_html and "Cuentas Quitadas" not in vh_html
    t_calidad_sync_y_juez_estricto()

    # ---------- resumen ----------
    shutil.rmtree(tmp, ignore_errors=True)
    n_ok = sum(1 for e, *_ in RESULTADOS if e == "OK")
    n_f = sum(1 for e, *_ in RESULTADOS if e == "FALLO")
    n_s = sum(1 for e, *_ in RESULTADOS if e == "SKIP")
    print(f"\n==== {n_ok} OK · {n_f} FALLOS · {n_s} OMITIDOS ====")
    return 1 if n_f else 0


if __name__ == "__main__":
    sys.exit(main())
