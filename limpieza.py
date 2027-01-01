"""Limpiezas de los campos: textos, números y fechas.

Cada limpieza genera una columna nueva, `<CAMPO>_LIMPIO`, y la original no cambia. El resultado puede ser texto, un
número o una fecha. Lo que no se puede convertir queda vacío: nunca se adivina un número.

Las que dependen de todo el campo, como completar con el promedio, pasan antes por `resolve`, que las cambia por el valor ya
calculado. Desde ahí cada valor se limpia por separado, y la vista previa, la salida y la verificación dan lo mismo.

Completar con el valor anterior depende del orden de las filas: eso lo resuelve `filas.carry_forward`.

    limpiar(" $ 1.234,56 ", ("numero_coma",))  ->  1234.56
"""

from __future__ import annotations

import csv
import datetime
import io
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

SUFFIX = "_LIMPIO"
HTML = ("html",)
PREVIOUS = "completar_anterior"
TABLE_HEAD = ("Dice", "Debe decir")


@dataclass(frozen=True)
class Operation:
    key: str
    name: str
    tip: str
    group: str = ""  # de cada grupo se puede elegir una sola
    kinds: tuple[str, ...] = ("texto",)  # a qué clases de dato se aplica


_KIND_NAMES = {"texto": "texto", "numero": "número", "fecha": "fecha", "logico": "verdadero o falso"}
_ANY = ("texto", "numero", "fecha", "logico")
_DONE = "\x01"  # delante de un valor que ya pasó por `resolve`


# En el orden en que se aplican, sin importar el orden en que se eligieron.
OPERATIONS = (
    Operation("html", "Quitar etiquetas HTML", "Saca <p>, <br> y otras etiquetas, y conserva los párrafos."),
    Operation("invisibles", "Quitar caracteres invisibles", "Espacios especiales, marcas de ancho cero y de control que no se ven."),
    Operation("saltos", "Unir en un solo renglón", "Cambia los saltos de línea y las tabulaciones por un espacio."),
    Operation("extremos", "Quitar espacios en los extremos", "«  Ana » pasa a ser «Ana»."),
    Operation("repetidos", "Quitar espacios repetidos", "«Ana   Paz» pasa a ser «Ana Paz»."),
    Operation("vacios", "Dejar vacío lo «sin dato»", "N/A, S/D, NULL, NaN, «Sin datos», «-» y el texto en blanco quedan vacíos."),
    Operation("mayusculas", "MAYÚSCULAS", "Todo en mayúsculas.", "letras"),
    Operation("minusculas", "minúsculas", "Todo en minúsculas.", "letras"),
    Operation("titulo", "Cada Palabra", "La primera letra de cada palabra en mayúscula.", "letras"),
    Operation("tildes", "Quitar tildes", "«José» pasa a ser «Jose». La ñ no cambia."),
    Operation("digitos", "Dejar solo los dígitos", "«30-12345678-9» pasa a ser «30123456789»."),
    Operation("reemplazar", "Reemplazar valores", "Cambia unos valores por otros con una tabla: «Bs. As.» pasa a ser «Buenos Aires».", "tabla"),
    Operation("solo_cuit", "Vaciar lo que no es un CUIT", "Queda vacío lo que no tiene 11 dígitos o tiene mal el verificador. Los CUIT y CUIL "
              "válidos no cambian.", kinds=("texto", "numero")),
    Operation("solo_email", "Vaciar los e-mail mal escritos", "Queda vacío lo que no tiene la forma nombre@dominio.com. Los bien escritos no cambian."),
    Operation("numero_coma", "Número con coma decimal (1.234,56)", "Saca $, USD, €, % y los puntos de miles. «15 %» pasa a ser 15.", "tipo"),
    Operation("numero_punto", "Número con punto decimal (1,234.56)", "Saca $, USD, €, % y las comas de miles. «15 %» pasa a ser 15.", "tipo"),
    Operation("numero_mixto", "Número con coma o punto decimal, mezclados", "Mira cada valor: «1234,56» y «1234.56» pasan a ser el mismo número. "
              "Lo que se puede leer de dos maneras, como «1.234», queda vacío.", "tipo"),
    Operation("fecha", "Fecha (día/mes/año o año-mes-día)", "31/12/2024, 31-12-2024 o 2024-12-31. El año va con cuatro cifras.", "tipo"),
    Operation("sin_hora", "Quitar la hora", "31/12/2024 14:30 pasa a ser 31/12/2024.", kinds=("fecha",)),
    Operation("atipicos_vacios", "Vaciar los valores atípicos", "Los que se alejan mucho del resto (más de 1,5 veces el rango entre "
              "cuartiles) quedan vacíos.", "atipicos", ("numero",)),
    Operation("atipicos_limite", "Llevar los valores atípicos al límite", "Los que se alejan mucho del resto pasan a valer lo máximo o lo "
              "mínimo esperable.", "atipicos", ("numero",)),
    Operation("redondear_0", "Redondear a entero", "1234,5 pasa a ser 1235.", "redondeo", ("numero",)),
    Operation("redondear_2", "Redondear a 2 decimales", "1234,565 pasa a ser 1234,57.", "redondeo", ("numero",)),
    Operation("logico", "Convertir a verdadero o falso (booleano)", "Sí, S, verdadero, true y 1 pasan a ser verdadero; no, N, falso, false y 0, falso.", "tipo",
              ("texto", "numero")),
    Operation("texto", "Convertir a texto", "1234,5 pasa a ser «1234,5», y una fecha, «31/12/2024».", "tipo", ("numero", "fecha")),
    Operation("completar_media", "Completar los vacíos con el promedio", "Se calcula con todas las filas que tienen dato.", "vacios", ("numero",)),
    Operation("completar_mediana", "Completar los vacíos con la mediana", "El valor del medio. No la mueven unos pocos valores muy altos "
              "o muy bajos.", "vacios", ("numero",)),
    Operation("completar_moda", "Completar los vacíos con el más frecuente", "La moda: el valor que más se repite.", "vacios", _ANY),
    Operation(PREVIOUS, "Completar los vacíos con el valor anterior", "El último dato de las filas de arriba, en el orden del QVD. Sirve "
              "cuando el valor está solo en la primera fila de cada grupo.", "vacios", _ANY),
    Operation("completar", "Completar los vacíos con un valor fijo", "Por ejemplo, 0 o «Sin dato».", "vacios", _ANY),
)
BY_KEY = {op.key: op for op in OPERATIONS}
NUMBERS = ("numero_coma", "numero_punto", "numero_mixto")
_TYPES = {**dict.fromkeys(NUMBERS, "double"), "fecha": "date32", "logico": "bool", "texto": "string"}
_LATE = ("logico", "texto")  # cambian el tipo después de redondear

# Las que dependen de todos los valores del campo: `resolve` las cambia por otra con los números ya calculados.
CALCULATED = frozenset({"completar_media", "completar_mediana", "completar_moda", "atipicos_vacios", "atipicos_limite"})
# Las que pone `resolve`: «fuera=» y «limites=» llevan el mínimo y el máximo; «decimal» pasa un entero a decimal.
_ORDER = [op.key for op in OPERATIONS if op.group not in ("vacios", "redondeo") and op.key not in _LATE] + ["fuera", "limites"]
_ORDER += [op.key for op in OPERATIONS if op.group == "redondeo"] + ["decimal", *_LATE] + [op.key for op in OPERATIONS if op.group == "vacios"]
_VALUED = ("completar", "fuera", "limites", "reemplazar")  # las que llevan un valor después del «=»
_GROUPS = ("letras", "tabla", "tipo", "atipicos", "redondeo", "vacios")

Specs = dict[str, tuple[str, ...]]


def base(op: str) -> str:
    """El nombre de una operación, sin su valor: de «completar=0», «completar»."""
    return op.split("=", 1)[0]


def normalize(ops: Iterable[str]) -> tuple[str, ...]:
    """Las operaciones sin repetir y en el orden en que se aplican. `ValueError` si no se reconocen o se contradicen."""
    chosen = set([ops] if isinstance(ops, str) else ops)
    unknown = sorted(op for op in chosen if base(op) not in _ORDER or ("=" in op) != (base(op) in _VALUED))
    if "completar" in unknown:
        raise ValueError("Falta con qué completar los vacíos. Por ejemplo: completar=0.")
    if "reemplazar" in unknown:
        raise ValueError("Falta la tabla de reemplazos.")
    if unknown:
        raise ValueError(f"No se reconoce la limpieza {', '.join(unknown)}. Las posibles son: {', '.join(BY_KEY)}.")
    for op in chosen:
        if op.startswith("reemplazar="):
            replacements(op)
    for group in _GROUPS:
        same = sorted(op for op in chosen if base(op) in BY_KEY and BY_KEY[base(op)].group == group)
        if len(same) > 1:
            raise ValueError(f"No se pueden usar juntas estas limpiezas: {', '.join(same)}.")
    return tuple(sorted(chosen, key=position))


def replacing(table: Mapping[str, str], rest: Optional[str] = None) -> str:
    """La operación que cambia unos valores por otros. `rest`: qué pasa con los demás (None: quedan igual; '': quedan vacíos)."""
    return "reemplazar=" + json.dumps({"tabla": dict(sorted(table.items())), "resto": rest}, ensure_ascii=False)


def replacements(op: str) -> tuple[dict[str, str], Optional[str]]:
    """La tabla de `replacing` y qué pasa con los valores que no están. `ValueError` si está mal escrita."""
    try:
        data = json.loads(op.split("=", 1)[1])
        table, rest = data["tabla"], data.get("resto")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("La tabla de reemplazos está mal escrita.") from None
    if not isinstance(table, dict) or not all(isinstance(v, str) for v in table.values()) or not isinstance(rest, (str, type(None))):
        raise ValueError("La tabla de reemplazos está mal escrita.")
    if not table and rest is None:
        raise ValueError("La tabla de reemplazos está vacía.")
    return table, rest


def read_table(path: Path) -> dict[str, str]:
    """La tabla de reemplazos de un CSV: lo que dice y lo que debe decir. La primera fila se saltea si son los títulos."""
    try:
        text = Path(path).read_bytes()
    except OSError as exc:
        raise ValueError(f"No se pudo leer {Path(path).name}: {exc.strerror or exc}.") from None
    try:
        text = text.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = text.decode("cp1252", errors="replace")  # como los guarda Excel
    first = text.split("\n", 1)[0]
    rows = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=max(";,\t", key=first.count)) if any(c.strip() for c in r)]
    if rows and rows[0][0].strip().casefold() == TABLE_HEAD[0].casefold():
        rows = rows[1:]
    if not rows:
        raise ValueError(f"{Path(path).name} no tiene ningún valor.")
    table: dict[str, str] = {}
    for row in rows:
        if len(row) < 2:
            raise ValueError(f"{Path(path).name}: a «{row[0]}» le falta la segunda columna, con lo que debe decir.")
        if table.get(row[0], row[1]) != row[1]:
            raise ValueError(f"{Path(path).name}: «{row[0]}» está dos veces, con valores distintos.")
        table[row[0]] = row[1]
    return table


def similar(found: Mapping[str, int]) -> dict[str, str]:
    """Valores que solo se distinguen por mayúsculas, tildes, espacios o signos, con el más frecuente de cada grupo.

    Si empatan, el que no tiene espacios de más, el que lleva tilde y el que empieza con mayúscula.

    `found`: cuántas filas tiene cada valor. Es una sugerencia: puede haber dos valores distintos que se escriban casi igual.
    """
    groups: dict[str, list[str]] = {}
    for value in found:
        key = re.sub(r"[\W_]+", "", _without_accents(value).casefold())
        if key and not key.isdigit():  # «1.5» y «15» no son lo mismo
            groups.setdefault(key, []).append(value)
    out = {}
    for values in groups.values():
        if len(values) > 1:
            best = max(values, key=lambda v: (found[v], v == v.strip(), _without_accents(v) != v, v.istitle(), v))
            out.update({v: best for v in values if v != best})
    return out


def position(op: str) -> int:
    """En qué lugar se aplica una operación."""
    return _ORDER.index(base(op))


def kind_of(arrow_type: Any) -> str:
    """La clase de dato de un tipo de Arrow: texto, numero, fecha o logico."""
    text = str(arrow_type)
    if text == "bool":
        return "logico"
    return "fecha" if text.startswith(("date", "timestamp")) else "texto" if "string" in text else "numero"


def problem(ops: Iterable[str], arrow_type: Any = "string") -> str:
    """Por qué esas operaciones no sirven para un campo de ese tipo ('' si sirven)."""
    kind = kind_of(arrow_type)
    for op in normalize(ops):
        known = BY_KEY.get(base(op))
        if known is None:
            continue
        if kind not in known.kinds:
            return f"«{known.name}» es para {' o '.join(_KIND_NAMES[k] for k in known.kinds)}, y el campo es de {_KIND_NAMES[kind]}"
        if op.startswith("completar="):
            try:
                _fixed(op.split("=", 1)[1], kind)
            except ValueError as exc:
                return str(exc)
        kind = kind_of(_TYPES[op]) if op in _TYPES else kind
    return ""


def _fixed(text: str, kind: str) -> Any:
    """El valor fijo con que se completan los vacíos, en el tipo del campo."""
    if text.startswith(_DONE):
        text, tag = text[2:], text[1]
        if tag == "t":
            return text
        if tag == "b":
            return text == "True"
        if tag == "f":
            moment = datetime.datetime.fromisoformat(text)
            return moment if "T" in text else moment.date()
        return float(text) if re.search(r"[.en]", text) else int(text)
    if kind == "texto":
        if not text.strip():
            raise ValueError("Escribí con qué completar los vacíos")
        return text
    if kind == "logico":
        answer = to_bool(text)
        if answer is None:
            raise ValueError(f"«{text}» no es sí ni no")
        return answer
    if kind == "fecha":
        found = to_date(text)
        if found is None:
            raise ValueError(f"«{text}» no es una fecha. Escribila como 31/12/2024")
        return found
    number = to_number(text, "numero_punto" if re.fullmatch(r"-?\d+\.(\d{1,2}|\d{4,})", text.strip()) else "numero_coma")
    if number is None:
        raise ValueError(f"«{text}» no es un número")
    return int(number) if number == int(number) else number


def _token(value: Any) -> str:
    if isinstance(value, str):
        return f"completar={_DONE}t{value}"
    if isinstance(value, bool):
        return f"completar={_DONE}b{value}"
    if isinstance(value, (datetime.date, datetime.datetime)):
        return f"completar={_DONE}f{value.isoformat()}"
    return f"completar={_DONE}n{value!r}"


def specs(clean: Iterable[str] | Mapping[str, Iterable[str]] | None) -> Specs:
    """Operaciones de cada campo. Una lista de nombres, sin operaciones, significa quitar el HTML."""
    if not clean:
        return {}
    if isinstance(clean, Mapping):
        return {name: ops for name, raw in clean.items() if (ops := normalize(raw))}
    return dict.fromkeys(clean, HTML)


def result_type(ops: Iterable[str], source: Any = "string") -> str:
    """Nombre de Arrow del tipo que se obtiene de un campo de tipo `source`: string, int64, double, date32, timestamp o bool."""
    ops = tuple(ops)
    for op in ops:
        if op in _TYPES:
            return _TYPES[op]
    text = str(source)
    if text == "bool":
        return text
    if text.startswith("timestamp"):
        return "date32" if "sin_hora" in ops else "timestamp"
    if text.startswith("date"):
        return "date32"
    if "string" in text:
        return "string"
    return "int64" if text.startswith(("int", "uint")) and "decimal" not in ops else "double"


_SHORT = {
    "html": "sin HTML", "invisibles": "sin invisibles", "saltos": "un renglón", "extremos": "sin espacios en los extremos",
    "repetidos": "sin espacios repetidos", "vacios": "«sin dato» vacío", "mayusculas": "mayúsculas",
    "minusculas": "minúsculas", "titulo": "Cada Palabra", "tildes": "sin tildes", "numero_coma": "número, coma decimal",
    "numero_punto": "número, punto decimal", "numero_mixto": "número, coma o punto decimal", "logico": "verdadero o falso", "texto": "texto", "fecha": "fecha", "digitos": "solo dígitos", "solo_cuit": "solo CUIT válidos", "solo_email": "solo e-mail bien escritos", "sin_hora": "sin la hora",
    "atipicos_vacios": "atípicos vacíos", "atipicos_limite": "atípicos al límite", "redondear_0": "redondeado a entero",
    "redondear_2": "con 2 decimales", "completar_media": "vacíos con el promedio", "completar_mediana": "vacíos con la mediana",
    "completar_moda": "vacíos con el más frecuente", PREVIOUS: "vacíos con el valor anterior",
}


def _shown(fixed: str) -> str:
    if not fixed.startswith(_DONE):
        return fixed
    if fixed[1] == "b":
        return "verdadero" if fixed[2:] == "True" else "falso"
    if fixed[1] == "n":
        return f"{float(fixed[2:]):.4f}".rstrip("0").rstrip(".").replace(".", ",")
    return re.sub(r"(\d{4})-(\d\d)-(\d\d)", r"\3/\2/\1", fixed[2:]) if fixed[1] == "f" else fixed[2:]


def _short(op: str) -> str:
    if op.startswith("completar="):
        return f"vacíos con «{_shown(op.split('=', 1)[1])}»"
    if op.startswith("reemplazar="):
        table, rest = replacements(op)
        text = f"{len(table)} {'valor reemplazado' if len(table) == 1 else 'valores reemplazados'}"
        return text + ("" if rest is None else " y el resto vacío" if not rest else f" y el resto «{rest}»")
    if "=" in op:
        low, high = op.split("=", 1)[1].replace(".", ",").split(";")
        return f"{'atípicos vacíos' if op.startswith('fuera') else 'atípicos al límite'} (entre {low} y {high})"
    return _SHORT[op]


def describe(ops: Iterable[str]) -> str:
    """En pocas palabras. Primero el tipo que se obtiene, que es lo que más cambia."""
    ops = tuple(op for op in normalize(ops) if op != "decimal")
    return " + ".join(_short(op) for op in sorted(ops, key=lambda op: op not in _TYPES))


# ----------------------------------------------------------------------------
# Operaciones
# ----------------------------------------------------------------------------

EMPTY = frozenset({
    "", "-", "--", "---", ".", "n/a", "#n/a", "n.a.", "null", "(null)", "none", "nan", "nil", "s/d", "s.d.", "sin dato",
    "sin datos", "no aplica",
})
_SPACES = re.compile(r"[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]")
_INVISIBLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_BREAKS = re.compile(r"\s*[\r\n\t\u2028\u2029]+\s*")
_REPEATED = re.compile(r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]{2,}")
_COIN = r"(?:AR\$|U\$S|US\$|U\$D|R\$|USD|ARS|EUR|BRL|UYU|\$|€|£|%)"
_NUMBER = re.compile(
    rf"(?P<open>\()?\s*(?P<s1>[+-])?\s*(?:{_COIN}\s*)*(?P<s2>[+-])?\s*(?P<body>\d[\d.,' ]*|[.,]\d+)\s*(?:{_COIN}\s*)*(?P<s3>-)?\s*(?P<close>\))?",
    re.I | re.A,
)
_PLAIN = re.compile(r"(-?)(\d{1,13})(?:([.,])(\d{1,2}))?", re.A)  # lo más común, que se lee de una sola manera
_GROUPED = {
    "numero_coma": re.compile(r"(?:\d{1,3}(?:([. '])\d{3}(?:\1\d{3})*)|\d+)?(?:,\d+)?", re.A),
    "numero_punto": re.compile(r"(?:\d{1,3}(?:([, '])\d{3}(?:\1\d{3})*)|\d+)?(?:\.\d+)?", re.A),
}
_DATE = re.compile(r"(?:(\d{1,2})([/.-])(\d{1,2})\2(\d{4})|(\d{4})([/-])(\d{1,2})\6(\d{1,2}))(?:[ T]00:00(?::00(?:\.0+)?)?)?", re.A)


_COINS = re.compile(_COIN, re.I)
_COIN_NAMES = {"AR$": "ARS", "U$S": "USD", "US$": "USD", "U$D": "USD", "R$": "BRL", "€": "EUR"}


def _same_coin(text: str) -> bool:
    """«$ 100 USD» repite la moneda de dos maneras; «USD ARS 100» y «100 %%» están mal escritos."""
    found = [m.upper() for m in _COINS.findall(text)]
    return "%" not in found and len({_COIN_NAMES.get(m, m) for m in found} - {"$"}) <= 1


def to_number(text: str, style: str) -> Optional[float]:
    """El número escrito en `text`, o None. Los separadores tienen que estar bien puestos: «1.5» no es 15.

    Un número de más de 15 cifras, como un CBU, perdería las últimas: tampoco se convierte. Con «numero_mixto» cada valor
    se lee con el separador que le corresponda, y si los dos sirven y dan distinto, no se convierte.
    """
    m = _PLAIN.fullmatch(text)
    if m is not None:
        sign, whole, mark, cents = m.groups()
        if mark and style != "numero_mixto" and mark != ("," if style == "numero_coma" else "."):
            return None
        value = float(f"{whole}.{cents}" if mark else whole)
        return -value if sign and value else value
    if style == "numero_mixto":
        comma, dot = to_number(text, "numero_coma"), to_number(text, "numero_punto")
        return comma if dot is None or comma == dot else dot if comma is None else None
    m = _NUMBER.fullmatch(_SPACES.sub(" ", text).strip())
    if m is None or bool(m["open"]) != bool(m["close"]):
        return None
    if len(_COINS.findall(text)) > 1 and not _same_coin(text):
        return None
    signs = [s for s in (m["s1"], m["s2"], m["s3"]) if s]
    body = m["body"].strip()
    if len(signs) + bool(m["open"]) > 1 or not _GROUPED[style].fullmatch(body):
        return None
    decimal, thousands = (",", ".") if style == "numero_coma" else (".", ",")
    plain = re.sub(rf"[{re.escape(thousands)}' ]", "", body).replace(decimal, ".")
    whole, _dot, fraction = plain.partition(".")
    if len((whole + fraction.rstrip("0")).lstrip("0")) > 15:
        return None
    value = float(plain)
    if not value and plain.strip("0."):
        return None  # tan chico que quedaría en cero
    return -value if value and (m["open"] or "-" in signs) else value


def to_date(text: str) -> Optional[datetime.date]:
    m = _DATE.fullmatch(text.strip())
    if m is None:
        return None
    day, month, year = (m[1], m[3], m[4]) if m[1] else (m[8], m[7], m[5])
    try:
        return datetime.date(int(year), int(month), int(day))
    except ValueError:
        return None


_TRUE = frozenset({"si", "s", "verdadero", "v", "true", "t", "yes", "y", "1"})
_FALSE = frozenset({"no", "n", "falso", "f", "false", "0"})


def to_bool(value: Any) -> Optional[bool]:
    """Sí o no, o None si no es ninguno de los dos."""
    if isinstance(value, str):
        text = _without_accents(_SPACES.sub(" ", value)).strip().casefold()
        return True if text in _TRUE else False if text in _FALSE else None
    return bool(value) if value in (0, 1) else None


def to_text(value: Any) -> Optional[str]:
    """Un número o una fecha como se escriben en castellano, sin separador de miles."""
    if isinstance(value, datetime.datetime):
        return value.strftime("%d/%m/%Y %H:%M:%S") if value.time() != datetime.time() else value.strftime("%d/%m/%Y")
    if isinstance(value, datetime.date):
        return f"{value.day:02}/{value.month:02}/{value.year:04}"
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return str(int(value)) if value == int(value) and abs(value) < 1e15 else format(Decimal(repr(value)), "f").replace(".", ",")
    return str(value)


def _without_accents(text: str) -> str:
    if text.isascii():
        return text
    parts = (c for c in unicodedata.normalize("NFD", text))
    out: list[str] = []
    for c in parts:
        if not unicodedata.combining(c) or (c == "\u0303" and out and out[-1] in "nN"):
            out.append(c)
    return unicodedata.normalize("NFC", "".join(out))


def _title(text: str) -> str:
    return re.sub(r"[^\W\d_]+", lambda m: m[0][0].upper() + m[0][1:].lower(), unicodedata.normalize("NFC", text))


def _is_empty(text: str) -> bool:
    return _SPACES.sub(" ", text).strip().casefold() in EMPTY


def _html(text: str) -> Optional[str]:
    from conversor_qvd import clean_html_text  # ese módulo importa a este

    return clean_html_text(text)


def _valid_cuit(value: Any) -> Any:
    from calidad import cuit_problem  # ese módulo importa a este

    return None if value != value or cuit_problem(value) else value


def _valid_email(text: str) -> Optional[str]:
    from calidad import email_problem

    return None if email_problem(text) else text


def _rounded(value: Any, unit: str) -> Any:
    """El 5 redondea hacia arriba, como en Excel."""
    if isinstance(value, int) or not math.isfinite(value) or abs(value) >= 1e15:
        return value
    return float(Decimal(repr(float(value))).quantize(Decimal(unit), ROUND_HALF_UP)) + 0.0  # «-0» se guarda como 0


def _bounds(op: str) -> Callable[[Any], Any]:
    low, high = (float(n) for n in op.split("=", 1)[1].split(";"))
    if base(op) == "fuera":
        return lambda v: v if low <= v <= high else None
    return lambda v: v if low <= v <= high else low if v < low else high if v > high else v


def _replacer(op: str) -> Callable[[str], Any]:
    table, rest = replacements(op)
    return lambda s: (table[s] or None) if s in table else s if rest is None else rest or None


_STEPS: dict[str, Callable[[str], Any]] = {
    "html": _html,
    "invisibles": lambda s: _INVISIBLE.sub("", _SPACES.sub(" ", s)),
    "saltos": lambda s: _BREAKS.sub(" ", s),
    "extremos": str.strip,
    "repetidos": lambda s: _REPEATED.sub(" ", s),
    "vacios": lambda s: None if _is_empty(s) else s,
    "mayusculas": str.upper,
    "minusculas": str.lower,
    "titulo": _title,
    "tildes": _without_accents,
    "digitos": lambda s: re.sub(r"[^0-9]", "", s) or None,
    "solo_cuit": _valid_cuit,
    "solo_email": _valid_email,
    "sin_hora": lambda v: v.date() if isinstance(v, datetime.datetime) else v,
    "redondear_0": lambda v: _rounded(v, "1"),
    "redondear_2": lambda v: _rounded(v, "0.01"),
    "decimal": float,
    "numero_coma": lambda s: to_number(s, "numero_coma"),
    "numero_punto": lambda s: to_number(s, "numero_punto"),
    "numero_mixto": lambda s: to_number(s, "numero_mixto"),
    "fecha": to_date,
    "logico": to_bool,
    "texto": to_text,
}


def fill_value(ops: Iterable[str]) -> Any:
    """Con qué se completan los vacíos, si ya se sabe."""
    found = next((op.split("=", 1)[1] for op in ops if op.startswith("completar=")), None)
    return None if found is None else _fixed(found, "texto")


@lru_cache(maxsize=256)
def cleaner(ops: tuple[str, ...]) -> Callable[[Optional[str]], Any]:
    """Función que aplica las operaciones a un valor. Las que hay que calcular no hacen nada hasta pasar por `resolve`."""
    ops = normalize(ops)
    steps = [_bounds(op) if base(op) in ("fuera", "limites") else _replacer(op) if base(op) == "reemplazar" else _STEPS[op] for op in ops
             if op not in CALCULATED and op != PREVIOUS and not op.startswith("completar=")]
    fill = fill_value(ops)

    def clean(value: Any) -> Any:
        for step in steps:
            if value is None:
                break
            value = step(value)
        if fill is not None and (value is None or isinstance(value, str) and not value.strip()):
            return fill
        return value

    return clean


def limpiar(value: Optional[str], ops: Iterable[str]) -> Any:
    return cleaner(tuple(ops))(value)


def clean_batch(values: list[Optional[str]], ops: tuple[str, ...]) -> list[Any]:
    """Limpia una lista. Corre también en procesos auxiliares: tiene que estar al nivel del módulo."""
    clean = cleaner(ops)
    return [clean(v) for v in values]


def not_converted(raw: Optional[str], cleaned: Any, ops: Iterable[str]) -> bool:
    """Si había un dato y no se pudo convertir al tipo pedido. Lo que las otras limpiezas ya dejan vacío no cuenta."""
    if raw is None or not _TYPES.keys() & set(ops) or (cleaned is not None and fill_value(ops) is None):
        return False
    before = [op for op in ops if base(op) in BY_KEY and op not in _TYPES and BY_KEY[base(op)].kinds == ("texto",)]
    if limpiar(raw, (*before, *(op for op in ops if op in _TYPES))) is not None:
        return False
    text = limpiar(raw, before)
    if not isinstance(text, str):
        return text is not None and text == text
    return text is not None and not _is_empty(_INVISIBLE.sub("", text))


# ----------------------------------------------------------------------------
# Las que dependen de todos los valores
# ----------------------------------------------------------------------------


def resolve(ops: Iterable[str], source: Any, values: Iterable[Any] = (), counts: Any = ()) -> tuple[str, ...]:
    """Las mismas operaciones, con lo que hay que calcular ya calculado y el valor fijo en su tipo.

    `values` y `counts`: los valores distintos del campo, sin limpiar, y en cuántas filas está cada uno. Solo hacen falta si
    alguna operación está en `CALCULATED`.
    """
    ops = normalize(ops)
    final = kind_of(result_type(ops, source))
    kind = kind_of(result_type([op for op in ops if op not in _LATE], source))  # la de los valores con los que se calcula
    out = [op for op in ops if op not in CALCULATED and base(op) != "completar"]
    fixed = fill = next((_fixed(op.split("=", 1)[1], final) for op in ops if op.startswith("completar=")), None)
    wanted = CALCULATED & set(ops)
    if wanted:
        rounding = [op for op in out if op.startswith("redondear") or op in _LATE]
        first = tuple(op for op in out if op not in rounding)
        found: dict[Any, int] = {}
        for value, times in zip(clean_batch(list(values), first) if first else values, counts):
            if value is not None and value == value and not (isinstance(value, str) and not value.strip()):
                found[value] = found.get(value, 0) + int(times)
        if kind == "numero":
            found = {v: n for v, n in found.items() if math.isfinite(v)}
        limits = next((op for op in wanted if op.startswith("atipicos")), "")
        if limits and found:
            bounds = outlier_limits(found)
            if bounds is not None:
                low, high = bounds
                token = f"{'fuera' if limits == 'atipicos_vacios' else 'limites'}={low!r};{high!r}"
                out.append(token)
                step, kept = _bounds(token), {}
                for value, times in found.items():
                    if (value := step(value)) is not None:
                        kept[value] = kept.get(value, 0) + times
                found = kept
        if found and "completar_media" in wanted:
            fill = math.fsum(v * n for v, n in found.items()) / sum(found.values())
        elif found and "completar_mediana" in wanted:
            fill = _quantile(found, 0.5)
        elif found and "completar_moda" in wanted:
            most = max(found.values())
            fill = min(v for v, n in found.items() if n == most)
        if fixed is None:
            for op in rounding:
                fill = fill if fill is None else _STEPS[op](fill)
    if isinstance(fill, float) and fill == int(fill) and abs(fill) < 1e15:
        fill = int(fill)
    whole = result_type(ops, source) == "int64"
    if whole and any(isinstance(n, float) and n != int(n) for n in (fill, *_limits(out)) if n is not None):
        out.append("decimal")
    if fill is not None:
        out.append(_token(float(fill) if final == "numero" and (not whole or "decimal" in out) else fill))
    return normalize(out)


def outlier_limits(found: Mapping[Any, int]) -> Optional[tuple[float, float]]:
    """Entre qué valores se espera que estén los datos: 1,5 veces el rango entre cuartiles. `found`: cuántas filas tiene cada valor.

    None si no se puede decidir: no hay datos o la mitad de las filas vale lo mismo.
    """
    if not found:
        return None
    q1, q3 = _quantile(found, 0.25), _quantile(found, 0.75)
    return (q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)) if q3 > q1 else None


def _limits(ops: Iterable[str]) -> list[float]:
    """Los límites que pueden llegar a la salida."""
    return [float(n) for op in ops if op.startswith("limites=") for n in op.split("=", 1)[1].split(";")]


def _quantile(found: Mapping[Any, int], q: float) -> float:
    """Cuantil de una lista en la que cada valor se repite `n` veces, con interpolación lineal, como Excel y pandas."""
    pairs = sorted(found.items())
    spot = q * (sum(found.values()) - 1)
    low, part = int(spot), spot - int(spot)
    seen, first = 0, None
    for value, times in pairs:
        seen += times
        if first is None and seen > low:
            first = value
        if first is not None and (seen > low + 1 or not part):
            return first + (value - first) * part if part else first
    return first if first is not None else pairs[-1][0]


# ----------------------------------------------------------------------------
# Sugerencias
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Suggestion:
    ops: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    doubt: str = ""  # un valor que se puede leer de dos maneras: el tipo de número lo tiene que elegir la persona

    @property
    def readings(self) -> tuple[Optional[float], Optional[float]]:
        """Ese valor con coma decimal y con punto decimal."""
        return to_number(self.doubt, "numero_coma"), to_number(self.doubt, "numero_punto")


def suggest(values: Iterable[Optional[str]], has_html: bool = False) -> Suggestion:
    """Limpiezas que convienen según una muestra de valores. Ante la duda, no sugiere."""
    texts = [v for v in values if v is not None]
    if not texts:
        return Suggestion()
    ops: list[str] = []
    reasons: list[str] = []

    def add(op: str, reason: str) -> None:
        ops.append(op)
        reasons.append(reason)

    if has_html:
        add("html", "hay etiquetas HTML")
    if any(_INVISIBLE.search(t) or _SPACES.search(t) for t in texts):
        add("invisibles", "hay caracteres que no se ven")
        # Esa limpieza va primero: lo demás se mira como queda después de aplicarla.
        texts = [_INVISIBLE.sub("", _SPACES.sub(" ", t)) for t in texts]
    if any(t != t.strip() for t in texts):
        add("extremos", "hay espacios al principio o al final")
    if not has_html and any(_REPEATED.search(t.strip()) for t in texts):
        add("repetidos", "hay espacios repetidos")
    marks = sorted({t.strip() for t in texts if t.strip() and _is_empty(t)})
    if marks:
        add("vacios", f"«{marks[0]}» parece indicar que no hay dato")
    data = [t for t in texts if not _is_empty(t)]
    doubt = ""
    if len(data) >= 2 and not has_html:
        found = _suggest_type(data)
        if isinstance(found, str):
            doubt = found
        elif found is not None:
            add(*found)
    return Suggestion(normalize(ops), tuple(reasons), doubt)


def _suggest_type(data: list[str]) -> tuple[str, str] | str | None:
    """La conversión y su motivo o, si los números se pueden leer de dos maneras, un valor de ejemplo."""
    enough = 0.95 * len(data)
    if sum(to_date(t) is not None for t in data) >= enough:
        return "fecha", "son fechas escritas como texto"
    as_comma = sum(to_number(t, "numero_coma") is not None for t in data)
    as_dot = sum(to_number(t, "numero_punto") is not None for t in data)
    as_any = sum(to_number(t, "numero_mixto") is not None for t in data)
    mixed = as_any > max(as_comma, as_dot)
    if max(as_comma, as_dot, as_any) < enough:
        return None
    coins = any(re.search(_COIN, t, re.I) for t in data)
    if not coins and not any(c in t for t in data for c in ".,"):
        return None  # solo cifras: puede ser un código, con ceros adelante que importan
    if not coins and any(re.match(r"\s*0\d", t) for t in data):
        return None  # «01.002.003» es un código
    if mixed:
        return "numero_mixto", "son números, unos con coma decimal y otros con punto"
    if as_comma == as_dot:
        # «1.234» puede ser mil doscientos treinta y cuatro o uno con decimales: elegir mal multiplica por mil.
        doubt = next((t for t in data if to_number(t, "numero_coma") != to_number(t, "numero_punto")), None)
        return ("numero_coma", "son importes") if doubt is None else doubt.strip()
    style = "numero_coma" if as_comma > as_dot else "numero_punto"
    return style, f"son {'importes' if coins else 'números'} con {'coma' if style == 'numero_coma' else 'punto'} decimal"
