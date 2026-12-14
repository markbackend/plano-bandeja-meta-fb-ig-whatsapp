"""Cliente de la Graph API de Meta: enviar respuestas por Messenger, Instagram o WhatsApp y leer perfiles."""

import logging
import re

import httpx

from .config import Config

log = logging.getLogger("bandeja.meta")

# Largo máximo de texto que acepta cada canal (Meta corta o rechaza si se pasa). Instagram: la doc dice "1,000
# bytes" en un lugar y "1,000 characters" en otro (12-12-2026): se corta por bytes UTF-8, que es lo más seguro.
LIMITE_TEXTO = {"messenger": 2000, "instagram": 1000, "whatsapp": 4096}
LIMITE_BYTES = {"instagram": 1000}

# Errores de Meta que significan "pasó la ventana" (código, subcódigo). Verificado el 12-12-2026 en
# developers.facebook.com/docs/messenger-platform/error-codes (la tabla vale para Messenger e Instagram):
#   10/2018278 "This message is sent outside of allowed window. Learn more about the new policy"
#   10/2534022 "This message is sent outside of allowed window." (la que reportan en Instagram)
# y en developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes: 131047.
ERRORES_VENTANA = {
    ("messenger", 10, 2018278), ("instagram", 10, 2018278),
    ("messenger", 10, 2534022), ("instagram", 10, 2534022),
    ("whatsapp", 131047, None),
}

# Ventana de la etiqueta HUMAN_AGENT: 7 días desde el último mensaje del cliente (Messenger e Instagram).
# Necesita la función "Human Agent" aprobada en App Review (no existe en modo desarrollo ni con acceso estándar).
HORAS_HUMAN_AGENT = 7 * 24

# BSUID (business-scoped user ID) de WhatsApp: "US.13491208655302741918" o, con portafolio padre, "ENT.US.xxx".
# Llega en messages[].from_user_id y contacts[].user_id desde abril de 2026; `from` puede faltar en usuarios con
# nombre de usuario. Se les responde con "recipient" en vez de "to" (desde julio de 2026). Doc oficial, consultada
# 12-12-2026: developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids
_BSUID = re.compile(r"^(ENT\.)?[A-Z]{2}\.[A-Za-z0-9]{1,128}$")


def es_bsuid(identificador: str) -> bool:
    """True si es un BSUID (usuario de WhatsApp sin teléfono visible) y no un número de teléfono."""
    return bool(_BSUID.fullmatch(str(identificador or "")))


# ---------------------------------------------------------------- errores de Meta explicados en castellano

_TOKEN_PAGINA = ("Arreglo: generá un token de la PÁGINA que no venza (business.facebook.com > Configuración > Usuarios "
                 "del sistema > tu usuario > Generar token, con la página asignada) y ponelo en FB_PAGE_TOKEN")
_APP_REVIEW = ("la app todavía no tiene {permiso} aprobado en App Review (Acceso avanzado): mientras tanto solo se "
               "puede escribir a cuentas que tengan rol en la app (administrador, desarrollador o tester). Arreglo: "
               "para probar ya, agregá a esa persona en developers.facebook.com > tu app > Roles; para clientes "
               "reales, pedí {permiso} en App Review (tarda días o semanas) con el negocio verificado")
_PERMISOS_WA = ("el token no tiene permiso sobre este número o le falta whatsapp_business_messaging. Arreglo: en "
                "business.facebook.com > Configuración > Usuarios del sistema > tu usuario > Asignar activos, dale "
                "control total de la cuenta de WhatsApp; después Generar token con whatsapp_business_messaging y "
                "whatsapp_business_management y ponelo en WA_TOKEN")

# Messenger e Instagram comparten tabla: developers.facebook.com/docs/messenger-platform/error-codes (12-12-2026).
# Clave: (código, subcódigo) o (código, None) para cualquier subcódigo.
EXPLICACIONES_PAGINA = {
    (10, 2018278): "pasaron más de 24 h desde el último mensaje del cliente. Arreglo: esperá a que vuelva a escribir "
                   "(o usá HUMAN_AGENT=si si la app tiene Human Agent aprobado)",
    (10, 2534022): "pasaron más de 24 h desde el último mensaje del cliente. Arreglo: esperá a que vuelva a escribir "
                   "(o usá HUMAN_AGENT=si si la app tiene Human Agent aprobado)",
    (10, 2018108): "esa persona no puede recibir mensajes de la página ahora (por ejemplo, la bloqueó o no aceptó la "
                   "conversación). Arreglo: no hay nada que configurar; contactala por otro canal",
    (10, 1893063): "la página está restringida temporalmente por Meta por incumplir las políticas de mensajes. Arreglo: "
                   "revisá los avisos en Meta Business Suite > Calidad de la página",
    (10, 2018300): "otra app controla esta conversación (Handover Protocol, por ejemplo un bot de otra empresa). Arreglo: "
                   "en la página > Configuración > Avanzada de mensajería, dejá esta app como receptora principal",
    (10, 2018065): "hace falta un permiso especial (News Messaging) para escribir fuera de la ventana. Arreglo: esperá "
                   "a que el cliente vuelva a escribir",
    (200, 2018028): _APP_REVIEW.format(permiso="pages_messaging"),
    (200, None): _APP_REVIEW.format(permiso="pages_messaging (Messenger) o instagram_manage_messages (Instagram)"),
    (551, None): "esa persona no está recibiendo mensajes de la página (la bloqueó o borró la conversación). "
                 "Arreglo: nada que configurar; contactala por otro canal",
    (100, 2018001): "Meta no encuentra a ese cliente para esta página: el id (PSID/IGSID) es de otra página o de otra "
                    "app. Arreglo: revisá que FB_PAGE_ID / IG_ACCOUNT_ID sean los de la cuenta que recibe los mensajes",
    (100, None): "Meta no reconoce un dato del pedido (casi siempre FB_PAGE_ID o IG_ACCOUNT_ID mal copiado o de otra "
                 "cuenta). Arreglo: corré python -m bandeja.verificar, que dice el id correcto",
    (190, None): "el token venció o es inválido (los de la herramienta de prueba duran 1-2 horas). " + _TOKEN_PAGINA,
    (2018247, None): "falta permiso para leer el perfil del cliente (solo afecta el nombre). Arreglo: poné "
                     "CONSULTAR_PERFILES=no o agregá pages_messaging / instagram_manage_messages al token",
    (4, None): "se pasó el límite de llamadas de la app. Arreglo: esperá unos minutos; si se repite, revisá que no "
               "haya un bucle de envíos",
    (613, None): "se pasó el límite de envíos. Arreglo: esperá unos minutos y volvé a probar",
}

# WhatsApp: developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes (12-12-2026),
# mismos textos que en plano-turnos-whatsapp y plano-ventas-catalogo-whatsapp.
EXPLICACIONES_WHATSAPP = {
    0: "Meta no pudo autenticar el token. Arreglo: generá un token nuevo del usuario del sistema y ponelo en WA_TOKEN",
    3: _PERMISOS_WA, 10: _PERMISOS_WA, 131005: _PERMISOS_WA,
    4: "se pasó el límite de llamadas de la app. Arreglo: esperá unos minutos; si se repite, revisá que no haya un "
       "bucle de envíos",
    80007: "se pasó el límite de la cuenta de WhatsApp. Arreglo: esperá unos minutos y revisá que no haya un bucle "
           "de envíos",
    100: "Meta no reconoce un dato del pedido (casi siempre WA_PHONE_NUMBER_ID mal copiado o de otra cuenta). "
         "Arreglo: copiá el 'Identificador del número de teléfono' (no el número) de developers.facebook.com > tu app "
         "> WhatsApp > Configuración de la API y ponelo en WA_PHONE_NUMBER_ID",
    190: "el token venció o es inválido (el de 'Configuración de la API' dura 24 h). Arreglo: creá un token "
         "permanente de un usuario del sistema en business.facebook.com > Configuración > Usuarios del sistema > "
         "Generar token, y ponelo en WA_TOKEN",
    368: "la cuenta de WhatsApp está restringida por una política de Meta. Arreglo: revisá los avisos en "
         "WhatsApp Manager > Estado de la cuenta y pedí revisión",
    131031: "la cuenta de WhatsApp está bloqueada o restringida (o el PIN de dos pasos no coincide). Arreglo: "
            "revisá WhatsApp Manager > Estado de la cuenta",
    130429: "se llegó al máximo de mensajes por segundo del número. Arreglo: esperá unos segundos y volvé a enviar",
    131056: "demasiados mensajes seguidos al mismo cliente. Arreglo: esperá unos segundos antes de volver a escribirle",
    131026: "no se pudo entregar: ese número no tiene WhatsApp, no aceptó los términos nuevos o usa una versión vieja. "
            "Arreglo: confirmá el número con el cliente",
    131030: "el número de prueba de Meta solo manda a destinatarios autorizados. Arreglo: en developers.facebook.com "
            "> tu app > WhatsApp > Configuración de la API, agregá ese teléfono en 'Para' y confirmalo con el código "
            "que le llega",
    131047: "pasaron más de 24 h desde el último mensaje del cliente: solo se puede mandar una plantilla aprobada. "
            "Arreglo: esperá a que el cliente vuelva a escribir (enviar plantillas no está incluido en este plano)",
    131062: "ese tipo de mensaje no se puede mandar a un usuario sin teléfono (BSUID). Arreglo: mandale un texto o "
            "pedile su número",
    133010: "el número no está registrado en la API de WhatsApp. Arreglo: terminá el registro del número en "
            "WhatsApp Manager > Números de teléfono (verificación por SMS y PIN de dos pasos)",
}


def explicar_error(canal: str, codigo, subcodigo=None) -> str:
    """Explicación en castellano con el paso exacto para un error de Meta ('' si no se conoce)."""
    try:
        codigo = int(codigo)
    except (TypeError, ValueError):
        return ""
    try:
        subcodigo = int(subcodigo) if subcodigo is not None else None
    except (TypeError, ValueError):
        subcodigo = None
    if canal == "whatsapp":
        if 200 <= codigo <= 299:
            return _PERMISOS_WA
        return EXPLICACIONES_WHATSAPP.get(codigo, "")
    if 200 <= codigo <= 299 and (codigo, subcodigo) not in EXPLICACIONES_PAGINA:
        codigo = 200
    return EXPLICACIONES_PAGINA.get((codigo, subcodigo)) or EXPLICACIONES_PAGINA.get((codigo, None), "")


class ErrorMeta(Exception):
    """La Graph API rechazó el pedido o no respondió."""

    def __init__(self, mensaje: str, status: int | None = None, codigo: int | None = None,
                 subcodigo: int | None = None):
        super().__init__(mensaje)
        self.status = status
        self.codigo = codigo
        self.subcodigo = subcodigo


class FueraDeVentana(Exception):
    """Pasaron más de 24 h desde el último mensaje del cliente: Meta no deja mandar texto libre."""


def explicar_ventana(canal: str, horas: int = 24) -> str:
    if canal == "whatsapp":
        return (f"Pasaron más de {horas} h desde el último mensaje del cliente. WhatsApp solo permite enviar "
                "una plantilla aprobada por Meta hasta que el cliente vuelva a escribir. No se envió nada.")
    if horas >= HORAS_HUMAN_AGENT:
        return (f"Pasaron más de 7 días desde el último mensaje del cliente: en {canal.capitalize()} ni la etiqueta "
                "HUMAN_AGENT permite escribirle. Hay que esperar a que vuelva a escribir. No se envió nada.")
    return (f"Pasaron más de {horas} h desde el último mensaje del cliente. En {canal.capitalize()} hace falta "
            "una etiqueta de mensaje (HUMAN_AGENT, hasta 7 días, si la app tiene Human Agent aprobado en App Review: "
            "poné HUMAN_AGENT=si en el .env) o esperar a que el cliente vuelva a escribir. No se envió nada.")


class ClienteMeta:
    def __init__(self, config: Config, http: httpx.Client | None = None):
        self.config = config
        self.http = http or httpx.Client(timeout=15)

    # ------------------------------------------------------------ armado de pedidos

    def _url_y_token(self, canal: str, cuenta_id: str | None = None) -> tuple[str, str]:
        c = self.config
        if canal == "messenger":
            return f"{c.graph_url}/{c.api_version}/{c.fb_page_id or 'me'}/messages", c.fb_token
        if canal == "instagram":
            base = c.ig_graph_url or c.graph_url
            return f"{base}/{c.api_version}/me/messages", c.ig_token
        if canal == "whatsapp":
            # Se responde desde el número que recibió el mensaje (cuenta_id); si no se sabe, WA_PHONE_NUMBER_ID.
            return f"{c.graph_url}/{c.api_version}/{cuenta_id or c.wa_phone_number_id}/messages", c.wa_token
        raise ValueError(f"Canal desconocido: {canal}")

    @staticmethod
    def cuerpo(canal: str, contacto_id: str, texto: str, etiqueta: str | None = None) -> dict:
        if len(texto) > LIMITE_TEXTO[canal]:
            log.warning("El texto para %s tiene %d caracteres: se recorta a %d", canal, len(texto), LIMITE_TEXTO[canal])
            texto = texto[:LIMITE_TEXTO[canal]]
        maximo_bytes = LIMITE_BYTES.get(canal)
        if maximo_bytes and len(texto.encode("utf-8")) > maximo_bytes:
            log.warning("El texto para %s pasa los %d bytes (las tildes ocupan 2): se recorta", canal, maximo_bytes)
            texto = texto.encode("utf-8")[:maximo_bytes].decode("utf-8", "ignore")
        if canal == "whatsapp":
            destino = {"recipient": contacto_id} if es_bsuid(contacto_id) else {"to": contacto_id}
            return {"messaging_product": "whatsapp", "recipient_type": "individual", **destino,
                    "type": "text", "text": {"preview_url": False, "body": texto}}
        # Messenger e Instagram usan la misma Send API. RESPONSE = respuesta dentro de la ventana de 24 h;
        # MESSAGE_TAG + tag HUMAN_AGENT = respuesta de una persona entre las 24 h y los 7 días.
        if etiqueta:
            return {"recipient": {"id": contacto_id}, "messaging_type": "MESSAGE_TAG", "tag": etiqueta,
                    "message": {"text": texto}}
        return {"recipient": {"id": contacto_id}, "messaging_type": "RESPONSE", "message": {"text": texto}}

    # ------------------------------------------------------------ envío

    def enviar_texto(self, canal: str, contacto_id: str, texto: str, etiqueta: str | None = None,
                     cuenta_id: str | None = None) -> str | None:
        """Envía un texto y devuelve el id que le asignó Meta. Reintenta una vez si Meta está saturado.

        cuenta_id (solo WhatsApp): phone_number_id que recibió el mensaje del cliente; se responde desde ese número.
        """
        url, token = self._url_y_token(canal, cuenta_id if canal == "whatsapp" else None)
        if not token:
            raise ErrorMeta(f"El canal {canal} no tiene token configurado (revisá el .env)")
        cuerpo = self.cuerpo(canal, contacto_id, texto, etiqueta)
        encabezados = {"Authorization": f"Bearer {token}"}
        for intento in range(2):
            try:
                r = self.http.post(url, json=cuerpo, headers=encabezados)
            except httpx.HTTPError as error:
                if intento == 0:
                    log.warning("Error de red enviando por %s (%s), reintento", canal, error)
                    continue
                raise ErrorMeta(f"No se pudo conectar con Meta: {error}") from error
            if r.status_code < 400:
                datos = r.json()
                if canal == "whatsapp":
                    return (datos.get("messages") or [{}])[0].get("id")
                return datos.get("message_id")
            if r.status_code in (429, 500, 502, 503, 504) and intento == 0:
                log.warning("Meta respondió %s enviando por %s, reintento", r.status_code, canal)
                continue
            self._lanzar_error(canal, r)
        return None  # inalcanzable: el bucle siempre devuelve o lanza

    @staticmethod
    def _lanzar_error(canal: str, r: httpx.Response):
        try:
            error = r.json().get("error") or {}
        except ValueError:
            error = {}
        codigo, subcodigo = error.get("code"), error.get("error_subcode")
        mensaje = error.get("message") or r.text[:300] or f"HTTP {r.status_code}"
        if (canal, codigo, subcodigo) in ERRORES_VENTANA or (canal, codigo, None) in ERRORES_VENTANA:
            raise FueraDeVentana(explicar_ventana(canal))
        log.error("Meta rechazó el envío por %s: %s (código %s/%s)", canal, mensaje, codigo, subcodigo)
        explicacion = explicar_error(canal, codigo, subcodigo)
        raise ErrorMeta(f"Meta rechazó el envío: {mensaje}" + (f" -> {explicacion}" if explicacion else ""),
                        status=r.status_code, codigo=codigo, subcodigo=subcodigo)

    # ------------------------------------------------------------ adjuntos de WhatsApp

    def descargar_media(self, media_id: str) -> tuple[bytes, str]:
        """Foto, audio, video o documento que mandó un cliente de WhatsApp: (contenido, tipo MIME).

        Doc (WhatsApp Cloud API, Media): GET /{media-id} con WA_TOKEN devuelve url (dura 5 minutos) y mime_type;
        después GET a esa url con el mismo token. Meta guarda la media unos 30 días.
        """
        c = self.config
        if not c.wa_token:
            raise ErrorMeta("WhatsApp no tiene token configurado. Arreglo: poné el token en WA_TOKEN")
        encabezados = {"Authorization": f"Bearer {c.wa_token}"}
        try:
            r = self.http.get(f"{c.graph_url}/{c.api_version}/{media_id}", headers=encabezados)
            if r.status_code >= 400:
                self._lanzar_error("whatsapp", r)
            datos = r.json()
            if not datos.get("url"):
                raise ErrorMeta("Meta no devolvió la dirección del archivo (puede haber vencido: guarda unos 30 días)")
            archivo = self.http.get(datos["url"], headers=encabezados, follow_redirects=True)
        except httpx.HTTPError as error:
            raise ErrorMeta(f"No se pudo descargar el archivo de WhatsApp: {error}") from error
        except ValueError as error:
            raise ErrorMeta("Meta respondió algo que no es JSON al pedir el archivo") from error
        if archivo.status_code >= 400:
            raise ErrorMeta(f"Meta no entregó el archivo (HTTP {archivo.status_code}); probá de nuevo")
        tipo = datos.get("mime_type") or archivo.headers.get("content-type") or "application/octet-stream"
        return archivo.content, tipo

    # ------------------------------------------------------------ perfiles

    def perfil(self, canal: str, contacto_id: str) -> str | None:
        """Nombre del cliente de Messenger/Instagram (el webhook no lo trae). None si no se puede leer."""
        if canal == "whatsapp":
            return None  # WhatsApp ya manda el nombre en el webhook
        c = self.config
        if canal == "messenger":
            base, token, campos = c.graph_url, c.fb_token, "first_name,last_name"
        else:
            base, token, campos = c.ig_graph_url or c.graph_url, c.ig_token, "name,username"
        if not token:
            return None
        try:
            r = self.http.get(f"{base}/{c.api_version}/{contacto_id}", params={"fields": campos},
                              headers={"Authorization": f"Bearer {token}"})
            if r.status_code >= 400:
                log.info("No se pudo leer el perfil %s de %s (HTTP %s)", contacto_id, canal, r.status_code)
                return None
            d = r.json()
        except (httpx.HTTPError, ValueError) as error:
            log.info("No se pudo leer el perfil %s de %s: %s", contacto_id, canal, error)
            return None
        if canal == "messenger":
            nombre = " ".join(p for p in (d.get("first_name"), d.get("last_name")) if p)
        else:
            nombre = d.get("name") or (f"@{d['username']}" if d.get("username") else "")
        return nombre or None
