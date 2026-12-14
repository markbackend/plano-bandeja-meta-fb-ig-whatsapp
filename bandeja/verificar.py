"""Primera conexión real: revisa el .env y reglas.json del cliente contra Meta SIN cambiar nada.

    .venv/Scripts/python.exe -m bandeja.verificar                         (usa el .env de la carpeta)
    .venv/Scripts/python.exe -m bandeja.verificar --env otro.env --url https://bandeja.ejemplo.com

Solo hace pedidos de LECTURA (GET) a la Graph API: la página y su token (tipo, permisos, vencimiento), la
suscripción de la página al webhook, la cuenta de Instagram conectada, el número de WhatsApp, su token y la
suscripción de la cuenta de WhatsApp; con --url, también /salud y la verificación del webhook del servidor
publicado. No manda mensajes ni crea nada. Cada línea dice OK, FALTA (no va a andar; trae el paso exacto) o AVISO
(anda, pero ojo). Sale con código 1 si hay alguna FALTA. Nunca muestra tokens ni claves.

Formatos según la documentación oficial (consultada 12-12-2026):
- GET /debug_token?input_token=...      developers.facebook.com/docs/graph-api/reference/debug_token
- GET /{page-id}/subscribed_apps        developers.facebook.com/docs/messenger-platform/webhooks
  (data[] con id de la app y subscribed_fields; vacío = la página no tiene apps suscriptas)
- GET /{page-id}?fields=instagram_business_account   (Instagram con inicio de sesión de Facebook)
- graph.instagram.com/{v}/me?fields=user_id,username (Instagram con inicio de sesión de Instagram)
  developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/messaging-api
- GET /{phone-number-id}?fields=...     y  GET /{waba-id}/subscribed_apps  (WhatsApp)
- Códigos de error: docs/messenger-platform/error-codes y whatsapp/support/error-codes
"""

import argparse
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .config import RAIZ, Config, ErrorConfig, revisar_entorno
from .meta import explicar_error
from .revisar_reglas import revisar_archivo

TOKEN_SISTEMA = ("business.facebook.com > Configuración > Usuarios del sistema > tu usuario > Asignar activos "
                 "(la página, la cuenta de Instagram y la de WhatsApp) > Generar token")
APP_REVIEW_FB = ("pages_messaging requiere App Review (Acceso avanzado) para escribirle a clientes reales: mientras "
                 "tanto la bandeja funciona solo con cuentas que tengan rol en la app (administrador, desarrollador o "
                 "tester; se agregan en developers.facebook.com > tu app > Roles). Desde la API no se puede ver si "
                 "ya está aprobado: miralo en developers.facebook.com > tu app > Revisión de la app")
APP_REVIEW_IG = ("instagram_manage_messages / instagram_business_manage_messages: si la app es del mismo negocio "
                 "dueño de la cuenta, la doc de Instagram dice que alcanza el Acceso estándar (sin App Review), pero la "
                 "de mensajes con inicio de sesión de Facebook dice que con acceso estándar solo se le escribe a "
                 "personas con rol en la app. Antes de entregar, probá con alguien SIN rol en la app; si no llega, "
                 "pedí Acceso avanzado en App Review. Además la app tiene que estar publicada (modo Live)")


@dataclass
class Informe:
    lineas: list[tuple[str, str]] = field(default_factory=list)
    secretos: tuple[str, ...] = ()

    def _agregar(self, nivel: str, texto: str) -> None:
        for secreto in self.secretos:
            if secreto and len(secreto) >= 6:
                texto = texto.replace(secreto, "***")
        self.lineas.append((nivel, texto))

    def ok(self, texto: str) -> None:
        self._agregar("OK", texto)

    def falta(self, texto: str) -> None:
        self._agregar("FALTA", texto)

    def aviso(self, texto: str) -> None:
        self._agregar("AVISO", texto)

    @property
    def faltas(self) -> int:
        return sum(1 for n, _ in self.lineas if n == "FALTA")

    @property
    def avisos(self) -> int:
        return sum(1 for n, _ in self.lineas if n == "AVISO")

    def texto(self) -> str:
        cuerpo = "\n".join(f"{nivel:<6}{texto}" for nivel, texto in self.lineas)
        if self.faltas:
            final = (f"\nResultado: {self.faltas} cosa(s) por arreglar y {self.avisos} aviso(s). Arreglá las FALTA y "
                     "volvé a correr este comando.")
        else:
            final = (f"\nResultado: todo lo que se puede revisar sin mandar mensajes está bien ({self.avisos} "
                     "aviso(s)). Siguiente paso: escribirle a la página, a Instagram y al número desde una cuenta "
                     "con rol en la app y responder desde la bandeja.")
        return cuerpo + final


class _Graph:
    """GET a la Graph API con el token en el encabezado. Devuelve (datos, error) y nunca lanza."""

    def __init__(self, http: httpx.Client):
        self.http = http

    def get(self, url: str, token: str, **params) -> tuple[dict | None, dict | None]:
        try:
            r = self.http.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            return None, {"code": None, "message": f"sin conexión con Meta ({type(e).__name__})"}
        try:
            datos = r.json()
        except ValueError:
            datos = {}
        if r.status_code >= 400 or (isinstance(datos, dict) and "error" in datos):
            error = (datos.get("error") if isinstance(datos, dict) else None) or {}
            return None, {"code": error.get("code"), "subcode": error.get("error_subcode"),
                          "message": error.get("message") or f"HTTP {r.status_code}"}
        return (datos if isinstance(datos, dict) else {}), None


def _error_meta(canal: str, error: dict) -> str:
    explicacion = explicar_error(canal, error.get("code"), error.get("subcode"))
    codigo = f" (código {error['code']})" if error.get("code") is not None else ""
    return f"Meta respondió{codigo}: {error.get('message')}" + (f". Qué pasa: {explicacion}" if explicacion else "")


def _fecha(valor) -> str:
    try:
        return datetime.fromtimestamp(int(valor), tz=timezone.utc).strftime("%d-%m-%Y %H:%M UTC")
    except (TypeError, ValueError, OverflowError, OSError):
        return str(valor)


def _debug_token(graph: _Graph, base: str, token: str, canal: str, variable: str,
                 informe: Informe) -> dict | None:
    """Datos del token (tipo, permisos, vencimiento, app). None si Meta no deja leerlos (no es grave)."""
    datos, error = graph.get(f"{base}/debug_token", token, input_token=token)
    if error:
        informe.aviso(f"No se pudieron leer los permisos de {variable} ({_error_meta(canal, error)}). No es grave si "
                      "lo demás da OK; los permisos se ven en developers.facebook.com > Herramientas > Depurador de "
                      "tokens de acceso")
        return None
    d = datos.get("data") or {}
    if d.get("is_valid") is False:
        informe.falta(f"{variable} no es válido o venció. " + explicar_error(canal, 190))
        return None
    vence = d.get("expires_at")
    if vence not in (0, None, "0"):
        informe.falta(f"{variable} vence el {_fecha(vence)} (es temporal: la bandeja deja de responder ese día). "
                      f"Arreglo: generá uno que no venza en {TOKEN_SISTEMA} y ponelo en {variable}")
    else:
        informe.ok(f"{variable} no vence")
    return d


def _permisos(d: dict | None, necesarios: list[str], variable: str, informe: Informe, que: str) -> None:
    if d is None:
        return
    tiene = set(d.get("scopes") or [])
    faltan = [p for p in necesarios if p not in tiene]
    if faltan:
        informe.falta(f"{variable} no tiene {', '.join(faltan)} ({que}). Arreglo: en {TOKEN_SISTEMA} marcá "
                      f"{', '.join(faltan)} y pegá el token nuevo en {variable}")
    else:
        informe.ok(f"{variable} con permisos {', '.join(necesarios)}")


# ---------------------------------------------------------------- Messenger

def _revisar_messenger(graph: _Graph, c: Config, base: str, informe: Informe) -> tuple[dict | None, str]:
    """Página, token y suscripción. Devuelve (datos del token, id de la página)."""
    datos, error = graph.get(f"{base}/me", c.fb_token, fields="id,name")
    if error:
        informe.falta(f"Messenger (FB_PAGE_TOKEN): {_error_meta('messenger', error)}")
        return None, ""
    pagina_id, nombre = str(datos.get("id") or ""), datos.get("name") or "?"
    d = _debug_token(graph, base, c.fb_token, "messenger", "FB_PAGE_TOKEN", informe)
    if d is not None and str(d.get("type") or "").upper() == "USER":
        informe.falta(f"FB_PAGE_TOKEN es un token de USUARIO ({nombre}), no de la página: la Send API lo rechaza. "
                      f"Arreglo: generá el token de la página en {TOKEN_SISTEMA} (o GET /me/accounts con ese usuario "
                      "y copiá el access_token de la página) y ponelo en FB_PAGE_TOKEN")
        return d, ""
    if c.fb_page_id and c.fb_page_id != pagina_id:
        informe.falta(f"FB_PAGE_ID={c.fb_page_id} no es la página del token ({nombre}, id {pagina_id}). Arreglo: poné "
                      f"FB_PAGE_ID={pagina_id}")
    elif not c.fb_page_id:
        informe.aviso(f"FB_PAGE_ID vacío: se usa /me. Arreglo: poné FB_PAGE_ID={pagina_id}")
    informe.ok(f"Página de Facebook: {nombre} (id {pagina_id})")
    _permisos(d, ["pages_messaging", "pages_manage_metadata"], "FB_PAGE_TOKEN", informe,
              "sin pages_messaging no responde; sin pages_manage_metadata no se suscribe al webhook")
    informe.aviso(APP_REVIEW_FB)

    subs, error = graph.get(f"{base}/{pagina_id}/subscribed_apps", c.fb_token)
    if error:
        informe.aviso(f"No se pudo ver si la página manda los mensajes a la app ({_error_meta('messenger', error)})")
        return d, pagina_id
    apps = [a for a in subs.get("data") or [] if isinstance(a, dict)]
    app_id = str((d or {}).get("app_id") or "")
    propia = next((a for a in apps if app_id and str(a.get("id")) == app_id), None)
    if propia is None and not app_id and len(apps) == 1:
        propia = apps[0]
    comando = (f"curl -X POST \"https://graph.facebook.com/{c.api_version}/{pagina_id}/subscribed_apps"
               "?subscribed_fields=messages,messaging_postbacks,message_echoes,message_edits"
               "&access_token=<FB_PAGE_TOKEN>\"")
    if propia is None:
        informe.falta("La página no está suscripta a esta app: los mensajes de Messenger NO llegan al webhook. "
                      "Arreglo: developers.facebook.com > tu app > Messenger > Configuración de la API > Webhooks > "
                      "Agregar suscripciones (messages, messaging_postbacks, message_echoes, message_edits), o: "
                      f"{comando}")
        return d, pagina_id
    campos = set(propia.get("subscribed_fields") or [])
    if "messages" not in campos:
        informe.falta("La página está conectada a la app pero sin el campo messages: no llegan los mensajes. "
                      f"Arreglo: {comando}")
    else:
        extras = [f for f in ("messaging_postbacks", "message_echoes", "message_edits") if f not in campos]
        informe.ok(f"La página manda los mensajes a la app ({propia.get('name') or propia.get('id')})")
        if extras:
            informe.aviso(f"Falta suscribir {', '.join(extras)} (botones, respuestas hechas desde Meta Business Suite y "
                          f"mensajes editados). Arreglo: {comando}")
    return d, pagina_id


# ---------------------------------------------------------------- Instagram

def _revisar_instagram(graph: _Graph, c: Config, base: str, token_fb: dict | None, pagina_id: str,
                       informe: Informe) -> None:
    if c.ig_graph_url:  # Instagram con inicio de sesión de Instagram (graph.instagram.com)
        ig_base = f"{c.ig_graph_url.rstrip('/')}/{c.api_version}"
        datos, error = graph.get(f"{ig_base}/me", c.ig_token, fields="user_id,username")
        if error:
            informe.falta(f"Instagram (IG_TOKEN en {c.ig_graph_url}): {_error_meta('instagram', error)}. Si el token "
                          "es de una página de Facebook, borrá IG_GRAPH_URL (queda vacío)")
            return
        ig_id = str(datos.get("user_id") or datos.get("id") or "")
        informe.ok(f"Instagram: @{datos.get('username') or '?'} (id {ig_id})")
        if c.ig_account_id and c.ig_account_id not in (ig_id, str(datos.get("id") or "")):
            informe.falta(f"IG_ACCOUNT_ID={c.ig_account_id} no es la cuenta del token. Arreglo: poné IG_ACCOUNT_ID={ig_id}")
        subs, error = graph.get(f"{ig_base}/me/subscribed_apps", c.ig_token)
        if error:
            informe.aviso(f"No se pudo ver la suscripción de Instagram ({_error_meta('instagram', error)}). Revisá en "
                          "developers.facebook.com > tu app > Instagram > Configuración de la API > Webhooks que el "
                          "campo messages esté suscripto")
        else:
            campos = {f for a in subs.get("data") or [] if isinstance(a, dict)
                      for f in a.get("subscribed_fields") or []}
            if "messages" in campos:
                informe.ok("La cuenta de Instagram manda los mensajes a la app")
            else:
                informe.falta("La cuenta de Instagram no está suscripta al campo messages: los mensajes NO llegan. "
                              f"Arreglo: curl -X POST \"{ig_base}/me/subscribed_apps?subscribed_fields=messages"
                              "&access_token=<IG_TOKEN>\" (o en el panel de la app > Instagram > Webhooks)")
        informe.aviso(APP_REVIEW_IG)
        return

    # Instagram con inicio de sesión de Facebook: la cuenta va conectada a la página y usa su token.
    if not pagina_id:
        informe.falta("Instagram necesita la página de Facebook (FB_PAGE_TOKEN) a la que está conectada la cuenta, o "
                      "IG_GRAPH_URL=https://graph.instagram.com con un token de Instagram en IG_TOKEN")
        return
    datos, error = graph.get(f"{base}/{pagina_id}", c.ig_token, fields="instagram_business_account{id,username}")
    if error:
        informe.falta(f"Instagram (IG_TOKEN): {_error_meta('instagram', error)}")
        return
    cuenta = datos.get("instagram_business_account") or {}
    ig_id = str(cuenta.get("id") or "")
    if not ig_id:
        texto = ("La página no tiene una cuenta profesional de Instagram conectada: no llegan mensajes de Instagram. "
                 "Arreglo: en la app de Instagram pasá la cuenta a profesional (Empresa o Creador) y conectala en "
                 "Meta Business Suite > Configuración > Cuentas de Instagram")
        if c.ig_account_id:
            informe.falta(texto)
        else:
            informe.aviso(texto + " (si el cliente no usa Instagram, ignorá este aviso)")
        return
    informe.ok(f"Instagram conectado a la página: @{cuenta.get('username') or '?'} (id {ig_id})")
    if c.ig_account_id and c.ig_account_id != ig_id:
        informe.falta(f"IG_ACCOUNT_ID={c.ig_account_id} no es la cuenta conectada. Arreglo: poné IG_ACCOUNT_ID={ig_id}")
    elif not c.ig_account_id:
        informe.aviso(f"IG_ACCOUNT_ID vacío. Arreglo: poné IG_ACCOUNT_ID={ig_id}")
    if c.ig_token == c.fb_token:
        _permisos(token_fb, ["instagram_basic", "instagram_manage_messages"], "FB_PAGE_TOKEN", informe,
                  "sin ellos no se leen ni responden los mensajes de Instagram")
    informe.aviso("Instagram (inicio de sesión de Facebook): además de la página, en developers.facebook.com > tu app "
                  "> Webhooks > objeto Instagram tiene que estar suscripto el campo messages (no se puede leer "
                  "desde acá), y en la app de Instagram > Configuración > Mensajes > Herramientas conectadas, "
                  "'Permitir acceso a los mensajes' activado")
    informe.aviso(APP_REVIEW_IG)


# ---------------------------------------------------------------- WhatsApp

def _revisar_whatsapp(graph: _Graph, c: Config, base: str, informe: Informe) -> None:
    datos, error = graph.get(f"{base}/{c.wa_phone_number_id}", c.wa_token,
                             fields="display_phone_number,verified_name,quality_rating,code_verification_status,"
                                    "name_status")
    if error:
        informe.falta(f"Número de WhatsApp (WA_PHONE_NUMBER_ID): {_error_meta('whatsapp', error)}")
        return
    informe.ok(f"Número de WhatsApp: {datos.get('display_phone_number', '?')} "
               f"({datos.get('verified_name') or 'sin nombre visible'})")
    calidad = str(datos.get("quality_rating") or "").upper()
    if calidad in ("RED", "YELLOW"):
        informe.aviso(f"La calidad del número está en {calidad}: Meta puede limitar los envíos. Revisá las quejas en "
                      "WhatsApp Manager > Números de teléfono > Calidad")
    verificacion = str(datos.get("code_verification_status") or "").upper()
    if verificacion and verificacion != "VERIFIED":
        informe.aviso(f"El número figura {verificacion} (no verificado). Arreglo: en WhatsApp Manager > Números de "
                      "teléfono, verificalo con el código por SMS o llamada")
    nombre = str(datos.get("name_status") or "").upper()
    if nombre and nombre not in ("APPROVED", "AVAILABLE_WITHOUT_REVIEW"):
        informe.aviso(f"El nombre visible está {nombre}: hasta que Meta lo apruebe, el número puede tener límites de "
                      "envío")
    d = _debug_token(graph, base, c.wa_token, "whatsapp", "WA_TOKEN", informe)
    _permisos(d, ["whatsapp_business_messaging"], "WA_TOKEN", informe, "sin él no manda mensajes")
    wabas: list[str] = []
    for g in (d or {}).get("granular_scopes") or []:
        if isinstance(g, dict) and g.get("scope") in ("whatsapp_business_management", "whatsapp_business_messaging"):
            for i in g.get("target_ids") or []:
                if str(i) not in wabas:
                    wabas.append(str(i))
    waba = c.wa_waba_id
    if waba and wabas and waba not in wabas:
        informe.falta(f"WA_WABA_ID={waba} no es una de las cuentas del token. Arreglo: poné WA_WABA_ID={wabas[0]}")
        return
    if not waba and len(wabas) == 1:
        waba = wabas[0]
    if not waba:
        informe.aviso("No se revisó si la cuenta de WhatsApp manda los mensajes al webhook: poné WA_WABA_ID (WhatsApp "
                      "Manager > Configuración de la cuenta > Identificador de la cuenta)")
        return
    subs, error = graph.get(f"{base}/{waba}/subscribed_apps", c.wa_token)
    if error:
        informe.aviso(f"No se pudo ver si la app recibe los mensajes de WhatsApp ({_error_meta('whatsapp', error)})")
        return
    if not [a for a in subs.get("data") or [] if isinstance(a, dict)]:
        informe.falta("Ninguna app está suscripta a la cuenta de WhatsApp: los mensajes NO llegan al webhook. Arreglo: "
                      "developers.facebook.com > tu app > WhatsApp > Configuración > Webhook > Administrar, suscribí "
                      f"el campo messages (o: curl -X POST \"https://graph.facebook.com/{c.api_version}/{waba}/"
                      "subscribed_apps\" -H \"Authorization: Bearer <WA_TOKEN>\")")
    else:
        informe.ok("La cuenta de WhatsApp manda los mensajes a la app")


# ---------------------------------------------------------------- servidor publicado

def _revisar_servidor(c: Config, url: str, http: httpx.Client, informe: Informe) -> None:
    url = url.rstrip("/")
    if not url.startswith("https://"):
        informe.aviso(f"--url {url}: Meta necesita una URL https pública (para probar: un túnel con cloudflared o "
                      "ngrok)")
        return
    try:
        r = http.get(f"{url}/salud")
    except httpx.HTTPError as e:
        informe.aviso(f"El servidor no responde en {url} ({type(e).__name__}). Si todavía no lo publicaste, está "
                      "bien; si ya está, revisá que esté prendido")
        return
    if r.status_code != 200:
        informe.aviso(f"{url}/salud respondió {r.status_code}: ¿es la URL de esta bandeja?")
        return
    informe.ok(f"El servidor responde en {url}")
    try:
        salud = r.json() or {}
        problemas = int(salud.get("reglas_con_problemas") or 0)
        firmas = int(salud.get("firmas_invalidas") or 0)
        arreglos = [str(a) for a in salud.get("arreglos") or [] if a]
    except (ValueError, AttributeError, TypeError):
        problemas, firmas, arreglos = 0, 0, []
    if firmas:
        informe.falta(f"El servidor recibió {firmas} aviso(s) de Meta con firma inválida: esos mensajes se perdieron. "
                      "Arreglo: en el .env del servidor poné en META_APP_SECRET la Clave secreta de la app "
                      "(developers.facebook.com > tu app > Configuración > Básica > Mostrar) y reinicialo")
    for arreglo in arreglos:
        if "firma inválida" not in arreglo:
            informe.falta(f"El servidor avisa: {arreglo}")
    if problemas:
        informe.falta(f"El reglas.json del servidor tiene {problemas} problema(s). Arreglo: corré este comando en el "
                      "servidor o copiale el reglas.json revisado")
    try:
        r = http.get(f"{url}/webhook", params={"hub.mode": "subscribe", "hub.challenge": "1234",
                                               "hub.verify_token": c.verify_token})
    except httpx.HTTPError:
        return
    if r.status_code == 200 and r.text.strip() == "1234":
        informe.ok(f"Webhook listo para registrar en Meta: {url}/webhook")
    else:
        informe.falta(f"{url}/webhook no acepta el META_VERIFY_TOKEN de este .env (respondió {r.status_code}). "
                      "Arreglo: usá el mismo .env en el servidor y reinicialo")


# ---------------------------------------------------------------- todo junto

def verificar(c: Config, http: httpx.Client | None = None, url: str = "") -> Informe:
    """Corre todas las revisiones de solo lectura y devuelve el informe (no imprime)."""
    informe = Informe(secretos=(c.fb_token, c.ig_token, c.wa_token, c.app_secret, c.ig_app_secret, c.verify_token,
                                c.clave_bandeja, c.telegram_token))
    propio = http is None
    http = http or httpx.Client(timeout=httpx.Timeout(15, connect=5))
    try:
        # 1. reglas.json (sin red). La bandeja arranca igual con problemas, pero esas automáticas no andan.
        problemas = revisar_archivo(c.reglas_path)
        if not c.reglas_path.exists():
            informe.aviso(f"No existe {c.reglas_path.name}: no hay respuestas automáticas (bienvenida, horario, "
                          "palabras clave)")
        elif problemas:
            for p in problemas:
                informe.falta(f"{c.reglas_path.name}: {p}")
        else:
            informe.ok(f"{c.reglas_path.name} sin problemas")
        for nombre, valor in (("META_APP_SECRET", c.app_secret), ("IG_APP_SECRET", c.ig_app_secret)):
            if valor and not re.fullmatch(r"[0-9a-f]{32}", valor):
                informe.aviso(f"{nombre} tiene {len(valor)} caracteres y la clave secreta de una app de Meta suele tener "
                              "32 (letras a-f y números). Si los mensajes no llegan, copiá de nuevo developers.facebook"
                              ".com > tu app > Configuración > Básica > Clave secreta de la app (Mostrar)")
        if len(c.clave_bandeja) < 12:
            informe.falta("BANDEJA_CLAVE es corta: cualquiera podría adivinarla. Arreglo: poné una clave de 12 "
                          "caracteres o más")
        if not c.canales_activos():
            informe.falta("No hay ningún canal con token: la bandeja recibe pero no puede responder. Arreglo: completá "
                          "FB_PAGE_TOKEN y/o WA_TOKEN + WA_PHONE_NUMBER_ID")
        graph = _Graph(http)
        base = f"{c.graph_url.rstrip('/')}/{c.api_version}"
        # 2. Messenger e Instagram
        token_fb, pagina_id = None, ""
        if c.fb_token:
            token_fb, pagina_id = _revisar_messenger(graph, c, base, informe)
        else:
            informe.aviso("FB_PAGE_TOKEN vacío: Messenger desactivado")
        if c.ig_token:
            _revisar_instagram(graph, c, base, token_fb, pagina_id, informe)
        else:
            informe.aviso("IG_TOKEN y FB_PAGE_TOKEN vacíos: Instagram desactivado")
        if c.human_agent:
            informe.aviso("HUMAN_AGENT=si: Meta rechaza la etiqueta si la app no tiene la función Human Agent aprobada "
                          "en App Review (no existe en modo desarrollo). Si no está aprobada, poné HUMAN_AGENT=no")
        # 3. WhatsApp
        if c.wa_token and c.wa_phone_number_id:
            _revisar_whatsapp(graph, c, base, informe)
        elif c.wa_token or c.wa_phone_number_id:
            informe.falta("WhatsApp necesita WA_TOKEN y WA_PHONE_NUMBER_ID juntos. Arreglo: completá el que falta "
                          "(developers.facebook.com > tu app > WhatsApp > Configuración de la API)")
        else:
            informe.aviso("WA_TOKEN vacío: WhatsApp desactivado")
        # 4. Servidor publicado (opcional)
        if url:
            _revisar_servidor(c, url, http, informe)
    finally:
        if propio:
            http.close()
    return informe


def main(argv: list[str] | None = None, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Revisa el .env y reglas.json del cliente contra Meta (solo lectura).")
    parser.add_argument("--env", default=str(RAIZ / ".env"), help="archivo .env (por defecto el de la carpeta)")
    parser.add_argument("--url", default="", help="URL pública de la bandeja ya publicada (https://...), opcional")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.getLogger("bandeja").setLevel(logging.ERROR)  # lo mismo sale en el informe, sin repetir
    if not Path(args.env).exists():
        print(f"FALTA {args.env} no existe. Arreglo: copiá .env.example a .env y completalo")
        return 1
    from dotenv import dotenv_values
    import os
    valores = {k: v or "" for k, v in dotenv_values(args.env).items()}
    errores = revisar_entorno(valores)
    if errores:
        print("\n".join(f"FALTA {e}" for e in errores))
        print("\nResultado: arreglá esos valores del .env y volvé a correr este comando.")
        return 1
    anteriores = {k: os.environ.get(k) for k in valores}
    os.environ.update(valores)
    try:
        config = Config.desde_entorno(cargar_env=False)
    except ErrorConfig as e:
        print(f"FALTA {e}")
        return 1
    finally:
        for k, v in anteriores.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    informe = verificar(config, http, args.url)
    print(informe.texto())
    return 1 if informe.faltas else 0


if __name__ == "__main__":
    sys.exit(main())
