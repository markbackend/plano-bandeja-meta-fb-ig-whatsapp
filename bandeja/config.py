"""Configuración por variables de entorno (archivo .env en la raíz del proyecto)."""

import difflib
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
log = logging.getLogger("bandeja.config")

CANALES = ("messenger", "instagram", "whatsapp")


class ErrorConfig(Exception):
    """Falta o está mal una variable de entorno obligatoria."""


def _bool(valor: str | None, defecto: bool = False) -> bool:
    if valor is None or valor.strip() == "":
        return defecto
    return valor.strip().lower() in ("1", "si", "sí", "true", "yes", "on")


def _ruta(valor: str) -> Path:
    ruta = Path(valor)
    return ruta if ruta.is_absolute() else RAIZ / ruta


# Nombres que la gente escribe en vez de la zona horaria de verdad.
_ZONAS_COMUNES = {
    "argentina": "America/Argentina/Buenos_Aires", "buenos aires": "America/Argentina/Buenos_Aires",
    "caba": "America/Argentina/Buenos_Aires", "art": "America/Argentina/Buenos_Aires",
    "gmt-3": "America/Argentina/Buenos_Aires", "utc-3": "America/Argentina/Buenos_Aires",
    "america/buenos_aires": "America/Argentina/Buenos_Aires",
    "uruguay": "America/Montevideo", "chile": "America/Santiago", "paraguay": "America/Asuncion",
    "bolivia": "America/La_Paz", "peru": "America/Lima", "perú": "America/Lima", "colombia": "America/Bogota",
    "ecuador": "America/Guayaquil", "venezuela": "America/Caracas", "mexico": "America/Mexico_City",
    "méxico": "America/Mexico_City", "cdmx": "America/Mexico_City", "españa": "Europe/Madrid",
    "espana": "Europe/Madrid", "madrid": "Europe/Madrid", "brasil": "America/Sao_Paulo",
}


def zona_sugerida(zona: str) -> str:
    """La zona horaria válida más parecida a lo que escribió la persona (por defecto la de Argentina)."""
    from zoneinfo import available_timezones
    texto = str(zona or "").strip()
    if texto.lower() in _ZONAS_COMUNES:
        return _ZONAS_COMUNES[texto.lower()]
    zonas = sorted(available_timezones())
    texto = texto.replace(" ", "_")
    por_nombre = {z.lower(): z for z in zonas}
    if texto.lower() in por_nombre:
        return por_nombre[texto.lower()]
    ciudad: dict[str, str] = {}
    for z in zonas:  # ante alias viejos (America/Buenos_Aires) gana el nombre completo vigente
        clave = z.rsplit("/", 1)[-1].lower()
        if len(z) > len(ciudad.get(clave, "")):
            ciudad[clave] = z
    if texto.lower() in ciudad:
        return ciudad[texto.lower()]
    cercanas = difflib.get_close_matches(texto, zonas, n=1, cutoff=0.6)
    return cercanas[0] if cercanas else "America/Argentina/Buenos_Aires"


def revisar_entorno(env: dict | None = None) -> list[str]:
    """Valores mal escritos en el .env. Cada error dice el valor exacto a poner ("Arreglo: poné ...")."""
    env = os.environ if env is None else env
    v = lambda nombre: str(env.get(nombre) or "").strip()  # noqa: E731
    errores = []
    for nombre, donde in (("FB_PAGE_ID", "el 'Identificador de la página' (Meta Business Suite > Configuración > "
                                         "Información de la página)"),
                          ("IG_ACCOUNT_ID", "el id de la cuenta profesional de Instagram (lo muestra "
                                            "python -m bandeja.verificar)"),
                          ("WA_PHONE_NUMBER_ID", "el 'Identificador del número de teléfono' de developers.facebook.com "
                                                 "> tu app > WhatsApp > Configuración de la API, no el teléfono"),
                          ("WA_WABA_ID", "el 'Identificador de la cuenta de WhatsApp Business' de WhatsApp Manager")):
        valor = v(nombre)
        if valor and not valor.isdigit():
            solo = re.sub(r"\D", "", valor)
            arreglo = (f"poné {nombre}={solo}" if len(solo) >= 10 and not valor.startswith("+")
                       else f"copiá {donde}")
            errores.append(f"{nombre} vale {valor!r}: va solo el número de id. Arreglo: {arreglo}")
    version = v("META_API_VERSION")
    if version and not re.fullmatch(r"v\d+\.0", version):
        numero = re.search(r"\d+", version)
        errores.append(f"META_API_VERSION vale {version!r}. Arreglo: poné META_API_VERSION="
                       f"v{numero.group() if numero else '27'}.0")
    for nombre, donde in (("META_APP_SECRET", "developers.facebook.com > tu app > Configuración > Básica > Clave "
                                              "secreta de la app (botón Mostrar)"),
                          ("IG_APP_SECRET", "developers.facebook.com > tu app > Instagram > Configuración de la API "
                                            "con inicio de sesión de Instagram > Clave secreta de la app de Instagram")):
        valor = v(nombre)
        if valor.isdigit():  # la clave secreta tiene letras y números (32); el id de la app, solo números
            errores.append(f"{nombre} vale un número de {len(valor)} dígitos: eso es el Identificador de la app, no la "
                           f"clave secreta (con eso ningún aviso de Meta pasa la firma). Arreglo: copiá {donde} y "
                           f"ponela en {nombre}")
    for nombre in ("FB_PAGE_TOKEN", "IG_TOKEN", "WA_TOKEN", "META_APP_SECRET", "IG_APP_SECRET"):
        valor = v(nombre)
        if valor.lower().startswith("bearer "):
            errores.append(f"{nombre} empieza con 'Bearer '. Arreglo: borrá 'Bearer ' y dejá solo el token")
        elif re.search(r"\s", valor):
            errores.append(f"{nombre} tiene espacios o saltos de línea en el medio (se copió cortado). Arreglo: "
                           "volvé a copiarlo entero en una sola línea")
    for nombre in ("CONSULTAR_PERFILES", "AVISAR_CADA_MENSAJE", "HUMAN_AGENT"):
        valor = v(nombre).lower()
        if valor and valor not in ("1", "0", "si", "sí", "no", "true", "false", "yes", "on", "off"):
            errores.append(f"{nombre} vale {v(nombre)!r}. Arreglo: poné {nombre}=si o {nombre}=no")
    for nombre, esperado in (("META_GRAPH_URL", "https://graph.facebook.com"),
                             ("IG_GRAPH_URL", "https://graph.instagram.com")):
        valor = v(nombre).rstrip("/")
        if valor and not valor.startswith("https://"):
            errores.append(f"{nombre} vale {valor!r}. Arreglo: poné {nombre}={esperado}")
        elif re.search(r"/v\d+\.\d+$", valor):
            errores.append(f"{nombre} vale {valor!r}: la versión va aparte, en META_API_VERSION. Arreglo: poné "
                           f"{nombre}={re.sub(r'/v[0-9]+[.][0-9]+$', '', valor)}")
    chat = v("TELEGRAM_CHAT_ID")
    if chat and not re.fullmatch(r"-?\d+|@\w+", chat):
        errores.append(f"TELEGRAM_CHAT_ID vale {chat!r}: va el número del chat (los grupos empiezan con -100) o "
                       "@nombre_del_canal. Arreglo: escribile al bot, abrí "
                       "https://api.telegram.org/bot<TOKEN>/getUpdates y copiá chat.id")
    puerto = v("PUERTO")
    if puerto and not (puerto.isdigit() and 1 <= int(puerto) <= 65535):
        errores.append(f"PUERTO vale {puerto!r}. Arreglo: poné PUERTO=8000")
    return errores


@dataclass
class Config:
    # Webhook de Meta (los tres canales llegan por la misma app de Meta)
    app_secret: str
    verify_token: str
    # Bandeja web
    clave_bandeja: str
    agentes: list[str] = field(default_factory=list)
    # Graph API
    graph_url: str = "https://graph.facebook.com"
    api_version: str = "v27.0"
    # Facebook Messenger (token de acceso de la página)
    fb_page_id: str = ""
    fb_token: str = ""
    # Instagram Direct (cuenta profesional conectada a la página; por defecto usa el token de la página)
    ig_account_id: str = ""
    ig_token: str = ""
    ig_graph_url: str = ""
    # Solo "Instagram con inicio de sesión de Instagram": si los avisos de Instagram llegan firmados con la clave
    # secreta de la app de Instagram (distinta de META_APP_SECRET), se acepta también esa firma.
    ig_app_secret: str = ""
    # WhatsApp Cloud API
    wa_phone_number_id: str = ""
    wa_token: str = ""
    wa_waba_id: str = ""          # opcional: solo lo usa python -m bandeja.verificar
    # Datos
    db_path: Path = field(default_factory=lambda: RAIZ / "datos" / "bandeja.db")
    reglas_path: Path = field(default_factory=lambda: RAIZ / "reglas.json")
    # Avisos al equipo
    aviso_webhook_url: str = ""
    telegram_token: str = ""
    telegram_chat_id: str = ""
    telegram_api_url: str = "https://api.telegram.org"
    avisar_cada_mensaje: bool = False
    url_publica: str = ""
    # Otros
    consultar_perfiles: bool = True
    ventana_horas: int = 24
    # Etiqueta HUMAN_AGENT (Messenger e Instagram): una persona puede responder hasta 7 días después del último
    # mensaje del cliente. Solo con la función Human Agent aprobada en App Review.
    human_agent: bool = False

    @classmethod
    def desde_entorno(cls, cargar_env: bool = True) -> "Config":
        if cargar_env:
            load_dotenv(RAIZ / ".env")
        e = os.environ.get
        try:
            ventana = int(e("VENTANA_HORAS", "24"))
        except ValueError as error:
            raise ErrorConfig("VENTANA_HORAS tiene que ser un número entero. Arreglo: poné VENTANA_HORAS=24") from error
        errores = revisar_entorno()
        if errores:
            raise ErrorConfig("El .env tiene valores mal escritos:\n" + "\n".join(f"  - {x}" for x in errores))
        fb_token = e("FB_PAGE_TOKEN", "")
        config = cls(
            app_secret=e("META_APP_SECRET", ""),
            verify_token=e("META_VERIFY_TOKEN", ""),
            clave_bandeja=e("BANDEJA_CLAVE", ""),
            agentes=[a.strip() for a in e("AGENTES", "").split(",") if a.strip()],
            graph_url=e("META_GRAPH_URL", "https://graph.facebook.com").rstrip("/"),
            api_version=e("META_API_VERSION", "v27.0"),
            fb_page_id=e("FB_PAGE_ID", ""),
            fb_token=fb_token,
            ig_account_id=e("IG_ACCOUNT_ID", ""),
            ig_token=e("IG_TOKEN", "") or fb_token,
            ig_graph_url=e("IG_GRAPH_URL", "").rstrip("/"),
            ig_app_secret=e("IG_APP_SECRET", ""),
            wa_phone_number_id=e("WA_PHONE_NUMBER_ID", ""),
            wa_token=e("WA_TOKEN", ""),
            wa_waba_id=e("WA_WABA_ID", ""),
            db_path=_ruta(e("DB_PATH", "datos/bandeja.db")),
            reglas_path=_ruta(e("REGLAS_PATH", "reglas.json")),
            aviso_webhook_url=e("AVISO_WEBHOOK_URL", ""),
            telegram_token=e("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=e("TELEGRAM_CHAT_ID", ""),
            telegram_api_url=e("TELEGRAM_API_URL", "https://api.telegram.org").rstrip("/"),
            avisar_cada_mensaje=_bool(e("AVISAR_CADA_MENSAJE"), False),
            url_publica=e("BANDEJA_URL_PUBLICA", "").rstrip("/"),
            consultar_perfiles=_bool(e("CONSULTAR_PERFILES"), True),
            ventana_horas=ventana,
            human_agent=_bool(e("HUMAN_AGENT"), False),
        )
        config.validar()
        return config

    def validar(self) -> None:
        faltan = [nombre for nombre, valor in (
            ("META_APP_SECRET", self.app_secret),
            ("META_VERIFY_TOKEN", self.verify_token),
            ("BANDEJA_CLAVE", self.clave_bandeja),
        ) if not valor]
        if faltan:
            raise ErrorConfig("Faltan variables de entorno obligatorias: " + ", ".join(faltan)
                              + ". Arreglo: copiá .env.example a .env y completalas (META_APP_SECRET: "
                              "developers.facebook.com > tu app > Configuración > Básica > Clave secreta; "
                              "META_VERIFY_TOKEN y BANDEJA_CLAVE: un texto que inventás, de 12 caracteres o más).")
        if len(self.clave_bandeja) < 8:
            log.warning("BANDEJA_CLAVE es muy corta: usá al menos 12 caracteres en producción.")
        if self.ventana_horas != 24:
            log.warning("VENTANA_HORAS=%s: la regla de Meta es 24 h. Si no cambió, poné VENTANA_HORAS=24 (para más "
                        "tiempo en Messenger e Instagram está HUMAN_AGENT=si).", self.ventana_horas)
        if not self.canales_activos():
            log.warning("No hay ningún canal con token configurado: se reciben mensajes pero no se puede responder.")

    def canales_activos(self) -> list[str]:
        activos = []
        if self.fb_token:
            activos.append("messenger")
        if self.ig_token:
            activos.append("instagram")
        if self.wa_token and self.wa_phone_number_id:
            activos.append("whatsapp")
        return activos
