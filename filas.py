"""Lo que se decide mirando varias filas a la vez: quitar o marcar las que no cumplen una regla de calidad, las repetidas y
las que tienen valores atípicos, y arrastrar el último dato hacia las filas vacías. No depende de Qt.

Se trabaja con los números que el QVD guarda en cada fila, no con los valores: así alcanza con pocos bytes por fila. Las
repetidas se buscan por partes, para no ordenar el archivo entero en memoria.
"""

from __future__ import annotations

import math
import mmap
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Iterator, Optional

import numpy as np
import pyarrow as pa

import conversor_qvd as cqvd
import limpieza

_BLOCK_ROWS = 1_000_000
_PART_ROWS = 4_000_000  # filas que se ordenan de una vez
_BATCH = 50_000
MAX_SHOWN = 20  # filas que se guardan de cada grupo de ejemplo

FIRST, LAST, GREATEST = "primera", "ultima", "mayor"
KEEPS = (FIRST, LAST, GREATEST)
REPEATED, OUTLIER, WRONG = "REPETIDA", "ATIPICO", "_ERROR"  # columnas que se agregan al marcar; la última, después del campo


@dataclass(frozen=True)
class RowDrop:
    """Qué filas se quitan, después de aplicar el filtro: las que no cumplen una regla, las que tienen atípicos y las repetidas."""

    duplicates: bool = False
    keys: tuple[str, ...] = ()  # campos que se tienen que repetir; ninguno: la fila completa
    keep: str = FIRST  # con cuál de las repetidas se queda
    by: str = ""  # con `GREATEST`, el campo que decide
    drop_outliers: bool = False
    outliers: tuple[str, ...] = ()
    clean: tuple[tuple[str, tuple[str, ...]], ...] = ()  # limpiezas con las que se comparan los valores
    removed: bool = False  # al revés: quedarse solo con las que se quitarían
    mark_duplicates: bool = False  # en vez de quitarlas, una columna dice cuáles sobran
    mark_outliers: bool = False
    checks: tuple[Any, ...] = ()  # reglas de calidad (`calidad.Rule`) que quitan o marcan las filas que no cumplen

    @property
    def active(self) -> Optional["RowDrop"]:
        """Solo lo que cambia la salida: dos elecciones que dan lo mismo son iguales. None si no quita ni marca nada."""
        out = replace(self, drop_outliers=self.drop_outliers and bool(self.outliers), mark_duplicates=self.mark_duplicates and not self.duplicates,
                      mark_outliers=self.mark_outliers and not self.drop_outliers and bool(self.outliers))
        repeated = out.duplicates or out.mark_duplicates
        if not repeated:
            out = replace(out, keys=(), keep=FIRST, by="")
        elif out.keep != GREATEST:
            out = replace(out, by="")
        odd = out.drop_outliers or out.mark_outliers
        if not odd:
            out = replace(out, outliers=())
        if not (repeated or odd or out.checks):
            return None
        used = set(replace(out, checks=()).fields(()))  # las reglas miran siempre los valores originales
        whole = repeated and not out.keys
        return replace(out, clean=tuple((n, ops) for n, ops in out.clean if whole or n in used))

    @property
    def only_removes(self) -> Optional["RowDrop"]:
        """Lo que quita filas, sin las marcas. None si no quita ninguna."""
        return replace(self, mark_duplicates=False, mark_outliers=False, checks=tuple(r for r in self.checks if r.action == "quitar")).active

    @property
    def search(self) -> "RowDrop":
        """Lo que hay que buscar, sin lo que se hace con lo encontrado: si es igual, no hace falta buscar otra vez."""
        out = replace(self, duplicates=True, drop_outliers=bool(self.outliers), mark_duplicates=False, mark_outliers=False).active
        return replace(out, drop_outliers=False)

    @property
    def marks(self) -> tuple[str, ...]:
        """Columnas que agrega."""
        rule = self.active
        if rule is None:
            return ()
        wrong = dict.fromkeys(check.field + WRONG for check in rule.checks if check.action == "marcar")
        return (REPEATED,) * rule.mark_duplicates + (OUTLIER,) * rule.mark_outliers + tuple(wrong)

    def fields(self, names: Iterable[str]) -> list[str]:
        """Campos que hace falta leer. `names`: los del archivo."""
        keys = (self.keys or tuple(names)) if self.duplicates or self.mark_duplicates else ()
        return list(dict.fromkeys((*keys, *filter(None, [self.by]), *self.outliers, *(r.field for r in self.checks))))


@dataclass
class Example:
    """Un grupo de filas repetidas: sus números de fila, cuál queda y cuántas son."""

    rows: list[int]
    kept: int
    size: int
    values: list[Any] = field(default_factory=list)  # lo que se repite; de la fila completa, los primeros campos


@dataclass
class Findings:
    """Qué se encontró, se quite o no."""

    total: int = 0
    filtered: int = 0  # filas que cumplen el filtro
    outliers: dict[str, int] = field(default_factory=dict)
    limits: dict[str, tuple[float, float]] = field(default_factory=dict)
    outlier_examples: dict[str, list[int]] = field(default_factory=dict)  # las primeras filas de cada campo
    outlier_rows: int = 0
    rejected: int = 0  # filas que se quitan por no cumplir una regla de calidad
    groups: int = 0  # valores que se repiten
    extra: int = 0  # filas de más
    different: Optional[int] = None  # grupos en los que las repetidas tienen otro dato distinto
    examples: list[Example] = field(default_factory=list)
    kept: int = 0
    marks: dict[str, np.ndarray] = field(default_factory=dict)  # por columna agregada, su valor en cada fila que queda
    search: Optional["Search"] = None  # si se buscó todo, para cambiar qué se hace sin volver a buscar


@dataclass
class Search:
    """Todo lo encontrado, se quite o no: qué filas tienen atípicos y cuáles sobran, contando o no las que tienen atípicos."""

    rows: Optional[np.ndarray]  # las que cumplen el filtro y no se quitan por una regla; None: todas
    size: int  # cuántas son
    odd: np.ndarray  # de a un bit por fila
    extra: dict[bool, np.ndarray]  # si antes se quitan las que tienen atípicos -> cuáles sobran
    found: dict[bool, Findings]
    wrong: dict[str, np.ndarray] = field(default_factory=dict)  # columna que se agrega -> las que no cumplen esas reglas

    def choose(self, drop: RowDrop) -> tuple[np.ndarray, Findings]:
        """Las filas que quedan con esas reglas, y lo encontrado."""
        rule = drop.active or RowDrop()
        found = self.found[rule.drop_outliers and len(self.found) > 1]
        bits = lambda packed: np.unpackbits(packed, count=self.size).view(bool)  # noqa: E731
        dtype = np.uint32 if found.total < 2**32 else np.int64
        return _chosen(rule, bits(self.odd), bits(self.extra[rule.drop_outliers and len(self.extra) > 1]), self.rows, dtype, replace(found, search=self),
                       {name: bits(packed) for name, packed in self.wrong.items()})


def _chosen(rule: RowDrop, odd: np.ndarray, extra: np.ndarray, rows: Optional[np.ndarray], dtype: Any, found: Findings,
            wrong: dict[str, np.ndarray]) -> tuple[np.ndarray, Findings]:
    keep = np.ones(len(odd), dtype=bool)
    if rule.drop_outliers:
        keep &= ~odd
    if rule.duplicates:
        keep &= ~extra
    left = np.flatnonzero(~keep if rule.removed else keep)
    found.kept = len(left)
    found.marks = {name: {**wrong, REPEATED: extra, OUTLIER: odd}[name][left] for name in rule.marks}
    return (left.astype(dtype) if rows is None else rows[left]), found


def mark_names(drop: Optional[RowDrop], taken: Iterable[str]) -> dict[str, str]:
    """Cómo se llama cada columna que se agrega; si el archivo ya tiene una con ese nombre, con un número al final."""
    used, out = {n.casefold() for n in taken}, {}
    for mark in drop.marks if drop is not None else ():
        name, n = mark, 2
        while name.casefold() in used:
            name, n = f"{mark}_{n}", n + 1
        used.add(name.casefold())
        out[mark] = name
    return out


def problem(drop: RowDrop, names: Iterable[str]) -> str:
    """Por qué no se puede aplicar ('' si se puede)."""
    have = set(names)
    missing = [n for n in drop.fields(()) if n not in have]
    if missing:
        return f"Para {'quitar' if drop.only_removes else 'marcar'} filas hace falta {', '.join(missing)}, que el archivo no tiene."
    if drop.keep not in KEEPS:
        return f"No se reconoce con cuál fila quedarse: «{drop.keep}». Las opciones son {', '.join(KEEPS)}."
    if (drop.duplicates or drop.mark_duplicates) and drop.keep == GREATEST and not drop.by:
        return "Elegí el campo cuyo mayor valor decide con qué fila quedarse."
    return ""


def describe(drop: Optional[RowDrop], values: bool = True) -> list[str]:
    """Una línea por regla. Con `values=False`, sin los valores con los que comparan las de calidad."""
    if drop is None or drop.active is None:
        return []
    drop, lines = drop.active, []
    clean = " (con los valores limpios)" if drop.clean else ""
    if drop.checks:
        import calidad

        texts = {how: "; ".join(f"{r.field} {calidad.describe(r, kind, values)}" for r in drop.checks if r.action == how for kind in [calidad.TEXTO])
                 for how in (calidad.REMOVE, calidad.MARK)}
        if texts[calidad.REMOVE]:
            lines.append(f"Sin las filas que no cumplen: {texts[calidad.REMOVE]}")
        if texts[calidad.MARK]:
            names = [m for m in drop.marks if m not in (REPEATED, OUTLIER)]
            lines.append(f"{', '.join(names)} dice{'n' if len(names) > 1 else ''} qué filas no cumplen: {texts[calidad.MARK]}")
    if drop.drop_outliers:
        lines.append(f"Sin las filas con valores atípicos en {', '.join(drop.outliers)}{clean}")
    if drop.mark_outliers:
        lines.append(f"{OUTLIER} dice qué filas tienen valores atípicos en {', '.join(drop.outliers)}{clean}")
    if drop.duplicates or drop.mark_duplicates:
        what = f"que repiten {' + '.join(drop.keys)}" if drop.keys else "iguales en todos los campos"
        which = {FIRST: "la primera", LAST: "la última", GREATEST: f"la de mayor {drop.by}"}[drop.keep]
        lines.append(f"De las filas {what}{clean}, queda {which}" if drop.duplicates
                     else f"{REPEATED} dice cuáles sobran de las filas {what}{clean}, si se deja {which}")
    if drop.removed:
        lines.append("Solo las filas quitadas")
    return lines


# ============================================================================
# Lectura por bloques
# ============================================================================


def _blocks(mm: mmap.mmap, header: cqvd.QvdHeader, rows: Optional[np.ndarray], fields: list[cqvd.QvdFieldHeader],
            check: Callable[[], None]) -> Iterator[tuple[int, int, list[np.ndarray]]]:
    """De a un bloque: qué posiciones de `rows` abarca y el índice de símbolo de cada campo (-1: nulo)."""
    size, done = header.record_byte_size, 0
    for start in range(0, header.no_of_records, _BLOCK_ROWS):
        check()
        count = min(_BLOCK_ROWS, header.no_of_records - start)
        if rows is None:
            lo, hi, wanted = start, start + count, None
        else:
            lo = done
            hi = lo + int(np.searchsorted(rows[lo : lo + count], start + count))
            done = hi
            if lo == hi:
                continue
            wanted = rows[lo:hi].astype(np.int64) - start
        if size:
            rec = np.frombuffer(mm, dtype=np.uint8, count=count * size, offset=header.record_offset + start * size).reshape(count, size)
        else:
            rec = np.empty((count, 0), dtype=np.uint8)
        if wanted is not None and hi - lo < count:
            rec = rec[wanted]
        found = []
        for fh in fields:
            ix = cqvd.unpack_field_indices(rec, fh)
            if ix.size and int(ix.max()) >= max(fh.no_of_symbols, 1):
                del rec
                raise cqvd.QvdCorruptError(f"Índice fuera de rango en '{fh.name}'.")
            found.append(np.where(ix < 0, -1, ix) if fh.no_of_symbols > 0 else np.full(hi - lo, -1, dtype=np.int64))
        del rec
        yield lo, hi, found


def _symbol_count(col: cqvd.PreparedColumn) -> int:
    return 0 if col.storage_kind == "empty" else max(0, col.header.no_of_symbols)


def _symbol_values(col: cqvd.PreparedColumn, ops: tuple[str, ...], check: Callable[[], None]) -> Iterator[Any]:
    """El valor de cada símbolo, en orden, ya limpio."""
    for start in range(0, _symbol_count(col), _BATCH):
        check()
        part = np.arange(start, min(start + _BATCH, _symbol_count(col)), dtype=np.int64)
        values = cqvd.materialize_column_chunk(col, part).to_pylist()
        yield from limpieza.clean_batch(values, ops) if ops else values


def _is_blank(value: Any) -> bool:
    return value is None or value != value or isinstance(value, str) and not value.strip()


def _empty_marks(col: cqvd.PreparedColumn, ops: tuple[str, ...], check: Callable[[], None]) -> np.ndarray:
    """Qué símbolos quedan vacíos; el último elemento es el de los nulos."""
    import filtros

    if not ops:
        return filtros.condition_marks(col, filtros.Condition(col.header.name, "empty"))
    return np.array([*map(_is_blank, _symbol_values(col, ops, check)), _is_blank(limpieza.limpiar(None, ops))], dtype=bool)


def carry_forward(
    mm: mmap.mmap, header: cqvd.QvdHeader, col: cqvd.PreparedColumn, ops: tuple[str, ...], rows: Optional[np.ndarray] = None,
    check: Callable[[], None] = lambda: None,
) -> np.ndarray:
    """El símbolo que le toca a cada fila de `rows` si las vacías toman el último dato anterior; -1 si no hay ninguno.

    Lo anterior es la fila de arriba en el QVD, aunque un filtro la deje afuera. Un valor que las otras limpiezas dejan
    vacío también se completa.
    """
    other = tuple(op for op in ops if op != limpieza.PREVIOUS)
    empty = _empty_marks(col, other, check)
    dtype = np.int32 if col.header.no_of_symbols < 2**31 else np.int64
    out = np.empty(header.no_of_records if rows is None else len(rows), dtype=dtype)
    last, done = -1, 0
    limit = header.no_of_records if rows is None else int(rows[-1]) + 1 if len(rows) else 0
    for lo, hi, (ix,) in _blocks(mm, header, None, [col.header], check):
        if lo >= limit:
            break
        spot = np.where(empty[ix], -1, np.arange(ix.size))
        np.maximum.accumulate(spot, out=spot)
        filled = np.where(spot < 0, last, ix[spot])
        last = int(filled[-1])
        if rows is None:
            out[lo:hi] = filled
        else:
            end = done + int(np.searchsorted(rows[done:], hi))
            out[done:end] = filled[rows[done:end].astype(np.int64) - lo]
            done = end
    return out


# ============================================================================
# Quitar filas
# ============================================================================


def _mixed(values: np.ndarray) -> np.ndarray:
    """Mezcla los bits de cada número (splitmix64)."""
    with np.errstate(over="ignore"):
        values = (values ^ (values >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        values = (values ^ (values >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return values ^ (values >> np.uint64(31))


def _codes(col: cqvd.PreparedColumn, ops: tuple[str, ...], check: Callable[[], None]) -> tuple[np.ndarray, int]:
    """Un número por símbolo, igual para los que valen lo mismo, y cuántos hay. El 0 es vacío; el último es el de los nulos."""
    import analisis

    if ops:
        found: dict[Any, int] = {}
        code = lambda v: 0 if _is_blank(v) else found.setdefault(v, len(found) + 1)  # noqa: E731
        codes = np.array([*map(code, _symbol_values(col, ops, check)), code(limpieza.limpiar(None, ops))], dtype=np.int64)
        return codes, len(found) + 1
    count = _symbol_count(col)
    same = analisis.same_values(col)
    codes = np.zeros(count + 1, dtype=np.int64)
    codes[:count] = (np.arange(count) if same is None else same) + 1
    codes[_empty_marks(col, (), check)] = 0
    return codes, count + 1


def _numbers(col: cqvd.PreparedColumn, ops: tuple[str, ...], check: Callable[[], None]) -> np.ndarray:
    """El valor de cada símbolo como número; NaN si está vacío. El último elemento es el de los nulos."""
    import filtros

    kind = limpieza.kind_of(limpieza.result_type(ops, col.arrow_type))
    if kind in ("texto", "logico"):
        name = col.header.name
        raise filtros.FilterError(f"{name} es de {'texto' if kind == 'texto' else 'verdadero o falso'}: hace falta un campo con números o fechas. Convertilo en Limpieza y usá los valores limpios.")
    if ops:
        values = [*_symbol_values(col, ops, check), limpieza.limpiar(None, ops)]
        array = pa.array(values, cqvd.clean_arrow_type(ops, col.arrow_type))
    else:
        array = pa.concat_arrays([cqvd.materialize_column_chunk(col, np.arange(_symbol_count(col), dtype=np.int64)),
                                  pa.nulls(1, col.arrow_type)])
    if kind == "fecha":
        array = array.cast(pa.timestamp("us")).cast(pa.int64())
    out = np.array(array.fill_null(0).to_numpy(zero_copy_only=False), dtype=np.float64)
    out[np.asarray(array.is_null())] = np.nan
    out[~np.isfinite(out)] = np.nan
    return out


def remove(
    mm: mmap.mmap, header: cqvd.QvdHeader, drop: RowDrop, rows: Optional[np.ndarray],
    column: Callable[[str], cqvd.PreparedColumn], check: Callable[[], None] = lambda: None,
    progress: Callable[[float, str], None] = lambda _f, _t: None, found: Optional[Findings] = None, examples: int = 0,
) -> np.ndarray:
    """Las filas de `rows` (None: todas) que quedan, en el mismo orden. `check` puede lanzar una excepción para cancelar.

    Con `examples` se busca todo, se quite o no, para mostrar esa cantidad de grupos antes de decidir; `found.search` permite
    cambiar después qué se hace. `found` recibe lo encontrado y las columnas que se agregan.
    """
    import analisis
    import filtros

    fields = {fh.name: fh for fh in header.fields}
    wrong = problem(drop, fields)
    if wrong:
        raise filtros.FilterError(wrong)
    look, found = examples > 0, found if found is not None else Findings()
    if not look:
        drop = drop.active or RowDrop()
    total = header.no_of_records if rows is None else len(rows)
    found.total, found.filtered = header.no_of_records, total
    dtype = np.uint32 if header.no_of_records < 2**32 else np.int64
    rejected, wrong_rows = np.empty(0, dtype=dtype), {}
    if drop.checks:
        rows, rejected, wrong_rows = _apply_checks(mm, header, drop, rows, total, dtype, column, check, lambda f: progress(f, "Comprobando las reglas"))
        found.rejected = len(rejected)
        if found.rejected:
            total = len(rows)
    whole = not drop.keys
    keys = list(drop.keys or fields) if drop.duplicates or drop.mark_duplicates or look else []
    by = drop.by if keys and drop.keep == GREATEST else ""
    needed = list(dict.fromkeys((*drop.outliers, *keys, *filter(None, [by]))))
    clean = {name: ops for name, ops in drop.clean if name in needed and not limpieza.problem(ops, column(name).arrow_type)}
    if clean:
        clean = analisis.resolve_cleaning(mm, header, clean, check)
    carried = {name: carry_forward(mm, header, column(name), ops, rows, check)
               for name, ops in clean.items() if limpieza.PREVIOUS in ops}
    odd = np.zeros(total, dtype=bool)

    def read(names: list[str]) -> Iterator[tuple[int, int, dict[str, np.ndarray]]]:
        for lo, hi, parts in _blocks(mm, header, rows, [fields[n] for n in names], check):
            yield lo, hi, {n: carried[n][lo:hi] if n in carried else ix for n, ix in zip(names, parts)}

    values: dict[str, np.ndarray] = {}
    if drop.outliers:
        progress(0.0, "Buscando valores atípicos")
        names = list(drop.outliers)
        for name in names:
            values[name] = _numbers(column(name), clean.get(name, ()), check)
            if limpieza.kind_of(limpieza.result_type(clean.get(name, ()), column(name).arrow_type)) != "numero":
                raise filtros.FilterError(f"{name} es una fecha: los valores atípicos se buscan en campos con números.")
        counts = {name: np.zeros(len(values[name]), dtype=np.int64) for name in names}
        for _lo, hi, parts in read(names):
            for name, ix in parts.items():
                counts[name] += np.bincount(np.where(ix < 0, len(values[name]) - 1, ix), minlength=len(values[name]))
            progress(0.15 * hi / total, "Buscando valores atípicos")
        bad = {}
        for name in names:
            used = (counts[name] > 0) & ~np.isnan(values[name])
            distinct, where = np.unique(values[name][used], return_inverse=True)
            times = np.bincount(where, weights=counts[name][used]).astype(np.int64) if distinct.size else []
            limits = limpieza.outlier_limits(dict(zip(distinct.tolist(), map(int, times))))
            with np.errstate(invalid="ignore"):
                bad[name] = (values[name] < limits[0]) | (values[name] > limits[1]) if limits else np.zeros(len(values[name]), dtype=bool)
            found.outliers[name] = int(counts[name][bad[name]].sum())
            if limits:
                found.limits[name] = limits
        for lo, hi, parts in read(names):
            for name, ix in parts.items():
                marks = bad[name][ix]
                odd[lo:hi] |= marks
                shown = found.outlier_examples.setdefault(name, [])
                if examples and len(shown) < 100 and marks.any():
                    spots = np.flatnonzero(marks)[: 100 - len(shown)] + lo
                    shown += (spots if rows is None else rows[spots]).tolist()
        found.outlier_rows = int(np.count_nonzero(odd))
    extra = {False: np.zeros(total, dtype=bool)}
    results = {False: found}
    if keys:
        # Un texto ya convertido a número no se convierte otra vez.
        done = {name: array for name, array in values.items() if set(limpieza.NUMBERS) & set(clean.get(name, ()))}
        numbered = _numbered(keys, by, whole, total, read, column, clean, check, progress, done)
        # Las repetidas se cuentan sobre lo que queda. Al buscar se resuelven las dos posibilidades: cuesta poco más.
        cases = [False, True] if look and found.outlier_rows else [drop.drop_outliers and not look]
        extra, results = {}, {}
        for i, without_odd in enumerate(cases):
            out = results[without_odd] = replace(found, examples=[])
            extra[without_odd] = _extra_rows(drop.keep, numbered, ~odd if without_odd else None, rows, check,
                                             lambda f, i=i: progress(0.7 + 0.25 * (i + f) / len(cases), "Buscando filas repetidas"), out, examples)
            if examples and out.groups:
                if not whole:
                    _compare_rest(mm, header, out, check)
                for name in keys[:4]:
                    col = column(name)
                    for example in out.examples:
                        example.values += _value_at(mm, header, col, example.rows[0])
        del numbered
    progress(1.0, "Quitando filas")
    if look:
        pack = np.packbits
        search = Search(rows, total, pack(odd), {k: pack(v) for k, v in extra.items()}, results, {k: pack(v) for k, v in wrong_rows.items()})
        left, final = search.choose(drop)
    else:
        case = next(iter(extra))
        left, final = _chosen(drop, odd, extra[case], rows, dtype, results[case], wrong_rows)
        if drop.removed and len(rejected):
            left = np.sort(np.concatenate([left.astype(dtype), rejected]))
            final.kept, final.marks = len(left), {}
    vars(found).update(vars(final))
    return left


def _apply_checks(mm, header, drop, rows, total, dtype, column, check, progress) -> tuple[Optional[np.ndarray], np.ndarray, dict[str, np.ndarray]]:
    """Las filas que siguen, las que se quitan por una regla y, por columna que se agrega, cuáles de las que siguen no cumplen."""
    import calidad

    fields = {fh.name: fh for fh in header.fields}
    failing = calidad.failing_values(mm, header, drop.checks, column, check, lambda f: progress(0.7 * f))
    out = np.zeros(total, dtype=bool)
    marks = {name: np.zeros(total, dtype=bool) for name in drop.marks if name not in (REPEATED, OUTLIER)}
    names = list(dict.fromkeys(rule.field for rule in failing))
    for lo, hi, parts in _blocks(mm, header, rows, [fields[n] for n in names], check) if names else ():
        read = dict(zip(names, parts))
        for rule, bad in failing.items():
            (out if rule.action == calidad.REMOVE else marks[rule.field + WRONG])[lo:hi] |= bad[read[rule.field]]
        progress(0.7 + 0.3 * hi / max(1, total))
    if not out.any():
        return rows, np.empty(0, dtype=dtype), marks
    numbers = np.arange(total, dtype=dtype) if rows is None else rows
    return numbers[~out], numbers[out].astype(dtype), {name: mark[~out] for name, mark in marks.items()}


def _numbered(keys, by, whole, total, read, column, clean, check, progress, done) -> tuple[Any, Any, Any, Any]:
    """Por fila: uno o dos números que identifican lo que se repite, si tiene algún dato y, con `by`, qué puesto ocupa."""
    progress(0.2, "Buscando filas repetidas")
    codes, sizes = {}, {}
    for i, name in enumerate(keys):
        if name in done:
            distinct, where = np.unique(done[name], return_inverse=True)  # los vacíos son NaN y van al final
            codes[name], sizes[name] = np.where(np.isnan(done[name]), 0, where + 1).astype(np.int64), len(distinct) + 1
        else:
            codes[name], sizes[name] = _codes(column(name), clean.get(name, ()), check)
        progress(0.2 + 0.3 * (i + 1) / len(keys), "Buscando filas repetidas")
    exact = math.prod(sizes.values()) < 2**63  # si no entra en un número, se usan dos mezclas de 64 bits
    first = np.zeros(total, dtype=np.uint64)
    second = None if exact else np.zeros(total, dtype=np.uint64)
    usable = None if whole else np.ones(total, dtype=bool)
    rank = None
    if by:
        numbers = _numbers(column(by), clean.get(by, ()), check)
        distinct = np.unique(numbers[~np.isnan(numbers)])
        # De mayor a menor: así el orden estable deja primero al mayor y, si empatan, al que está antes. Los vacíos, al final.
        order = np.where(np.isnan(numbers), len(distinct), len(distinct) - 1 - np.searchsorted(distinct, numbers))
        rank = np.empty(total, dtype=np.int64)
    for lo, hi, parts in read(list(dict.fromkeys((*keys, *([by] if by else []))))):
        if rank is not None:
            rank[lo:hi] = order[parts[by]]
        blank = np.ones(hi - lo, dtype=bool)
        a = np.zeros(hi - lo, dtype=np.uint64)
        b = a.copy()
        for i, name in enumerate(keys):
            code = codes[name][parts[name]]
            blank &= code == 0
            code = code.astype(np.uint64)
            if exact:
                a = a * np.uint64(sizes[name]) + code
            else:
                with np.errstate(over="ignore"):
                    a = _mixed(a + np.uint64(0x9E3779B97F4A7C15) + code)
                    b = _mixed((b ^ code) * np.uint64(0xD6E8FEB86659FD93) + np.uint64(i + 1))
        first[lo:hi] = a
        if second is not None:
            second[lo:hi] = b
        if usable is not None:
            usable[lo:hi] = ~blank  # sin ningún dato en esos campos no se puede decir que sean la misma
        progress(0.5 + 0.2 * hi / total, "Buscando filas repetidas")
    return first, second, usable, rank


def _extra_rows(keep: str, numbered, allowed: Optional[np.ndarray], rows, check, progress, found: Findings, examples: int) -> np.ndarray:
    """Cuáles sobran si de cada grupo queda una sola, y anota en `found` cuántas son. `allowed`: las que participan."""
    first, second, usable, rank = numbered
    total = len(first)
    extra = np.zeros(total, dtype=bool)
    usable = allowed if usable is None else usable if allowed is None else usable & allowed
    found.groups = found.extra = 0
    parts_count = 1
    while total / parts_count > _PART_ROWS and parts_count < 2**15:
        parts_count *= 2
    bucket = None
    if parts_count > 1:
        bucket = np.empty(total, dtype=np.uint16)
        for lo in range(0, total, _BLOCK_ROWS):
            bucket[lo : lo + _BLOCK_ROWS] = (_mixed(first[lo : lo + _BLOCK_ROWS]) & np.uint64(parts_count - 1)).astype(np.uint16)
    samples: list[tuple[int, np.ndarray, int, int]] = []
    for p in range(parts_count):
        check()
        progress(p / parts_count)
        if bucket is None:
            sel = np.arange(total) if usable is None else np.flatnonzero(usable)
        else:
            sel = np.flatnonzero(bucket == p if usable is None else usable & (bucket == p))
        if not sel.size:
            continue
        a, b = first[sel], None if second is None else second[sel]
        levels = [x for x in (None if rank is None else rank[sel], b, a) if x is not None]
        order_ = np.lexsort(levels) if len(levels) > 1 else np.argsort(a, kind="stable")
        new = np.ones(sel.size, dtype=bool)
        new[1:] = a[order_][1:] != a[order_][:-1]
        if b is not None:
            new[1:] |= b[order_][1:] != b[order_][:-1]
        starts = np.flatnonzero(new)
        lengths = np.diff(np.append(starts, sel.size))
        many = lengths > 1
        members = sel[order_]
        winners = members[starts + lengths - 1] if keep == LAST else members[starts]
        found.groups += int(np.count_nonzero(many))
        found.extra += int(sel.size - starts.size)
        if examples and many.any():
            earliest = np.minimum.reduceat(members, starts)
            spots = np.flatnonzero(many)
            spots = spots[np.argsort(earliest[spots], kind="stable")[:examples]]
            samples += [(int(earliest[g]), np.sort(members[starts[g] : starts[g] + lengths[g]])[:MAX_SHOWN], int(winners[g]), int(lengths[g]))
                        for g in spots]
        extra[sel] = True
        extra[winners] = False
    samples.sort(key=lambda s: s[0])
    number = (lambda i: int(i)) if rows is None else (lambda i: int(rows[i]))
    for _first, members, winner, size in samples[:examples]:
        shown = [number(m) for m in members]
        if number(winner) not in shown:
            shown[-1] = number(winner)
        found.examples.append(Example(shown, number(winner), size))
    return extra


def _value_at(mm, header, col: cqvd.PreparedColumn, row: int) -> list[Any]:
    size = header.record_byte_size
    rec = np.frombuffer(mm, dtype=np.uint8, count=size, offset=header.record_offset + row * size).reshape(1, size).copy()
    return cqvd.materialize_column_chunk(col, cqvd.unpack_field_indices(rec, col.header)).to_pylist()


def _compare_rest(mm, header, found: Findings, check) -> None:
    """En cuántos de los grupos de ejemplo las filas repetidas tienen otro dato distinto."""
    size = header.record_byte_size
    used = [fh for fh in header.fields if fh.no_of_symbols > 0]
    found.different = 0
    for example in found.examples:
        check()
        if not size:
            continue
        rec = np.stack([np.frombuffer(mm, dtype=np.uint8, count=size, offset=header.record_offset + row * size).copy() for row in example.rows])
        found.different += any(len(np.unique(np.maximum(cqvd.unpack_field_indices(rec, fh), -1))) > 1 for fh in used)
