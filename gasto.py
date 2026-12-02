"""Control de gasto de Gemini: estima el costo de cada llamada, lo acumula por día y frena al llegar al límite.
Los precios son por millón de tokens (USD): (entrada texto, salida, entrada audio). Son estimaciones conservadoras;
si usas el plan gratuito el costo real es $0."""
from __future__ import annotations

import json
import logging
import threading
from datetime import date
from pathlib import Path

log = logging.getLogger("zt.gasto")

PRECIOS = {
    "gemini-3.8-flash": (0.30, 2.50, 0.70),
    "gemini-flash-latest": (0.30, 2.50, 0.70),
    "gemini-3.7-flash": (0.30, 2.50, 0.70),
    "gemini-3.5-flash": (0.30, 2.50, 0.70),
    "gemini-3.5-flash-lite": (0.10, 0.40, 0.30),
    "gemini-flash-lite-latest": (0.10, 0.40, 0.30),
    "gemini-3.1-flash-lite": (0.10, 0.40, 0.30),
    "gemini-2.5-flash": (0.30, 2.50, 1.00),
    "gemini-2.5-flash-lite": (0.10, 0.40, 0.30),
    "_defecto": (0.50, 3.00, 1.00),
}


class PresupuestoAgotado(Exception):
    """El gasto estimado de hoy alcanzó el límite configurado."""


class Gasto:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.archivo: Path | None = None
        self.limite = 3.0
        self.plan = "gratis"
        self.on_cambio = None  # callback(dict) para refrescar la GUI

    def configurar(self, work_dir: Path, limite: float, on_cambio=None, plan: str = "gratis") -> None:
        self.archivo = Path(work_dir) / "gasto.json"
        self.limite = float(limite)
        self.plan = plan
        if on_cambio:
            self.on_cambio = on_cambio

    def _leer(self) -> dict:
        try:
            return json.loads(self.archivo.read_text(encoding="utf-8")) if self.archivo else {}
        except (OSError, ValueError):
            return {}

    def hoy(self) -> float:
        return float(self._leer().get(date.today().isoformat(), {}).get("usd", 0.0))

    def estado(self) -> dict:
        return {"hoy": self.hoy(), "limite": self.limite, "plan": getattr(self, "plan", "gratis")}

    def uso_ratio(self) -> float:
        """Devuelve proporción usada del presupuesto diario (0.0 en plan gratuito o sin límite)."""
        if getattr(self, "plan", "gratis") == "gratis" or self.limite <= 0:
            return 0.0
        return min(1.0, self.hoy() / float(self.limite))

    def excedido(self) -> bool:
        if getattr(self, "plan", "gratis") == "gratis":
            return False  # En plan gratuito no hay cargos de tarjeta
        return self.limite > 0 and self.hoy() >= self.limite

    def verificar(self) -> None:
        if self.excedido():
            raise PresupuestoAgotado(f"Presupuesto diario de Gemini agotado (${self.hoy():.2f} de ${self.limite:.2f})")

    def registrar(self, modelo: str, uso: dict) -> float:
        """Suma el costo estimado de una respuesta (usa usageMetadata de Gemini)."""
        ent, sal, aud = PRECIOS.get(modelo, PRECIOS["_defecto"])
        det = {d.get("modality"): d.get("tokenCount", 0) for d in uso.get("promptTokensDetails", [])}
        audio = det.get("AUDIO", 0)
        texto = max(0, uso.get("promptTokenCount", 0) - audio)
        salida = uso.get("candidatesTokenCount", 0) + uso.get("thoughtsTokenCount", 0)
        usd = (texto * ent + audio * aud + salida * sal) / 1e6
        if self.archivo is None:
            return usd
        with self._lock:
            datos = self._leer()
            hoy = datos.setdefault(date.today().isoformat(), {"usd": 0.0, "llamadas": 0})
            hoy["usd"] = round(hoy["usd"] + usd, 6)
            hoy["llamadas"] += 1
            self.archivo.parent.mkdir(parents=True, exist_ok=True)
            self.archivo.write_text(json.dumps(datos), encoding="utf-8")
        if self.on_cambio:
            self.on_cambio(self.estado())
        return usd


GASTO = Gasto()  # instancia única compartida por toda la app
