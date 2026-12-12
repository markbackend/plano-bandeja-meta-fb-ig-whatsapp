"""Primera vez con un cliente real: BSUID de WhatsApp, errores de Meta explicados, HUMAN_AGENT, formato "changes"
de Instagram, reglas.json y .env con "Arreglo: poné <valor exacto>"."""

import json
import logging

import httpx
import pytest

from bandeja.automaticas import Reglas
from bandeja.config import Config, ErrorConfig, revisar_entorno, zona_sugerida
from bandeja.meta import ClienteMeta, ErrorMeta, FueraDeVentana, es_bsuid, explicar_error
from bandeja.normalizar import leer_evento
from bandeja.revisar_reglas import explicar_json_roto, revisar_archivo, revisar_reglas
from conftest import AUTH, AHORA, conversaciones, hacer_config, mandar
from simulador.eventos import evento_messenger

BSUID = "AR.13491208655302741918"


def _aviso_bsuid(texto="hola", con_from=False):
    """Ejemplo de la doc (business-scoped-user-ids): usuario con nombre de usuario, sin `from` ni `wa_id`."""
    mensaje = {"from_user_id": BSUID, "id": "wamid.BSUID1", "timestamp": str(int(AHORA.timestamp())),
               "type": "text", "text": {"body": texto}}
    contacto = {"profile": {"name": "Juli"}, "user_id": BSUID}
    if con_from:
        mensaje["from"] = contacto["wa_id"] = "5491100000009"
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "PHONE1"},
        "contacts": [contacto], "messages": [mensaje]}}]}]}


# ---------------------------------------------------------------- BSUID (usuarios de WhatsApp sin teléfono)

def test_es_bsuid():
    assert es_bsuid(BSUID) and es_bsuid("ENT.US.abc123")
    assert not es_bsuid("5491100000001") and not es_bsuid("") and not es_bsuid("PSID1")


def test_whatsapp_sin_telefono_se_atiende_por_bsuid():
    mensajes, _ = leer_evento(_aviso_bsuid())
    assert len(mensajes) == 1
    assert (mensajes[0].contacto_id, mensajes[0].contacto_nombre) == (BSUID, "Juli")


def test_si_viene_el_telefono_gana_el_telefono():
    mensajes, _ = leer_evento(_aviso_bsuid(con_from=True))
    assert mensajes[0].contacto_id == "5491100000009"


def test_sin_telefono_ni_bsuid_valido_se_ignora():
    aviso = _aviso_bsuid()
    aviso["entry"][0]["changes"][0]["value"]["messages"][0]["from_user_id"] = "cualquier cosa"
    assert leer_evento(aviso)[0] == []


def test_respuesta_a_bsuid_va_con_recipient_y_sin_to(armar, tmp_path, graph):
    (tmp_path / "reglas.json").write_text("{}", encoding="utf-8")
    cliente = armar()
    mandar(cliente, _aviso_bsuid())
    conv = conversaciones(cliente)[0]
    assert conv["contacto_id"] == BSUID
    r = cliente.post(f"/api/conversaciones/{conv['id']}/responder", json={"texto": "Hola Juli"}, headers=AUTH)
    assert r.status_code == 200, r.text
    _, cuerpo = graph.envios()[-1]
    assert cuerpo["recipient"] == BSUID and "to" not in cuerpo
    assert cuerpo["text"]["body"] == "Hola Juli"


# ---------------------------------------------------------------- errores de Meta en castellano

def test_errores_de_ventana_verificados():
    for subcodigo in (2018278, 2534022):
        r = httpx.Response(400, json={"error": {"message": "This message is sent outside of allowed window.",
                                                "code": 10, "error_subcode": subcodigo}})
        for canal in ("messenger", "instagram"):
            with pytest.raises(FueraDeVentana):
                ClienteMeta._lanzar_error(canal, r)


def test_error_200_explica_app_review_y_roles():
    r = httpx.Response(403, json={"error": {
        "message": "(#200) Cannot message users who are not admins, developers or testers of the app until "
                   "pages_messaging permission is reviewed", "code": 200, "error_subcode": 2018028}})
    with pytest.raises(ErrorMeta) as e:
        ClienteMeta._lanzar_error("messenger", r)
    texto = str(e.value)
    assert "Cannot message users" in texto and "App Review" in texto and "rol en la app" in texto
    assert e.value.codigo == 200 and e.value.subcodigo == 2018028


def test_explicaciones_por_canal():
    assert "FB_PAGE_TOKEN" in explicar_error("messenger", 190)
    assert "WA_TOKEN" in explicar_error("whatsapp", 190)
    assert "BSUID" in explicar_error("whatsapp", 131062)
    assert "Para" in explicar_error("whatsapp", 131030)
    assert "bloqueó" in explicar_error("instagram", 551)
    assert "pages_messaging" in explicar_error("messenger", 299)  # cualquier 2xx de permisos
    assert explicar_error("messenger", 999999) == "" and explicar_error("whatsapp", None) == ""


def test_error_de_meta_llega_explicado_a_la_bandeja(armar, tmp_path, graph, reloj):
    (tmp_path / "reglas.json").write_text("{}", encoding="utf-8")
    cliente = armar()
    mandar(cliente, evento_messenger("PAGE1", "PSID1", "hola", ts=reloj.ts()))
    graph.respuestas_forzadas.append(httpx.Response(400, json={"error": {"message": "Invalid OAuth access token",
                                                                         "code": 190}}))
    r = cliente.post(f"/api/conversaciones/{conversaciones(cliente)[0]['id']}/responder", json={"texto": "x"},
                     headers=AUTH)
    assert r.status_code == 502
    assert "Invalid OAuth access token" in r.json()["detail"] and "Arreglo" in r.json()["detail"]


def test_instagram_se_recorta_a_1000_bytes():
    cuerpo = ClienteMeta.cuerpo("instagram", "IGSID1", "ñ" * 900)  # 900 caracteres = 1800 bytes
    texto = cuerpo["message"]["text"]
    assert len(texto.encode("utf-8")) <= 1000 and texto == "ñ" * 500


# ---------------------------------------------------------------- HUMAN_AGENT (opcional)

def test_sin_human_agent_despues_de_24h_no_envia(armar, tmp_path, graph, reloj):
    (tmp_path / "reglas.json").write_text("{}", encoding="utf-8")
    cliente = armar()
    mandar(cliente, evento_messenger("PAGE1", "PSID1", "hola", ts=reloj.ts(horas_atras=30)))
    r = cliente.post(f"/api/conversaciones/{conversaciones(cliente)[0]['id']}/responder", json={"texto": "x"},
                     headers=AUTH)
    assert r.status_code == 409 and "HUMAN_AGENT=si" in r.json()["detail"]
    assert graph.envios() == []


def test_human_agent_responde_hasta_7_dias_con_la_etiqueta(armar, tmp_path, graph, reloj):
    (tmp_path / "reglas.json").write_text("{}", encoding="utf-8")
    cliente = armar(human_agent=True)
    mandar(cliente, evento_messenger("PAGE1", "PSID1", "hola", ts=reloj.ts(horas_atras=30)))
    conv = conversaciones(cliente)[0]
    assert conv["ventana_abierta"] is True
    r = cliente.post(f"/api/conversaciones/{conv['id']}/responder", json={"texto": "Perdón la demora"}, headers=AUTH)
    assert r.status_code == 200, r.text
    _, cuerpo = graph.envios()[-1]
    assert cuerpo == {"recipient": {"id": "PSID1"}, "messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT",
                      "message": {"text": "Perdón la demora"}}
    reloj.adelantar(days=6)  # ya son más de 7 días
    r = cliente.post(f"/api/conversaciones/{conv['id']}/responder", json={"texto": "x"}, headers=AUTH)
    assert r.status_code == 409 and "7 días" in r.json()["detail"]


def test_human_agent_dentro_de_24h_manda_response_normal(armar, tmp_path, graph, reloj):
    (tmp_path / "reglas.json").write_text("{}", encoding="utf-8")
    cliente = armar(human_agent=True)
    mandar(cliente, evento_messenger("PAGE1", "PSID1", "hola", ts=reloj.ts()))
    cliente.post(f"/api/conversaciones/{conversaciones(cliente)[0]['id']}/responder", json={"texto": "x"},
                 headers=AUTH)
    assert graph.envios()[-1][1]["messaging_type"] == "RESPONSE"


# ---------------------------------------------------------------- formato "changes" en Instagram

def test_instagram_en_formato_changes_tambien_se_lee():
    """Aviso de prueba del panel de Meta: mismo contenido dentro de changes[].value y timestamp en segundos."""
    aviso = {"object": "instagram", "entry": [{"id": "0", "time": 1_700_000_000, "changes": [{"field": "messages",
             "value": {"sender": {"id": "12334"}, "recipient": {"id": "23245"}, "timestamp": "1700000000",
                       "message": {"mid": "random_mid", "text": "random_text"}}}]}]}
    m = leer_evento(aviso)[0][0]
    assert (m.canal, m.contacto_id, m.texto, m.id) == ("instagram", "12334", "random_text", "random_mid")
    assert m.fecha.timestamp() == 1_700_000_000


# ---------------------------------------------------------------- reglas.json con el valor exacto

VALIDAS = {"zona_horaria": "America/Argentina/Buenos_Aires",
           "horario": {"dias": [1, 2, 3, 4, 5, 6], "desde": "09:00", "hasta": "18:00"},
           "bienvenida": {"activa": True, "texto": "Hola"},
           "fuera_de_horario": {"activa": True, "repetir_cada_horas": 12, "texto": "Cerrado"},
           "palabras_clave": [{"palabras": ["riego"], "respuesta": "Contanos", "canales": ["todos"]}]}


def _con(**cambios):
    datos = json.loads(json.dumps(VALIDAS))
    for clave, valor in cambios.items():
        if clave in ("dias", "desde", "hasta"):
            datos["horario"][clave] = valor
        else:
            datos[clave] = valor
    return revisar_reglas(datos)


def test_reglas_del_plano_y_del_pedido_vivero_estan_bien(tmp_path):
    from bandeja.config import RAIZ
    assert revisar_archivo(RAIZ / "reglas.json") == []
    assert revisar_reglas(VALIDAS) == []


@pytest.mark.parametrize("cambios, esperado", [
    ({"desde": "9", "hasta": "18hs"}, ['"desde": "09:00"', '"hasta": "18:00"']),
    ({"desde": "9-18"}, ['"desde": "09:00" y "hasta": "18:00"']),
    ({"desde": "9.30"}, ['"desde": "09:30"']),
    ({"hasta": "24:00"}, ['"hasta": "23:59"']),
    ({"desde": "18:00", "hasta": "09:00"}, ['"desde": "09:00" y "hasta": "18:00"']),
    ({"dias": ["martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]},
     ['"dias": [1, 2, 3, 4, 5, 6] (martes a domingo)']),
    ({"dias": "martes a domingo"}, ['"dias": [1, 2, 3, 4, 5, 6]']),
    ({"dias": ["1", "2"]}, ['"dias": [1, 2]']),
    ({"dias": [1, 2, 3, 4, 5, 6, 7]}, ['si 7 era el domingo, poné "dias": [1, 2, 3, 4, 5, 6]',
                                       'si contaste 1 = lunes, poné "dias": [0, 1, 2, 3, 4, 5, 6]']),
    ({"dias": []}, ['"dias": [0, 1, 2, 3, 4]']),
    ({"zona_horaria": "Argentina"}, ['"zona_horaria": "America/Argentina/Buenos_Aires"']),
    ({"zona_horaria": "America/Argentina/Buenos Aires"}, ['"zona_horaria": "America/Argentina/Buenos_Aires"']),
    ({"zona_horaria": "america/montevideo"}, ['"zona_horaria": "America/Montevideo"']),
    ({"horario": "9-18"}, ['"horario": {"dias": [0, 1, 2, 3, 4], "desde": "09:00", "hasta": "18:00"}']),
    ({"bienvenida": {"activa": "si", "texto": "Hola"}}, ['"activa": true']),
    ({"fuera_de_horario": {"activa": True, "repetir_cada_horas": "12 horas", "texto": "x"}},
     ['"repetir_cada_horas": 12']),
    ({"bienvenida": {"activa": True, "texto": {"facebook": "Hola"}}}, ['cambiá "facebook" por "messenger"']),
    ({"bienvenida": {"activa": True}}, ['agregá "texto"']),
    ({"palabras_clave": [{"palabras": "riego, regar", "respuesta": "x"}]}, ['"palabras": ["riego", "regar"]']),
    ({"palabras_clave": [{"palabras": ["x"], "respuesta": "y", "canales": ["facebook", "ig"]}]},
     ['"canales": ["messenger", "instagram"]']),
    ({"palabras_clave": [{"palabras": ["x"], "texto": "y"}]}, ['cambiá "texto" por "respuesta"']),
    ({"palabras clave": []}, ['cambiá "palabras clave" por "palabras_clave"']),
])
def test_reglas_mal_escritas_dicen_el_valor_exacto(cambios, esperado):
    errores = _con(**cambios)
    assert errores, cambios
    juntos = "\n".join(errores)
    assert "Arreglo" in juntos
    for pedazo in esperado:
        assert pedazo in juntos, juntos


@pytest.mark.parametrize("texto, pedazo", [
    ('{"a": 1,\n}', "sacá la coma que sobra al final de la línea 1"),
    ("{'a': 1}", "comillas dobles"),
    ('{"a": 1\n "b": 2}', "falta una coma al final de la línea 1"),
    ('{"activa": si}', "cambiá si por true"),
])
def test_json_roto_dice_donde_y_como(texto, pedazo):
    with pytest.raises(json.JSONDecodeError) as e:
        json.loads(texto)
    assert pedazo in explicar_json_roto(texto, e.value)


def test_activa_no_como_texto_no_activa_la_bienvenida(tmp_path):
    ruta = tmp_path / "reglas.json"
    ruta.write_text(json.dumps({"bienvenida": {"activa": "no", "texto": "Hola"}}), encoding="utf-8")
    assert Reglas(ruta).respuestas_para("messenger", "buenas", True, AHORA) == []
    ruta.write_text(json.dumps({"bienvenida": {"activa": "si", "texto": "Hola"}}), encoding="utf-8")
    assert [r.tipo for r in Reglas(ruta).respuestas_para("messenger", "buenas", True, AHORA)] == ["bienvenida"]


def test_repetir_mal_escrito_no_frena_las_automaticas(tmp_path):
    ruta = tmp_path / "reglas.json"
    ruta.write_text(json.dumps({"zona_horaria": "UTC", "horario": {"dias": [], "desde": "09:00", "hasta": "10:00"},
                                "fuera_de_horario": {"activa": True, "repetir_cada_horas": "doce", "texto": "Cerrado"}}),
                    encoding="utf-8")
    assert [r.tipo for r in Reglas(ruta).respuestas_para("whatsapp", "hola", False, AHORA)] == ["fuera_de_horario"]


def test_al_arrancar_avisa_reglas_con_problemas_y_sigue(armar, tmp_path, caplog):
    (tmp_path / "reglas.json").write_text(json.dumps({"horario": {"dias": [1, 2, 3, 4, 5, 6, 7]}}), encoding="utf-8")
    with caplog.at_level(logging.ERROR, logger="bandeja.automaticas"):
        cliente = armar()
    assert "reglas.json tiene" in caplog.text and "Arreglo" in caplog.text and '"dias": [1, 2, 3, 4, 5, 6]' in caplog.text
    salud = cliente.get("/salud").json()
    assert salud["ok"] is True and salud["reglas_con_problemas"] == 2  # el 7 y la zona horaria que falta


def test_reglas_json_roto_queda_explicado(tmp_path):
    ruta = tmp_path / "reglas.json"
    ruta.write_text('{"bienvenida": {"activa": true, "texto": "Hola"},}', encoding="utf-8")
    r = Reglas(ruta)
    assert r.datos() == {}  # tolera el error y sigue sin automáticas
    assert len(r.problemas) == 1 and "sacá la coma" in r.problemas[0]


# ---------------------------------------------------------------- .env con el valor exacto

@pytest.mark.parametrize("env, esperado", [
    ({"META_API_VERSION": "27"}, "META_API_VERSION=v27.0"),
    ({"META_API_VERSION": "v27"}, "META_API_VERSION=v27.0"),
    ({"WA_PHONE_NUMBER_ID": "id: 106540352242922"}, "WA_PHONE_NUMBER_ID=106540352242922"),
    ({"WA_PHONE_NUMBER_ID": "+54 9 11 5555-5555"}, "Identificador del número de teléfono"),
    ({"FB_PAGE_ID": "Vivero Las Margaritas"}, "Identificador de la página"),
    ({"FB_PAGE_TOKEN": "Bearer EAAabc"}, "borrá 'Bearer '"),
    ({"WA_TOKEN": "EAA abc"}, "una sola línea"),
    ({"HUMAN_AGENT": "quizás"}, "HUMAN_AGENT=si o HUMAN_AGENT=no"),
    ({"IG_GRAPH_URL": "graph.instagram.com"}, "IG_GRAPH_URL=https://graph.instagram.com"),
    ({"META_GRAPH_URL": "https://graph.facebook.com/v27.0"}, "META_GRAPH_URL=https://graph.facebook.com"),
    ({"TELEGRAM_CHAT_ID": "mi grupo"}, "getUpdates"),
    ({"PUERTO": "ochomil"}, "PUERTO=8000"),
])
def test_env_mal_escrito_dice_el_valor_exacto(env, esperado):
    errores = revisar_entorno(env)
    assert len(errores) == 1 and "Arreglo" in errores[0] and esperado in errores[0], errores


def test_env_correcto_no_da_errores():
    assert revisar_entorno({"META_API_VERSION": "v27.0", "FB_PAGE_ID": "1234567890", "WA_PHONE_NUMBER_ID": "106540352242922",
                            "FB_PAGE_TOKEN": "EAAabc", "TELEGRAM_CHAT_ID": "-1001234", "HUMAN_AGENT": "no",
                            "IG_GRAPH_URL": "https://graph.instagram.com", "PUERTO": "8000"}) == []


def test_env_mal_escrito_frena_el_arranque(monkeypatch):
    for k, v in {"META_APP_SECRET": "s", "META_VERIFY_TOKEN": "v", "BANDEJA_CLAVE": "una-clave-larga",
                 "META_API_VERSION": "27"}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ErrorConfig, match="META_API_VERSION=v27.0"):
        Config.desde_entorno(cargar_env=False)


def test_zona_sugerida():
    assert zona_sugerida("Buenos Aires") == "America/Argentina/Buenos_Aires"
    assert zona_sugerida("Mexico") == "America/Mexico_City"
    assert zona_sugerida("Europe/Madird") == "Europe/Madrid"


def test_config_de_prueba_sigue_andando(tmp_path):
    assert hacer_config(tmp_path).human_agent is False
