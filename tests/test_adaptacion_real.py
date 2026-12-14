"""Fallas típicas de la primera adaptación real (14-12-2026).

1. Firma del webhook: META_APP_SECRET mal copiado (o Instagram con su propia clave) -> nada llega y el log no
   decía qué poner. Ahora el log y /salud dicen el arreglo, y verificar --url lo marca como FALTA.
2. Avisos de otra página / cuenta / número que el del .env: WhatsApp respondía desde WA_PHONE_NUMBER_ID (p. ej.
   el número de prueba) en vez del que recibió el mensaje. Ahora responde desde el que recibió y avisa el valor.
3. Fotos y audios de WhatsApp: llegaban como id y no se podían ver. Ahora /api/adjuntos/whatsapp/{id}.
4. Mensajes de anuncios (referral): se perdía de qué anuncio venía el cliente.
5. Mensajes editados (Messenger) y borrados (Instagram): quedaba el texto viejo.
"""

import httpx

from bandeja.config import Config, revisar_entorno
from bandeja.normalizar import leer_evento
from bandeja.verificar import verificar
from conftest import AUTH, SECRETO, conversaciones, hacer_config, mandar
from simulador.eventos import evento_instagram, evento_messenger, evento_whatsapp


def _hilo(cliente, conv_id):
    return [m for m in cliente.get(f"/api/conversaciones/{conv_id}", headers=AUTH).json()["mensajes"]
            if m["direccion"] == "entrante"]


# ---------------------------------------------------------------- 1. firma del webhook

def test_app_secret_con_el_id_de_la_app_dice_que_poner():
    errores = revisar_entorno({"META_APP_SECRET": "1234567890123456"})
    assert len(errores) == 1
    assert "Identificador de la app" in errores[0] and "Arreglo:" in errores[0]
    assert "Configuración > Básica" in errores[0]
    assert revisar_entorno({"META_APP_SECRET": "0123456789abcdef0123456789abcdef"}) == []


def test_firma_invalida_queda_en_salud_con_el_arreglo(cliente, reloj):
    assert cliente.get("/salud").json()["firmas_invalidas"] == 0
    assert mandar(cliente, evento_messenger("PAGE1", "PSID1", "hola", ts=reloj.ts()), secreto="otro").status_code == 403
    salud = cliente.get("/salud").json()
    assert salud["firmas_invalidas"] == 1
    assert any("META_APP_SECRET" in a and "Arreglo:" in a for a in salud["arreglos"])


def test_instagram_con_su_propia_clave_se_acepta_con_ig_app_secret(armar, reloj):
    cliente = armar(ig_app_secret="clave-de-instagram")
    aviso = evento_instagram("IG1", "IGSID1", "hola", ts=reloj.ts())
    assert mandar(cliente, aviso, secreto="clave-de-instagram").status_code == 200
    assert mandar(cliente, evento_messenger("PAGE1", "PSID1", "hola", ts=reloj.ts())).status_code == 200
    assert len(conversaciones(cliente)) == 2


def test_firma_invalida_de_instagram_sugiere_ig_app_secret(cliente, reloj):
    mandar(cliente, evento_instagram("IG1", "IGSID1", "hola", ts=reloj.ts()), secreto="otra")
    assert any("IG_APP_SECRET" in a for a in cliente.get("/salud").json()["arreglos"])


def test_verificar_url_marca_falta_si_hubo_firmas_invalidas(tmp_path):
    def servidor(pedido: httpx.Request) -> httpx.Response:
        if pedido.url.path == "/salud":
            return httpx.Response(200, json={"ok": True, "reglas_con_problemas": 0, "firmas_invalidas": 3,
                                             "arreglos": ["Arreglo: poné el META_APP_SECRET correcto"]})
        if pedido.url.path == "/webhook":
            return httpx.Response(200, text=pedido.url.params["hub.challenge"])
        return httpx.Response(404, json={"error": {"message": "no", "code": 100}})

    c = hacer_config(tmp_path, fb_token="", ig_token="", wa_token="", wa_phone_number_id="")
    informe = verificar(c, httpx.Client(transport=httpx.MockTransport(servidor)), url="https://bandeja.test")
    faltas = [t for n, t in informe.lineas if n == "FALTA"]
    assert any("3 aviso(s) de Meta con firma inválida" in f and "META_APP_SECRET" in f for f in faltas)


# ---------------------------------------------------------------- 2. otra cuenta en el aviso

def test_whatsapp_responde_desde_el_numero_que_recibio(cliente, graph, reloj):
    mandar(cliente, evento_whatsapp("PHONE_REAL", "5491122223333", "hola", ts=reloj.ts()))
    conv = conversaciones(cliente)[0]
    r = cliente.post(f"/api/conversaciones/{conv['id']}/responder", json={"texto": "Hola!"}, headers=AUTH)
    assert r.status_code == 200, r.text
    url = [u for u, cuerpo in graph.envios() if cuerpo.get("text", {}).get("body") == "Hola!"][0]
    assert "/PHONE_REAL/messages" in url


def test_aviso_de_otra_cuenta_dice_el_valor_exacto(cliente, reloj):
    mandar(cliente, evento_whatsapp("PHONE_REAL", "5491122223333", "hola", ts=reloj.ts()))
    mandar(cliente, evento_messenger("PAGE_OTRA", "PSID9", "hola", ts=reloj.ts()))
    mandar(cliente, evento_messenger("PAGE1", "PSID1", "hola", ts=reloj.ts()))
    arreglos = cliente.get("/salud").json()["arreglos"]
    assert any("WA_PHONE_NUMBER_ID=PHONE_REAL" in a for a in arreglos)
    assert any("FB_PAGE_ID=PAGE_OTRA" in a for a in arreglos)
    assert len(arreglos) == 2  # el mensaje a PAGE1 (la del .env) no genera aviso


# ---------------------------------------------------------------- 3. fotos y audios de WhatsApp

def test_descargar_adjunto_de_whatsapp(cliente, graph, reloj):
    mandar(cliente, evento_whatsapp("PHONE1", "5491122223333", "", ts=reloj.ts(), tipo="audio",
                                    extra={"id": "MEDIA77", "mime_type": "audio/ogg"}))
    assert cliente.get("/api/adjuntos/whatsapp/MEDIA77").status_code == 401
    graph.respuestas_forzadas += [
        httpx.Response(200, json={"url": "https://lookaside.test/archivo?x=1", "mime_type": "audio/ogg", "id": "MEDIA77"}),
        httpx.Response(200, content=b"OGGDATA", headers={"Content-Type": "audio/ogg"}),
    ]
    antes = len(graph.pedidos)
    r = cliente.get("/api/adjuntos/whatsapp/MEDIA77", headers=AUTH)
    assert r.status_code == 200 and r.content == b"OGGDATA"
    assert r.headers["content-type"].startswith("audio/ogg")
    pedido_id, pedido_archivo = graph.pedidos[antes:]
    assert pedido_id.url.path.endswith("/v27.0/MEDIA77") and pedido_id.headers["Authorization"] == "Bearer tok-wa"
    assert str(pedido_archivo.url) == "https://lookaside.test/archivo?x=1"
    assert pedido_archivo.headers["Authorization"] == "Bearer tok-wa"
    # Un id que no está en ningún mensaje no se pide a Meta
    assert cliente.get("/api/adjuntos/whatsapp/OTRO", headers=AUTH).status_code == 404
    assert len(graph.pedidos) == antes + 2


# ---------------------------------------------------------------- 4. anuncios

def test_mensaje_de_anuncio_de_whatsapp_guarda_el_anuncio(cliente, reloj):
    aviso = evento_whatsapp("PHONE1", "5491122223333", "Hola, quiero info", ts=reloj.ts())
    aviso["entry"][0]["changes"][0]["value"]["messages"][0]["referral"] = {
        "source_url": "https://fb.me/abc", "source_id": "123", "source_type": "ad",
        "headline": "Promo verano 20% off", "body": "Escribinos", "ctwa_clid": "ARAkLk"}
    mandar(cliente, aviso)
    adjuntos = _hilo(cliente, conversaciones(cliente)[0]["id"])[0]["adjuntos"]
    assert {"tipo": "anuncio", "titulo": "Promo verano 20% off", "url": "https://fb.me/abc"} in adjuntos


def test_mensaje_de_anuncio_de_messenger_guarda_el_anuncio(reloj):
    aviso = evento_messenger("PAGE1", "PSID1", "Hola", ts=reloj.ts())
    aviso["entry"][0]["messaging"][0]["referral"] = {
        "source": "ADS", "type": "OPEN_THREAD", "ad_id": "999",
        "ads_context_data": {"ad_title": "Zapatillas running", "post_id": "1_2"}}
    mensajes, _ = leer_evento(aviso)
    assert mensajes[0].adjuntos == ({"tipo": "anuncio", "titulo": "Zapatillas running", "url": None},)


# ---------------------------------------------------------------- 5. editados y borrados

def test_mensaje_editado_en_messenger_cambia_el_texto(cliente, reloj):
    mandar(cliente, evento_messenger("PAGE1", "PSID1", "Mi dirección es Calle 123", mid="m_1", ts=reloj.ts()))
    mandar(cliente, {"object": "page", "entry": [{"id": "PAGE1", "time": 1, "messaging": [{
        "sender": {"id": "PSID1"}, "recipient": {"id": "PAGE1"}, "timestamp": 2,
        "message_edit": {"mid": "m_1", "text": "Mi dirección es Calle 132", "num_edit": 1}}]}]})
    conv = conversaciones(cliente)[0]
    assert [m["texto"] for m in _hilo(cliente, conv["id"])] == ["Mi dirección es Calle 132 (editado)"]


def test_mensaje_borrado_en_instagram_se_marca(cliente, reloj):
    mandar(cliente, evento_instagram("IG1", "IGSID1", "texto que se borra", mid="m_ig1", ts=reloj.ts()))
    mandar(cliente, {"object": "instagram", "entry": [{"id": "IG1", "time": 1, "messaging": [{
        "sender": {"id": "IGSID1"}, "recipient": {"id": "IG1"}, "timestamp": 2,
        "message": {"mid": "m_ig1", "is_deleted": True}}]}]})
    conv = conversaciones(cliente)[0]
    assert [m["texto"] for m in _hilo(cliente, conv["id"])] == ["[el cliente borró este mensaje]"]


def test_config_lee_ig_app_secret(monkeypatch):
    for nombre, valor in (("META_APP_SECRET", "0123456789abcdef0123456789abcdef"), ("META_VERIFY_TOKEN", "v"),
                          ("BANDEJA_CLAVE", "clave-larga-123"), ("IG_APP_SECRET", "fedcba9876543210fedcba9876543210")):
        monkeypatch.setenv(nombre, valor)
    assert Config.desde_entorno(cargar_env=False).ig_app_secret == "fedcba9876543210fedcba9876543210"
    assert SECRETO  # el de las pruebas sigue sirviendo
