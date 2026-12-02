"""Distribución de clips aprobados: YouTube (API oficial) + Instagram Reels / Facebook Reels (Meta Graph API nativa)."""
from __future__ import annotations

import logging
import time
from pathlib import Path

import requests

from analyzer import Clip
from config import Config, reintentar

log = logging.getLogger("zt.publisher")
YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
PISTAS_N8N = {
    413: "n8n rechazó el tamaño del clip. Ciérralo y arráncalo así: $env:N8N_PAYLOAD_SIZE_MAX=256; npx n8n",
    404: "n8n no encontró el webhook. ¿El flujo está en Active y la URL termina en /webhook/zero-touch-clip (no /webhook-test/)?",
    401: "n8n pidió autenticación para el webhook.",
}


class Publisher:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.errores: list[str] = []  # motivos legibles de lo que falló (se muestran en Cola y Clips)

    # ───── Distribución ─────
    def publicar(self, clip: Clip, plataformas_dest: dict[str, bool] | None = None) -> dict[str, str]:
        if getattr(self.cfg, "bloquear_subidas", False):
            log.info("Modo Pruebas Activo (BLOQUEAR_SUBIDAS=True): Subidas a redes deshabilitadas. Se omite el envío externo.")
            return {"simulado": "modo_pruebas_activo"}

        res = {}
        dest = plataformas_dest or {}
        yt_activo = dest.get("youtube", getattr(self.cfg, "pub_youtube", True))
        ig_activo = dest.get("instagram", getattr(self.cfg, "pub_instagram", True))
        fb_activo = dest.get("facebook", getattr(self.cfg, "pub_facebook", True))

        log.info("Destinos configurados: YouTube %s · Instagram %s · Facebook %s",
                 "sí" if yt_activo else "no", "sí" if ig_activo else "no", "sí" if fb_activo else "no")

        # 1. YouTube Shorts (API Oficial)
        if yt_activo:
            if self.cfg.youtube_token.exists():  # solo con token ya autorizado; nunca abre el navegador desde la cola
                try:
                    res["youtube"] = self._youtube(clip)
                    log.info("YouTube OK: %s", res["youtube"])
                except Exception as e:
                    log.error("YouTube falló: %s", e)
                    self.errores.append(f"YouTube: {e}")
            else:
                log.info("YouTube sin autorizar: se omite")
        else:
            log.info("YouTube desactivado por el usuario: se omite")

        # 2. Facebook Reels (Meta Graph API nativa)
        if fb_activo:
            if self.cfg.meta_page_token and self.cfg.meta_page_id:
                try:
                    res["facebook"] = reintentar(lambda: self._facebook(clip), "Facebook Reels")
                    log.info("Facebook OK: %s", res["facebook"])
                except Exception as e:
                    log.error("Facebook falló: %s", e)
                    self.errores.append(f"Facebook: {e}")
            elif self.cfg.n8n_webhook_url:
                self._enviar_n8n_individual(clip, "facebook", res)
            else:
                log.info("Facebook sin credenciales (falta META_PAGE_TOKEN o META_PAGE_ID): se omite")
        else:
            log.info("Facebook desactivado por el usuario: se omite")

        # 3. Instagram Reels (Meta Graph API nativa)
        if ig_activo:
            if self.cfg.meta_page_token and self.cfg.meta_ig_id:
                try:
                    res["instagram"] = reintentar(lambda: self._instagram(clip), "Instagram Reels")
                    log.info("Instagram OK: %s", res["instagram"])
                except Exception as e:
                    log.error("Instagram falló: %s", e)
                    self.errores.append(f"Instagram: {e}")
            elif self.cfg.n8n_webhook_url:
                self._enviar_n8n_individual(clip, "instagram", res)
            else:
                log.info("Instagram sin credenciales (falta META_PAGE_TOKEN o META_IG_ID): se omite")
        else:
            log.info("Instagram desactivado por el usuario: se omite")

        return res

    def _facebook(self, clip: Clip) -> str:
        token = self.cfg.meta_page_token
        page_id = self.cfg.meta_page_id
        v = self.cfg.meta_api_version or "v26.0"
        if not (token and page_id):
            raise RuntimeError("Falta META_PAGE_TOKEN o META_PAGE_ID en la configuración")

        p_path = Path(clip.path) if clip.path else None
        if not p_path or not p_path.exists():
            raise FileNotFoundError(f"Archivo de clip no encontrado o nulo: {clip.path}")
        file_size = p_path.stat().st_size
        log.info("Publicando en Facebook Reels: %s (%.1f MB)…", p_path.name, file_size / 1e6)

        # 1. Iniciar sesión de subida resumable
        r_start = requests.post(
            f"https://graph.facebook.com/{v}/{page_id}/video_reels",
            data={"upload_phase": "start", "access_token": token},
            timeout=30,
        )
        if not r_start.ok:
            raise RuntimeError(f"Fallo al iniciar sesión en Facebook ({r_start.status_code}): {r_start.text}")
        d_start = r_start.json()
        video_id = d_start.get("video_id")
        upload_url = d_start.get("upload_url")
        if not (video_id and upload_url):
            raise RuntimeError(f"Respuesta inesperada al iniciar Facebook Reels: {r_start.text}")

        # 2. Subir binario a upload_url
        headers = {
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(file_size),
        }
        with open(p_path, "rb") as f:
            video_bytes = f.read()
        r_up = requests.post(upload_url, headers=headers, data=video_bytes, timeout=(30, 300))
        if not r_up.ok:
            raise RuntimeError(f"Fallo al transferir vídeo a Facebook ({r_up.status_code}): {r_up.text}")

        # 3. Finalizar y publicar
        caption = f"{clip.descripcion or clip.hook}\n\n{' '.join(clip.hashtags)} #Reels".strip()[:5000]
        r_finish = requests.post(
            f"https://graph.facebook.com/{v}/{page_id}/video_reels",
            data={
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "PUBLISHED",
                "title": (clip.title or "Clip")[:100],
                "description": caption,
                "access_token": token,
            },
            timeout=30,
        )
        if not r_finish.ok:
            raise RuntimeError(f"Fallo al finalizar Reel en Facebook ({r_finish.status_code}): {r_finish.text}")

        d_finish = r_finish.json()
        post_id = d_finish.get("post_id") or video_id
        return f"https://facebook.com/{post_id}"

    def _instagram(self, clip: Clip) -> str:
        token = self.cfg.meta_page_token
        ig_id = self.cfg.meta_ig_id
        v = self.cfg.meta_api_version or "v26.0"
        if not (token and ig_id):
            raise RuntimeError("Falta META_PAGE_TOKEN o META_IG_ID en la configuración")

        p_path = Path(clip.path) if clip.path else None
        if not p_path or not p_path.exists():
            raise FileNotFoundError(f"Archivo de clip no encontrado o nulo: {clip.path}")
        file_size = p_path.stat().st_size
        log.info("Publicando en Instagram Reels: %s (%.1f MB)…", p_path.name, file_size / 1e6)

        # 1. Crear contenedor de Reel resumable
        caption = f"{clip.descripcion or clip.hook}\n\n{' '.join(clip.hashtags)} #Reels".strip()[:2150]
        r_cont = requests.post(
            f"https://graph.facebook.com/{v}/{ig_id}/media",
            data={
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": caption,
                "share_to_feed": "true",
                "access_token": token,
            },
            timeout=30,
        )
        if not r_cont.ok:
            raise RuntimeError(f"Fallo al crear contenedor en Instagram ({r_cont.status_code}): {r_cont.text}")
        d_cont = r_cont.json()
        cid = d_cont.get("id")
        upload_uri = d_cont.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{v}/{cid}"
        if not cid:
            raise RuntimeError(f"Respuesta inesperada al crear contenedor Instagram: {r_cont.text}")

        # 2. Subir binario a upload_uri
        # Nota: rupload.facebook.com es sumamente estricto con los encabezados binarios y el streaming HTTP.
        # Ejecutar la transferencia directa con curl asegura streaming sin consumo excesivo de RAM y 100% compatibilidad con Meta.
        import subprocess
        curl_cmd = [
            "curl.exe", "-s", "-X", "POST", upload_uri,
            "-H", f"Authorization: OAuth {token}",
            "-H", "offset: 0",
            "-H", f"file_size: {file_size}",
            "--data-binary", f"@{p_path.resolve()}"
        ]
        res_curl = subprocess.run(curl_cmd, capture_output=True, text=True, timeout=300,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out_text = (res_curl.stdout or "").strip()
        if res_curl.returncode != 0 or ('"success":true' not in out_text.replace(" ", "").lower() and '"success": true' not in out_text.lower()):
            # Si curl falla por alguna razón del sistema, intentar fallback con requests
            if res_curl.returncode != 0:
                log.warning("curl falló con código %d (%s), reintentando vía streaming HTTP...", res_curl.returncode, res_curl.stderr)
                headers = {
                    "Authorization": f"OAuth {token}",
                    "offset": "0",
                    "file_size": str(file_size),
                }
                with open(p_path, "rb") as f:
                    r_up = requests.post(upload_uri, headers=headers, data=f, timeout=(30, 300))
                if not r_up.ok:
                    raise RuntimeError(f"Fallo al transferir vídeo a Instagram ({r_up.status_code}): {r_up.text}")
            else:
                raise RuntimeError(f"Fallo al transferir vídeo a Instagram: {out_text or res_curl.stderr}")

        # 3. Esperar procesamiento (polling de status_code)
        max_intentos = 25
        listo = False
        for intento in range(max_intentos):
            time.sleep(6)
            try:
                r_st = requests.get(
                    f"https://graph.facebook.com/{v}/{cid}",
                    params={"fields": "status_code,status", "access_token": token},
                    timeout=15,
                )
                if r_st.ok:
                    d_st = r_st.json()
                    st = d_st.get("status_code")
                    if st == "FINISHED":
                        listo = True
                        break
                    elif st == "ERROR":
                        raise RuntimeError(f"Instagram reportó error en el contenedor: {d_st.get('status', 'Error desconocido')}")
                log.info("Instagram procesando vídeo (intento %d/%d)…", intento + 1, max_intentos)
            except requests.RequestException as e:
                log.warning("Aviso consultando estado Instagram (%d/%d): %s", intento + 1, max_intentos, e)

        if not listo:
            raise TimeoutError("Tiempo de espera agotado esperando el procesamiento de vídeo en Instagram")

        # 4. Publicar contenedor
        r_pub = requests.post(
            f"https://graph.facebook.com/{v}/{ig_id}/media_publish",
            data={"creation_id": cid, "access_token": token},
            timeout=30,
        )
        if not r_pub.ok:
            raise RuntimeError(f"Fallo al publicar Reel en Instagram ({r_pub.status_code}): {r_pub.text}")

        media_id = r_pub.json().get("id") or cid
        return f"https://instagram.com/reel/{media_id}"

    def _enviar_n8n_individual(self, clip: Clip, plataforma: str, res: dict) -> None:
        """Respaldo para enviar a n8n si el usuario no tiene credenciales nativas directas."""
        try:
            def _tarea():
                p_path = Path(clip.path)
                with open(p_path, "rb") as f:
                    r = requests.post(self.cfg.n8n_webhook_url, timeout=(15, 300),
                                      files={"video": (p_path.name, f, "video/mp4")}, data={
                        "title": clip.title, "hook": clip.hook, "score": clip.score,
                        "description": clip.descripcion, "hashtags": " ".join(clip.hashtags),
                        "platforms": plataforma, "api_version": self.cfg.meta_api_version,
                        "fb_page_id": self.cfg.meta_page_id, "fb_page_token": self.cfg.meta_page_token,
                        "ig_user_id": self.cfg.meta_ig_id})
                if r.status_code in PISTAS_N8N:
                    raise PermissionError(f"{r.status_code}: {PISTAS_N8N[r.status_code]}")
                r.raise_for_status()
            reintentar(_tarea, f"n8n {plataforma}", fatal=lambda e: isinstance(e, PermissionError))
            res[plataforma] = "n8n"
        except Exception as e:
            log.error("n8n falló para %s: %s", plataforma, e)
            self.errores.append(f"n8n {plataforma}: {e}")

    def _youtube(self, clip: Clip) -> str:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload

        tok = self.cfg.youtube_token
        creds = Credentials.from_authorized_user_file(str(tok), YT_SCOPES) if tok.exists() else None
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                raise RuntimeError("YouTube no está autorizado todavía (falta token.json)")
            tok.write_text(creds.to_json())

        yt = build("youtube", "v3", credentials=creds)
        body = {"snippet": {"title": f"{clip.title[:90]}", "description": f"{clip.descripcion or clip.hook}\n\n{' '.join(clip.hashtags)} #Shorts",
                            "categoryId": "24"},
                "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False}}
        media = MediaFileUpload(str(clip.path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
        req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
        resp = None
        while resp is None:
            _, resp = req.next_chunk()
        return f"https://youtube.com/shorts/{resp['id']}"


# ───── Chequeos de estado para los LED ─────
def check_youtube(cfg: Config) -> bool | None:
    if cfg.youtube_token.exists():
        return True
    return None if cfg.youtube_client_secret.exists() else False


def autorizar_youtube(cfg: Config) -> None:
    """Acción explícita (no se llama desde la cola): abre el navegador una vez y guarda token.json."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(cfg.youtube_client_secret), YT_SCOPES)
    cfg.youtube_token.write_text(flow.run_local_server(port=0).to_json())


def check_n8n(cfg: Config) -> bool | None:
    """¿Está n8n corriendo? (/healthz). None = sin URL configurada."""
    if not cfg.n8n_webhook_url:
        return None
    try:
        from urllib.parse import urlparse
        u = urlparse(cfg.n8n_webhook_url)
        return requests.get(f"{u.scheme}://{u.netloc}/healthz", timeout=3).ok
    except requests.RequestException:
        return False
