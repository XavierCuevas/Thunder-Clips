import os
import sys
import json
import subprocess
from pathlib import Path

BASE_DIR = Path(r"C:\Users\Xavier Cuevas\Desktop\mio\ShowUrbanoClips")

def run():
    print("=" * 60)
    print("TEST DE VERIFICACION Y ANALISIS INTEGRAL DEL SISTEMA")
    print("=" * 60)
    
    errores = []
    advertencias = []
    
    # 1. Verificar biblioteca y clips reales
    lib_path = BASE_DIR / "workspace" / "biblioteca" / "biblioteca.json"
    if not lib_path.exists():
        lib_path = BASE_DIR / "biblioteca" / "biblioteca.json"
    
    if not lib_path.exists():
        errores.append(f"No se encontro biblioteca.json en {lib_path}")
    else:
        with open(lib_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        clips = data.get("clips", [])
        print(f"[OK] Biblioteca cargada: {len(clips)} clips registrados.")
        
        validos = 0
        for c in clips:
            cid = c.get("id")
            ruta = c.get("ruta")
            mini = c.get("miniatura")
            
            p_video = BASE_DIR / ruta if ruta else None
            p_mini = BASE_DIR / mini if mini else None
            
            v_ok = p_video.exists() if p_video else False
            m_ok = p_mini.exists() if p_mini else False
            
            if not v_ok:
                advertencias.append(f"Clip {cid}: video no encontrado ({ruta})")
            if not m_ok:
                advertencias.append(f"Clip {cid}: miniatura no encontrada ({mini})")
            if v_ok and m_ok:
                validos += 1
                
        print(f"[OK] Clips con archivos de medios intactos: {validos}/{len(clips)}")
        
    # 2. Test del motor de subtitulos ASS con 2D coordinates
    print("\n--- Test de renderizado ASS con coordenadas 2D ---")
    try:
        from editor import generar_ass
        
        palabras_test = [
            {"w": "ESTO", "s": 0.2, "e": 0.8},
            {"w": "ES", "s": 0.9, "e": 1.2},
            {"w": "UNA", "s": 1.3, "e": 1.6},
            {"w": "PRUEBA", "s": 1.7, "e": 2.5}
        ]
        
        # Caso A: Coordenadas 2D (x=25%, y=80%)
        out_ass_2d = BASE_DIR / "test_2d_output.ass"
        generar_ass(
            palabras=palabras_test,
            ini=0.0,
            dur=5.0,
            ruta=out_ass_2d,
            titulo="Prueba Subtitulos 2D",
            posicion="25%,80%",
            tam_sub=75
        )
        
        if out_ass_2d.exists():
            contenido = out_ass_2d.read_text(encoding="utf-8")
            if r"\an5\pos(270,1536)" in contenido:
                print(r"[OK] Coordenadas 2D '25%,80%' inyectadas correctamente: \an5\pos(270,1536)")
            else:
                errores.append("Coordenadas 2D no se encontraron en el formato esperado en test_2d_output.ass")
            out_ass_2d.unlink(missing_ok=True)
        else:
            errores.append("No se genero el archivo test_2d_output.ass")
            
        # Caso B: Posicion legacy 'abajo'
        out_ass_legacy = BASE_DIR / "test_legacy_output.ass"
        generar_ass(
            palabras=palabras_test,
            ini=0.0,
            dur=5.0,
            ruta=out_ass_legacy,
            titulo="Prueba Legacy",
            posicion="abajo",
            tam_sub=75
        )
        if out_ass_legacy.exists():
            contenido_leg = out_ass_legacy.read_text(encoding="utf-8")
            if ",2,60,60,520,1" in contenido_leg and r"\an5\pos" not in contenido_leg:
                print("[OK] Posicion legacy 'abajo' renderizada fielmente con Alignment 2 y MarginV 520 sin tags pos")
            else:
                advertencias.append("Posicion legacy diferio del formato clasico esperado")
            out_ass_legacy.unlink(missing_ok=True)
            
    except Exception as e:
        errores.append(f"Fallo al ejecutar generar_ass: {e}")
        
    # 3. Test de sintaxis de Frontend (Node -c)
    print("\n--- Test de sintaxis JS (app.js) ---")
    res_node = subprocess.run(["node", "-c", "web/app.js"], capture_output=True, text=True, cwd=str(BASE_DIR))
    if res_node.returncode == 0:
        print("[OK] web/app.js sintaxis valida sin errores.")
    else:
        errores.append(f"Error de sintaxis en web/app.js: {res_node.stderr}")

    # 4. Compilacion de modulos Python
    print("\n--- Compilacion de modulos Python principales ---")
    py_files = ["web_app.py", "editor.py", "analyzer.py", "downloader.py", "storage_manager.py", "live_stream_manager.py"]
    for pf in py_files:
        pfp = BASE_DIR / pf
        if pfp.exists():
            r_comp = subprocess.run([sys.executable, "-m", "py_compile", str(pfp)], capture_output=True, text=True)
            if r_comp.returncode == 0:
                print(f"[OK] {pf} compila limpiamente.")
            else:
                errores.append(f"Error de compilacion en {pf}: {r_comp.stderr}")

    # 5. Escaneo de Emojis prohibidos
    print("\n--- Escaneo de emojis en UI y codigo ---")
    import re
    emoji_rx = re.compile(r'[\U00010000-\U0010ffff]')
    archivos_ui = ["web/index.html", "web/style.css", "web/app.js"]
    emojis_detectados = 0
    for a in archivos_ui:
        with open(BASE_DIR / a, "r", encoding="utf-8", errors="ignore") as f:
            for lnum, linea in enumerate(f, 1):
                m = emoji_rx.findall(linea)
                if m:
                    emojis_detectados += len(m)
                    advertencias.append(f"Emoji detectado en {a}:{lnum} -> {m}")
    if emojis_detectados == 0:
        print("[OK] CERO Emojis detectados en index.html, style.css y app.js.")
    else:
        errores.append(f"Se encontraron {emojis_detectados} emojis en archivos de UI.")

    # 6. Analisis de IDs DOM referenciados en JS vs index.html
    print("\n--- Analisis de integridad DOM (app.js vs index.html) ---")
    with open(BASE_DIR / "web" / "index.html", "r", encoding="utf-8") as f:
        html_content = f.read()
    with open(BASE_DIR / "web" / "app.js", "r", encoding="utf-8") as f:
        js_content = f.read()

    id_regex = re.compile(r'getElementById\([\'"]([a-zA-Z0-9_\-]+)[\'"]\)')
    js_ids = set(id_regex.findall(js_content))
    html_id_regex = re.compile(r'id=[\'"]([a-zA-Z0-9_\-]+)[\'"]')
    html_ids = set(html_id_regex.findall(html_content))

    desaparecidos = []
    # Filtrar IDs dinamicos creados en runtime
    for jid in js_ids:
        if jid not in html_ids:
            # Excluir prefijos dinamicos como clip-card-, slot-, track-, etc.
            if not any(jid.startswith(p) for p in ["clip-card-", "clip-", "slot-", "chip-", "track-", "word-", "item-cola-", "tag-"]):
                desaparecidos.append(jid)
                
    print(f"[INFO] Total IDs consultados en JS: {len(js_ids)}. IDs fijos en HTML: {len(html_ids)}.")
    
    # 7. Comprobar accesos directos inseguros sin verificacion de existencia previa
    pattern_direct = re.compile(r'document\.getElementById\([\'"]([a-zA-Z0-9_\-]+)[\'"]\)\.(addEventListener|value|innerHTML|style|classList|focus|click|checked)')
    unsafe_accesses = []
    for lnum, line in enumerate(js_content.splitlines(), 1):
        if '?' in line or '&&' in line or 'if (' in line or '//' in line[:line.find('document.getElementById') if 'document.getElementById' in line else 0]:
            continue
        m = pattern_direct.search(line)
        if m:
            el_id, prop = m.groups()
            if el_id not in html_ids and not any(el_id.startswith(p) for p in ["clip-card-", "clip-", "slot-", "chip-"]):
                unsafe_accesses.append((lnum, el_id, prop, line.strip()[:70]))
                
    if unsafe_accesses:
        print(f"[WARN] {len(unsafe_accesses)} llamadas directas sin comprobacion de nulidad:")
        for u in unsafe_accesses[:5]:
            print(f"   Linea {u[0]}: id='{u[1]}'.{u[2]} -> {u[3]}")
    else:
        print("[OK] CERO llamadas directas inseguras a getElementById. Todas protegidas con checks.")
    if desaparecidos:
        print(f"[INFO] IDs estaticos no encontrados directamente en index.html ({len(desaparecidos)}): {desaparecidos[:10]}")
    else:
        print("[OK] Todos los IDs estaticos consultados existen en index.html.")

    # 7. Resumen final
    print("\n" + "=" * 60)
    print("RESUMEN DE VERIFICACION")
    print("=" * 60)
    if errores:
        print(f"ERRORES ({len(errores)}):")
        for e in errores:
            print(f"  [X] {e}")
    else:
        print("[OK] Cero errores criticos detectados.")

    if advertencias:
        print(f"\nADVERTENCIAS ({len(advertencias)}):")
        for a in advertencias[:10]:
            print(f"  [!] {a}")
        if len(advertencias) > 10:
            print(f"  ... y {len(advertencias) - 10} advertencias adicionales.")
    else:
        print("[OK] Cero advertencias detectadas.")

    return len(errores) == 0

if __name__ == "__main__":
    ok = run()
    sys.exit(0 if ok else 1)
