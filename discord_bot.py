"""Aprobación por Discord: el bot publica cada clip (vista previa liviana) en tu canal y tú reaccionas
✅ para aprobar o ❌ para rechazar, desde el celular o la PC. Solo usa la API REST (sin librerías extra ni Gateway).
Si pasa el timeout sin reacción, la decisión es 'timeout' (con el piloto automático ON se publica solo)."""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from urllib.parse import quote

import requests

from analyzer import Clip
from config import Cancelado, Config, reintentar
from editor import preview_ligero

log = logging.getLogger("zt.discord")
API = "https://discord.com/api/v10"
OK_E, NO_E = "✅", "❌"


class Discord:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._h = {"Authorization": f"Bot {cfg.discord_token}", "User-Agent": "ThunderClips (local, 1.0)"}
        self.mensajes: dict[str, str] = {}  # id de clip → id de mensaje
        self._yo: str | None = None
        self._lock = threading.Lock()

    @property
    def listo(self) -> bool:
        return bool(self.cfg.discord_token and self.cfg.discord_channel)

    def _req(self, metodo: str, ruta: str, **kw) -> requests.Response:
        """Llamada REST que respeta los límites de Discord (429 → espera lo que pida y reintenta)."""
        for _ in range(6):
            r = requests.request(metodo, f"{API}{ruta}", headers=self._h, timeout=60, **kw)
            if r.status_code == 429:
                time.sleep(float(r.json().get("retry_after", 1)) + 0.2)
                continue
            return r
        return r

    def _bot_id(self) -> str:
        if not self._yo:
            r = self._req("GET", "/users/@me")
            r.raise_for_status()
            self._yo = r.json()["id"]
        return self._yo

    def enviar_aprobacion(self, clip: Clip, autopilot: bool) -> None:
        """Sube la vista previa liviana (el archivo completo se queda en tu equipo) y añade ✅ ❌."""
        horas = self.cfg.approval_timeout_s / 3600
        aviso = (f"Se publica solo en {horas:g} h si no respondes." if autopilot
                 else "Piloto automatico OFF: solo se publica si apruebas.")
        contenido = (f"**{clip.title}**\nScore: {clip.score:.1f}/10 · {clip.duration:.0f} s\n\n{clip.descripcion}\n"
                     f"{' '.join(clip.hashtags)}\n\nReacciona {OK_E} para aprobar o {NO_E} para rechazar. {aviso}\n"
                     f"`ID {clip.id}`")[:1990]
        prev = Path(clip.path).with_name(f"{clip.id}_preview.mp4")
        if not preview_ligero(Path(clip.path), prev, clip.duration, self.cfg.discord_max_mb):
            raise RuntimeError("no pude crear la vista previa liviana")

        def subir() -> str:
            with open(prev, "rb") as f:
                r = self._req("POST", f"/channels/{self.cfg.discord_channel}/messages",
                              data={"payload_json": json.dumps({"content": contenido})},
                              files={"files[0]": (prev.name, f, "video/mp4")})
            if r.status_code in (401, 403, 404):
                raise PermissionError(f"Discord {r.status_code}: {r.json().get('message', '')}")
            r.raise_for_status()
            return r.json()["id"]
        msg = reintentar(subir, "Discord", fatal=lambda e: isinstance(e, PermissionError))
        with self._lock:
            self.mensajes[clip.id] = msg
        for emoji in (OK_E, NO_E):  # Discord limita las reacciones: una cada ~0.5 s
            self._req("PUT", f"/channels/{self.cfg.discord_channel}/messages/{msg}/reactions/{quote(emoji)}/@me")
            time.sleep(0.6)
        prev.unlink(missing_ok=True)
        log.info("Discord: clip %s enviado para aprobación", clip.id)

    def _reaccion(self, msg: str, emoji: str) -> bool:
        """¿Reaccionó alguien que no sea el bot?"""
        r = self._req("GET", f"/channels/{self.cfg.discord_channel}/messages/{msg}/reactions/{quote(emoji)}",
                      params={"limit": 10})
        if r.status_code == 404:
            return False
        r.raise_for_status()
        return any(u["id"] != self._bot_id() for u in r.json())

    def esperar_decisiones(self, pendientes: dict[str, Clip], stop: threading.Event, omitir=None) -> dict[str, str]:
        """{clip_id: 'aprobado'|'rechazado'|'timeout'|'omitido'}. `omitir(id)` = ya decidido desde la app."""
        decisiones: dict[str, str] = {}
        limite = time.time() + self.cfg.approval_timeout_s
        while len(decisiones) < len(pendientes) and time.time() < limite:
            if stop.is_set():
                raise Cancelado()
            for cid in list(pendientes):
                if cid in decisiones:
                    continue
                if omitir and omitir(cid):  # lo aprobaste/rechazaste desde la pestaña Clips
                    decisiones[cid] = "omitido"
                    continue
                msg = self.mensajes.get(cid)
                if not msg:
                    decisiones[cid] = "timeout"  # nunca se pudo enviar: que decida el piloto automático
                    continue
                try:
                    if self._reaccion(msg, OK_E):
                        decisiones[cid] = "aprobado"
                    elif self._reaccion(msg, NO_E):
                        decisiones[cid] = "rechazado"
                except Exception as e:
                    log.warning("Discord: no pude leer reacciones (%s)", str(e)[:100])
                if cid in decisiones:
                    log.info("Clip %s → %s", cid, decisiones[cid])
                    self._req("POST", f"/channels/{self.cfg.discord_channel}/messages",
                              json={"content": f"{OK_E if decisiones[cid] == 'aprobado' else NO_E} "
                                               f"`{cid}` {decisiones[cid]}",
                                    "message_reference": {"message_id": msg}})
                time.sleep(0.4)
            if stop.wait(8):
                raise Cancelado()
        for cid in pendientes:
            decisiones.setdefault(cid, "timeout")
        return decisiones


def check(cfg: Config) -> bool | None:
    """True = bot válido y con acceso al canal · False = error · None = sin configurar."""
    if not (cfg.discord_token and cfg.discord_channel):
        return None
    try:
        r = requests.get(f"{API}/channels/{cfg.discord_channel}", timeout=10,
                         headers={"Authorization": f"Bot {cfg.discord_token}", "User-Agent": "ThunderClips (local, 1.0)"})
        return r.ok
    except requests.RequestException:
        return False


def probar(cfg: Config) -> tuple[bool, str]:
    if not (cfg.discord_token and cfg.discord_channel):
        return False, "Falta el token del bot o el ID del canal"
    try:
        r = requests.post(f"{API}/channels/{cfg.discord_channel}/messages", timeout=15,
                          headers={"Authorization": f"Bot {cfg.discord_token}", "User-Agent": "ThunderClips (local, 1.0)"},
                          json={"content": "✅ ThunderClips conectado. Aquí te llegarán los clips para aprobar."})
        if r.ok:
            return True, "Mensaje de prueba enviado: revisa tu canal de Discord"
        msg = r.json().get("message", "")
        pista = {401: "el token del bot no es válido", 403: "el bot no tiene permisos en ese canal (Send Messages, "
                 "Attach Files, Add Reactions, Read Message History)", 404: "el ID del canal no existe o el bot no está en el servidor"}
        return False, f"Discord respondió {r.status_code}: {pista.get(r.status_code, msg)}"
    except requests.RequestException as e:
        return False, f"Sin conexión con Discord: {e}"
