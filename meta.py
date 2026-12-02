"""Ayuda para Meta (Instagram + Facebook): a partir de un token de usuario encuentra tus Páginas, sus tokens y el
Instagram vinculado. Si das App ID y App Secret, primero convierte el token en uno de larga duración, para que el
token de la Página no caduque."""
from __future__ import annotations

import requests

G = "https://graph.facebook.com"


def detectar(token: str, app_id: str = "", app_secret: str = "", version: str = "v26.0") -> dict:
    avisos: list[str] = []
    token = token.strip()
    if app_id and app_secret:
        r = requests.get(f"{G}/{version}/oauth/access_token", timeout=20, params={
            "grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": app_secret,
            "fb_exchange_token": token})
        if r.ok and r.json().get("access_token"):
            token = r.json()["access_token"]
        else:
            avisos.append("No pude alargar el token (revisa App ID / App Secret); el token de la Página podría caducar pronto")
    else:
        avisos.append("Sin App ID/Secret no puedo alargar el token: si el tuyo es de 1 hora, el de la Página también")
    r = requests.get(f"{G}/{version}/me/accounts", timeout=20, params={
        "fields": "id,name,access_token,instagram_business_account{id,username}", "access_token": token})
    if not r.ok:
        raise RuntimeError(f"Meta respondió {r.status_code}: {r.json().get('error', {}).get('message', r.text[:150])}")
    paginas = []
    for p in r.json().get("data", []):
        ig = p.get("instagram_business_account") or {}
        paginas.append({"id": p["id"], "nombre": p.get("name", ""), "token": p.get("access_token", ""),
                        "ig_id": ig.get("id", ""), "ig_user": ig.get("username", "")})
    if not paginas:
        raise RuntimeError("El token no administra ninguna Página (¿faltan los permisos pages_show_list?)")
    return {"paginas": paginas, "avisos": avisos}


def check(page_id: str, token: str, version: str = "v26.0") -> bool | None:
    """True = token válido · False = caducado/rechazado · None = sin configurar."""
    if not (page_id and token):
        return None
    try:
        r = requests.get(f"{G}/{version}/{page_id}", params={"fields": "id", "access_token": token}, timeout=8)
        return r.ok
    except requests.RequestException:
        return False
