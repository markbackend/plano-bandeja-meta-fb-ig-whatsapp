"""Aplicación web: webhook único de Meta + API y página de la bandeja (protegida con clave).

Arranque:  python -m bandeja      (o  uvicorn bandeja.app:crear_app --factory)
"""

import hmac
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .almacen import Almacen
from .automaticas import Reglas
from .avisos import Avisador
from .config import CANALES, Config
from .meta import ClienteMeta, ErrorMeta, FueraDeVentana, explicar_ventana
from .normalizar import firma_valida
from .servicio import Bandeja, NoEncontrada, ahora_utc

log = logging.getLogger("bandeja.app")
ESTATICOS = Path(__file__).resolve().parent / "estatico"
_MEDIA_ID = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")

ARREGLO_FIRMA = ("Llegan avisos de Meta con firma inválida ({cuantos} hasta ahora, el último de {objeto}): META_APP_SECRET no "
                 "es la clave secreta de la app que tiene el webhook, y esos mensajes se pierden. Arreglo: copiá "
                 "developers.facebook.com > tu app > Configuración > Básica > Clave secreta de la app (botón Mostrar), "
                 "ponela en META_APP_SECRET y reiniciá la bandeja")
ARREGLO_FIRMA_IG = (" Si solo fallan los de Instagram y usás Instagram con inicio de sesión de Instagram, poné también "
                    "IG_APP_SECRET=<Clave secreta de la app de Instagram> (developers.facebook.com > tu app > Instagram > "
                    "Configuración de la API con inicio de sesión de Instagram)")


class Respuesta(BaseModel):
    # Cada canal tiene su largo máximo (ver meta.LIMITE_TEXTO): lo que sobra se recorta y queda en el log
    texto: str = Field(min_length=1, max_length=8000)
    autor: str = Field(default="agente", max_length=60)


class CambioEstado(BaseModel):
    estado: Literal["abierta", "resuelta"]


class Asignacion(BaseModel):
    agente: str | None = Field(default=None, max_length=60)


class Nota(BaseModel):
    texto: str = Field(min_length=1, max_length=2000)
    autor: str = Field(default="agente", max_length=60)


def crear_app(config: Config | None = None, http: httpx.Client | None = None,
              reloj: Callable[[], datetime] = ahora_utc) -> FastAPI:
    config = config or Config.desde_entorno()
    http = http or httpx.Client(timeout=15)
    almacen = Almacen(config.db_path)
    bandeja = Bandeja(config, almacen, ClienteMeta(config, http), Reglas(config.reglas_path),
                      Avisador(config, http), reloj)

    # Al arrancar se lee reglas.json: si tiene problemas, quedan en el log con el arreglo exacto (y en /salud).
    bandeja.reglas.datos()

    app = FastAPI(title="Bandeja Meta (Messenger, Instagram, WhatsApp)", docs_url=None, redoc_url=None)
    app.state.bandeja = bandeja
    app.state.config = config
    firmas = {"invalidas": 0, "objeto": ""}

    def anotar_firma_invalida(cuerpo: bytes, con_firma: bool) -> None:
        if not con_firma:  # sin encabezado: no vino de Meta (alguien probando la URL); no es de configuración
            log.warning("Aviso sin firma X-Hub-Signature-256: se rechaza (Meta siempre firma)")
            return
        try:
            objeto = str(json.loads(cuerpo).get("object") or "?")
        except (ValueError, AttributeError):
            objeto = "?"
        firmas["invalidas"] += 1
        firmas["objeto"] = objeto
        texto = ARREGLO_FIRMA.format(cuantos=firmas["invalidas"], objeto=objeto)
        if objeto == "instagram":
            texto += ARREGLO_FIRMA_IG
        log.warning(texto)

    def arreglos() -> list[str]:
        lista = list(bandeja.arreglos.values())
        if firmas["invalidas"]:
            texto = ARREGLO_FIRMA.format(cuantos=firmas["invalidas"], objeto=firmas["objeto"])
            lista.insert(0, texto + (ARREGLO_FIRMA_IG if firmas["objeto"] == "instagram" else ""))
        return lista

    def exigir_clave(authorization: str = Header(default="")) -> None:
        clave = authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(clave.encode(), config.clave_bandeja.encode()):
            raise HTTPException(401, "Clave incorrecta")

    def buscar(conv_id: int) -> dict:
        conv = almacen.conversacion(conv_id)
        if not conv:
            raise HTTPException(404, "No existe esa conversación")
        return conv

    # ------------------------------------------------------------ webhook de Meta

    @app.get("/webhook")
    def verificar(modo: str = Query("", alias="hub.mode"), token: str = Query("", alias="hub.verify_token"),
                  desafio: str = Query("", alias="hub.challenge")):
        """Meta llama acá una vez, al configurar el webhook, para confirmar que es nuestro."""
        if modo == "subscribe" and hmac.compare_digest(token.encode(), config.verify_token.encode()):
            log.info("Webhook verificado por Meta")
            return PlainTextResponse(desafio)
        log.warning("Verificación de webhook rechazada (modo=%r)", modo)
        raise HTTPException(403, "Token de verificación incorrecto")

    @app.post("/webhook")
    async def recibir(request: Request, tareas: BackgroundTasks):
        cuerpo = await request.body()
        firma = request.headers.get("x-hub-signature-256")
        if not (firma_valida(cuerpo, firma, config.app_secret)
                or (config.ig_app_secret and firma_valida(cuerpo, firma, config.ig_app_secret))):
            anotar_firma_invalida(cuerpo, bool(firma))
            raise HTTPException(403, "Firma inválida")
        try:
            aviso = json.loads(cuerpo)
        except ValueError:
            raise HTTPException(400, "El cuerpo no es JSON")
        if not isinstance(aviso, dict):
            raise HTTPException(400, "El cuerpo no es un objeto JSON")
        # Guardar es rápido; lo lento (enviar automáticas, avisos, perfiles) va en segundo plano para
        # contestar 200 enseguida, como pide Meta. Si guardar falla, devolvemos 500 y Meta reintenta.
        pendientes = await run_in_threadpool(bandeja.procesar_aviso, aviso)
        if pendientes:
            tareas.add_task(bandeja.reaccionar, pendientes)
        return {"recibidos": len(pendientes)}

    # ------------------------------------------------------------ página y salud

    @app.get("/", include_in_schema=False)
    def pagina():
        return FileResponse(ESTATICOS / "bandeja.html", media_type="text/html; charset=utf-8")

    @app.get("/salud")
    def salud():
        bandeja.reglas.datos()
        return {"ok": True, "canales_activos": config.canales_activos(),
                "reglas_con_problemas": len(bandeja.reglas.problemas),
                "firmas_invalidas": firmas["invalidas"],
                # problemas de configuración vistos en los avisos, cada uno con "Arreglo: poné ..."
                "arreglos": arreglos()}

    # ------------------------------------------------------------ API de la bandeja

    api = [Depends(exigir_clave)]

    @app.get("/api/config", dependencies=api)
    def ver_config():
        return {"agentes": config.agentes, "canales_activos": config.canales_activos(),
                "ventana_horas": config.ventana_horas}

    @app.get("/api/conversaciones", dependencies=api)
    def listar(estado: Literal["abierta", "resuelta", ""] = "", canal: str = "", agente: str = "",
               buscar_texto: str = Query("", alias="buscar")):
        if canal and canal not in CANALES:
            raise HTTPException(400, f"Canal desconocido: {canal}")
        convs = almacen.listar(estado or None, canal or None, agente or None, buscar_texto.strip() or None)
        return [{**c, "ventana_abierta": bandeja.ventana_abierta(c, agente=True)} for c in convs]

    @app.get("/api/conversaciones/{conv_id}", dependencies=api)
    def ver(conv_id: int):
        conv = buscar(conv_id)
        almacen.marcar_leida(conv_id)
        abierta = bandeja.ventana_abierta(conv, agente=True)
        return {
            "conversacion": {**conv, "no_leidos": 0, "ventana_abierta": abierta},
            "aviso_ventana": None if abierta else explicar_ventana(conv["canal"],
                                                                   bandeja.horas_ventana(conv["canal"], True)),
            "mensajes": almacen.mensajes(conv_id),
            "notas": almacen.notas(conv_id),
        }

    @app.post("/api/conversaciones/{conv_id}/responder", dependencies=api)
    def responder(conv_id: int, datos: Respuesta):
        try:
            return bandeja.responder(conv_id, datos.texto, datos.autor)
        except NoEncontrada:
            raise HTTPException(404, "No existe esa conversación")
        except ValueError as error:
            raise HTTPException(400, str(error))
        except FueraDeVentana as error:
            raise HTTPException(409, str(error))
        except ErrorMeta as error:
            raise HTTPException(502, str(error))

    @app.get("/api/adjuntos/whatsapp/{media_id}", dependencies=api)
    def adjunto_whatsapp(media_id: str):
        """Foto, audio, video o documento que mandó un cliente de WhatsApp (Meta solo manda el id)."""
        if not _MEDIA_ID.fullmatch(media_id) or not almacen.tiene_adjunto("whatsapp", media_id):
            raise HTTPException(404, "No hay un adjunto de WhatsApp con ese id")
        try:
            contenido, tipo = bandeja.meta.descargar_media(media_id)
        except (ErrorMeta, FueraDeVentana) as error:
            raise HTTPException(502, str(error))
        return Response(contenido, media_type=tipo, headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/conversaciones/{conv_id}/estado", dependencies=api)
    def cambiar_estado(conv_id: int, datos: CambioEstado):
        buscar(conv_id)
        almacen.cambiar_estado(conv_id, datos.estado)
        log.info("Conversación %s marcada como %s", conv_id, datos.estado)
        return {"ok": True, "estado": datos.estado}

    @app.post("/api/conversaciones/{conv_id}/asignar", dependencies=api)
    def asignar(conv_id: int, datos: Asignacion):
        buscar(conv_id)
        agente = (datos.agente or "").strip() or None
        if agente and config.agentes and agente not in config.agentes:
            raise HTTPException(400, f"{agente} no está en la lista de AGENTES")
        almacen.asignar(conv_id, agente)
        log.info("Conversación %s asignada a %s", conv_id, agente or "nadie")
        return {"ok": True, "agente": agente}

    @app.post("/api/conversaciones/{conv_id}/notas", dependencies=api)
    def agregar_nota(conv_id: int, datos: Nota):
        buscar(conv_id)
        return almacen.agregar_nota(conv_id, datos.autor.strip() or "agente", datos.texto.strip())

    return app
