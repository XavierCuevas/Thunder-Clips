# Aprobar clips con Discord (5 minutos)

Cada clip llega a tu canal de Discord con título, descripción y hashtags. Reaccionas **✅ para aprobar** o **❌ para rechazar**
(desde el celular o la PC). También puedes aprobar desde la pestaña **Clips generados** de la app.

## 1. Crear tu servidor y canal
1. En Discord: **+** (Añadir servidor) → *Crear el mío* → *Para mí y mis amigos*.
2. Crea un canal de texto, por ejemplo `#aprobacion`.

## 2. Crear el bot
1. Entra a **discord.com/developers/applications** → *New Application* → nómbrala `ZeroTouch`.
2. Menú **Bot** → *Reset Token* → copia el token (se muestra una sola vez). No actives ningún "Privileged Intent".
3. Menú **OAuth2 → URL Generator**: marca el scope `bot` y estos permisos:
   *View Channels, Send Messages, Attach Files, Add Reactions, Read Message History*.
4. Copia la URL generada, ábrela en el navegador, elige **tu servidor** y autoriza.

## 3. Copiar el ID del canal
1. Discord → Ajustes de usuario → Avanzado → activa **Modo desarrollador**.
2. Clic derecho en `#aprobacion` → **Copiar ID del canal**.

## 4. Conectarlo
App → **Configuración → Publicación → Discord**: pega el token y el ID del canal →
**Guardar y probar Discord**. Debe llegar un mensaje al canal y el LED "Discord Bot" queda en verde.

## Cosas a saber
- Discord limita el tamaño de los archivos. Por eso el bot sube una **vista previa liviana (540p, ≤ 9 MB)**.
  El clip en calidad completa se queda en tu equipo (y en Drive si lo configuraste) y es el que se publica.
- Si tu servidor permite archivos más grandes, sube `DISCORD_MAX_MB` en el `.env` (ej. 18) para mejor calidad de la vista previa.
- Si el bot da error 403: faltan permisos en ese canal. Error 401: el token es inválido (haz *Reset Token* y pégalo de nuevo).
- Nunca compartas el token del bot. Si lo expones, haz *Reset Token*.
