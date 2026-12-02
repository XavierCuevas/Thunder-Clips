"""Módulo de envío de correos electrónicos y códigos OTP para ThunderClips.
Diseño visual vanguardista (Cyberpunk / Neon Violet / Premium Dark UI).
Soporta servidores SMTP (Gmail, Outlook, Brevo, Sendgrid, etc.).
"""
from __future__ import annotations

import email.utils
import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

log = logging.getLogger("tc.security.mailer")


def _obtener_config_smtp() -> dict[str, str | int | bool]:
    """Lee la configuración SMTP desde variables de entorno."""
    host = os.environ.get("SMTP_HOST", "").strip()
    port_str = os.environ.get("SMTP_PORT", "").strip()
    port = int(port_str) if port_str.isdigit() else 587
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    from_name = os.environ.get("SMTP_FROM_NAME", "ThunderClips Security").strip()
    from_email = os.environ.get("SMTP_FROM_EMAIL", user).strip()
    use_ssl = os.environ.get("SMTP_USE_SSL", "").strip().lower() in ("true", "1", "yes")

    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "from_name": from_name,
        "from_email": from_email,
        "use_ssl": use_ssl,
        "activo": bool(host and user and password),
    }


def generar_html_codigo(correo: str, codigo: str, tipo: str = "verificacion", expira_minutos: int = 15) -> str:
    """Genera una plantilla HTML de diseño estético de alta gama (Dark Glow / Cyberpunk)."""
    asunto_map = {
        "verificacion": "Verificación de Cuenta y Correo",
        "recuperacion": "Restablecimiento de Contraseña",
        "activacion": "Activación de Licencia Comercial",
        "cambio_hwid": "Autorización de Transferencia de Equipo",
    }
    titulo = asunto_map.get(tipo, "Código de Seguridad Oficial")

    descripcion_map = {
        "verificacion": "Bienvenido a <strong>ThunderClips PRO Studio</strong>. Para verificar la autenticidad de tu correo electrónico y completar tu registro antes de la activación de tu cuenta, ingresa el siguiente código de seguridad:",
        "recuperacion": "Has solicitado restablecer la contraseña de tu cuenta en <strong>ThunderClips PRO Studio</strong>. Utiliza el siguiente código seguro para confirmar tu identidad y definir tu nueva contraseña:",
        "activacion": "Gracias por adquirir <strong>ThunderClips PRO Studio</strong>. Para vincular y activar tu licencia de forma permanente, introduce el siguiente código en tu aplicación:",
        "cambio_hwid": "Se ha detectado una solicitud para transferir tu licencia a un nuevo equipo físico. Usa este código de confirmación para autorizar la migración de Hardware ID:",
    }
    descripcion = descripcion_map.get(tipo, "Utiliza el siguiente código para verificar tu identidad en ThunderClips:")

    # Formatear el código con espacio visual entre los números
    codigo_formateado = " ".join(list(codigo))

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{titulo} · ThunderClips</title>
</head>
<body style="margin: 0; padding: 0; background-color: #080b11; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; color: #f8fafc;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color: #080b11; padding: 40px 15px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" style="max-width: 520px; background-color: #0f1420; border: 1px solid #1a2233; border-radius: 16px; overflow: hidden;">
          <tr>
            <td style="padding: 28px 32px 18px 32px; text-align: center; border-bottom: 1px solid #1a2233;">
              <h1 style="margin: 0; font-size: 20px; font-weight: 800; color: #ffffff; letter-spacing: -0.3px;">
                ThunderClips
              </h1>
              <p style="margin: 4px 0 0 0; font-size: 12px; color: #94a3b8;">
                Seguridad de cuenta y acceso
              </p>
            </td>
          </tr>

          <tr>
            <td style="padding: 28px 32px 18px 32px;">
              <h2 style="margin: 0 0 12px 0; font-size: 18px; font-weight: 700; color: #ffffff;">
                {titulo}
              </h2>
              <p style="margin: 0 0 22px 0; font-size: 14px; line-height: 1.6; color: #cbd5e1;">
                Hola,<br><br>
                {descripcion}
              </p>

              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin: 22px 0; background-color: #080b11; border: 1px solid #27324a; border-radius: 12px;">
                <tr>
                  <td align="center" style="padding: 22px 18px;">
                    <div style="font-size: 11px; font-weight: 700; color: #c4b5fd; text-transform: uppercase; letter-spacing: 1.2px; margin-bottom: 8px;">
                      Código de verificación
                    </div>
                    <div style="font-family: Consolas, monospace; font-size: 34px; font-weight: 800; letter-spacing: 8px; color: #ffffff;">
                      {codigo_formateado}
                    </div>
                    <div style="margin-top: 10px; font-size: 12px; color: #10b981;">
                      Válido durante {expira_minutos} minutos
                    </div>
                  </td>
                </tr>
              </table>

              <!-- Caja de Advertencia de Seguridad -->
              <div style="background: rgba(244, 63, 94, 0.08); border-left: 3px solid #f43f5e; border-radius: 8px; padding: 13px 16px; margin: 24px 0 10px 0;">
                <p style="margin: 0; font-size: 12px; line-height: 1.5; color: #fecdd3;">
                  <strong>Aviso de Seguridad:</strong> Este código es personal e intransferible. Si tú no solicitaste este código, ignora este mensaje. El equipo de ThunderClips nunca te solicitará tu código por mensaje o teléfono.
                </p>
              </div>
            </td>
          </tr>

          <!-- Footer Estético -->
          <tr>
            <td style="padding: 24px 35px; background-color: #090b12; border-top: 1px solid rgba(255, 255, 255, 0.06); text-align: center;">
              <p style="margin: 0 0 6px 0; font-size: 11.5px; color: #64748b;">
                Mensaje generado de forma automática y cifrada para <span style="color: #94a3b8; font-weight: 600;">{correo}</span>
              </p>
              <p style="margin: 0; font-size: 11px; color: #475569;">
                ThunderClips PRO Studio &copy; {2026} · Panel Maestro de Activación y Licencias.
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""
    return html


def enviar_correo_codigo(
    destinatario: str,
    codigo: str,
    tipo: str = "verificacion",
    expira_minutos: int = 15,
) -> tuple[bool, str]:
    """
    Envía un código OTP de 6 dígitos con diseño de alta estética al correo.
    Intenta primero vía Supabase Edge Function (`send-otp`) si está desplegada,
    luego vía SMTP local si está configurado en .env.
    Si ninguno está disponible, devuelve `(False, 'SMTP_NO_CONFIGURADO')` sin fingir envío.
    """
    destinatario = (destinatario or "").strip().lower()
    if not destinatario or "@" not in destinatario:
        return False, "Correo electrónico no válido."

    asunto_map = {
        "verificacion": f"Tu código de verificación: {codigo} · ThunderClips PRO",
        "recuperacion": f"Restablecer contraseña: {codigo} · ThunderClips PRO",
        "activacion": f"Tu código de activación: {codigo} · ThunderClips PRO",
        "cambio_hwid": f"Autorización de cambio de equipo: {codigo} · ThunderClips PRO",
    }
    asunto = asunto_map.get(tipo, f"Código de seguridad: {codigo} · ThunderClips PRO")
    html_cuerpo = generar_html_codigo(destinatario, codigo, tipo, expira_minutos)

    # 1. Intentar entrega vía Webhook personalizado (n8n / Make / API propia) o Supabase Edge Function (send-otp)
    webhook_otp = os.environ.get("OTP_WEBHOOK_URL", "").strip()
    if webhook_otp:
        try:
            import requests
            r_wh = requests.post(
                webhook_otp,
                json={
                    "to": destinatario,
                    "subject": asunto,
                    "codigo": codigo,
                    "tipo": tipo,
                    "expira_minutos": expira_minutos,
                    "html": html_cuerpo,
                },
                timeout=8,
            )
            if r_wh.ok:
                log.info("Correo OTP enviado vía OTP_WEBHOOK_URL a %s", destinatario)
                return True, "Código enviado exitosamente a tu correo electrónico."
        except Exception as e_wh:
            log.debug("OTP_WEBHOOK_URL falló (%s), intentando Edge Function...", e_wh)

    supa_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    supa_key = os.environ.get("SUPABASE_KEY", "").strip() or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if supa_url and supa_key:
        try:
            import requests
            r_fn = requests.post(
                f"{supa_url}/functions/v1/send-otp",
                headers={
                    "apikey": supa_key,
                    "Authorization": f"Bearer {supa_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "to": destinatario,
                    "subject": asunto,
                    "codigo": codigo,
                    "tipo": tipo,
                    "expira_minutos": expira_minutos,
                    "html": html_cuerpo,
                },
                timeout=8,
            )
            if r_fn.ok:
                data_fn = {}
                try:
                    data_fn = r_fn.json()
                except Exception:
                    pass
                if data_fn.get("ok", True):
                    log.info("Correo OTP enviado vía Supabase Edge Function a %s", destinatario)
                    return True, "Código enviado exitosamente a tu correo electrónico."
        except Exception as e_fn:
            log.debug("Edge Function send-otp no disponible (%s), verificando SMTP local...", e_fn)

    config = _obtener_config_smtp()

    # 2. Si NO hay SMTP configurado en el entorno
    if not config["activo"]:
        log.warning(
            "[SMTP NO CONFIGURADO] No se ha configurado SMTP_HOST/SMTP_USER ni Edge Function send-otp. "
            "Código OTP registrado en BD para %s (Tipo: %s, Expira: %d min).",
            destinatario,
            tipo,
            expira_minutos,
        )
        return False, "SMTP_NO_CONFIGURADO"

    # 3. Si hay SMTP configurado, procedemos al envío real vía smtplib
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = asunto
        msg["From"] = email.utils.formataddr((str(config["from_name"]), str(config["from_email"])))
        msg["To"] = destinatario
        msg["Date"] = email.utils.formatdate(localtime=True)

        texto_plano = (
            f"ThunderClips PRO Studio\n"
            f"Código de seguridad: {codigo}\n\n"
            f"Válido por {expira_minutos} minutos.\n"
            f"Si tú no lo solicitaste, desestímalo.\n"
        )
        msg.attach(MIMEText(texto_plano, "plain", "utf-8"))
        msg.attach(MIMEText(html_cuerpo, "html", "utf-8"))

        host = str(config["host"])
        port = int(config["port"])
        user = str(config["user"])
        password = str(config["password"])

        if config["use_ssl"] or port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=12)
        else:
            server = smtplib.SMTP(host, port, timeout=12)
            server.ehlo()
            server.starttls()
            server.ehlo()

        server.login(user, password)
        server.sendmail(str(config["from_email"]), [destinatario], msg.as_string())
        server.quit()

        log.info("Correo con código OTP enviado exitosamente a %s", destinatario)
        return True, "Código enviado exitosamente a tu correo electrónico."

    except Exception as e:
        log.error("Error al enviar correo SMTP a %s: %s", destinatario, e)
        return False, f"Error al enviar correo ({e}). Revisa la configuración SMTP."
