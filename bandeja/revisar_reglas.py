"""Revisión de reglas.json: cada problema dice el valor exacto a poner ("Arreglo: poné ...").

La bandeja tolera un reglas.json con errores (lo anota en el log y sigue; lo que está mal no responde). Esta
revisión es para avisarlo claro al arrancar y en `python -m bandeja.verificar`, sin cambiar el formato del archivo:
    {"zona_horaria": "...", "horario": {"dias": [0..6], "desde": "HH:MM", "hasta": "HH:MM"},
     "bienvenida": {"activa": true, "texto": ...}, "fuera_de_horario": {"activa": true, "repetir_cada_horas": 12,
     "texto": ...}, "palabras_clave": [{"palabras": [...], "respuesta": ..., "canales": [...]}]}
"""

import difflib
import json
import re
import unicodedata
from pathlib import Path

from .config import zona_sugerida

CLAVES = ("zona_horaria", "horario", "bienvenida", "fuera_de_horario", "palabras_clave")
CANALES_VALIDOS = ("todos", "messenger", "instagram", "whatsapp")
NOMBRES_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
# Cómo escribe la gente un canal -> el nombre que usa la bandeja
_CANAL_PARECIDO = {"facebook": "messenger", "fb": "messenger", "face": "messenger", "messenger": "messenger",
                   "ig": "instagram", "insta": "instagram", "instagram": "instagram", "wa": "whatsapp",
                   "wsp": "whatsapp", "whatsapp": "whatsapp", "todo": "todos", "todos": "todos", "all": "todos"}


def _sin_tildes(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto)) if not unicodedata.combining(c)).lower().strip()


_DIAS = {}
for _i, _nombre in enumerate(NOMBRES_DIAS):
    _base = _sin_tildes(_nombre)
    _DIAS[_base] = _i
    _DIAS[_base[:3]] = _i
_DIAS.update({"mie": 2, "sab": 5, "do": 6, "lu": 0, "ma": 1, "ju": 3, "vi": 4, "sa": 5})


def _j(valor) -> str:
    return json.dumps(valor, ensure_ascii=False)


def _nombres(dias: list[int]) -> str:
    if not dias:
        return "ningún día"
    if len(dias) > 2 and dias == list(range(dias[0], dias[-1] + 1)):
        return f"{NOMBRES_DIAS[dias[0]]} a {NOMBRES_DIAS[dias[-1]]}"
    return ", ".join(NOMBRES_DIAS[d] for d in dias)


def _dia(valor) -> int | None:
    """Un día escrito como número (0-6, también en texto) o nombre ('martes', 'mar', 'Sábado')."""
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor if 0 <= valor <= 6 else None
    texto = _sin_tildes(valor).rstrip(".")
    if texto.isdigit():
        return int(texto) if 0 <= int(texto) <= 6 else None
    return _DIAS.get(texto)


def _dias_de_texto(texto: str) -> list[int] | None:
    """'martes a domingo', 'lun-vie', '1-6', 'lunes, miércoles y viernes', 'todos los días' -> lista de números."""
    t = _sin_tildes(texto)
    if "todos" in t or "toda la semana" in t:
        return list(range(7))
    rango = re.fullmatch(r"\s*(\w+)\s*(?:a|-|al|hasta)\s*(\w+)\s*", t)
    if rango:
        a, b = _dia(rango.group(1)), _dia(rango.group(2))
        if a is not None and b is not None:
            return list(range(a, b + 1)) if a <= b else sorted(set(range(a, 7)) | set(range(0, b + 1)))
    partes = [p for p in re.split(r"[,\s]+|\by\b", t) if p and p != "y"]
    dias = [_dia(p) for p in partes]
    if partes and all(d is not None for d in dias):
        return sorted(set(dias))
    return None


def _sugerir_dias(dias) -> list[str]:
    """Problemas de horario.dias con el valor exacto a poner."""
    if isinstance(dias, str):
        lista = _dias_de_texto(dias)
        arreglo = (f"poné \"dias\": {_j(lista)} ({_nombres(lista)})" if lista is not None
                   else "poné \"dias\": [0, 1, 2, 3, 4] (lunes a viernes) o los números de los días que abre")
        return [f"horario.dias vale {_j(dias)}: va una lista de números (0 = lunes ... 6 = domingo). Arreglo: {arreglo}"]
    if not isinstance(dias, list):
        return [f"horario.dias vale {_j(dias)}: va una lista de números (0 = lunes ... 6 = domingo). Arreglo: poné "
                "\"dias\": [0, 1, 2, 3, 4] (lunes a viernes) o los números de los días que abre"]
    if not dias:
        return ["horario.dias está vacío: así la bandeja está siempre fuera de horario. Arreglo: poné "
                "\"dias\": [0, 1, 2, 3, 4] (lunes a viernes) o los números de los días que abre"]
    if all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in dias):
        return []
    numeros = [d for d in dias if isinstance(d, int) and not isinstance(d, bool)]
    if any(d == 7 for d in numeros) and all(0 <= d <= 7 for d in numeros) and len(numeros) == len(dias):
        # El 7 no existe: o era el domingo (6) o se contó desde 1 (1 = lunes).
        sin_siete = sorted({6 if d == 7 else d for d in numeros})
        texto = (f"horario.dias tiene el 7, que no existe (0 = lunes ... 6 = domingo). Arreglo: si 7 era el domingo, "
                 f"poné \"dias\": {_j(sin_siete)} ({_nombres(sin_siete)})")
        if 0 not in numeros:
            desde_uno = sorted({d - 1 for d in numeros})
            if desde_uno != sin_siete:
                texto += f"; si contaste 1 = lunes, poné \"dias\": {_j(desde_uno)} ({_nombres(desde_uno)})"
        return [texto]
    convertidos = [_dia(d) for d in dias]
    if all(c is not None for c in convertidos):
        lista = sorted(set(convertidos))
        return [f"horario.dias vale {_j(dias)}: van números, no nombres ni textos (0 = lunes ... 6 = domingo). "
                f"Arreglo: poné \"dias\": {_j(lista)} ({_nombres(lista)})"]
    malos = [d for d, c in zip(dias, convertidos) if c is None]
    buenos = sorted({c for c in convertidos if c is not None})
    return [f"horario.dias tiene {', '.join(_j(m) for m in malos)}, que no es un día (0 = lunes ... 6 = domingo). "
            f"Arreglo: poné \"dias\": {_j(buenos or [0, 1, 2, 3, 4])} ({_nombres(buenos or [0, 1, 2, 3, 4])}) o "
            "agregá el número del día que falte"]


def hora_valida(valor) -> bool:
    if not isinstance(valor, str):
        return False
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", valor.strip())
    return bool(m) and int(m.group(1)) <= 23 and int(m.group(2)) <= 59


def sugerir_hora(valor, defecto: str) -> str:
    """'9' / 9 / '9hs' / '9.30' / '9 am' / '18:00:00' / '24:00' -> 'HH:MM'. Si no se entiende, el defecto."""
    t = _sin_tildes(str(valor)).replace(" ", "")
    t = re.sub(r"(hs|h|horas|hrs)$", "", t)
    pm = t.endswith("pm")
    t = re.sub(r"(am|pm)$", "", t)
    m = re.fullmatch(r"(\d{1,2})(?:[:.,h](\d{2}))?(?::\d{2})?", t)
    if not m:
        return defecto
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if pm and h < 12:
        h += 12
    if h == 24 and mi == 0:
        return "23:59"
    if h > 23 or mi > 59:
        return defecto
    return f"{h:02d}:{mi:02d}"


# "9-18", "9 a 18", "09:00 hasta 18:00" (la "a" con espacios, para no cortar "9am")
SEPARADOR_HORAS = r"\s*-\s*|\s+a\s+|\s+hasta\s+"


def _revisar_horario(horario) -> list[str]:
    if horario is None:
        return []
    if isinstance(horario, str):
        partes = re.split(SEPARADOR_HORAS, horario.strip(), maxsplit=1)
        desde = sugerir_hora(partes[0], "09:00")
        hasta = sugerir_hora(partes[1], "18:00") if len(partes) > 1 else "18:00"
        sugerido = {"dias": [0, 1, 2, 3, 4], "desde": desde, "hasta": hasta}
        return [f"horario vale {_j(horario)}: va un objeto con dias, desde y hasta. Arreglo: poné \"horario\": "
                f"{_j(sugerido)} (dias 0 a 4 = lunes a viernes: cambialos si abre otros días)"]
    if not isinstance(horario, dict):
        return [f"horario vale {_j(horario)}. Arreglo: poné \"horario\": "
                f"{_j({'dias': [0, 1, 2, 3, 4], 'desde': '09:00', 'hasta': '18:00'})}"]
    errores = _sugerir_dias(horario.get("dias", [0, 1, 2, 3, 4]))
    horas = {}
    for clave, defecto in (("desde", "00:00"), ("hasta", "23:59")):
        valor = horario.get(clave, defecto)
        if hora_valida(valor):
            horas[clave] = valor.strip()
            continue
        # "desde": "9-18" (las dos horas juntas)
        if isinstance(valor, str) and len(re.split(SEPARADOR_HORAS, valor.strip(), maxsplit=1)) == 2:
            a, b = re.split(SEPARADOR_HORAS, valor.strip(), maxsplit=1)
            errores.append(f"horario.{clave} vale {_j(valor)}: va una sola hora \"HH:MM\". Arreglo: poné "
                           f"\"desde\": {_j(sugerir_hora(a, '09:00'))} y \"hasta\": {_j(sugerir_hora(b, '18:00'))}")
            continue
        sugerida = sugerir_hora(valor, "09:00" if clave == "desde" else "18:00")
        errores.append(f"horario.{clave} vale {_j(valor)}: va una hora \"HH:MM\" entre comillas. Arreglo: poné "
                       f"\"{clave}\": {_j(sugerida)}")
    if len(horas) == 2:
        a = tuple(int(x) for x in horas["desde"].split(":"))
        b = tuple(int(x) for x in horas["hasta"].split(":"))
        if b <= a:
            errores.append(f"horario: \"hasta\" ({horas['hasta']}) no es después de \"desde\" ({horas['desde']}) y la "
                           "bandeja no maneja horarios que cruzan la medianoche. Arreglo: poné \"desde\": "
                           f"{_j(horas['hasta'] if b < a else '09:00')} y \"hasta\": "
                           f"{_j(horas['desde'] if b < a else '18:00')}")
    for clave in horario:
        if clave not in ("dias", "desde", "hasta") and not str(clave).startswith("_"):
            parecida = difflib.get_close_matches(_sin_tildes(clave), ["dias", "desde", "hasta"], n=1, cutoff=0.5)
            errores.append(f"horario.{clave} no se usa. Arreglo: "
                           + (f"cambiá \"{clave}\" por \"{parecida[0]}\"" if parecida else f"borrá \"{clave}\""))
    return errores


def _revisar_texto(ruta: str, texto, clave: str = "texto", canales=None) -> list[str]:
    """'texto' o 'respuesta': un texto, o un objeto por canal (messenger, instagram, whatsapp, todos)."""
    if isinstance(texto, str):
        return [] if texto.strip() else [f"{ruta}.{clave} está vacío. Arreglo: poné \"{clave}\": \"<el texto que "
                                         "pidió el cliente>\""]
    if isinstance(texto, dict):
        errores = []
        for canal, valor in texto.items():
            if canal not in CANALES_VALIDOS:
                correcto = _CANAL_PARECIDO.get(_sin_tildes(canal))
                errores.append(f"{ruta}.{clave} tiene el canal {_j(canal)}, que no existe. Arreglo: "
                               + (f"cambiá {_j(canal)} por {_j(correcto)}" if correcto else
                                  "usá messenger, instagram, whatsapp o todos"))
            elif not isinstance(valor, str) or not valor.strip():
                errores.append(f"{ruta}.{clave}.{canal} está vacío o no es un texto. Arreglo: poné \"{canal}\": "
                               "\"<el texto>\"")
        usados = ("messenger", "instagram", "whatsapp") if not isinstance(canales, list) or "todos" in canales \
            else [c for c in canales if c in CANALES_VALIDOS]
        faltan = [c for c in usados if c not in texto]
        if texto and not errores and "todos" not in texto and faltan:
            errores.append(f"{ruta}.{clave} no tiene texto para {', '.join(faltan)} (ahí no se responde nada). "
                           f"Arreglo: agregá \"todos\": {_j(next(iter(texto.values())))}")
        if not texto:
            errores.append(f"{ruta}.{clave} está vacío. Arreglo: poné \"{clave}\": \"<el texto que pidió el cliente>\"")
        return errores
    if texto is None:
        return [f"{ruta} no tiene \"{clave}\". Arreglo: agregá \"{clave}\": \"<el texto que pidió el cliente>\""]
    return [f"{ruta}.{clave} vale {_j(texto)}: va un texto entre comillas. Arreglo: poné \"{clave}\": {_j(str(texto))}"]


def _revisar_activa(ruta: str, bloque: dict) -> list[str]:
    activa = bloque.get("activa", False)
    if isinstance(activa, bool):
        return []
    sugerido = _sin_tildes(activa) in ("si", "true", "1", "yes", "activa", "on") if isinstance(activa, str) \
        else bool(activa)
    return [f"{ruta}.activa vale {_j(activa)} (texto): va true o false sin comillas. Arreglo: poné \"activa\": "
            f"{_j(sugerido)}"]


def _revisar_bloque(clave: str, bloque) -> list[str]:
    if bloque is None:
        return []
    if not isinstance(bloque, dict):
        if isinstance(bloque, str):
            sugerido = {"activa": True, "texto": bloque}
            if clave == "fuera_de_horario":
                sugerido = {"activa": True, "repetir_cada_horas": 12, "texto": bloque}
            return [f"{clave} es un texto suelto. Arreglo: poné \"{clave}\": {_j(sugerido)}"]
        return [f"{clave} vale {_j(bloque)}. Arreglo: poné \"{clave}\": {_j({'activa': False, 'texto': ''})}"]
    errores = _revisar_activa(clave, bloque)
    activa = bloque.get("activa")
    if activa is True or (isinstance(activa, str) and _sin_tildes(activa) in ("si", "true")):
        errores += _revisar_texto(clave, bloque.get("texto"))
    if clave == "fuera_de_horario" and "repetir_cada_horas" in bloque:
        valor = bloque["repetir_cada_horas"]
        try:
            ok = not isinstance(valor, bool) and float(valor) > 0 and not isinstance(valor, str)
        except (TypeError, ValueError):
            ok = False
        if not ok:
            numero = re.search(r"\d+(?:[.,]\d+)?", str(valor))
            sugerido = float(numero.group().replace(",", ".")) if numero and float(numero.group().replace(",", ".")) > 0 \
                else 12
            sugerido = int(sugerido) if sugerido == int(sugerido) else sugerido
            errores.append(f"fuera_de_horario.repetir_cada_horas vale {_j(valor)}: va un número de horas sin "
                           f"comillas. Arreglo: poné \"repetir_cada_horas\": {_j(sugerido)}")
    return errores


def _revisar_palabras_clave(reglas) -> list[str]:
    if reglas is None:
        return []
    if not isinstance(reglas, list):
        return ["palabras_clave va como lista de reglas. Arreglo: poné \"palabras_clave\": "
                + _j([{"palabras": ["horario"], "respuesta": "Atendemos de 9 a 18.", "canales": ["todos"]}])]
    errores = []
    for i, regla in enumerate(reglas, 1):
        ruta = f"palabras_clave (regla {i})"
        if not isinstance(regla, dict):
            errores.append(f"{ruta} vale {_j(regla)}: cada regla es un objeto. Arreglo: poné "
                           + _j({"palabras": [str(regla)], "respuesta": "<respuesta>", "canales": ["todos"]}))
            continue
        palabras = regla.get("palabras")
        if isinstance(palabras, str):
            lista = [p.strip() for p in re.split(r"[,;]|\s+y\s+", palabras) if p.strip()]
            errores.append(f"{ruta}: palabras es un texto y tiene que ser una lista. Arreglo: poné "
                           f"\"palabras\": {_j(lista)}")
        elif not isinstance(palabras, list) or not palabras:
            errores.append(f"{ruta} no tiene palabras. Arreglo: poné \"palabras\": [\"<palabra>\", \"<otra>\"]")
        elif not all(isinstance(p, str) and p.strip() for p in palabras):
            limpias = [str(p).strip() for p in palabras if str(p).strip()]
            errores.append(f"{ruta}: palabras tiene valores vacíos o que no son texto. Arreglo: poné "
                           f"\"palabras\": {_j(limpias)}")
        if "respuesta" not in regla and "texto" in regla:
            errores.append(f"{ruta} usa \"texto\" y acá la clave es \"respuesta\". Arreglo: cambiá \"texto\" por "
                           "\"respuesta\"")
        else:
            errores += _revisar_texto(ruta, regla.get("respuesta"), clave="respuesta",
                                      canales=regla.get("canales", ["todos"]))
        canales = regla.get("canales", ["todos"])
        if isinstance(canales, str):
            canales_lista = [_CANAL_PARECIDO.get(_sin_tildes(c), c) for c in re.split(r"[,\s]+", canales) if c]
            errores.append(f"{ruta}: canales es un texto y tiene que ser una lista. Arreglo: poné "
                           f"\"canales\": {_j(canales_lista)}")
        elif not isinstance(canales, list):
            errores.append(f"{ruta}: canales vale {_j(canales)}. Arreglo: poné \"canales\": [\"todos\"]")
        else:
            malos = [c for c in canales if c not in CANALES_VALIDOS]
            if malos:
                arreglados = [_CANAL_PARECIDO.get(_sin_tildes(c), "todos") if c not in CANALES_VALIDOS else c
                              for c in canales]
                arreglados = list(dict.fromkeys(arreglados))
                errores.append(f"{ruta}: canales tiene {', '.join(_j(m) for m in malos)}, que no existe(n). Arreglo: "
                               f"poné \"canales\": {_j(arreglados)}")
            elif not canales:
                errores.append(f"{ruta}: canales está vacío (no responde en ningún lado). Arreglo: poné "
                               "\"canales\": [\"todos\"]")
    return errores


def revisar_reglas(datos) -> list[str]:
    """Lista de problemas de un reglas.json ya leído. Vacía = está bien."""
    if not isinstance(datos, dict):
        return ["reglas.json tiene que ser un objeto { ... }. Arreglo: partí del reglas.json del plano"]
    errores = []
    zona = datos.get("zona_horaria")
    if zona is not None:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            if not isinstance(zona, str) or not zona.strip():
                raise ValueError
            ZoneInfo(zona)
        except (ZoneInfoNotFoundError, ValueError):
            errores.append(f"zona_horaria vale {_j(zona)} y no existe. Arreglo: poné \"zona_horaria\": "
                           f"{_j(zona_sugerida(str(zona)))}")
    elif datos.get("horario"):
        errores.append("Falta zona_horaria: el horario se calcularía en UTC (3 h de diferencia con Argentina). "
                       "Arreglo: poné \"zona_horaria\": \"America/Argentina/Buenos_Aires\"")
    errores += _revisar_horario(datos.get("horario"))
    errores += _revisar_bloque("bienvenida", datos.get("bienvenida"))
    errores += _revisar_bloque("fuera_de_horario", datos.get("fuera_de_horario"))
    errores += _revisar_palabras_clave(datos.get("palabras_clave"))
    for clave in datos:
        if clave in CLAVES or str(clave).startswith("_"):
            continue
        normal = _sin_tildes(clave).replace(" ", "_").replace("-", "_")
        parecida = difflib.get_close_matches(normal, CLAVES, n=1, cutoff=0.6)
        errores.append(f"La clave {_j(clave)} no se usa (la bandeja la ignora). Arreglo: "
                       + (f"cambiá {_j(clave)} por {_j(parecida[0])}" if parecida
                          else f"borrala o usá una de {', '.join(CLAVES)}"))
    return errores


def explicar_json_roto(texto: str, error: json.JSONDecodeError) -> str:
    """Dónde está el error de sintaxis y cómo se arregla, en castellano."""
    lineas = texto.splitlines()
    renglon = lineas[error.lineno - 1].strip() if 0 < error.lineno <= len(lineas) else ""
    antes = texto[:error.pos].rstrip()
    caracter = texto[error.pos:error.pos + 1]
    lugar = f"línea {error.lineno}, columna {error.colno}"
    if error.msg.startswith("Expecting property name") and caracter == "'":
        arreglo = "usá comillas dobles \"...\" en vez de simples '...'"
    elif error.msg.startswith(("Expecting property name", "Expecting value")) and antes.endswith(","):
        linea_coma = texto[:len(antes)].count("\n") + 1
        arreglo = f"sacá la coma que sobra al final de la línea {linea_coma} (antes de }} o ])"
    elif error.msg.startswith("Expecting ',' delimiter"):
        linea_ant = texto[:len(antes)].count("\n") + 1
        arreglo = f"falta una coma al final de la línea {linea_ant}" if linea_ant != error.lineno \
            else f"falta una coma o unas comillas en la línea {error.lineno}"
    elif error.msg.startswith("Invalid control character"):
        arreglo = f"hay un salto de línea dentro de un texto en la línea {error.lineno}: escribilo en una sola línea"
    elif error.msg.startswith("Expecting value") and caracter.isalpha():
        palabra = re.match(r"\w+", texto[error.pos:]).group()
        arreglo = (f"cambiá {palabra} por {'true' if _sin_tildes(palabra) in ('si', 'true', 'verdadero') else 'false'}"
                   if _sin_tildes(palabra) in ("si", "no", "true", "false", "verdadero", "falso", "True", "False")
                   else f"poné {palabra} entre comillas dobles: \"{palabra}\"")
    else:
        arreglo = "revisá comillas, comas y llaves en esa línea"
    return f"reglas.json no es un JSON válido ({lugar}: {error.msg}). Renglón: {renglon!r}. Arreglo: {arreglo}"


def revisar_archivo(ruta: Path | str) -> list[str]:
    """Lee reglas.json y devuelve todos sus problemas (vacía = está bien; si no existe, también: no hay automáticas)."""
    ruta = Path(ruta)
    if not ruta.exists():
        return []
    texto = ruta.read_text(encoding="utf-8-sig")
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as error:
        return [explicar_json_roto(texto, error)]
    return revisar_reglas(datos)
