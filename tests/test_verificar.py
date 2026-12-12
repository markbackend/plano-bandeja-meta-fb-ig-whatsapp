"""python -m bandeja.verificar contra una Meta falsa que responde con el formato de la documentación oficial."""

import json

import httpx
import pytest

from bandeja.verificar import main, verificar
from conftest import GRAPH, hacer_config

TOKEN_FB, TOKEN_WA = "EAApagina-secreta-123", "EAAwhatsapp-secreto-456"


class MetaFalsa:
    """Responde GET como la Graph API. Cada respuesta se puede pisar para imitar un error de Meta."""

    def __init__(self):
        self.r: dict[str, httpx.Response] = {
            "/v27.0/me": httpx.Response(200, json={"id": "PAGE1", "name": "Vivero Las Margaritas"}),
            "/v27.0/debug_token:" + TOKEN_FB: httpx.Response(200, json={"data": {
                "app_id": "APP1", "type": "PAGE", "is_valid": True, "expires_at": 0, "profile_id": "PAGE1",
                "scopes": ["pages_messaging", "pages_manage_metadata", "pages_show_list", "instagram_basic",
                           "instagram_manage_messages"]}}),
            "/v27.0/debug_token:" + TOKEN_WA: httpx.Response(200, json={"data": {
                "app_id": "APP1", "type": "SYSTEM_USER", "is_valid": True, "expires_at": 0,
                "scopes": ["whatsapp_business_messaging", "whatsapp_business_management"],
                "granular_scopes": [{"scope": "whatsapp_business_messaging", "target_ids": ["WABA1"]}]}}),
            "/v27.0/PAGE1/subscribed_apps": httpx.Response(200, json={"data": [{
                "category": "Business", "link": "https://x", "name": "Bandeja", "id": "APP1",
                "subscribed_fields": ["messages", "messaging_postbacks", "message_echoes"]}]}),
            "/v27.0/PAGE1": httpx.Response(200, json={"instagram_business_account": {"id": "IG1",
                                                                                     "username": "vivero.lm"},
                                                      "id": "PAGE1"}),
            "/v27.0/PHONE1": httpx.Response(200, json={"display_phone_number": "+54 221 555-0000",
                                                       "verified_name": "Vivero", "quality_rating": "GREEN",
                                                       "code_verification_status": "VERIFIED",
                                                       "name_status": "APPROVED", "id": "PHONE1"}),
            "/v27.0/WABA1/subscribed_apps": httpx.Response(200, json={"data": [{"whatsapp_business_api_data": {
                "name": "Bandeja", "id": "APP1"}}]}),
            "/salud": httpx.Response(200, json={"ok": True, "reglas_con_problemas": 0}),
            "/webhook": httpx.Response(200, text="1234"),
        }
        self.pedidos: list[httpx.Request] = []

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        self.pedidos.append(pedido)
        assert pedido.method == "GET", "verificar solo puede leer"
        clave = pedido.url.path
        if clave.endswith("/debug_token"):
            clave += ":" + pedido.url.params["input_token"]
        return self.r.get(clave, httpx.Response(404, json={"error": {"message": "Unknown path", "code": 100}}))

    def error(self, ruta: str, codigo: int, mensaje: str, subcodigo: int | None = None, status: int = 400):
        error = {"message": mensaje, "type": "OAuthException", "code": codigo, "fbtrace_id": "A1"}
        if subcodigo:
            error["error_subcode"] = subcodigo
        self.r[ruta] = httpx.Response(status, json={"error": error})


@pytest.fixture
def meta():
    return MetaFalsa()


def _correr(tmp_path, meta, url="", **cambios):
    datos = dict(fb_token=TOKEN_FB, ig_token=TOKEN_FB, wa_token=TOKEN_WA, clave_bandeja="una-clave-bien-larga")
    datos.update(cambios)
    config = hacer_config(tmp_path, **datos)
    return verificar(config, httpx.Client(transport=httpx.MockTransport(meta)), url)


def _lineas(informe, nivel):
    return [t for n, t in informe.lineas if n == nivel]


def test_todo_bien(tmp_path, meta):
    informe = _correr(tmp_path, meta, url="https://bandeja.ejemplo.com")
    assert informe.faltas == 0, informe.texto()
    texto = informe.texto()
    for esperado in ("Vivero Las Margaritas", "@vivero.lm", "+54 221 555-0000", "La página manda los mensajes",
                     "La cuenta de WhatsApp manda los mensajes", "Webhook listo"):
        assert esperado in texto
    # siempre avisa lo de App Review, que no se puede ver desde la API
    assert any("App Review" in a and "rol en la app" in a for a in _lineas(informe, "AVISO"))
    assert all(p.method == "GET" for p in meta.pedidos)


def test_nunca_muestra_tokens_ni_claves(tmp_path, meta):
    meta.error("/v27.0/PHONE1", 190, f"Invalid token {TOKEN_WA}")
    texto = _correr(tmp_path, meta).texto()
    assert TOKEN_WA not in texto and TOKEN_FB not in texto and "una-clave-bien-larga" not in texto
    assert "***" in texto


def test_token_vencido(tmp_path, meta):
    meta.error("/v27.0/me", 190, "Error validating access token: Session has expired", subcodigo=463)
    informe = _correr(tmp_path, meta)
    falta = " ".join(_lineas(informe, "FALTA"))
    assert "Messenger (FB_PAGE_TOKEN)" in falta and "FB_PAGE_TOKEN" in falta and "Arreglo" in falta


def test_token_temporal(tmp_path, meta):
    datos = json.loads(meta.r["/v27.0/debug_token:" + TOKEN_FB].content)
    datos["data"]["expires_at"] = 1_800_000_000
    meta.r["/v27.0/debug_token:" + TOKEN_FB] = httpx.Response(200, json=datos)
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "FB_PAGE_TOKEN vence el" in falta and "Usuarios del sistema" in falta


def test_token_de_usuario_en_vez_de_pagina(tmp_path, meta):
    datos = json.loads(meta.r["/v27.0/debug_token:" + TOKEN_FB].content)
    datos["data"]["type"] = "USER"
    meta.r["/v27.0/debug_token:" + TOKEN_FB] = httpx.Response(200, json=datos)
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "token de USUARIO" in falta and "/me/accounts" in falta


def test_faltan_permisos(tmp_path, meta):
    datos = json.loads(meta.r["/v27.0/debug_token:" + TOKEN_FB].content)
    datos["data"]["scopes"] = ["pages_show_list"]
    meta.r["/v27.0/debug_token:" + TOKEN_FB] = httpx.Response(200, json=datos)
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "pages_messaging, pages_manage_metadata" in falta
    assert "instagram_basic, instagram_manage_messages" in falta


def test_debug_token_rechazado_es_solo_aviso(tmp_path, meta):
    meta.error("/v27.0/debug_token:" + TOKEN_FB, 100, "(#100) You must provide an app access token")
    informe = _correr(tmp_path, meta)
    assert informe.faltas == 0, informe.texto()
    assert any("permisos de FB_PAGE_TOKEN" in a for a in _lineas(informe, "AVISO"))


def test_page_id_equivocado(tmp_path, meta):
    falta = " ".join(_lineas(_correr(tmp_path, meta, fb_page_id="999"), "FALTA"))
    assert "Arreglo: poné FB_PAGE_ID=PAGE1" in falta


def test_pagina_sin_suscripcion(tmp_path, meta):
    meta.r["/v27.0/PAGE1/subscribed_apps"] = httpx.Response(200, json={"data": []})
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "NO llegan al webhook" in falta and "subscribed_fields=messages,messaging_postbacks,message_echoes" in falta


def test_pagina_suscripta_sin_messages(tmp_path, meta):
    meta.r["/v27.0/PAGE1/subscribed_apps"] = httpx.Response(200, json={"data": [
        {"id": "APP1", "name": "Bandeja", "subscribed_fields": ["feed"]}]})
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "sin el campo messages" in falta


def test_pagina_sin_postbacks_es_aviso(tmp_path, meta):
    meta.r["/v27.0/PAGE1/subscribed_apps"] = httpx.Response(200, json={"data": [
        {"id": "APP1", "name": "Bandeja", "subscribed_fields": ["messages"]}]})
    informe = _correr(tmp_path, meta)
    assert informe.faltas == 0
    assert any("messaging_postbacks, message_echoes" in a for a in _lineas(informe, "AVISO"))


def test_instagram_no_conectado(tmp_path, meta):
    meta.r["/v27.0/PAGE1"] = httpx.Response(200, json={"id": "PAGE1"})
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "Cuentas de Instagram" in falta
    # si el cliente no usa Instagram (IG_ACCOUNT_ID vacío) es solo un aviso
    informe = _correr(tmp_path, meta, ig_account_id="")
    assert informe.faltas == 0 and any("ignorá este aviso" in a for a in _lineas(informe, "AVISO"))


def test_instagram_id_equivocado(tmp_path, meta):
    falta = " ".join(_lineas(_correr(tmp_path, meta, ig_account_id="555"), "FALTA"))
    assert "Arreglo: poné IG_ACCOUNT_ID=IG1" in falta


def test_instagram_con_login_de_instagram(tmp_path, meta):
    meta.r["/v27.0/me/subscribed_apps"] = httpx.Response(200, json={"data": [{"subscribed_fields": ["comments"]}]})
    meta.r["/v27.0/me"] = httpx.Response(200, json={"id": "PAGE1", "name": "Vivero Las Margaritas",
                                                    "user_id": "IG1", "username": "vivero.lm"})
    informe = _correr(tmp_path, meta, ig_graph_url=GRAPH, ig_token="IGtoken-largo-789")
    falta = " ".join(_lineas(informe, "FALTA"))
    assert "subscribed_fields=messages" in falta and "@vivero.lm" in informe.texto()


def test_whatsapp_numero_equivocado(tmp_path, meta):
    meta.error("/v27.0/PHONE1", 100, "Unsupported get request. Object with ID 'PHONE1' does not exist",
               subcodigo=33)
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "WA_PHONE_NUMBER_ID" in falta and "Identificador del número de teléfono" in falta


def test_whatsapp_sin_suscripcion_y_sin_permiso(tmp_path, meta):
    meta.r["/v27.0/WABA1/subscribed_apps"] = httpx.Response(200, json={"data": []})
    datos = json.loads(meta.r["/v27.0/debug_token:" + TOKEN_WA].content)
    datos["data"]["scopes"] = ["whatsapp_business_management"]
    meta.r["/v27.0/debug_token:" + TOKEN_WA] = httpx.Response(200, json=datos)
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert "Ninguna app está suscripta" in falta and "whatsapp_business_messaging" in falta


def test_whatsapp_waba_equivocada(tmp_path, meta):
    falta = " ".join(_lineas(_correr(tmp_path, meta, wa_waba_id="777"), "FALTA"))
    assert "Arreglo: poné WA_WABA_ID=WABA1" in falta


def test_reglas_con_problemas_son_falta(tmp_path, meta):
    (tmp_path / "reglas.json").write_text(json.dumps({"zona_horaria": "Argentina"}), encoding="utf-8")
    falta = " ".join(_lineas(_correr(tmp_path, meta), "FALTA"))
    assert '"zona_horaria": "America/Argentina/Buenos_Aires"' in falta


def test_servidor_con_otro_verify_token(tmp_path, meta):
    meta.r["/webhook"] = httpx.Response(403, json={"detail": "Token de verificación incorrecto"})
    falta = " ".join(_lineas(_correr(tmp_path, meta, url="https://bandeja.ejemplo.com"), "FALTA"))
    assert "META_VERIFY_TOKEN" in falta


def test_sin_conexion(tmp_path):
    def caido(pedido):
        raise httpx.ConnectError("sin red")
    config = hacer_config(tmp_path, fb_token=TOKEN_FB, ig_token=TOKEN_FB, wa_token=TOKEN_WA)
    informe = verificar(config, httpx.Client(transport=httpx.MockTransport(caido)))
    assert informe.faltas >= 1 and "sin conexión" in informe.texto()


def test_main_sin_env(tmp_path, capsys):
    assert main(["--env", str(tmp_path / "no-existe.env")]) == 1
    assert "copiá .env.example" in capsys.readouterr().out


def test_main_env_mal_escrito(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("META_APP_SECRET=s\nMETA_VERIFY_TOKEN=v\nBANDEJA_CLAVE=una-clave-larga\nMETA_API_VERSION=27\n",
                   encoding="utf-8")
    assert main(["--env", str(env)]) == 1
    assert "META_API_VERSION=v27.0" in capsys.readouterr().out


def test_main_completo(tmp_path, meta, capsys, monkeypatch):
    reglas = tmp_path / "reglas.json"
    reglas.write_text("{}", encoding="utf-8")
    # En un .env real los ids son números
    meta.r["/v27.0/me"] = httpx.Response(200, json={"id": "1111", "name": "Vivero Las Margaritas"})
    meta.r["/v27.0/1111/subscribed_apps"] = meta.r["/v27.0/PAGE1/subscribed_apps"]
    meta.r["/v27.0/1111"] = httpx.Response(200, json={"instagram_business_account": {"id": "2222", "username": "v"}})
    meta.r["/v27.0/3333"] = meta.r["/v27.0/PHONE1"]
    env = tmp_path / ".env"
    env.write_text(f"META_APP_SECRET=secreto-app\nMETA_VERIFY_TOKEN=verificame-largo\nBANDEJA_CLAVE=una-clave-bien-larga\n"
                   f"META_GRAPH_URL={GRAPH}\nFB_PAGE_ID=1111\nFB_PAGE_TOKEN={TOKEN_FB}\nIG_ACCOUNT_ID=2222\n"
                   f"WA_PHONE_NUMBER_ID=3333\nWA_TOKEN={TOKEN_WA}\nREGLAS_PATH={reglas}\n", encoding="utf-8")
    for nombre in ("FB_PAGE_ID", "IG_TOKEN", "IG_GRAPH_URL", "WA_WABA_ID", "HUMAN_AGENT"):
        monkeypatch.delenv(nombre, raising=False)
    codigo = main(["--env", str(env)], http=httpx.Client(transport=httpx.MockTransport(meta)))
    salida = capsys.readouterr().out
    assert codigo == 0, salida
    assert TOKEN_FB not in salida and "Resultado: todo lo que se puede revisar" in salida
