"""Lógica de la bandeja: guardar lo que llega, reaccionar (automáticas, avisos) y responder respetando las 24 h."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from .almacen import Almacen, Guardado, de_texto
from .automaticas import Reglas, combinar
from .avisos import Avisador
from .config import Config
from .meta import HORAS_HUMAN_AGENT, ClienteMeta, ErrorMeta, FueraDeVentana, explicar_ventana
from .normalizar import Mensaje, leer_cambios, leer_evento

log = logging.getLogger("bandeja.servicio")


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


class NoEncontrada(Exception):
    """La conversación no existe."""


@dataclass
class Pendiente:
    """Mensaje recién guardado que todavía tiene que disparar automáticas y avisos."""
    mensaje: Mensaje
    guardado: Guardado


class Bandeja:
    def __init__(self, config: Config, almacen: Almacen, meta: ClienteMeta, reglas: Reglas,
                 avisador: Avisador, reloj: Callable[[], datetime] = ahora_utc):
        self.config = config
        self.almacen = almacen
        self.meta = meta
        self.reglas = reglas
        self.avisador = avisador
        self.reloj = reloj
        # Problemas de configuración vistos en los avisos (clave -> texto con "Arreglo: poné ..."). Van al log una
        # vez y a /salud, que también lee python -m bandeja.verificar --url.
        self.arreglos: dict[str, str] = {}

    def anotar_arreglo(self, clave: str, texto: str) -> None:
        if clave not in self.arreglos:
            self.arreglos[clave] = texto
            log.warning(texto)

    def _revisar_cuenta(self, m: Mensaje) -> None:
        """Avisa si el mensaje llegó a una página/cuenta/número distinto del .env, con el valor exacto a poner."""
        c = self.config
        configurado = {"messenger": c.fb_page_id, "instagram": c.ig_account_id,
                       "whatsapp": c.wa_phone_number_id}.get(m.canal, "")
        if not configurado or not m.cuenta_id or m.cuenta_id == configurado:
            return
        if m.canal == "whatsapp":
            texto = (f"Llegan mensajes de WhatsApp al número con id {m.cuenta_id} pero WA_PHONE_NUMBER_ID={configurado}. "
                     f"La bandeja responde desde el número que recibió el mensaje. Si ese es el número del cliente, "
                     f"Arreglo: poné WA_PHONE_NUMBER_ID={m.cuenta_id}")
        elif m.canal == "messenger":
            texto = (f"Llegan mensajes de la página {m.cuenta_id} pero FB_PAGE_ID={configurado}: las respuestas salen "
                     f"por la página del .env y Meta las rechaza. Si esa es la página del cliente, Arreglo: poné "
                     f"FB_PAGE_ID={m.cuenta_id} y en FB_PAGE_TOKEN el token de esa página")
        else:
            texto = (f"Llegan mensajes de la cuenta de Instagram {m.cuenta_id} pero IG_ACCOUNT_ID={configurado}. Si esa "
                     f"es la cuenta del cliente, Arreglo: poné IG_ACCOUNT_ID={m.cuenta_id} (y revisá con "
                     "python -m bandeja.verificar que el token sea de esa cuenta)")
        self.anotar_arreglo(f"cuenta:{m.canal}:{m.cuenta_id}", texto)

    # ------------------------------------------------------------ entrada (webhook)

    def procesar_aviso(self, aviso: dict) -> list[Pendiente]:
        """Guarda los mensajes del aviso (sin duplicados) y devuelve los que hay que procesar después."""
        mensajes, estados = leer_evento(aviso)
        pendientes = []
        for m in mensajes:
            if not m.saliente:
                self._revisar_cuenta(m)
            guardado = self.almacen.guardar_mensaje(m)
            if not guardado.nuevo:
                log.info("Mensaje %s de %s repetido, se ignora", m.id, m.canal)
                continue
            log.info("%s %s de %s (%s): %r", "Eco" if m.saliente else "Mensaje", m.id, m.canal,
                     m.contacto_id, m.texto[:80])
            if not m.saliente:
                pendientes.append(Pendiente(m, guardado))
        for cambio in leer_cambios(aviso):
            if self.almacen.cambiar_texto(cambio.id, cambio.canal, cambio.texto):
                log.info("Mensaje %s de %s cambiado por el cliente: %r", cambio.id, cambio.canal, cambio.texto[:80])
        for e in estados:
            if self.almacen.actualizar_estado(e.id, e.estado):
                log.info("Mensaje %s: %s%s", e.id, e.estado, f" ({e.error})" if e.error else "")
        return pendientes

    def reaccionar(self, pendientes: list[Pendiente]) -> None:
        """Completa nombres, avisa al equipo y manda respuestas automáticas. Se corre en segundo plano."""
        for p in pendientes:
            for paso in (self._completar_nombre, self._avisar, self._automaticas):
                try:
                    paso(p)
                except Exception:  # un paso que falla no debe frenar a los demás
                    log.exception("Falló %s para el mensaje %s", paso.__name__, p.mensaje.id)

    def _completar_nombre(self, p: Pendiente) -> None:
        if not self.config.consultar_perfiles or p.mensaje.canal == "whatsapp":
            return
        conv = self.almacen.conversacion(p.guardado.conversacion_id)
        if conv and not conv["contacto_nombre"]:
            nombre = self.meta.perfil(conv["canal"], conv["contacto_id"])
            if nombre:
                self.almacen.poner_nombre(conv["id"], nombre)

    def _avisar(self, p: Pendiente) -> None:
        if not self.avisador.activo():
            return
        g = p.guardado
        if g.conversacion_nueva:
            motivo = "Conversación nueva"
        elif g.reabierta:
            motivo = "Volvió a escribir"
        elif self.config.avisar_cada_mensaje:
            motivo = "Mensaje nuevo"
        else:
            return
        conv = self.almacen.conversacion(g.conversacion_id)
        if conv:
            self.avisador.avisar(conv, p.mensaje.texto, motivo)

    def _automaticas(self, p: Pendiente) -> None:
        conv = self.almacen.conversacion(p.guardado.conversacion_id)
        if not conv:
            return
        ahora = self.reloj()
        r = combinar(self.reglas.respuestas_para(
            conv["canal"], p.mensaje.texto, p.guardado.conversacion_nueva, ahora,
            de_texto(conv["aviso_fuera_horario"])))
        if r is None:
            return
        try:
            self._enviar(conv, r.texto, autor=f"automática ({r.tipo})")
        except (FueraDeVentana, ErrorMeta) as error:
            log.warning("No se mandó la respuesta automática %s a %s: %s", r.tipo, conv["contacto_id"], error)
            return
        if "fuera_de_horario" in r.tipo.split("+"):
            self.almacen.marcar_aviso_fuera_horario(conv["id"], ahora)

    # ------------------------------------------------------------ salida (respuestas)

    def ventana_abierta(self, conv: dict, agente: bool = False) -> bool:
        """True si se le puede escribir. agente=True: una persona (con HUMAN_AGENT=si, hasta 7 días)."""
        ultimo = de_texto(conv.get("ultimo_entrante"))
        if ultimo is None:
            return False
        return self.reloj() - ultimo <= timedelta(hours=self.horas_ventana(conv["canal"], agente))

    def horas_ventana(self, canal: str, agente: bool = False) -> int:
        """24 h; 7 días para una persona en Messenger/Instagram si la app tiene Human Agent (HUMAN_AGENT=si)."""
        if agente and self.config.human_agent and canal in ("messenger", "instagram"):
            return max(self.config.ventana_horas, HORAS_HUMAN_AGENT)
        return self.config.ventana_horas

    def _etiqueta(self, conv: dict, automatica: bool) -> str | None:
        """HUMAN_AGENT si responde una persona después de las 24 h normales (y antes de los 7 días)."""
        if automatica or self.ventana_abierta(conv):
            return None
        if self.ventana_abierta(conv, agente=True):
            return "HUMAN_AGENT"
        return None

    def responder(self, conv_id: int, texto: str, autor: str) -> dict:
        """Responde desde la bandeja. Lanza FueraDeVentana sin enviar si pasaron las 24 h."""
        texto = (texto or "").strip()
        if not texto:
            raise ValueError("El mensaje está vacío")
        conv = self.almacen.conversacion(conv_id)
        if not conv:
            raise NoEncontrada(f"No existe la conversación {conv_id}")
        meta_id = self._enviar(conv, texto, autor=autor or "agente")
        return {"meta_id": meta_id, "texto": texto, "autor": autor}

    def _enviar(self, conv: dict, texto: str, autor: str) -> str | None:
        automatica = autor.startswith("automática")
        if not self.ventana_abierta(conv, agente=not automatica):
            raise FueraDeVentana(explicar_ventana(conv["canal"], self.horas_ventana(conv["canal"], not automatica)))
        etiqueta = self._etiqueta(conv, automatica)
        extra = {}
        if etiqueta:
            extra["etiqueta"] = etiqueta
        if conv["canal"] == "whatsapp" and conv.get("cuenta_id"):
            extra["cuenta_id"] = conv["cuenta_id"]  # responder desde el número que recibió el mensaje
        meta_id = self.meta.enviar_texto(conv["canal"], conv["contacto_id"], texto, **extra)
        self.almacen.guardar_saliente(conv["id"], meta_id, texto, autor, self.reloj(), automatica=automatica)
        log.info("Enviado por %s a %s (%s): %s", conv["canal"], conv["contacto_id"], autor, meta_id)
        return meta_id
