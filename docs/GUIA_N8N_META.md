# Publicar en Instagram y Facebook con n8n (guía rápida)

La app manda cada clip aprobado a n8n y n8n lo sube. Los tokens viven en la app (Configuración → Publicación),
**no hay que editar nada dentro de n8n**. TikTok queda manual (su API solo publica en privado para apps sin auditar).

## 0. Requisitos de tus cuentas (una sola vez)
1. Instagram en **cuenta profesional** (Creator o Business): Configuración → Cuenta → Cambiar a cuenta profesional.
2. Instagram **vinculado a una Página de Facebook** (no a un perfil personal).
3. Tú eres **administrador** de esa Página.

## 1. Instalar n8n (local)
1. Instala Node.js LTS (nodejs.org).
2. En una PowerShell nueva: `$env:N8N_PAYLOAD_SIZE_MAX=256` y, en la MISMA ventana, `npx n8n` (si no, n8n rechaza los clips con error 413).
   Para que quede fijo: `setx N8N_PAYLOAD_SIZE_MAX 256` y abre una PowerShell nueva.
3. Abre http://localhost:5678 y crea tu usuario.
4. Workflows → Import from file → `n8n_workflow.json` → **Active** (interruptor arriba a la derecha).
5. En la app: Configuración → Publicación → Webhook de n8n = `http://localhost:5678/webhook/zero-touch-clip`.
n8n debe estar abierto (la ventana de `npx n8n`) mientras publicas.

## 2. App de Meta (modo desarrollo, sin revisión)
1. developers.facebook.com → Mis apps → Crear app (tipo Empresa/Business).
2. Añade el producto **Facebook Login for Business** (o Facebook Login).
3. Configuración de la app → Básica: copia **App ID** y **App Secret** (opcionales, pero así el token no caduca).
4. Herramientas → **Graph API Explorer** → elige tu app → "Generar token de acceso de usuario" con permisos:
   `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`, `instagram_content_publish`
   (si te lo pide: `business_management`). Acepta eligiendo tu Página y tu Instagram.
5. En la app: Configuración → Publicación → pega App ID/Secret → **Detectar…** → pega ese token de usuario.
   Rellena solo: ID de la Página, ID de Instagram y el token de la Página.
6. Pulsa **Guardar cambios**. El LED "Instagram / Facebook" debe quedar en verde.

## 3. Probar
1. En **Clips generados**, pulsa **Aprobar** en un clip → entra a la cola. Para probar ya: **Publicar ahora**.
2. Mira n8n → **Executions**: ahí ves paso a paso si Instagram y Facebook aceptaron el vídeo.
3. La app mantiene la cola: un clip cada N minutos (por defecto 45), aunque cierres y abras la app.
   La cola solo avanza con la app abierta.

## Límites y avisos
- Instagram: máx. 100 publicaciones por API al día. Facebook Reels: máx. 30.
- Reels: vídeo vertical 9:16, mp4 (los clips ya salen así).
- Si Instagram rechaza la subida directa del vídeo (error en el nodo "IG 1 Crear contenedor" o "IG 2 Subir vídeo"),
  copia el mensaje del error de n8n y pásalo: se ajusta.
