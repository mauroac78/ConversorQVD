"""Limpiezas de los campos de texto.

Cada limpieza genera una columna nueva, `<CAMPO>_LIMPIO`, y la original no cambia. El resultado puede ser texto, un
número o una fecha. Lo que no se puede convertir queda vacío: nunca se adivina un número.

    limpiar(" $ 1.234,56 ", ("numero_coma",))  ->  1234.56
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping, Optional

SUFFIX = "_LIMPIO"
HTML = ("html",)


@dataclass(frozen=True)
class Operation:
    key: str
    name: str
    tip: str
    group: str = ""  # de cada grupo se puede elegir una sola


# En el orden en que se aplican, sin importar el orden en que se eligieron.
OPERATIONS = (
    Operation("html", "Quitar etiquetas HTML", "Saca <p>, <br> y otras etiquetas, y conserva los párrafos."),
    Operation("invisibles", "Quitar caracteres invisibles", "Espacios especiales, marcas de ancho cero y de control que no se ven."),
    Operation("saltos", "Unir en un solo renglón", "Cambia los saltos de línea y las tabulaciones por un espacio."),
    Operation("extremos", "Quitar espacios al principio y al final", "«  Ana » pasa a ser «Ana»."),
    Operation("repetidos", "Quitar espacios repetidos", "«Ana   Paz» pasa a ser «Ana Paz»."),
    Operation("vacios", "Dejar vacío lo que significa «sin dato»", "N/A, S/D, NULL, NaN, «Sin datos», «-» y el texto en blanco quedan vacíos."),
    Operation("mayusculas", "MAYÚSCULAS", "Todo en mayúsculas.", "letras"),
    Operation("minusculas", "minúsculas", "Todo en minúsculas.", "letras"),
    Operation("titulo", "Cada Palabra", "La primera letra de cada palabra en mayúscula.", "letras"),
    Operation("tildes", "Quitar tildes", "«José» pasa a ser «Jose». La ñ no cambia."),
    Operation("numero_coma", "Número con coma decimal (1.234,56)", "Saca $, USD, €, % y los puntos de miles. «15 %» pasa a ser 15.", "tipo"),
    Operation("numero_punto", "Número con punto decimal (1,234.56)", "Saca $, USD, €, % y las comas de miles. «15 %» pasa a ser 15.", "tipo"),
    Operation("fecha", "Fecha (día/mes/año o año-mes-día)", "31/12/2024, 31-12-2024 o 2024-12-31. El año va con cuatro cifras.", "tipo"),
)
BY_KEY = {op.key: op for op in OPERATIONS}
_TYPES = {"numero_coma": "double", "numero_punto": "double", "fecha": "date32"}

Specs = dict[str, tuple[str, ...]]


def normalize(ops: Iterable[str]) -> tuple[str, ...]:
    """Las operaciones sin repetir y en el orden en que se aplican. `ValueError` si no se reconocen o se contradicen."""
    chosen = set([ops] if isinstance(ops, str) else ops)
    unknown = sorted(chosen - BY_KEY.keys())
    if unknown:
        raise ValueError(f"No se reconoce la limpieza {', '.join(unknown)}. Las posibles son: {', '.join(BY_KEY)}.")
    for group in ("letras", "tipo"):
        same = [op.key for op in OPERATIONS if op.group == group and op.key in chosen]
        if len(same) > 1:
            raise ValueError(f"No se pueden usar juntas estas limpiezas: {', '.join(same)}.")
    return tuple(op.key for op in OPERATIONS if op.key in chosen)


def specs(clean: Iterable[str] | Mapping[str, Iterable[str]] | None) -> Specs:
    """Operaciones de cada campo. Una lista de nombres, sin operaciones, significa quitar el HTML."""
    if not clean:
        return {}
    if isinstance(clean, Mapping):
        return {name: ops for name, raw in clean.items() if (ops := normalize(raw))}
    return dict.fromkeys(clean, HTML)


def result_type(ops: Iterable[str]) -> str:
    """Nombre de Arrow del tipo que se obtiene: string, double o date32."""
    return next((_TYPES[op] for op in ops if op in _TYPES), "string")


_SHORT = {
    "html": "sin HTML", "invisibles": "sin invisibles", "saltos": "un renglón", "extremos": "sin espacios en los extremos",
    "repetidos": "sin espacios repetidos", "vacios": "«sin dato» vacío", "mayusculas": "mayúsculas",
    "minusculas": "minúsculas", "titulo": "Cada Palabra", "tildes": "sin tildes", "numero_coma": "número, coma decimal",
    "numero_punto": "número, punto decimal", "fecha": "fecha",
}


def describe(ops: Iterable[str]) -> str:
    """En pocas palabras. Primero el tipo que se obtiene, que es lo que más cambia."""
    ops = normalize(ops)
    return " + ".join(_SHORT[op] for op in sorted(ops, key=lambda op: op not in _TYPES))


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
_REPEATED = re.compile(r"[ \t\u00a0]{2,}")
_COIN = r"(?:AR\$|U\$S|US\$|U\$D|R\$|USD|ARS|EUR|BRL|UYU|\$|€|£|%)"
_NUMBER = re.compile(
    rf"(?P<open>\()?\s*(?P<s1>[+-])?\s*(?:{_COIN}\s*)*(?P<s2>[+-])?\s*(?P<body>\d[\d.,' ]*|[.,]\d+)\s*(?:{_COIN}\s*)*(?P<s3>-)?\s*(?P<close>\))?",
    re.I,
)
_GROUPED = {
    "numero_coma": re.compile(r"(?:\d{1,3}(?:([. '])\d{3}(?:\1\d{3})*)|\d+)?(?:,\d+)?"),
    "numero_punto": re.compile(r"(?:\d{1,3}(?:([, '])\d{3}(?:\1\d{3})*)|\d+)?(?:\.\d+)?"),
}
_DATE = re.compile(r"(?:(\d{1,2})([/.-])(\d{1,2})\2(\d{4})|(\d{4})([/-])(\d{1,2})\6(\d{1,2}))(?:[ T]00:00(?::00(?:\.0+)?)?)?")


def to_number(text: str, style: str) -> Optional[float]:
    """El número escrito en `text`, o None. Los separadores tienen que estar bien puestos: «1.5» no es 15.

    Un número de más de 15 cifras, como un CBU, perdería las últimas: tampoco se convierte.
    """
    m = _NUMBER.fullmatch(_SPACES.sub(" ", text).strip())
    if m is None or bool(m["open"]) != bool(m["close"]):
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
    return re.sub(r"[^\W\d_]+", lambda m: m[0][0].upper() + m[0][1:].lower(), text)


def _is_empty(text: str) -> bool:
    return _SPACES.sub(" ", text).strip().casefold() in EMPTY


def _html(text: str) -> Optional[str]:
    from conversor_qvd import clean_html_text  # ese módulo importa a este

    return clean_html_text(text)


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
    "numero_coma": lambda s: to_number(s, "numero_coma"),
    "numero_punto": lambda s: to_number(s, "numero_punto"),
    "fecha": to_date,
}


@lru_cache(maxsize=256)
def cleaner(ops: tuple[str, ...]) -> Callable[[Optional[str]], Any]:
    """Función que aplica las operaciones a un valor."""
    steps = [_STEPS[op] for op in normalize(ops)]

    def clean(value: Optional[str]) -> Any:
        for step in steps:
            if value is None:
                return None
            value = step(value)
        return value

    return clean


def limpiar(value: Optional[str], ops: Iterable[str]) -> Any:
    return cleaner(tuple(ops))(value)


def clean_batch(values: list[Optional[str]], ops: tuple[str, ...]) -> list[Any]:
    """Limpia una lista. Corre también en procesos auxiliares: tiene que estar al nivel del módulo."""
    clean = cleaner(ops)
    return [clean(v) for v in values]


def not_converted(raw: Optional[str], cleaned: Any, ops: Iterable[str]) -> bool:
    """Si había un dato y no se pudo convertir al tipo pedido."""
    return cleaned is None and raw is not None and result_type(ops) != "string" and not _is_empty(raw)


# ----------------------------------------------------------------------------
# Sugerencias
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Suggestion:
    ops: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()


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
    if any(t != t.strip() for t in texts):
        add("extremos", "hay espacios al principio o al final")
    if not has_html and any(_REPEATED.search(t.strip()) for t in texts):
        add("repetidos", "hay espacios repetidos")
    marks = sorted({t.strip() for t in texts if t.strip() and _is_empty(t)})
    if marks:
        add("vacios", f"«{marks[0]}» parece indicar que no hay dato")
    data = [t for t in texts if not _is_empty(t)]
    if len(data) >= 2 and not has_html:
        found = _suggest_type(data)
        if found is not None:
            add(*found)
    return Suggestion(normalize(ops), tuple(reasons))


def _suggest_type(data: list[str]) -> Optional[tuple[str, str]]:
    enough = 0.95 * len(data)
    if sum(to_date(t) is not None for t in data) >= enough:
        return "fecha", "son fechas escritas como texto"
    as_comma = sum(to_number(t, "numero_coma") is not None for t in data)
    as_dot = sum(to_number(t, "numero_punto") is not None for t in data)
    if max(as_comma, as_dot) < enough:
        return None
    coins = any(re.search(_COIN, t, re.I) for t in data)
    if not coins and not any(c in t for t in data for c in ".,"):
        return None  # solo cifras: puede ser un código, con ceros adelante que importan
    if as_comma == as_dot:
        # «1.234» se puede leer de las dos maneras. Sin otra evidencia, el punto es de miles, como se escribe acá.
        return "numero_coma", "son importes" if coins else "son números; revisá si el punto es de miles"
    style = "numero_coma" if as_comma > as_dot else "numero_punto"
    return style, f"son {'importes' if coins else 'números'} con {'coma' if style == 'numero_coma' else 'punto'} decimal"
