# Bandeja única: Messenger + Instagram + WhatsApp

Una sola bandeja web para atender los mensajes de **Facebook Messenger**, **Instagram Direct** y **WhatsApp**
(Cloud API) usando las APIs oficiales de Meta. Python 3.12 + FastAPI + SQLite + httpx.

## Qué resuelve

- **Un solo webhook** para los tres canales: verificación (`hub.challenge`), firma `X-Hub-Signature-256`
  calculada sobre el cuerpo crudo y lectura de los avisos de Messenger (`object: page`), Instagram
  (`object: instagram`) y WhatsApp (`object: whatsapp_business_account`) a un formato común
  (canal, contacto, texto, adjuntos, fecha, id). Los avisos repetidos se ignoran por id de mensaje.
- **Responder por el canal correcto**: Send API de Messenger/Instagram con el token de la página y
  `/{phone_number_id}/messages` de WhatsApp. Respeta la **ventana de 24 horas**: si pasó, no envía y avisa
  que hace falta una plantilla (WhatsApp) o una etiqueta de mensaje (Messenger/Instagram).
- **Bandeja web** protegida con clave: conversaciones de los tres canales con su etiqueta (FB / IG / WA),
  hilo, responder, marcar como resuelta, asignar a un agente, notas internas, filtros y búsqueda.
  Se actualiza sola cada 4 segundos.
- **Respuestas automáticas** opcionales por canal: bienvenida, fuera de horario y palabras clave, en
  `reglas.json` (se relee solo al guardarlo).
- **Aviso al equipo** de conversaciones nuevas o reabiertas por webhook propio (JSON) y/o Telegram.
- **Simulador local** de Meta para la demo: manda avisos firmados de los tres canales y recibe los envíos.
- Guarda los ecos (mensajes contestados desde otra herramienta, por ejemplo Meta Business Suite) y los
  estados de entrega de WhatsApp (enviado, entregado, leído, fallido).
- **Usuarios de WhatsApp sin teléfono** (con nombre de usuario): se atienden por su BSUID (`from_user_id`) y
  se les responde con `recipient` en vez de `to`, como pide Meta desde 2026.
- **Errores de Meta en castellano** con el paso exacto para arreglarlos (token vencido, falta App Review,
  usuario que bloqueó la página, número de prueba, etc.).
- **`python -m bandeja.verificar`**: revisa el `.env` y `reglas.json` del cliente contra Meta sin cambiar nada
  y dice qué falta y cómo arreglarlo.
- **Fotos, audios, videos y documentos de WhatsApp** se ven y se escuchan en la bandeja (botón "ver": la bandeja
  los baja de Meta con `WA_TOKEN`; Meta los guarda unos 30 días).
- **Mensajes desde anuncios** (Click to WhatsApp / Messenger / Instagram): se guarda el título del anuncio.
  **Editados** (Messenger) y **borrados** (Instagram/Messenger): se actualiza el texto en la bandeja.
- **Problemas de configuración a la vista**: firma inválida (clave secreta equivocada) o avisos de otra
  página/número que el del `.env` quedan en el log y en `/salud` con el valor exacto a poner; WhatsApp responde
  desde el número que recibió el mensaje.
- **Etiqueta `HUMAN_AGENT`** opcional (`HUMAN_AGENT=si`): una persona responde en Messenger e Instagram hasta
  7 días después, si la app tiene Human Agent aprobado.

## Pedidos de Workana que cubre

- "Integración de mensajes de Facebook e Instagram con WhatsApp para centralizar la atención."
- "Necesito que todos los mensajes de Instagram, Facebook y WhatsApp lleguen a un solo lugar y que
  varios vendedores puedan responder."
- "Conectar la API oficial de WhatsApp Business (Cloud API) con nuestro sistema y responder desde una web."
- "Bot de respuesta automática fuera de horario para WhatsApp e Instagram."
- "Webhook de Meta que guarde los mensajes en una base de datos y avise al equipo por Telegram."

## Estructura

```
bandeja/
  config.py        variables de entorno (y revisión del .env con "Arreglo: poné ...")
  revisar_reglas.py  revisión de reglas.json con el valor exacto a poner
  verificar.py     python -m bandeja.verificar (solo lectura contra Meta)
  normalizar.py    firma del webhook y lectura de los avisos de los tres canales
  meta.py          cliente de la Graph API (envíos, perfiles, errores de ventana)
  almacen.py       SQLite: conversaciones, mensajes (sin duplicados) y notas
  automaticas.py   bienvenida, fuera de horario y palabras clave (reglas.json)
  avisos.py        aviso al equipo por webhook o Telegram
  servicio.py      lógica: guardar, reaccionar, responder respetando las 24 h
  app.py           FastAPI: /webhook, /api/... y la página
  estatico/bandeja.html
simulador/         Meta falsa (clientes + Graph API) para la demo
demo.py            levanta bandeja + simulador
reglas.json        respuestas automáticas
tests/             pruebas (sin internet ni claves)
```

## Instalar

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt     # Windows
# en Linux/Mac: .venv/bin/python -m pip install -r requirements.txt
```

## Probar en 1 minuto (sin cuentas ni claves)

```bash
.venv/Scripts/python.exe demo.py
```

- Bandeja: http://127.0.0.1:8000 (clave `demo`)
- Simulador: http://127.0.0.1:8001: escribís como cliente de Messenger, Instagram o WhatsApp y ves las
  respuestas (las del agente y las automáticas) y los avisos al equipo.

Arranca con 4 conversaciones de ejemplo, una de ellas de hace 30 horas para ver el bloqueo de la ventana
de 24 h. Con `demo.py --verificar` hace la prueba de punta a punta y sale (imprime `DEMO OK`).

## Pruebas

```bash
.venv/Scripts/python.exe -m pytest
```

160 pruebas. No usan internet: la Graph API, Telegram y el webhook de avisos se simulan con un transporte
httpx falso (`tests/conftest.py`), y la prueba de punta a punta conecta el simulador con la bandeja por
`TestClient`. Cubren firma, verificación, los tres formatos, duplicados, ecos, estados de WhatsApp, envío
por cada canal, ventana de 24 h (propia y error de Meta), reintentos, API con clave, asignación, notas,
automáticas, horario, recarga de reglas y avisos; además (`test_primera_vez.py`, `test_verificar.py`) BSUID,
errores de Meta explicados, HUMAN_AGENT, cada error de `reglas.json` y `.env` con su arreglo, y el verificador
contra una Meta falsa que responde como la documentación (token vencido, de usuario, sin permisos, página sin
suscripción, Instagram sin conectar, número equivocado...); y (`test_adaptacion_real.py`) firma inválida con su
arreglo, avisos de otra cuenta, adjuntos de WhatsApp, anuncios, editados y borrados.

## Configurar con Meta (producción)

1. Copiar `.env.example` a `.env` y completar `META_APP_SECRET`, `META_VERIFY_TOKEN` y `BANDEJA_CLAVE`.
2. Crear una app de tipo **Empresa** en developers.facebook.com y agregar los productos **Messenger**,
   **Instagram** y **WhatsApp**.
3. Webhook: URL `https://tu-dominio/webhook`, token de verificación = `META_VERIFY_TOKEN`.
   - Messenger: suscribir la página a `messages`, `messaging_postbacks`, `message_echoes` y `message_edits`.
   - Instagram: suscribir a `messages` (y `messaging_postbacks` si se usan botones).
   - WhatsApp: suscribir la cuenta de WhatsApp Business al campo `messages`.
4. Tokens: `FB_PAGE_TOKEN` (token de la página, mejor de un usuario del sistema para que no venza),
   `IG_TOKEN` (vacío = usa el de la página), `WA_PHONE_NUMBER_ID` y `WA_TOKEN`. `META_APP_SECRET` es la
   **Clave secreta** (32 letras y números), no el Identificador de la app: si está mal, ningún aviso pasa la firma.
5. Arrancar: `.venv/Scripts/python.exe -m bandeja` (o `uvicorn bandeja.app:crear_app --factory`).

### Permisos de Meta que hacen falta (revisado en la doc oficial el 12-12-2026)

| Canal | Permisos | ¿App Review? |
|---|---|---|
| Messenger | `pages_messaging`, `pages_manage_metadata` (y `pages_show_list`) | **Sí** para clientes reales |
| Instagram (login de Facebook) | `instagram_basic`, `instagram_manage_messages`, `pages_manage_metadata` | Ver abajo |
| Instagram (login de Instagram) | `instagram_business_basic`, `instagram_business_manage_messages` | Ver abajo |
| WhatsApp | `whatsapp_business_messaging` (y `whatsapp_business_management`) | No para el propio negocio |
| Responder entre 24 h y 7 días (Messenger e Instagram) | función **Human Agent** (`HUMAN_AGENT=si`) | **Sí**, siempre |

- **Messenger**: sin App Review la app solo recibe y responde a cuentas con **rol en la app** (administrador,
  desarrollador, tester). Meta lo dice con el error `200` "Cannot message users who are not admins,
  developers or testers of the app until pages_messaging permission is reviewed", y la doc de webhooks pide
  "Advanced Access" para recibir avisos de clientes sin rol. Además la app tiene que estar **publicada (Live)**.
- **Instagram**: la doc de Instagram dice que si la app es del mismo negocio dueño de la cuenta alcanza el
  **Acceso estándar** (sin App Review), pero la página de mensajes de Instagram con login de Facebook dice que
  con acceso estándar solo se le escribe a personas con rol en la app. **Probar con alguien sin rol** antes de
  entregar; si no llega, pedir Acceso avanzado.
- **Human Agent** no existe en modo desarrollo ni con acceso estándar: hay que pedirlo en App Review (con
  video) y solo es para respuestas de una persona (no automáticas). La bandeja nunca lo usa en las automáticas.
- **App Review**: video de uso por permiso, política de privacidad, ícono, categoría y verificación del
  negocio. Suele tardar de unos días a un par de semanas y a veces rechazan y hay que reenviar.
- **Ventana**: errores de Meta verificados `10/2018278` y `10/2534022` (Messenger e Instagram, "This message is
  sent outside of allowed window") y `131047` (WhatsApp). La bandeja no manda nada si ya pasó la ventana.
- **WhatsApp**: el número de prueba que da Meta sirve para desarrollar. Para producción hay que registrar un
  número propio, verificar el negocio y aprobar el nombre visible; los mensajes fuera de las 24 h solo
  con **plantillas aprobadas** (y tienen costo por conversación o por mensaje según la tarifa vigente).

> **Importante:** permisos, nombres de campos, versión de la Graph API, códigos de error, tiempos de
> revisión y precios cambian seguido. Verificarlos en la documentación vigente de Meta
> (developers.facebook.com/docs) antes de presupuestar y de desplegar.
>
> Versión de la Graph API: `v27.0` (la vigente, salió el 04/11/2026; la v21.0 deja de funcionar el
> 21/01/2027). Se cambia con `META_API_VERSION`. Ver el
> [changelog de Meta](https://developers.facebook.com/docs/graph-api/changelog).

## Desplegar

- Necesita **HTTPS público** para que Meta mande el webhook: un VPS con Caddy o Nginx delante, o Render,
  Railway, Fly.io. Para probar desde la PC: un túnel (cloudflared, ngrok).
- Comando: `uvicorn bandeja.app:crear_app --factory --host 0.0.0.0 --port 8000` con el `.env` cargado.
- Usar **un solo proceso** (un worker): SQLite y las tareas en segundo plano están pensadas así. Para
  mucho volumen, pasar a PostgreSQL y una cola (ver checklist).
- Hacer copia de `datos/bandeja.db` (por ejemplo un cron diario).
- Logs: el nivel se cambia con `LOG_LEVEL`. Las URLs de httpx no se loguean para no mostrar tokens.

## PRIMERA VEZ CON EL CLIENTE

Orden recomendado (con pantalla compartida; el cliente inicia sesión, nunca nos pasa su clave):

1. **Pedirle** (antes de la reunión): acceso de administrador a la página de Facebook, la cuenta de Instagram
   en modo **profesional** y conectada a la página, el **Business Manager** (si está verificado, mejor), y si
   quiere WhatsApp, un número que NO esté usando en la app del celular (o aceptar migrarlo). Textos de
   bienvenida, horario y palabras clave para `reglas.json`.
2. **App de Meta** (30-60 min): crear la app tipo Empresa en developers.facebook.com, agregar Messenger,
   Instagram y WhatsApp. Agregar como **tester** a 1 o 2 personas del equipo (Roles): con ellas se prueba todo
   mientras no esté el App Review.
3. **Tokens** (15-30 min): en business.facebook.com > Usuarios del sistema, crear uno, asignarle la página, la
   cuenta de Instagram y la de WhatsApp, y generar un token que no venza con los permisos de la tabla de arriba.
   Pegar en `.env`: `FB_PAGE_TOKEN`, `WA_TOKEN`, `WA_PHONE_NUMBER_ID` (y `FB_PAGE_ID`, `IG_ACCOUNT_ID`,
   `WA_WABA_ID`: si no se saben, el verificador los dice).
4. **Correr el verificador** (1 min):

   ```bash
   .venv/Scripts/python.exe -m bandeja.verificar
   ```

   Solo lee (no manda mensajes). Cada línea es OK, FALTA (con "Arreglo: ...") o AVISO. Revisa: `reglas.json`,
   `.env`, el token de la página (que sea de página y no de usuario, que no venza, permisos), la suscripción de
   la página al webhook, la cuenta de Instagram conectada, el número de WhatsApp, su token y la suscripción de
   la cuenta de WhatsApp. Repetir hasta que no queden FALTA.
5. **Publicar** la bandeja con HTTPS (ver Desplegar), registrar el webhook en Meta con `META_VERIFY_TOKEN` y
   correr `python -m bandeja.verificar --url https://la-bandeja-del-cliente` (prueba /salud y el webhook).
6. **Prueba real** con una cuenta tester: escribir a la página, a Instagram y al número; ver que llegan, que
   salen las automáticas y responder desde la bandeja. Mandar también una foto y un audio por WhatsApp y abrirlos.
   Después, **volver a correr** `python -m bandeja.verificar --url ...`: si la bandeja vio avisos con firma
   inválida o de otra página/número, sale FALTA con el valor exacto (`/salud` lo muestra en `arreglos`).
   - **No llega nada de un canal**: mirar `/salud`. `firmas_invalidas` > 0 = `META_APP_SECRET` equivocado
     (si son solo de Instagram con login de Instagram: `IG_APP_SECRET`). Si está en 0, la página/cuenta no está
     suscripta (lo dice el verificador) o la persona que escribe no tiene rol en la app (sin App Review).
7. **App Review** (días o semanas): pedir `pages_messaging` (Messenger) y, si hace falta, el acceso avanzado de
   Instagram y Human Agent. **Mientras tanto funciona solo con cuentas que tengan rol en la app**: avisarle al
   cliente desde el presupuesto; WhatsApp no depende de esto.

Tiempo total con el cliente: 2-3 h la primera vez (más la espera de App Review).

## CÓMO ADAPTARLO A UN CLIENTE

| Qué | Archivo | Tiempo |
|---|---|---|
| Crear/ajustar la app de Meta, webhook y tokens con el cliente (pantalla compartida) | `.env` | 1-2 h |
| Textos de bienvenida, horario y palabras clave del negocio (después: `python -m bandeja.verificar`, que dice el valor exacto si algo quedó mal) | `reglas.json` | 30 min |
| Lista de agentes y clave | `.env` (`AGENTES`, `BANDEJA_CLAVE`) | 5 min |
| Colores, logo y nombre en la bandeja | `bandeja/estatico/bandeja.html` | 30 min |
| Aviso por Telegram o al sistema del cliente | `.env` (`TELEGRAM_*`, `AVISO_WEBHOOK_URL`) | 15-30 min |
| Usuarios con clave propia por agente (en vez de una clave común) | `bandeja/app.py` (`exigir_clave`) + tabla en `almacen.py` | 2-3 h |
| Enviar plantillas de WhatsApp fuera de las 24 h | `bandeja/meta.py` (cuerpo `type: template`) + botón en el HTML | 2-3 h |
| Etiqueta `HUMAN_AGENT` en Messenger e Instagram (si la tienen aprobada) | `.env` (`HUMAN_AGENT=si`) | 5 min |
| Enviar imágenes/archivos (recibirlos y verlos ya está) | `bandeja/meta.py`, `app.py` | 2-3 h |
| Pasar a PostgreSQL | `bandeja/almacen.py` | 2-3 h |
| Despliegue en VPS/Render con HTTPS y copia de la base | servidor | 1-2 h |
| Probar con el número/página real y ajustar | — | 1 h |

Lo mínimo (Meta + reglas + despliegue) son unas 4 horas; con plantillas y usuarios por agente, 8 o más.

## Qué preguntarle al cliente

1. ¿Qué canales usan hoy y cuáles quieren en la bandeja (página de Facebook, Instagram, número de WhatsApp)?
2. ¿El número de WhatsApp ya está en la app de WhatsApp Business? (para la Cloud API hay que migrarlo o usar
   otro número; deja de funcionar en la app del celular).
3. ¿Tienen Business Manager con el negocio verificado y acceso de administrador a la página y a Instagram?
4. ¿Cuántas personas van a atender y necesitan usuario y clave propios o alcanza una clave común?
5. ¿Qué horario de atención tienen y qué textos quieren para bienvenida, fuera de horario y preguntas frecuentes?
6. ¿Necesitan escribirle a clientes después de 24 h (seguimientos, recordatorios)? Eso requiere plantillas
   aprobadas en WhatsApp y tiene costo.
7. ¿Dónde quieren que avisen los mensajes nuevos (Telegram, su sistema, mail) y dónde se va a alojar
   (servidor propio, hosting, lo contratamos nosotros)?
8. ¿Cuántos mensajes por día reciben aproximadamente?

## Limitaciones conocidas

- Solo texto saliente (los adjuntos entrantes se ven: los de WhatsApp con el botón "ver", que los baja de Meta;
  los de Messenger/Instagram son enlaces de Meta que vencen con el tiempo).
- Reacciones (emoji sobre un mensaje) no se muestran.
- Una clave común para la bandeja; el nombre del agente lo escribe cada uno al entrar.
- No envía plantillas de WhatsApp: fuera de las 24 h avisa y no envía (ver checklist). La etiqueta
  `HUMAN_AGENT` está, pero solo sirve con la función aprobada en App Review.
- Nunca se probó contra Meta real: está hecho y probado con el formato de la documentación oficial.
- Comentarios de publicaciones no están incluidos (solo mensajes directos).

## Licencia

MIT, markbackend. Hecho con ayuda de herramientas de IA.
