"""Quita emojis de la interfaz (HTML/JS/CSS/Python de la app). Uso: python herramientas/quitar_emojis.py [--aplicar]

Sin --aplicar solo informa. Conserva símbolos tipográficos útiles (flechas, viñetas, guiones, ©, ·, ✓ ✗ simples no).
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARCHIVOS = [RAIZ / "web" / "index.html", RAIZ / "web" / "app.js", RAIZ / "web" / "style.css",
            RAIZ / "web_app.py"]  # editor.py/analyzer.py llevan emojis como CONTENIDO de subtítulos/prompts: no son interfaz

# Emojis "de color": pictogramas y símbolos suplementarios, dingbats seleccionados, banderas, selectores.
EMOJI = re.compile(
    "["
    "\U0001F300-\U0001FAFF"   # pictogramas, emoticonos, transporte, suplementarios
    "\U0001F000-\U0001F2FF"   # fichas, cartas, mahjong
    "\u2600-\u26FF"           # símbolos varios (sol, rayo, alerta...)
    "\u2700-\u27BF"           # dingbats (tijeras, check, estrella...) -- excepto flecha ➔ (se restituye abajo)
    "\u2B50\u2B55\u2B1B\u2B1C"
    "\u231A\u231B\u23E9-\u23FA"
    "\u200D\uFE0F\uFE0E"      # unión y selectores de variación
    "]"
)
CONSERVAR = set("\u2794\u2713\u2717\u2714\u2716\u2022\u00b7\u2192\u2190\u2191\u2193")  # flechas/viñetas/checks tipográficos


def limpiar(txt: str) -> tuple[str, Counter]:
    cuenta: Counter = Counter()

    def sub(m: re.Match) -> str:
        c = m.group(0)
        if c in CONSERVAR:
            return c
        cuenta[c] += 1
        return ""
    nuevo = EMOJI.sub(sub, txt)
    return nuevo, cuenta


def main() -> None:
    aplicar = "--aplicar" in sys.argv
    total = Counter()
    for f in ARCHIVOS:
        if not f.exists():
            continue
        txt = f.read_text(encoding="utf-8")
        nuevo, cuenta = limpiar(txt)
        if cuenta:
            print(f"{f.name}: {sum(cuenta.values())} emojis -> {' '.join(f'{k}x{v}' for k, v in cuenta.most_common(12))}")
            total.update(cuenta)
            if aplicar:
                # Limpia el hueco que deja el emoji al inicio de textos: "> Texto" y "' Texto" -> sin espacio inicial
                nuevo = re.sub(r"(>)\s{1,2}(?=[A-Za-z\u00c0-\u00ff¡¿])", r"\1", nuevo) if f.suffix == ".html" else nuevo
                f.write_text(nuevo, encoding="utf-8", newline="")
    print(f"TOTAL: {sum(total.values())} emojis en {len(total)} tipos" + ("  [APLICADO]" if aplicar else "  [solo informe]"))


if __name__ == "__main__":
    main()
