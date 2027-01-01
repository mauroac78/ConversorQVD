"""Filtro de filas de un QVD: condiciones numeradas que se combinan con Y, O y NO.

Un QVD guarda una sola vez cada valor distinto de un campo. Cada condición se evalúa sobre esos valores y
después, fila por fila, solo se busca el resultado que le corresponde a su índice. No depende de Qt.
"""

from __future__ import annotations

import datetime
import html
import html.entities
import mmap
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

import conversor_qvd as cqvd
import filas

_BLOCK_ROWS = 1_000_000
_BLOCK_TEXT_BYTES = 16 * 1024 * 1024

FECHA, NUMERO, TEXTO = "fecha", "numero", "texto"
_CUIT = [("cuit", "es un CUIT o CUIL válido"), ("not_cuit", "no es un CUIT o CUIL válido")]
_EMAIL = [("email", "es un e-mail bien escrito"), ("not_email", "no es un e-mail bien escrito")]
_EMPTY = [("empty", "está vacío"), ("not_empty", "no está vacío")]
OPERATORS: dict[str, list[tuple[str, str]]] = {
    FECHA: [("gt", "es posterior a"), ("ge", "desde"), ("lt", "es anterior a"), ("le", "hasta"),
            ("between", "está entre"), ("eq", "es igual a"), *_EMPTY],
    NUMERO: [("gt", "es mayor que"), ("ge", "es mayor o igual a"), ("lt", "es menor que"), ("le", "es menor o igual a"),
             ("between", "está entre"), ("eq", "es igual a"), ("ne", "es distinto de"), ("in", "está en la lista"),
             *_CUIT, *_EMPTY],
    TEXTO: [("contains", "contiene"), ("starts", "empieza con"), ("ends", "termina con"), ("eq", "es igual a"),
            ("ne", "es distinto de"), ("in", "está en la lista"), *_CUIT, *_EMAIL, *_EMPTY],
}
NO_VALUE = ("empty", "not_empty", "cuit", "not_cuit", "email", "not_email")
_KIND_NAMES = {FECHA: "de fecha", NUMERO: "numérico", TEXTO: "de texto"}


class FilterError(cqvd.SelectionError):
    """Filtro mal armado. `field` y `kind` se completan si el tipo real del campo no es el que se suponía."""

    def __init__(self, message: str, field: str = "", kind: str = "") -> None:
        super().__init__(message)
        self.field = field
        self.kind = kind


@dataclass(frozen=True)
class Condition:
    field: str
    op: str
    value: str = ""
    value2: str = ""
    exact: bool = False  # textos: distinguir mayúsculas y acentos


@dataclass(frozen=True)
class RowFilter:
    conditions: tuple[Condition, ...] = field(default_factory=tuple)
    mode: str = "all"  # all | any | formula
    formula: str = ""
    drop: Optional[filas.RowDrop] = None  # filas que se quitan o se marcan después, por repetidas o por valores atípicos

    def fields(self, names: Iterable[str]) -> list[str]:
        """Campos que hace falta leer para saber qué filas quedan. `names`: los del archivo."""
        return list(dict.fromkeys([c.field for c in self.conditions] + (self.drop.fields(names) if self.drop is not None else [])))

    @property
    def rows_only(self) -> Optional["RowFilter"]:
        """Lo que decide qué filas salen, sin las columnas que solo las marcan. None: salen todas."""
        drop = self.drop.only_removes if self.drop is not None else None
        return replace(self, drop=drop) if self.conditions or drop is not None else None

    def as_request(self) -> dict[str, Any]:
        """Para la constancia. Sin filas quitadas es igual al de las versiones anteriores, y las constancias siguen sirviendo."""
        out = asdict(self)
        if self.drop is None:
            del out["drop"]
        elif self.drop.checks:  # «hoy» no es lo mismo mañana
            today = f"{datetime.date.today():%d/%m/%Y}"
            for rule in out["drop"]["checks"]:
                rule.update({k: today for k in ("value", "value2") if rule[k].strip().lower() == "hoy"})
        return out


# ============================================================================
# 1. Fórmula: números de condición, paréntesis y Y / O / NO (o AND / OR / NOT)
# ============================================================================

_WORDS = {"Y": "and", "AND": "and", "O": "or", "OR": "or", "NO": "not", "NOT": "not"}


def parse_formula(text: str, count: int) -> tuple:
    """Árbol de la fórmula: ('cond', i) | ('not', a) | ('and', a, b) | ('or', a, b), con i desde 0."""
    tokens: list[tuple[str, Any]] = []
    for m in re.finditer(r"\s*(?:(\d+)|([^\W\d_]+)|([()])|(\S))", text):
        number, word, paren, other = m.groups()
        if number:
            if len(number) > 6 or not 1 <= int(number) <= count:
                raise FilterError(f"La fórmula menciona la condición {number[:12]}, que no existe.")
            tokens.append(("cond", int(number) - 1))
        elif word:
            if word.upper() not in _WORDS:
                raise FilterError(f"No se entiende «{word}» en la fórmula. Usá números, Y, O, NO y paréntesis.")
            tokens.append((_WORDS[word.upper()], word))
        elif paren:
            tokens.append((paren, paren))
        elif other == "?":
            raise FilterError("Se quitó una condición que la fórmula usaba: borrá «?» o poné otra en su lugar.")
        else:
            raise FilterError(f"No se entiende «{other}» en la fórmula. Usá números, Y, O, NO y paréntesis.")
    if not tokens:
        raise FilterError("Escribí la fórmula, por ejemplo: 1 Y NO 2.")
    if len(tokens) > 500:
        raise FilterError("La fórmula es demasiado larga.")
    pos = 0

    def peek() -> str:
        return tokens[pos][0] if pos < len(tokens) else ""

    def binary(kind: str, operand: Callable[[], tuple]) -> tuple:
        nonlocal pos
        node = operand()
        while peek() == kind:
            pos += 1
            node = (kind, node, operand())
        return node

    def unary() -> tuple:
        nonlocal pos
        kind = peek()
        if kind == "not":
            pos += 1
            return ("not", unary())
        if kind == "(":
            pos += 1
            node = expression()
            if peek() != ")":
                raise FilterError("Falta cerrar un paréntesis en la fórmula.")
            pos += 1
            return node
        if kind == "cond":
            pos += 1
            return tokens[pos - 1]
        if kind == "":
            raise FilterError("La fórmula está incompleta: falta una condición al final.")
        raise FilterError(f"En la fórmula falta una condición antes de «{tokens[pos][1]}».")

    def expression() -> tuple:
        return binary("or", lambda: binary("and", unary))

    tree = expression()
    if pos < len(tokens):
        if peek() == ")":
            raise FilterError("Sobra un paréntesis de cierre en la fórmula.")
        raise FilterError("En la fórmula falta Y u O entre dos condiciones.")
    unused = sorted(set(range(count)) - {i for kind, i in tokens if kind == "cond"})
    if unused:
        names = ", ".join(str(i + 1) for i in unused)
        raise FilterError(
            f"La fórmula no usa la condición {names}. Agregala o quitala." if len(unused) == 1
            else f"La fórmula no usa las condiciones {names}. Agregalas o quitalas."
        )
    return tree


def _tree(rf: RowFilter) -> tuple:
    if not rf.conditions:
        raise FilterError("El filtro no tiene condiciones.")
    if rf.mode == "formula":
        return parse_formula(rf.formula, len(rf.conditions))
    if rf.mode not in ("all", "any"):
        raise FilterError(f"No se reconoce la forma de combinar «{rf.mode}»: es all, any o formula.")
    node: tuple = ("cond", 0)
    for i in range(1, len(rf.conditions)):
        node = ("or" if rf.mode == "any" else "and", node, ("cond", i))
    return node


def _combine(node: tuple, marks: list[np.ndarray]) -> np.ndarray:
    kind = node[0]
    if kind == "cond":
        return marks[node[1]]
    if kind == "not":
        return ~_combine(node[1], marks)
    left, right = _combine(node[1], marks), _combine(node[2], marks)
    return left & right if kind == "and" else left | right


# ============================================================================
# 2. Valores escritos por la persona
# ============================================================================


def parse_date(text: str) -> datetime.date:
    clean = text.strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(clean, fmt).date()
        except ValueError:
            continue
    raise FilterError(f"«{clean}» no es una fecha válida. Escribila como 31/12/2024." if clean else "Falta la fecha.")


def parse_number(text: str) -> float:
    clean = text.strip().replace(" ", "")
    if not clean:
        raise FilterError("Falta el número.")
    if re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+,\d+", clean) or re.fullmatch(r"[+-]?\d{1,3}(\.\d{3}){2,}", clean):
        clean = clean.replace(".", "")
    elif re.fullmatch(r"[+-]?[1-9]\d{0,2}\.\d{3}", clean):
        plain, decimal = clean.replace(".", ""), clean.replace(".", ",")
        raise FilterError(f"«{clean}» se puede leer de dos maneras: escribí {plain} o {decimal}0.")
    clean = clean.replace(",", ".")
    if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", clean):
        raise FilterError(f"«{text.strip()}» no es un número válido.")
    value = float(clean)
    if value in (float("inf"), float("-inf")):
        raise FilterError("El número es demasiado grande.")
    return value


def split_list(text: str) -> list[str]:
    """Valores de una lista: uno por línea o tabulación (pegado desde Excel); en una sola línea, separados por ; o ,"""
    parts = re.split(r"[\r\n\t]+", text.strip())
    if len(parts) == 1:
        parts = parts[0].split(";") if ";" in parts[0] else parts[0].split(",")
    values = list(dict.fromkeys(p.strip() for p in parts if p.strip()))
    if not values:
        raise FilterError("La lista está vacía.")
    return values


def _numbers_in_list(text: str) -> list[float]:
    # En una sola línea la coma puede ser decimal: ahí solo separa el punto y coma, salvo que sean todos enteros.
    one_line = text.strip()
    if ";" not in one_line and "\n" not in one_line and re.search(r",\s", one_line) and re.search(r"\d,\d", one_line):
        raise FilterError("No se sabe qué comas separan y cuáles son decimales. Separá los números con punto y coma: 1,5; 2,5.")
    # «1,5,2,5» son cuatro enteros o dos decimales. Con espacios, o con una cantidad impar, no hay duda.
    if ";" not in one_line and not re.search(r"\s", one_line) and one_line.count(",") % 2 and one_line.count(",") > 1:
        raise FilterError("No se sabe si la coma separa números o es decimal. Separá los números con punto y coma: 1; 5; 2; 5.")
    if ";" not in one_line and not re.search(r"[\r\n\t]", one_line) and not re.fullmatch(r"[\d\s,+-]+,[\d\s,+-]+,[\d\s,+-]+", one_line):
        parts = re.split(r",\s+", one_line) if re.search(r",\s", one_line) else [one_line]
    else:
        parts = split_list(text)
    return [parse_number(p) for p in parts]


def _check_value(cond: Condition, kind: str) -> None:
    if cond.op not in dict(OPERATORS[kind]):
        raise FilterError(f"El campo {cond.field} es {_KIND_NAMES[kind]}: elegí un operador para ese tipo.", cond.field, kind)
    if cond.op in NO_VALUE:
        return
    if kind == TEXTO:
        if cond.op == "in":
            split_list(cond.value)
        elif not cond.value.strip():
            raise FilterError("Falta el texto a buscar.")
        return
    if cond.op == "in":
        _numbers_in_list(cond.value)
        return
    parse = parse_date if kind == FECHA else parse_number
    first = parse(cond.value)
    if cond.op == "between" and parse(cond.value2) < first:
        raise FilterError("El segundo valor es menor que el primero.")


def condition_problem(cond: Condition, kinds: dict[str, str]) -> str:
    """Qué le falta o qué tiene mal una condición ('' si se puede aplicar)."""
    if cond.field not in kinds:
        return f"El campo «{cond.field}» no existe en el archivo."
    try:
        _check_value(cond, kinds[cond.field])
    except FilterError as exc:
        return str(exc)
    return ""


def validate(rf: RowFilter, kinds: dict[str, str]) -> None:
    """Lanza FilterError, con el número de condición, si el filtro no se puede aplicar."""
    for i, cond in enumerate(rf.conditions, start=1):
        if cond.field not in kinds:
            raise FilterError(f"Condición {i}: el campo «{cond.field}» no existe en el archivo.")
        try:
            _check_value(cond, kinds[cond.field])
        except FilterError as exc:
            raise FilterError(f"Condición {i}: {exc}", exc.field, exc.kind) from None
    if rf.drop is not None:
        wrong = filas.problem(rf.drop, kinds)
        if wrong:
            raise FilterError(wrong)
        for rule in rf.drop.checks:
            import calidad

            try:
                calidad.validate_rule(rule, kinds)
            except FilterError as exc:
                raise FilterError(f"Regla de Calidad de {rule.field}: {exc}", exc.field, exc.kind) from None
    if rf.conditions or rf.drop is None:
        _tree(rf)


def field_kinds(header: cqvd.QvdHeader) -> dict[str, str]:
    """Tipo de cada campo, sin leerlo completo: fecha, numero o texto. `find_rows` confirma el tipo real."""
    numeric = cqvd.find_numeric_fields(header)
    kinds: dict[str, str] = {}
    with header.path.open("rb") as fp:
        for fh in header.fields:
            if fh.number_format_type in ("DATE", "TIMESTAMP"):
                kinds[fh.name] = FECHA
            elif fh.name in numeric:
                kinds[fh.name] = NUMERO
            elif fh.no_of_symbols == 0:
                kinds[fh.name] = NUMERO if fh.number_format_type in ("FIX", "REAL", "MONEY", "TIME", "INTERVAL") else TEXTO
            else:
                # Enteros y decimales mezclados: se miran los primeros valores.
                fp.seek(header.symbol_base_offset + fh.offset)
                raw, pos, seen = fp.read(min(fh.length, 9 * 1000)), 0, 0
                while pos < len(raw) and raw[pos] in (1, 2):
                    pos += 5 if raw[pos] == 1 else 9
                    seen += 1
                kinds[fh.name] = NUMERO if seen and pos >= len(raw) else TEXTO
    return kinds


# ============================================================================
# 3. Evaluación sobre los valores distintos
# ============================================================================

_ACCENTS = {"a": "áàâäãå", "e": "éèêë", "i": "íìîï", "o": "óòôöõ", "u": "úùûü", "c": "ç", "y": "ýÿ"}
_BASE = {v: k for k, vs in _ACCENTS.items() for v in vs}
_FOLD = str.maketrans({**_BASE, "\xa0": " "})


def _char_pattern(ch: str, exact: bool) -> str:
    """Un carácter buscado, escrito tal cual o como entidad HTML (`ó`, `&oacute;`, `&#243;`)."""
    if ch.isspace():
        return r"(?:[\s\x{A0}]|&nbsp;|&#160;|&#[xX][aA]0;)"
    options = [ch]
    if not exact:
        base = _BASE.get(ch.lower(), ch.lower())
        options = [base, *_ACCENTS.get(base, "")]
    out: list[str] = []
    for c in options:
        out.append(re.escape(c))
        for variant in {c} if exact else {c, c.upper()}:
            code = ord(variant[0])
            name = html.entities.codepoint2name.get(code)
            if len(variant) == 1 and name:
                hexa = "".join(f"[{h}{h.upper()}]" if h.isalpha() else h for h in f"{code:x}")
                out += [f"&{name};", f"&#0*{code};", f"&#[xX]0*{hexa};"]
    return out[0] if len(out) == 1 else f"(?:{'|'.join(dict.fromkeys(out))})"


def _text_pattern(cond: Condition) -> str:
    body = "".join(_char_pattern(ch, cond.exact) for ch in cond.value.strip())
    blank = _char_pattern(" ", True)
    start = rf"\A{blank}*" if cond.op in ("eq", "ne", "starts") else ""
    end = rf"{blank}*\z" if cond.op in ("eq", "ne", "ends") else ""
    return f"{start}{body}{end}"


def _fold(text: str, exact: bool) -> str:
    text = html.unescape(text) if "&" in text else text
    return text.replace("\xa0", " ").strip() if exact else text.lower().translate(_FOLD).strip()


def _match_texts(texts: pa.Array, cond: Condition, wanted: frozenset[str], longest: int) -> np.ndarray:
    if cond.op in ("empty", "not_empty"):
        # Los mismos espacios que en Estadísticas y en Limpieza: también los que no son del teclado.
        blank = pc.or_(pc.equal(pc.utf8_length(texts), 0), pc.utf8_is_space(texts))
        found = blank if cond.op == "empty" else pc.invert(blank)
    elif cond.op == "in":
        # Los textos mucho más largos que los buscados no pueden coincidir: no hace falta normalizarlos.
        trimmed = texts
        if pc.any(pc.match_substring(texts, "&")).as_py():  # los espacios de los extremos pueden ser entidades
            blank = r"(?:\s|&nbsp;|&#160;|&#[xX][aA]0;)+"
            trimmed = pc.replace_substring_regex(texts, rf"\A{blank}|{blank}\z", "")
        short = pc.less_equal(pc.utf8_length(pc.utf8_trim_whitespace(trimmed)), longest)
        out = np.zeros(len(texts), dtype=bool)
        where = np.flatnonzero(short.to_numpy(zero_copy_only=False))
        values = pc.take(texts, pa.array(where)).to_pylist()
        out[where] = [_fold(v, cond.exact) in wanted for v in values]
        return out
    else:
        found = pc.match_substring_regex(texts, _text_pattern(cond), ignore_case=not cond.exact)
        if cond.op == "ne":
            found = pc.invert(found)
    return found.to_numpy(zero_copy_only=False)


def _text_marks(
    col: cqvd.PreparedColumn, cond: Condition, cancelled: Callable[[], bool], progress: Callable[[float], None]
) -> Optional[np.ndarray]:
    wanted: frozenset[str] = frozenset()
    if cond.op == "in":
        wanted = frozenset(_fold(v, cond.exact) for v in split_list(cond.value))
    longest = max(map(len, wanted), default=0) * 8 + 8  # una entidad ocupa hasta unos 8 caracteres
    if col.storage_kind == "fallback_list":
        return _match_texts(pa.array(col.fallback_values, pa.string()), cond, wanted, longest)
    offsets = np.asarray(col.str_offsets, dtype=np.int64)
    nsym = len(offsets) - 1
    blocks: list[tuple[int, int]] = []
    lo = 0
    while lo < nsym:
        hi = int(np.searchsorted(offsets, offsets[lo] + _BLOCK_TEXT_BYTES, side="left"))
        hi = min(max(hi, lo + 1), nsym)
        blocks.append((lo, hi))
        lo = hi
    out = np.zeros(nsym, dtype=bool)

    def work(block: tuple[int, int]) -> int:
        a, b = block
        if not cancelled():
            tags = None if col.str_tags is None else col.str_tags[a:b]
            idx = pa.array(np.arange(a, b, dtype=np.int64))
            texts = cqvd._materialize_str_slice(col.str_array, idx, [False], chunk_tags=tags)
            out[a:b] = _match_texts(texts, cond, wanted, longest)
        return b

    if len(blocks) == 1:
        work(blocks[0])
    else:
        # Arrow libera el intérprete mientras busca: varios hilos leen bloques distintos a la vez.
        with ThreadPoolExecutor(max_workers=max(1, min(4, cqvd.plan_parallelism().cpus // 2))) as pool:
            for done in pool.map(work, blocks):
                progress(float(offsets[done] / max(1, offsets[-1])))
    return None if cancelled() else out


def _serial_day(d: datetime.date) -> int:
    return (d - datetime.date(1970, 1, 1)).days


def _number_marks(values: np.ndarray, valid: np.ndarray, cond: Condition, parse: Callable[[str], float]) -> np.ndarray:
    if cond.op == "empty":
        return ~valid
    if cond.op == "not_empty":
        return valid
    if cond.op == "in":
        return valid & np.isin(values, np.array(_numbers_in_list(cond.value)))
    x = parse(cond.value)
    with np.errstate(invalid="ignore"):
        if cond.op == "between":
            return valid & (values >= x) & (values <= parse(cond.value2))
        if cond.op == "ne":
            return ~valid | (values != x)
        return valid & {"gt": values > x, "ge": values >= x, "lt": values < x, "le": values <= x, "eq": values == x}[cond.op]


def _real_kind(col: cqvd.PreparedColumn) -> str:
    t = col.arrow_type
    if pa.types.is_date(t) or pa.types.is_timestamp(t):
        return FECHA
    return TEXTO if pa.types.is_string(t) else NUMERO


def condition_marks(
    col: cqvd.PreparedColumn, cond: Condition, cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[float], None] = lambda _f: None,
) -> Optional[np.ndarray]:
    """Resultado de la condición para cada valor distinto del campo; el último elemento es el de los nulos."""
    kind = _real_kind(col)
    _check_value(cond, kind)
    null_mark = np.array([cond.op in ("empty", "ne")])
    nsym = 0 if col.storage_kind == "empty" else col.header.no_of_symbols
    if nsym == 0:
        return null_mark
    if cond.op in ("cuit", "not_cuit", "email", "not_email"):  # los vacíos no son válidos ni inválidos, igual que en Calidad
        import calidad

        bad = (calidad._bad_cuits if "cuit" in cond.op else calidad._bad_emails)(col, nsym, cancelled, progress)
        blank = None if bad is None else condition_marks(col, Condition(cond.field, "empty"), cancelled)
        return None if blank is None else np.append((bad if cond.op.startswith("not_") else ~bad) & ~blank[:-1], False)
    if kind == TEXTO:
        marks = _text_marks(col, cond, cancelled, progress)
        if marks is None:
            return None
    else:
        # Los mismos valores que se escriben en la salida, con el mismo redondeo.
        arr = cqvd.materialize_column_chunk(col, np.arange(nsym, dtype=np.int64))
        valid = np.asarray(arr.is_valid())
        if kind == FECHA:
            days = arr.cast(pa.timestamp("us")).cast(pa.int64()).fill_null(0).to_numpy() // cqvd.US_PER_DAY
            marks = _number_marks(days, valid, cond, lambda s: _serial_day(parse_date(s)))
        else:
            values = arr.fill_null(0).to_numpy(zero_copy_only=False)
            if values.dtype.kind == "f":
                valid = valid & ~np.isnan(values)
            marks = _number_marks(values, valid, cond, parse_number)
    return np.concatenate([marks, null_mark])


# ============================================================================
# 4. Filas que cumplen
# ============================================================================


def find_rows(
    mm: mmap.mmap,
    header: cqvd.QvdHeader,
    rf: RowFilter,
    column: Callable[[str], cqvd.PreparedColumn],
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[float, str], None] = lambda _f, _t: None,
    each: Optional[list[int]] = None,
    found: Optional[filas.Findings] = None,
    examples: int = 0,
) -> Optional[np.ndarray]:
    """Números de las filas que cumplen, en orden. `column` entrega el campo preparado. None si se canceló.

    `each` recibe cuántas filas cumplen cada condición por separado, y `found`, qué se encontró de repetidas y atípicos.
    """
    if rf.drop is not None:
        rows = None
        share = 0.5 if rf.conditions else 0.0
        if rf.conditions:
            only = RowFilter(rf.conditions, rf.mode, rf.formula)
            rows = find_rows(mm, header, only, column, cancelled, lambda f, t: progress(share * f, t), each)
            if rows is None:
                return None
        return _without(mm, header, rf.drop, rows, column, cancelled, lambda f, t: progress(share + (1 - share) * f, t), found, examples)
    tree = _tree(rf)
    by_name = {fh.name: fh for fh in header.fields}
    marks: list[np.ndarray] = []
    total = len(rf.conditions)
    for i, cond in enumerate(rf.conditions):
        if cancelled():
            return None
        label = f"Condición {i + 1} de {total}: {cond.field}"
        progress(0.8 * i / total, label)
        try:
            found = condition_marks(
                column(cond.field), cond, cancelled, lambda f, i=i, label=label: progress(0.8 * (i + f) / total, label)
            )
        except FilterError as exc:
            raise FilterError(f"Condición {i + 1}: {exc}", exc.field, exc.kind) from None
        if found is None:
            return None
        marks.append(found)

    n, size = header.no_of_records, header.record_byte_size
    dtype = np.uint32 if n < 2**32 else np.int64
    parts: list[np.ndarray] = []
    if each is not None:
        each[:] = [0] * total
    for start in range(0, n, _BLOCK_ROWS):
        if cancelled():
            return None
        rows = min(_BLOCK_ROWS, n - start)
        if size:
            rec = np.frombuffer(mm, dtype=np.uint8, count=rows * size, offset=header.record_offset + start * size)
            rec = rec.reshape(rows, size)
        else:
            rec = np.empty((rows, 0), dtype=np.uint8)
        per_field: dict[str, np.ndarray] = {}
        row_marks: list[np.ndarray] = []
        for cond, found in zip(rf.conditions, marks):
            ix = per_field.get(cond.field)
            if ix is None:
                ix = cqvd.unpack_field_indices(rec, by_name[cond.field])
                if ix.size and int(ix.max()) >= max(by_name[cond.field].no_of_symbols, 1):
                    del rec
                    raise cqvd.QvdCorruptError(f"Índice fuera de rango en '{cond.field}'.")
                ix = per_field[cond.field] = np.where(ix < 0, -1, ix)
            row_marks.append(found[ix])  # -1 es la última posición: la de los nulos
            if each is not None:
                each[len(row_marks) - 1] += int(np.count_nonzero(row_marks[-1]))
        parts.append((np.flatnonzero(_combine(tree, row_marks)) + start).astype(dtype))
        del rec
        progress(0.8 + 0.2 * (start + rows) / n, "Recorriendo las filas")
    return np.concatenate(parts) if parts else np.empty(0, dtype=dtype)


def _without(mm, header, drop, rows, column, cancelled, progress, found, examples) -> Optional[np.ndarray]:
    class Stop(Exception):
        pass

    def check() -> None:
        if cancelled():
            raise Stop

    try:
        return filas.remove(mm, header, drop, rows, column, check, progress, found, examples)
    except Stop:
        return None


def count_rows(
    qvd_path: Path,
    rf: RowFilter,
    cancel_event: Optional[threading.Event] = None,
    progress: Callable[[float, str], None] = lambda _f, _t: None,
    each: Optional[list[int]] = None,
    found: Optional[filas.Findings] = None,
    examples: int = 0,
) -> Optional[np.ndarray]:
    """Abre el QVD en modo lectura y devuelve las filas que cumplen (None si se canceló). Lo demás: ver `find_rows`."""
    header = cqvd.parse_qvd_header(Path(qvd_path))
    try:
        validate(rf, {fh.name: _loose_kind(rf, fh.name) for fh in header.fields})
    except FilterError:
        validate(rf, field_kinds(header))  # el mensaje, según el tipo del campo
    fields = {fh.name: fh for fh in header.fields}
    cols: dict[str, cqvd.PreparedColumn] = {}

    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:

            def column(name: str) -> cqvd.PreparedColumn:
                if name not in cols:
                    cols[name] = cqvd.prepare_symbol_column(mm, header, fields[name])
                return cols[name]

            return find_rows(mm, header, rf, column, cancelled, progress, each, found, examples)
        finally:
            cqvd.release_prepared_columns(list(cols.values()))
            try:
                mm.close()
            except BufferError:
                pass  # un error dejó una vista en uso: se libera al descartarse, sin tapar ese error


def _loose_kind(rf: RowFilter, name: str) -> str:
    """Un tipo que admite las condiciones y las reglas pedidas; el real se comprueba al leer el campo."""
    rules = [rule for rule in rf.drop.checks if rule.field == name] if rf.drop is not None else []
    if rules:
        import calidad

        for kind in (TEXTO, NUMERO, FECHA):
            try:
                for cond in rf.conditions:
                    if cond.field == name:
                        _check_value(cond, kind)
                for rule in rules:
                    calidad.validate_rule(rule, {name: kind})
                return kind
            except FilterError:
                continue
    for cond in rf.conditions:
        if cond.field == name:
            for kind in (TEXTO, NUMERO, FECHA):
                try:
                    _check_value(cond, kind)
                    return kind
                except FilterError:
                    continue
            # No sirve para ninguno: el del operador, para que el error diga qué le falta al valor.
            dated = re.search(r"\d[/-]\d", f"{cond.value} {cond.value2}")
            for kind in (FECHA, NUMERO) if dated else (TEXTO, NUMERO, FECHA):
                if cond.op in dict(OPERATORS[kind]):
                    return kind
    return TEXTO


# ============================================================================
# 5. Texto legible y línea de comandos
# ============================================================================

_SYMBOLS = {"gt": ">", "ge": ">=", "lt": "<", "le": "<=", "eq": "=", "ne": "!="}


def describe_condition(cond: Condition, kind: str = TEXTO, values: bool = True) -> str:
    # Si no se sabe el tipo, «mayor que», salvo que el valor sea una fecha.
    dated = re.search(r"\d[/-]\d", cond.value) is not None
    labels = {op: text for k in (*((NUMERO, FECHA) if dated else (FECHA, NUMERO)), TEXTO, kind) for op, text in OPERATORS[k]}
    text = f"{cond.field} {labels.get(cond.op, cond.op)}"
    if cond.op in NO_VALUE:
        return text
    if not values:
        return f"{text} (valor oculto)"
    if cond.op == "in":
        try:
            values = split_list(cond.value)
        except FilterError:
            values = []
        return f"{text} ({len(values)} valores)"
    text += f" {cond.value.strip()}"
    if cond.op == "between":
        text += f" y {cond.value2.strip()}"
    return text + (" (exacto)" if cond.exact else "")


def describe(rf: RowFilter, kinds: Optional[dict[str, str]] = None, values: bool = True) -> list[str]:
    """Una línea por condición y, si hay varias, cómo se combinan. Con `values=False`, sin los valores."""
    lines = [f"{i}. {describe_condition(c, (kinds or {}).get(c.field, TEXTO), values)}" for i, c in enumerate(rf.conditions, 1)]
    if rf.mode == "formula":
        lines.append(f"Combinación: {rf.formula.strip()}")
    elif len(rf.conditions) > 1:
        lines.append("Se cumplen todas" if rf.mode == "all" else "Se cumple alguna")
    return lines + filas.describe(rf.drop, values)


def explain(rf: RowFilter, kinds: Optional[dict[str, str]] = None) -> str:
    """El filtro completo en una oración. Lanza FilterError si la fórmula no se entiende."""

    def words(node: tuple) -> str:
        kind = node[0]
        if kind == "cond":
            cond = rf.conditions[node[1]]
            return describe_condition(cond, (kinds or {}).get(cond.field, TEXTO))
        if kind == "not":
            return f"no se cumple que ({words(node[1])})"
        parts = [f"({words(n)})" if n[0] in ("and", "or") and n[0] != kind else words(n) for n in node[1:]]
        return (" y además " if kind == "and" else " o bien ").join(parts)

    return f"Se incluyen las filas en las que {words(_tree(rf))}."


def summary(rf: RowFilter, kinds: Optional[dict[str, str]] = None) -> str:
    """El filtro en un solo renglón."""
    if rf.mode == "formula":
        return "; ".join(describe(rf, kinds))
    parts = [describe_condition(c, (kinds or {}).get(c.field, TEXTO)) for c in rf.conditions]
    return "; ".join(filter(None, [(" y " if rf.mode == "all" else " o ").join(parts), *filas.describe(rf.drop)]))


CLI_HELP = (
    "Condición para filtrar filas; se puede repetir y se numeran en orden. Formas: \"CAMPO > 2024-01-01\" "
    "(también >=, <, <=, =, !=), \"CAMPO contiene texto\", \"CAMPO empieza texto\", \"CAMPO termina texto\", "
    "\"CAMPO entre A y B\", \"CAMPO lista A;B;C\", \"CAMPO vacio\", \"CAMPO no vacio\", \"CAMPO es cuit\", \"CAMPO no es cuit\", "
    "\"CAMPO es email\", \"CAMPO no es email\"."
)


def parse_cli_condition(text: str, names: Iterable[str]) -> Condition:
    """Interpreta una condición de `--filter`. El nombre del campo puede tener espacios."""
    clean = text.strip()
    for name in sorted(names, key=len, reverse=True):
        if clean[: len(name)].lower() == name.lower():
            rest = clean[len(name):]
            if rest[:1] and not re.match(r"[\s<>=!]", rest):
                continue
            rest = rest.strip()
            m = re.match(r"(>=|<=|!=|<>|=|>|<)\s*(.*)", rest, re.S)
            if m:
                op = "ne" if m[1] == "<>" else {v: k for k, v in _SYMBOLS.items()}[m[1]]
                return Condition(name, op, m[2])
            if re.fullmatch(r"(est[aá]\s+)?vac[ií]o", rest, re.I):
                return Condition(name, "empty")
            if re.fullmatch(r"no\s+(est[aá]\s+)?vac[ií]o", rest, re.I):
                return Condition(name, "not_empty")
            m = re.fullmatch(r"(no\s+)?es\s+(?:cui[tl]|(e-?mail))", rest, re.I)
            if m:
                return Condition(name, ("not_" if m[1] else "") + ("email" if m[2] else "cuit"))
            m = re.fullmatch(r"entre\s+(\S+)\s+y\s+(\S+)", rest, re.I)
            if m:
                return Condition(name, "between", m[1], m[2])
            m = re.match(r"(contiene|empieza(?:\s+con)?|termina(?:\s+con)?|lista)\s+(.+)", rest, re.I | re.S)
            if m:
                op = {"c": "contains", "e": "starts", "t": "ends", "l": "in"}[m[1][0].lower()]
                return Condition(name, op, m[2])
            raise FilterError(f"No se entiende la condición «{clean}». {CLI_HELP}")
    raise FilterError(f"La condición «{clean}» no empieza con el nombre de un campo del archivo.")
