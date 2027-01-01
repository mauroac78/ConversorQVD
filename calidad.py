"""Reglas de calidad: qué tiene que cumplir cada campo, cuántas filas no lo cumplen y un informe para compartir.

Como el filtro, cada regla se evalúa una vez por valor distinto; las filas solo se cuentan. No depende de Qt.
"""

from __future__ import annotations

import datetime
import html
import mmap
import re
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

import analisis
import conversor_qvd as cqvd
import escritores
import filtros
from filtros import FECHA, NUMERO, TEXTO, Condition, FilterError

ERROR, WARNING = "error", "aviso"
SEVERITIES = {ERROR: "Error", WARNING: "Aviso"}
NOT_EMPTY, UNIQUE, LENGTH, MAX_LENGTH = "not_empty", "unique", "length", "max_length"
_LENGTHS = (LENGTH, MAX_LENGTH)
CUIT, EMAIL = "cuit", "email"
NO_VALUE = (NOT_EMPTY, UNIQUE, CUIT, EMAIL)
_COMMON = [(NOT_EMPTY, "no está vacío"), (UNIQUE, "no se repite")]
CHECKS: dict[str, list[tuple[str, str]]] = {
    kind: _COMMON + [(op, text) for op, text in ops if op not in filtros.NO_VALUE]
    for kind, ops in filtros.OPERATORS.items()
}
for _kind in (TEXTO, NUMERO):
    CHECKS[_kind].insert(len(_COMMON), (CUIT, "es un CUIT o CUIL válido"))
CHECKS[TEXTO].insert(len(_COMMON) + 1, (EMAIL, "es un e-mail bien escrito"))
CHECKS[TEXTO] += [(LENGTH, "tiene de largo"), (MAX_LENGTH, "tiene de largo hasta")]
TODAY = "hoy"
MARK, REMOVE = "marcar", "quitar"  # qué se hace en la salida con las filas que no cumplen
EXAMPLES = 5
ROWS = 1000  # filas que no cumplen de las que se guarda el número, para mostrarlas
# Resultado de una regla.
OK, FAILED_ERROR, FAILED_WARNING, NOT_CHECKED = "ok", ERROR, WARNING, "sin_comprobar"
STATE_LABELS = {OK: "Cumple", FAILED_ERROR: "Error", FAILED_WARNING: "Aviso", NOT_CHECKED: "Sin comprobar"}


@dataclass(frozen=True)
class Rule:
    """Lo que un campo tiene que cumplir. Las filas vacías solo cuentan en «no está vacío»."""

    field: str
    check: str
    value: str = ""
    value2: str = ""
    exact: bool = False
    severity: str = ERROR
    action: str = ""  # MARK | REMOVE; vacío: las filas salen igual

    @property
    def test(self) -> "Rule":
        """Lo que se comprueba, sin lo que se hace después: si es igual, el resultado sigue sirviendo."""
        return replace(self, action="")

    def condition(self, kind: str = FECHA) -> Condition:
        """La regla como condición. En un campo de fecha, «hoy» es la fecha del día; en los demás, un texto más."""
        values = [self.value, self.value2]
        if kind == FECHA:
            today = f"{datetime.date.today():%d/%m/%Y}"
            values = [today if v.strip().lower() == TODAY else v for v in values]
        return Condition(self.field, self.check, values[0], values[1], self.exact)


@dataclass
class Result:
    rule: Rule
    kind: str = TEXTO
    failed: int = 0  # filas que no cumplen
    examples: list[tuple[Any, int]] = field(default_factory=list)  # valores que no cumplen y sus filas
    problem: str = ""  # por qué no se pudo comprobar
    rows: Optional[np.ndarray] = None  # números de las primeras `ROWS` filas que no cumplen

    @property
    def state(self) -> str:
        return NOT_CHECKED if self.problem else self.rule.severity if self.failed else OK


@dataclass
class Report:
    path: Path
    rows: int
    results: list[Result]
    when: datetime.datetime = field(default_factory=datetime.datetime.now)

    def count(self, state: str) -> int:
        return sum(r.state == state for r in self.results)

    @property
    def has_errors(self) -> bool:
        """Hay algún error, o alguna regla que no se pudo comprobar."""
        return bool(self.count(FAILED_ERROR) or self.count(NOT_CHECKED))

    @property
    def summary(self) -> str:
        parts = [
            f"{n} {one if n == 1 else many}"
            for state, one, many in (
                (FAILED_ERROR, "error", "errores"), (FAILED_WARNING, "aviso", "avisos"),
                (NOT_CHECKED, "sin comprobar", "sin comprobar"), (OK, "regla cumplida", "reglas cumplidas"),
            )
            if (n := self.count(state))
        ]
        return " · ".join(parts) or "Sin reglas"


def _length_limit(rule: Rule) -> int:
    clean = rule.value.strip()
    if not (clean.isascii() and clean.isdigit()) or len(clean) > 9:
        raise FilterError("Escribí el largo en caracteres, con un número entero.")
    return int(clean)


def validate_rule(rule: Rule, kinds: dict[str, str]) -> None:
    """Lanza FilterError si la regla no se puede comprobar."""
    kind = kinds.get(rule.field)
    if kind is None:
        raise FilterError(f"El campo «{rule.field}» no está en el archivo. Elegí otro campo o quitá la regla.")
    _check_rule(rule, kind)


def _check_rule(rule: Rule, kind: str) -> None:
    if rule.check not in dict(CHECKS[kind]):
        raise FilterError("Esa regla no corresponde al tipo del campo: elegí otra.", rule.field, kind)
    if rule.check in _LENGTHS:
        _length_limit(rule)
    elif rule.check not in NO_VALUE:
        filtros._check_value(rule.condition(kind), kind)


# El tipo que el QVD declara para un campo aunque hoy no tenga datos.
_DECLARED = {**dict.fromkeys(("DATE", "TIMESTAMP"), FECHA), **dict.fromkeys(("FIX", "REAL", "MONEY", "TIME", "INTERVAL"), NUMERO)}


def _check_without_data(rule: Rule, kind: str) -> None:
    """Un campo vacío no dice de qué tipo es: la regla vale si está bien escrita para alguno."""
    problem: Optional[FilterError] = None
    for option in dict.fromkeys((kind, NUMERO, FECHA, TEXTO)):
        if rule.check in dict(CHECKS[option]):
            try:
                return _check_rule(rule, option)
            except FilterError as exc:
                problem = problem or exc
    raise problem or FilterError("No se reconoce la regla: elegí otra.")


def describe(rule: Rule, kind: str = TEXTO, values: bool = True) -> str:
    """La regla en palabras, sin el nombre del campo. Con `values=False`, sin los valores con los que compara."""
    labels = {op: text for k in (*CHECKS, kind) for op, text in CHECKS[k]}
    label = labels.get(rule.check, rule.check)
    if rule.check in NO_VALUE:
        return label
    if rule.check in _LENGTHS:
        return f"{label} {rule.value.strip()} caracteres"
    if not values:
        return f"{label} (valor oculto)"
    if rule.check == "in":
        try:
            listed = filtros.split_list(rule.value)
        except FilterError:
            listed = []
        shown = "; ".join(listed[:8]) + ("; …" if len(listed) > 8 else "")
        return f"{label}: {shown}"
    text = f"{label} {rule.value.strip()}"
    if rule.check == "between":
        text += f" y {rule.value2.strip()}"
    return text + (" (exacto)" if rule.exact else "")


# ============================================================================
# CUIT y CUIL
# ============================================================================

_CUIT_WEIGHTS = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
_CUIT_NAME = re.compile(r"(?:^|[^a-z])(?:cuit|cuil)(?:[^a-z]|$)", re.IGNORECASE)


def _digits(value: Any) -> str:
    """Los dígitos de un CUIT, sin guiones, barras, puntos ni letras."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub("[^0-9]", "", str(value))


def cuit_digit(first: str) -> Optional[int]:
    """El dígito verificador de los primeros 10. None si con esos números no puede haber un CUIT."""
    rest = 11 - sum(int(d) * w for d, w in zip(first, _CUIT_WEIGHTS)) % 11
    return None if rest == 10 or not first.strip("0") else rest % 11


def cuit_problem(value: Any) -> str:
    """Qué tiene mal un CUIT, o '' si está bien."""
    if not isinstance(value, str) and (value < 0 or value != int(value)):
        return "No es un número entero positivo"
    digits = _digits(value)
    if not digits:
        return "No tiene ningún número"
    if len(digits) != 11:
        return f"Tiene {len(digits)} dígito{'' if len(digits) == 1 else 's'}, y tienen que ser 11"
    right = cuit_digit(digits[:10])
    if right is None:
        return "Ningún CUIT empieza con esos 10 dígitos"
    return "" if right == int(digits[10]) else f"El dígito verificador es {digits[10]}, y tendría que ser {right}"


def _bad_cuits(col: cqvd.PreparedColumn, size: int, cancelled: Callable[[], bool], progress: Callable[[float], None]) -> Optional[np.ndarray]:
    """Lo mismo que `cuit_problem`, para todos los valores distintos de un campo. None si se canceló."""
    out = np.ones(size, dtype=bool)
    for start in range(0, size, 200_000):
        if cancelled():
            return None
        ids = np.arange(start, min(size, start + 200_000), dtype=np.int64)
        values = cqvd.materialize_column_chunk(col, ids)
        if pa.types.is_integer(values.type) or pa.types.is_floating(values.type):
            plain = np.nan_to_num(pc.fill_null(values, 0).to_numpy(zero_copy_only=False))
            good = (plain >= 10**9) & (plain < 10**11) & (plain == np.floor(plain))
            number = np.where(good, plain, 0).astype(np.int64)
            good &= number >= 10**10
        else:
            digits = pc.fill_null(pc.replace_substring_regex(values.cast(pa.large_string()), "[^0-9]", ""), "")
            right = pc.equal(pc.binary_length(digits), 11)
            number = pc.if_else(right, digits, "0").cast(pa.int64()).to_numpy(zero_copy_only=False)
            good = right.to_numpy(zero_copy_only=False).copy()
        total = np.zeros(ids.size, dtype=np.int64)
        for place, weight in enumerate(_CUIT_WEIGHTS):
            total += number // 10 ** (10 - place) % 10 * weight
        rest = 11 - total % 11
        out[ids] = ~(good & (number >= 10) & (rest != 10) & (rest % 11 == number % 10))
        progress((start + ids.size) / size)
    return out


def looks_like_cuit(name: str, values: Iterable[Any]) -> bool:
    """Si un campo parece tener CUIT: por su nombre, o porque casi todos los valores mirados lo son."""
    seen = [v for v in values if isinstance(v, (str, int, float)) and str(v).strip()]
    if _CUIT_NAME.search(name):
        return not seen or sum(len(_digits(v)) >= 8 for v in seen) * 2 >= len(seen)
    return len(seen) >= 3 and sum(len(_digits(v)) == 11 and not cuit_problem(v) for v in seen) >= 0.8 * len(seen)


# ============================================================================
# E-mail
# ============================================================================

_LOCAL = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_EMAIL = rf"{_LOCAL}@(?:{_LABEL}\.)+(?:[A-Za-z]{{2,63}}|[Xx][Nn]--[A-Za-z0-9-]{{1,58}}[A-Za-z0-9])"
_EMAIL_NAME = re.compile(r"(?:^|[^a-z])(?:e[-_ ]?mails?|mails?|correos?)(?:[^a-z]|$)", re.IGNORECASE)


def email_problem(value: Any) -> str:
    """Qué tiene mal escrita una dirección de e-mail, o '' si está bien. No dice si la casilla existe."""
    text = str(value)
    local, at, domain = text.partition("@")
    if len(text) <= 254 and len(local) <= 64 and re.fullmatch(_EMAIL, text, re.A):
        return ""
    if text != text.strip():
        return "Tiene espacios al principio o al final"
    if not at:
        return "No tiene @"
    if "@" in domain:
        return "Tiene más de una @"
    if re.search(r"\s", text):
        return "Tiene espacios"
    if not local or not domain:
        return f"Falta lo que va {'antes' if not local else 'después'} de la @"
    wrong = next((c for c in text if not re.fullmatch(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~@.-]", c)), "")
    if wrong:
        return f"«{wrong}» no puede ir en un e-mail"
    if ".." in text or local.startswith(".") or local.endswith(".") or domain.startswith(".") or domain.endswith("."):
        return "Tiene un punto de más"
    if "." not in domain:
        return "Después de la @ falta la terminación, como .com"
    if len(text) > 254 or len(local) > 64:
        return "Es demasiado largo"
    return "Lo que va después de la @ no es un dominio válido"


def _bad_emails(col: cqvd.PreparedColumn, size: int, cancelled: Callable[[], bool], progress: Callable[[float], None]) -> Optional[np.ndarray]:
    """Lo mismo que `email_problem`, para todos los valores distintos de un campo. None si se canceló."""
    out = np.ones(size, dtype=bool)
    for start in range(0, size, 200_000):
        if cancelled():
            return None
        ids = np.arange(start, min(size, start + 200_000), dtype=np.int64)
        texts = pc.fill_null(cqvd.materialize_column_chunk(col, ids).cast(pa.large_string()), "")
        good = pc.and_(pc.match_substring_regex(texts, rf"\A{_EMAIL}\z"),
                       pc.and_(pc.match_substring_regex(texts, r"\A[^@]{1,64}@"), pc.less_equal(pc.utf8_length(texts), 254)))
        out[ids] = ~good.to_numpy(zero_copy_only=False)
        progress((start + ids.size) / size)
    return out


def looks_like_email(name: str, values: Iterable[Any]) -> bool:
    """Si un campo parece tener direcciones de e-mail: casi todos los valores mirados tienen @, o la mitad si el nombre lo dice."""
    seen = [v for v in values if isinstance(v, str) and v.strip()]
    share = sum("@" in v for v in seen) / len(seen) if seen else 0
    return share >= (0.5 if _EMAIL_NAME.search(name) else 0.8)


def reason(rule: Rule, value: Any) -> str:
    """Por qué `value` no cumple la regla."""
    dated = isinstance(value, datetime.date)
    low, high = rule.value.strip(), rule.value2.strip()
    below, above = ("Anterior a", "Posterior a") if dated else ("Menor que", "Mayor que")
    if rule.check == "between":
        cond = rule.condition(FECHA if dated else NUMERO)
        if dated:
            day = value.date() if isinstance(value, datetime.datetime) else value
            return f"{below} {low}" if day < filtros.parse_date(cond.value) else f"{above} {high}"
        return f"{below} {low}" if value < filtros.parse_number(cond.value) else f"{above} {high}"
    if rule.check in _LENGTHS:
        n = len(str(value))
        return f"Tiene {cqvd.format_number(n)} {'carácter' if n == 1 else 'caracteres'}"
    if rule.check == CUIT:
        return cuit_problem(value) or "No cumple"
    if rule.check == EMAIL:
        return email_problem(value) or "No cumple"
    return {
        NOT_EMPTY: "Está vacío", UNIQUE: "Se repite", "in": "No está en la lista", "ge": f"{below} {low}", "le": f"{above} {low}",
        "gt": f"No es posterior a {low}" if dated else f"No es mayor que {low}",
        "lt": f"No es anterior a {low}" if dated else f"No es menor que {low}",
        "eq": f"Distinto de {low}", "ne": f"Igual a {low}", "contains": f"No contiene «{low}»",
        "starts": f"No empieza con «{low}»", "ends": f"No termina con «{low}»",
    }.get(rule.check, "No cumple")


# ============================================================================
# Comprobación
# ============================================================================


def _symbol_lengths(col: cqvd.PreparedColumn, cancelled: Callable[[], bool]) -> np.ndarray:
    if col.storage_kind == "fallback_list":
        return np.array([len(v or "") for v in col.fallback_values], dtype=np.int64)
    ones = np.ones(len(col.str_offsets) - 1, dtype=np.int64)
    parts = [np.asarray(lengths, dtype=np.int64) for lengths, _, _ in analisis._text_lengths(col, ones, cancelled, lambda _n: None)]
    return np.concatenate(parts) if parts else np.empty(0, dtype=np.int64)


def _failing(
    rule: Rule, col: cqvd.PreparedColumn, counts: np.ndarray, blank: np.ndarray, same: Optional[np.ndarray],
    cancelled: Callable[[], bool], progress: Callable[[float], None],
) -> Optional[np.ndarray]:
    """Qué valores distintos no cumplen. None si se canceló."""
    if rule.check == NOT_EMPTY:
        return blank
    if rule.check == UNIQUE:
        rows = analisis.merge_counts(counts, same)
        return ((rows if same is None else rows[same]) > 1) & ~blank
    if rule.check in (CUIT, EMAIL):
        bad = (_bad_cuits if rule.check == CUIT else _bad_emails)(col, counts.size, cancelled, progress)
        return None if bad is None else bad & ~blank
    if rule.check in _LENGTHS:
        lengths = _symbol_lengths(col, cancelled)
        if cancelled():
            return None
        limit = _length_limit(rule)
        return ((lengths != limit) if rule.check == LENGTH else (lengths > limit)) & ~blank
    marks = filtros.condition_marks(col, rule.condition(filtros._real_kind(col)), cancelled, progress)
    return None if marks is None else ~marks[:-1] & ~blank


def check_file(
    qvd_path: Path, rules: Iterable[Rule], cancel_event: Optional[threading.Event] = None,
    progress: Callable[[float, str], None] = lambda _f, _t: None,
) -> Optional[Report]:
    """Comprueba las reglas sobre todas las filas del archivo, sin aplicar el filtro. None si se canceló."""

    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    results = [Result(rule) for rule in rules]
    report = Report(Path(qvd_path), hdr.no_of_records, results)
    by_name = {fh.name: fh for fh in hdr.fields}
    pending: dict[str, list[Result]] = {}
    for res in results:
        if res.rule.field in by_name:
            pending.setdefault(res.rule.field, []).append(res)
        else:
            res.problem = "El archivo no tiene ese campo."
    if not pending:
        return report
    fields = [by_name[name] for name in pending]
    counts = {fh.name: np.zeros(max(fh.no_of_symbols, 0), dtype=np.int64) for fh in fields}
    nulls = dict.fromkeys(counts, 0)
    failing: list[tuple[Result, np.ndarray]] = []  # valores distintos que no cumplen; al final, si tampoco los nulos
    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            seen = 0
            for rec in analisis._index_blocks(mm, hdr):
                if cancelled():
                    del rec
                    return None
                for fh in fields:
                    nulls[fh.name] += analisis._count_values(cqvd.unpack_field_indices(rec, fh), fh, counts[fh.name])
                seen += len(rec)
                del rec
                progress(0.25 * seen / max(1, hdr.no_of_records), "contando valores")
            for i, fh in enumerate(fields):
                if cancelled():
                    return None
                base, width = 0.25 + 0.65 * i / len(fields), 0.65 / len(fields)
                progress(base, fh.name)
                col = cqvd.prepare_symbol_column(mm, hdr, fh)
                try:
                    finished = _check_field(
                        col, pending[fh.name], counts[fh.name], nulls[fh.name], failing, cancelled,
                        lambda f, base=base, width=width, name=fh.name: progress(base + width * f, name),
                    )
                finally:
                    cqvd.release_prepared_columns([col])
                    del col
                if not finished:
                    return None
            if not _find_failing_rows(mm, hdr, by_name, failing, cancelled, progress):
                return None
        finally:
            analisis._close_map(mm)
    progress(1.0, "")
    return report


def failing_values(
    mm: mmap.mmap, hdr: cqvd.QvdHeader, rules: Iterable[Rule], column: Callable[[str], cqvd.PreparedColumn], check: Callable[[], None],
    progress: Callable[[float], None] = lambda _f: None,
) -> dict[Rule, np.ndarray]:
    """Por regla, qué valores distintos no cumplen (al final, si tampoco los nulos). Las que cumplen todas las filas no están.

    Se mira el archivo entero, igual que en `check_file`. `check` puede lanzar una excepción para cancelar.
    """

    def cancelled() -> bool:
        check()
        return False

    by_name = {fh.name: fh for fh in hdr.fields}
    pending: dict[str, list[Result]] = {}
    for rule in rules:
        pending.setdefault(rule.field, []).append(Result(rule))
    counts = {name: np.zeros(max(by_name[name].no_of_symbols, 0), dtype=np.int64) for name in pending}
    nulls, seen = dict.fromkeys(counts, 0), 0
    for rec in analisis._index_blocks(mm, hdr):
        for name in pending:
            nulls[name] += analisis._count_values(cqvd.unpack_field_indices(rec, by_name[name]), by_name[name], counts[name])
        seen += len(rec)
        del rec
        check()
        progress(0.3 * seen / max(1, hdr.no_of_records))
    failing: list[tuple[Result, np.ndarray]] = []
    for i, (name, results) in enumerate(pending.items()):
        _check_field(column(name), results, counts[name], nulls[name], failing, cancelled,
                     lambda f, i=i: progress(0.3 + 0.7 * (i + f) / len(pending)))
        for res in results:
            if res.problem:
                raise FilterError(f"Regla de Calidad de {name}: {res.problem}")
    return {res.rule: marks for res, marks in failing}


def _find_failing_rows(
    mm: mmap.mmap, hdr: cqvd.QvdHeader, by_name: dict[str, cqvd.QvdFieldHeader], failing: list[tuple[Result, np.ndarray]],
    cancelled: Callable[[], bool], progress: Callable[[float, str], None],
) -> bool:
    """Las primeras filas que no cumplen cada regla. Deja de leer cuando ya tiene las que hacen falta."""
    found: list[list[np.ndarray]] = [[] for _ in failing]
    missing = [min(ROWS, res.failed) for res, _marks in failing]
    seen = 0
    for rec in analisis._index_blocks(mm, hdr):
        if cancelled():
            del rec
            return False
        if not any(missing):
            del rec
            break
        read: dict[str, np.ndarray] = {}
        for i, (res, marks) in enumerate(failing):
            if not missing[i]:
                continue
            name = res.rule.field
            if name not in read:
                ix = cqvd.unpack_field_indices(rec, by_name[name])
                read[name] = np.where(ix < 0, -1, ix)  # -1 es la última posición: la de los nulos
            rows = np.flatnonzero(marks[read[name]])[: missing[i]]
            missing[i] -= rows.size
            found[i].append(rows + seen)
        seen += len(rec)
        del rec
        progress(0.9 + 0.1 * seen / max(1, hdr.no_of_records), "buscando las filas")
    for (res, _marks), parts in zip(failing, found):
        res.rows = np.concatenate(parts).astype(np.int64) if parts else np.empty(0, dtype=np.int64)
    return True


def _check_field(
    col: cqvd.PreparedColumn, results: list[Result], counts: np.ndarray, nulls: int, found: list[tuple[Result, np.ndarray]],
    cancelled: Callable[[], bool], progress: Callable[[float], None],
) -> bool:
    name = col.header.name
    no_data = col.storage_kind == "empty" or not counts.any()
    kind = filtros._real_kind(col)
    blank = np.zeros(counts.size, dtype=bool)
    if not no_data:
        marks = filtros.condition_marks(col, Condition(name, "empty"), cancelled)
        if marks is None:
            return False
        blank = marks[:-1]
    # Solo hace falta para contar repetidos y para no mostrar dos veces el mismo ejemplo.
    same = None if no_data else analisis.same_values(col)
    for i, res in enumerate(results):
        res.kind = kind
        if no_data:  # sin valores, solo puede fallar «no está vacío»
            try:
                declared = _DECLARED.get(col.header.number_format_type)
                _check_rule(res.rule, declared) if declared else _check_without_data(res.rule, kind)
            except FilterError as exc:
                res.problem = str(exc)
                continue
            res.failed = nulls if res.rule.check == NOT_EMPTY else 0
            if res.failed:
                found.append((res, np.append(blank, True)))
            continue
        try:
            _check_rule(res.rule, kind)
            failing = _failing(res.rule, col, counts, blank, same, cancelled, lambda f, i=i: progress((i + f) / len(results)))
        except FilterError as exc:
            res.problem = str(exc)
            continue
        if failing is None:
            return False
        bad = np.where(failing, counts, 0)
        res.failed = int(bad.sum()) + (nulls if res.rule.check == NOT_EMPTY else 0)
        if res.failed:
            found.append((res, np.append(failing, res.rule.check == NOT_EMPTY)))
        if res.rule.check != NOT_EMPTY and res.failed:
            bad = analisis.merge_counts(bad, same)
            best = analisis.top_indices(bad, EXAMPLES)
            res.examples = [(v, int(bad[k])) for v, k in zip(analisis.read_values(col, best, 120), best)]
    return not cancelled()


# ============================================================================
# Sugerencias
# ============================================================================


def suggest_rules(stats: Iterable[analisis.FieldStats]) -> list[Rule]:
    """Reglas para empezar, según las estadísticas. Lo que casi siempre se cumple se propone como aviso.

    Son un punto de partida: que hoy se cumpla no significa que siempre tenga que cumplirse.
    """
    out: list[Rule] = []
    for s in stats:
        if s.source:  # una columna _LIMPIO no está en el archivo
            continue
        if not s.rows or s.kind == "vacio":
            continue
        blanks = s.nulls + (s.empties or 0)
        if blanks == 0:
            out.append(Rule(s.name, NOT_EMPTY))
        elif blanks <= 0.01 * s.rows:
            out.append(Rule(s.name, NOT_EMPTY, severity=WARNING))
        cuit = s.kind in ("texto", "numero") and looks_like_cuit(s.name, s.sample)
        if cuit:
            out.append(Rule(s.name, CUIT))
        elif s.kind == "texto" and looks_like_email(s.name, s.sample):
            out.append(Rule(s.name, EMAIL))
        whole_or_short = s.kind == "texto" and (s.len_max or 0) <= 40 or s.kind == "numero" and isinstance(s.minimum, int)
        used = s.rows - s.nulls
        if used <= 0:
            continue
        if used > 1 and whole_or_short and s.distinct >= 0.99 * used:
            out.append(Rule(s.name, UNIQUE, severity=ERROR if s.distinct == used else WARNING))
        if cuit:
            continue
        if s.kind == "numero" and s.negatives is not None and s.minimum is not None and s.negatives <= 0.01 * used:
            out.append(Rule(s.name, "ge", "0", severity=WARNING))
        if s.kind == "fecha" and s.minimum is not None:
            out.append(Rule(s.name, "between", "01/01/1900", TODAY, severity=WARNING))
        if s.kind == "texto" and 1 < s.distinct <= 12 and len(s.top) == s.distinct and used >= 20 * s.distinct:
            values = [str(v) for v, _ in s.top]
            if all(v.strip() and len(v) <= 40 and not any(c in v for c in "\r\n\t") for v in values):
                out.append(Rule(s.name, "in", "\n".join(values), severity=WARNING))
    return out


# ============================================================================
# Informe
# ============================================================================

_MARKS = {OK: "✓", FAILED_ERROR: "✕", FAILED_WARNING: "!", NOT_CHECKED: "?"}
_ORDER = (FAILED_ERROR, NOT_CHECKED, FAILED_WARNING, OK)


def result_text(res: Result, rows: int) -> str:
    """Resultado de una regla, en una línea."""
    if res.problem:
        return res.problem
    if not res.failed:
        return "Cumplen todas las filas"
    pct = 100 * res.failed / max(1, rows)
    share = "menos de 0,01" if 0 < pct < 0.01 else cqvd.format_number(pct, 2)
    what = "filas con valores repetidos" if res.rule.check == UNIQUE else "filas no cumplen"
    if res.failed == 1:
        what = "fila no cumple"
    return f"{cqvd.format_number(res.failed)} {what} ({share} %)"


def export_html(reports: list[Report], out_path: Path, examples: bool = True) -> None:
    """Página autónoma, sin recursos externos. Con `examples=False` no incluye valores de los datos."""
    esc = html.escape
    parts: list[str] = []
    for rep in reports:
        body = []
        for res in sorted(rep.results, key=lambda r: _ORDER.index(r.state)):
            shown = "; ".join(f"«{analisis.format_value(v)}» ({cqvd.format_number(n)})" for v, n in res.examples)
            body.append(
                f'<tr><td class="e {res.state}">{_MARKS[res.state]} {STATE_LABELS[res.state]}</td><td>{esc(res.rule.field)}</td>'
                f"<td>{esc(describe(res.rule, res.kind))}</td><td>{SEVERITIES[res.rule.severity]}</td>"
                f"<td>{esc(result_text(res, rep.rows))}</td>" + (f"<td>{esc(shown)}</td>" if examples else "") + "</tr>"
            )
        last = "<th>Ejemplos (filas)</th>" if examples else ""
        parts.append(
            f"<h2>{esc(rep.path.name)}</h2>\n<p>{cqvd.format_number(rep.rows)} filas · {esc(rep.summary)}</p>\n"
            '<div class="tabla"><table><thead><tr><th>Resultado</th><th>Campo</th><th>Regla</th><th>Si no se cumple</th>'
            f"<th>Detalle</th>{last}</tr></thead><tbody>\n" + "\n".join(body) + "\n</tbody></table></div>"
        )
    when = max((r.when for r in reports), default=datetime.datetime.now())
    page = (
        f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><title>Informe de calidad</title>
<style>
body {{ font: 14px "Segoe UI", sans-serif; color: #14211B; margin: 24px; }}
h1 {{ font-size: 20px; color: #175236; margin: 0 0 4px; }}
h2 {{ font-size: 16px; color: #175236; margin: 24px 0 4px; }}
p {{ color: #52605A; margin: 0 0 12px; }}
.tabla {{ overflow-x: auto; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid #D5DBD8; padding: 5px 9px; text-align: left; vertical-align: top; }}
th {{ background: #E3EFE8; white-space: nowrap; }}
td.e {{ font-weight: 600; white-space: nowrap; }}
td.ok {{ color: #175236; background: #E3EFE8; }}
td.error {{ color: #8C1D18; background: #FBE4E2; }}
td.aviso {{ color: #6B3A00; background: #FFF1D6; }}
td.sin_comprobar {{ color: #3D4843; background: #E9ECEA; }}
</style></head><body>
<h1>Informe de calidad</h1>
<p>ConversorQVD {esc(cqvd.__version__)} · {when:%d/%m/%Y %H:%M}. Un error es un dato que no debería existir; un aviso, algo
que conviene revisar. Las filas vacías solo cuentan en la regla «no está vacío».</p>
{chr(10).join(parts)}
</body></html>
"""
    )
    with escritores.saving(out_path) as fp:
        fp.write(page)


# ============================================================================
# Lectura y escritura en recetas
# ============================================================================


def to_dict(rule: Rule) -> dict[str, Any]:
    out: dict[str, Any] = {"campo": rule.field, "regla": rule.check, "gravedad": rule.severity}
    if rule.check not in NO_VALUE:
        out["valor"] = rule.value
    if rule.check == "between":
        out["valor2"] = rule.value2
    if rule.exact:
        out["exacta"] = True
    if rule.action:
        out["filas"] = rule.action
    return out


def from_dict(data: Any) -> Rule:
    """Lanza ValueError, con un mensaje para la persona, si no es una regla."""
    if not isinstance(data, dict) or not isinstance(data.get("campo"), str) or not data["campo"].strip():
        raise ValueError("Hay una regla de calidad sin el nombre del campo.")
    unknown = set(data) - {"campo", "regla", "gravedad", "valor", "valor2", "exacta", "filas"}
    if unknown:
        raise ValueError(f"No se reconoce «{sorted(unknown)[0]}» en una regla de {data['campo']}.")
    if str(data.get("regla")) not in {op for ops in CHECKS.values() for op, _ in ops}:
        raise ValueError(f"No se reconoce la regla «{data.get('regla')}» de {data['campo']}.")
    if str(data.get("gravedad", ERROR)) not in SEVERITIES:
        raise ValueError(f"«gravedad» admite {', '.join(SEVERITIES)}.")
    if data.get("filas", "") not in ("", MARK, REMOVE):
        raise ValueError(f"«filas» de una regla de {data['campo']} admite {MARK} y {REMOVE}.")
    if not all(isinstance(data.get(k, ""), str) for k in ("valor", "valor2")) or not isinstance(data.get("exacta", False), bool):
        raise ValueError(f"Una regla de {data['campo']} no tiene el formato esperado.")
    return Rule(
        data["campo"], data["regla"], data.get("valor", ""), data.get("valor2", ""), data.get("exacta", False),
        data.get("gravedad", ERROR), data.get("filas", ""),
    )
