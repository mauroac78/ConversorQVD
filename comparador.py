"""Compara dos versiones de un QVD por una clave: qué filas son nuevas, cuáles se eliminaron y qué valores cambiaron.

Se comparan todas las filas originales. Primero se guarda, por fila, la clave y una huella del resto: alcanza para saber
cuáles cambiaron sin retener los datos. Después se leen los valores solo de esas filas.

    res = compare(Path("VENTAS_noviembre.qvd"), Path("VENTAS_diciembre.qvd"), ["NRO_VENTA"])
    res.changes()           # primeros cambios: clave, campo, antes y después
    export(res, Path("diferencias.csv"))
"""

from __future__ import annotations

import gc
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

import duckdb
import numpy as np
import pyarrow as pa

import analisis
import consultas
import conversor_qvd as cqvd
import escritores
import excel

SAMPLE = 1000  # filas o cambios que se muestran; al exportar van todos
BLOCK = 100_000
ROW = "__fila"
DATE_FORMATS = "['%d/%m/%Y', '%d/%m/%Y %H:%M:%S', '%Y-%m-%d', '%Y-%m-%d %H:%M:%S']"
NEW, REMOVED, CHANGED, EQUAL = "nuevas", "eliminadas", "cambiadas", "iguales"
STATE_NAMES = {NEW: "Nueva", REMOVED: "Eliminada", CHANGED: "Cambiada"}

Progress = Callable[[str], None]
CompareError = consultas.QueryError


class RepeatedKey(CompareError):
    """La clave no identifica a cada fila: el resultado sería engañoso."""


@dataclass(frozen=True)
class Pair:
    """Un campo que está en las dos versiones, con el nombre de su columna en cada una."""

    name: str
    old: str
    new: str


@dataclass
class Structure:
    """Qué campos tienen en común dos archivos."""

    pairs: list[Pair]
    only_old: list[str]
    only_new: list[str]
    keys: list[str]  # campos que no se repiten en ninguna de las dos versiones

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.pairs]


def structure(old: consultas.Table, new: consultas.Table) -> Structure:
    """Campos en común, por nombre. Solo mira las cabeceras.

    De un campo con número y texto se compara el texto, que es lo que se ve; si en la otra versión es solo un número, los
    números.
    """
    def columns(table: consultas.Table) -> dict[str, tuple[str, Optional[str]]]:
        numbers = {c.source: c.name for c in table.columns if c.number}
        return {c.source: (c.name, numbers.get(c.source)) for c in table.columns if not c.number}

    a, b = columns(old), columns(new)
    kinds = {t.name: {c.source: c.type for c in t.columns if not c.number} for t in (old, new)}
    pairs = []
    for name in (f.name for f in new.header.fields):
        if name not in a:
            continue
        (text_a, number_a), (text_b, number_b) = a[name], b[name]
        if number_a and not number_b and kinds[new.name][name] != "string":
            text_a = number_a
        elif number_b and not number_a and kinds[old.name][name] != "string":
            text_b = number_b
        pairs.append(Pair(name, text_a, text_b))
    likely = {c for (_t, c), key in consultas.guess_keys([new]).items() if key.kind == "PK"}
    keys = [p.name for p in pairs if p.old == a[p.name][0] and p.new in likely and old.unique(p.name)]
    return Structure(pairs, [n for n in a if n not in b], [n for n in b if n not in a], keys)


def likeness(a: consultas.Table, b: consultas.Table) -> float:
    """Qué parte de los campos comparten, de 0 a 1."""
    mine, other = ({f.name for f in t.header.fields} for t in (a, b))
    return len(mine & other) / max(1, len(mine | other))


@dataclass
class Comparison:
    """Resultado. Las filas se guardan por su número en cada archivo; los valores, solo los de la muestra."""

    old: Path
    new: Path
    old_rows: int
    new_rows: int
    key: list[Pair]
    fields: list[Pair]
    retyped: list[str]  # campos que cambiaron de tipo
    added: np.ndarray = field(default_factory=lambda: np.empty(0, np.int64))
    removed: np.ndarray = field(default_factory=lambda: np.empty(0, np.int64))
    changed_old: np.ndarray = field(default_factory=lambda: np.empty(0, np.int64))
    changed_new: np.ndarray = field(default_factory=lambda: np.empty(0, np.int64))
    marks: np.ndarray = field(default_factory=lambda: np.empty((0, 0), bool))  # qué campos cambiaron en cada fila
    notices: list[str] = field(default_factory=list)
    seconds: float = 0.0
    _old_values: dict[int, tuple] = field(default_factory=dict)
    _new_values: dict[int, tuple] = field(default_factory=dict)

    @property
    def counts(self) -> dict[str, int]:
        changed = len(self.changed_new)
        return {NEW: len(self.added), REMOVED: len(self.removed), CHANGED: changed,
                EQUAL: self.new_rows - len(self.added) - changed}

    @property
    def columns(self) -> list[Pair]:
        return self.key + self.fields

    def by_field(self) -> list[tuple[str, int]]:
        """Campos que cambiaron y en cuántas filas, del que más al que menos."""
        found = [(p.name, int(n)) for p, n in zip(self.fields, self.marks.sum(axis=0)) if n]
        return sorted(found, key=lambda x: -x[1])

    def _rows_of(self, name: str) -> np.ndarray:
        """Posiciones, entre las filas cambiadas, donde cambió ese campo ("": cualquiera)."""
        if not name:
            return np.arange(len(self.changed_new))
        return np.flatnonzero(self.marks[:, [p.name for p in self.fields].index(name)])

    def changes(self, name: str = "") -> list[tuple]:
        """Primeros cambios: los valores de la clave, el campo, antes y después."""
        k, found = len(self.key), []
        for at in self._rows_of(name)[:SAMPLE]:
            before, after = self._old_values[int(self.changed_old[at])], self._new_values[int(self.changed_new[at])]
            for i, pair in enumerate(self.fields):
                if self.marks[at, i] and name in ("", pair.name):
                    found.append((*after[:k], pair.name, before[k + i], after[k + i]))
        return found[:SAMPLE]

    def rows(self, state: str) -> list[tuple]:
        """Primeras filas nuevas o eliminadas, con la clave y los campos comparados."""
        values, rows = (self._new_values, self.added) if state == NEW else (self._old_values, self.removed)
        return [values[int(r)] for r in rows[:SAMPLE]]


class _Side:
    """Una de las dos versiones, abierta."""

    def __init__(self, table: consultas.Table, columns: list[str], check: Callable[[], None], progress: Progress) -> None:
        self.columns = columns
        self.source = consultas._Source(table, set(columns), check, progress)
        self._check = check
        self.types = {f.name: f.type for f in self.source.schema}

    def batches(self, rows: Optional[np.ndarray] = None) -> Iterator[pa.RecordBatch]:
        """Las filas pedidas, en ese orden, con las columnas en el orden de `columns`."""
        s = self.source
        size = consultas.lector.choose_chunk_rows(s.reader.columns, consultas.CHUNK_MB)
        for batch in s.reader.batches(rows, chunk_rows=size, schema=s.schema, derive=s._derive):
            self._check()
            yield batch.select(self.columns)

    def numbered(self, rows: Optional[np.ndarray], progress: Progress = lambda _t: None) -> pa.RecordBatchReader:
        """Lo mismo para DuckDB, con la posición de cada fila y las columnas llamadas c0, c1…"""
        schema = pa.schema([pa.field(ROW, pa.int64())] + [pa.field(f"c{i}", self.types[c]) for i, c in enumerate(self.columns)])
        total = self.source.rows if rows is None else len(rows)

        def read() -> Iterator[pa.RecordBatch]:
            done = 0
            for batch in self.batches(rows):
                at = pa.array(np.arange(done, done + batch.num_rows, dtype=np.int64))
                yield pa.RecordBatch.from_arrays([at, *batch.columns], schema=schema)
                done += batch.num_rows
                progress(f"Leyendo {self.source.table.path.name}: {cqvd.format_number(done)} de {cqvd.format_number(total)} filas")

        return pa.RecordBatchReader.from_batches(schema, read())

    def values(self, rows: np.ndarray) -> dict[int, tuple]:
        if not len(rows):
            return {}
        found: list[tuple] = []
        for batch in self.batches(rows):
            found.extend(zip(*(c.to_pylist() for c in batch.columns)))
        return dict(zip((int(r) for r in rows), found))


def _family(kind: pa.DataType) -> str:
    if pa.types.is_integer(kind) or pa.types.is_floating(kind):
        return "numero"
    return "fecha" if pa.types.is_date(kind) or pa.types.is_timestamp(kind) else str(kind)


def _expressions(a: pa.DataType, b: pa.DataType, i: int, key: bool) -> tuple[str, str, bool]:
    """Cómo comparar una columna que puede tener otro tipo en cada versión, y si hubo que pasarla a texto.

    Fuera de la clave, un texto que se lee como el número o la fecha de la otra versión es el mismo valor: «5,50» y 5.5.
    """
    column = f"c{i}"
    if a == b:
        return column, column, False
    kinds = {_family(a), _family(b)}
    if len(kinds) == 1 and kinds <= {"numero", "fecha"}:
        common = "DOUBLE" if kinds == {"numero"} else "TIMESTAMP"
        return f"{column}::{common}", f"{column}::{common}", False

    def number(x: str) -> str:  # 5.0 y el texto «5» son lo mismo
        return f"CASE WHEN {x} = trunc({x}) AND abs({x}) < 1e15 THEN {x}::BIGINT::VARCHAR ELSE {x}::VARCHAR END"

    def text(kind: pa.DataType) -> str:
        if _family(kind) == "numero":
            return number(f"{column}::DOUBLE")
        if _family(kind) == "fecha":
            return f"{column}::TIMESTAMP::VARCHAR"
        if not key and "numero" in kinds:
            parsed = f"TRY_CAST(replace({column}, ',', '.') AS DOUBLE)"
            return f"coalesce({number(parsed)}, {column})"
        if not key and "fecha" in kinds:
            return f"coalesce(try_strptime({column}, {DATE_FORMATS})::VARCHAR, {column})"
        return f"{column}::VARCHAR"

    # Una columna sin ningún valor no tiene un tipo propio: no es un cambio.
    return text(a), text(b), not (pa.types.is_null(a) or pa.types.is_null(b))


def _pick(pairs: list[Pair], names: list[str]) -> list[Pair]:
    by_name = {p.name: p for p in pairs}
    missing = [n for n in names if n not in by_name]
    if missing:
        raise CompareError(f"No está en las dos versiones: {', '.join(missing)}.")
    return [by_name[n] for n in names]


@contextmanager
def _opened(tables: list[consultas.Table], columns: list[Pair], check: Callable[[], None], progress: Progress) -> Iterator[tuple[_Side, _Side]]:
    sides: list[_Side] = []
    try:
        for table, names in zip(tables, ([p.old for p in columns], [p.new for p in columns])):
            sides.append(_Side(table, names, check, progress))
        yield sides[0], sides[1]
    finally:
        gc.collect()
        for side in sides:
            side.source.close()


def _checker(cancel: threading.Event) -> Callable[[], None]:
    def check() -> None:
        if cancel.is_set():
            raise cqvd.ConversionCancelledError("Comparación cancelada.")

    return check


def compare(
    old: Path, new: Path, key: list[str], fields: Optional[list[str]] = None, cancel: Optional[threading.Event] = None,
    progress: Optional[Progress] = None,
) -> Comparison:
    """`key`: campos que identifican a cada fila. `fields`: cuáles comparar (None: todos los que están en los dos)."""
    start, cancel = time.perf_counter(), cancel or threading.Event()
    progress, check = progress or (lambda _t: None), _checker(cancel)
    tables = consultas.make_tables([old, new])
    shape = structure(*tables)
    if not key:
        raise CompareError("Elegí al menos un campo como clave.")
    keys = _pick(shape.pairs, list(dict.fromkeys(key)))
    wanted = shape.names if fields is None else fields
    compared = _pick(shape.pairs, [n for n in wanted if n not in key])
    columns, k = keys + compared, len(keys)
    try:
        with _opened(tables, columns, check, progress) as (a, b), consultas._sandbox() as con:
            with cqvd._interrupt_on_cancel(con, cancel):
                how = [_expressions(a.types[p.old], b.types[p.new], i, i < k) for i, p in enumerate(columns)]
                res = Comparison(tables[0].path, tables[1].path, tables[0].rows, tables[1].rows, keys, compared,
                                 [p.name for p, h in zip(columns, how) if h[2] and a.source.rows and b.source.rows])
                for name, side, which in (("a", a, 0), ("b", b, 1)):
                    parts = [f"{h[which]} AS k{i}" for i, h in enumerate(how[:k])]
                    # Cada campo lleva su número: así, dos valores intercambiados no dan la misma huella.
                    marks = ", ".join(f"{i}, {h[which]}" for i, h in enumerate(how[k:]))
                    con.register("origen", side.numbered(None, progress))
                    con.execute(f"CREATE TEMP TABLE {name} AS SELECT {ROW}, {', '.join(parts)}, "
                                f"{f'hash({marks})' if marks else '0'} AS h FROM origen")
                    con.unregister("origen")
                    progress(f"Revisando la clave en {side.source.table.path.name}…")
                    _reject_repeated(con, name, side.source.table.path.name, keys)
                progress("Buscando diferencias…")
                same = " AND ".join(f"a.k{i} IS NOT DISTINCT FROM b.k{i}" for i in range(k))
                con.execute(f"CREATE TEMP TABLE d AS SELECT a.{ROW} AS fa, b.{ROW} AS fb FROM a FULL JOIN b ON {same} "
                            f"WHERE a.{ROW} IS NULL OR b.{ROW} IS NULL OR a.h <> b.h")
                get = lambda sql: [np.asarray(v, np.int64) for v in con.execute(sql).fetchnumpy().values()]  # noqa: E731
                res.added, = get("SELECT fb FROM d WHERE fa IS NULL ORDER BY 1")
                res.removed, = get("SELECT fa FROM d WHERE fb IS NULL ORDER BY 1")
                fa, fb = get("SELECT fa, fb FROM d WHERE fa IS NOT NULL AND fb IS NOT NULL ORDER BY fb")
                con.execute("DROP TABLE a; DROP TABLE b; DROP TABLE d")
                found = [np.empty((0, len(compared)), bool)]
                tests = ", ".join(f"({_prefixed(x, i, 'a')}) IS DISTINCT FROM ({_prefixed(y, i, 'b')}) AS m{i}" for i, (x, y, _t) in enumerate(how) if i >= k)
                for at in range(0, len(fa), BLOCK):
                    check()
                    progress(f"Comparando valores: {cqvd.format_number(at)} de {cqvd.format_number(len(fa))} filas con cambios")
                    con.register("x", a.numbered(fa[at:at + BLOCK]))
                    con.register("y", b.numbered(fb[at:at + BLOCK]))
                    got = con.execute(f"SELECT {tests} FROM x a JOIN y b USING ({ROW}) ORDER BY {ROW}").fetchnumpy()
                    found.append(np.column_stack([np.asarray(v, bool) for v in got.values()]))
                    con.unregister("x")
                    con.unregister("y")
                marks = np.concatenate(found)
                real = marks.any(axis=1)  # la huella puede distinguir valores que son iguales, como 0 y -0
                res.changed_old, res.changed_new, res.marks = fa[real], fb[real], marks[real]
            progress("Preparando la muestra…")
            shown = [res._rows_of("")[:SAMPLE]] + [res._rows_of(name)[:SAMPLE] for name, _n in res.by_field()]
            sample = np.unique(np.concatenate(shown))
            res._old_values = a.values(np.concatenate([res.changed_old[sample], res.removed[:SAMPLE]]))
            res._new_values = b.values(np.concatenate([res.changed_new[sample], res.added[:SAMPLE]]))
            res.notices = consultas._type_notices([a.source]) + consultas._type_notices([b.source])
    except (duckdb.Error, pa.ArrowException, MemoryError) as exc:
        if cancel.is_set():
            raise cqvd.ConversionCancelledError("Comparación cancelada.") from None
        raise CompareError(consultas.explain_error(exc)) from exc
    if res.retyped:
        res.notices.insert(0, f"Cambió el tipo de {', '.join(res.retyped)}: se compararon los valores, no el formato.")
    res.seconds = time.perf_counter() - start
    return res


def _prefixed(expression: str, i: int, side: str) -> str:
    return expression.replace(f"c{i}", f"{side}.c{i}")


def _reject_repeated(con: duckdb.DuckDBPyConnection, table: str, name: str, keys: list[Pair]) -> None:
    columns = ", ".join(f"k{i}" for i in range(len(keys)))
    groups = f"(SELECT {columns}, count(*) AS n FROM {table} GROUP BY {columns} HAVING n > 1)"
    many, rows = con.execute(f"SELECT count(*), coalesce(sum(n), 0) FROM {groups}").fetchall()[0]
    if not many:
        return
    *values, times = con.execute(f"SELECT * FROM {groups} ORDER BY n DESC, {columns} LIMIT 1").fetchall()[0]
    example = ", ".join(f"{p.name} = {'vacío' if v is None else analisis.format_value(v, thousands=False)}" for p, v in zip(keys, values))
    what = keys[0].name if len(keys) == 1 else "La combinación de " + ", ".join(p.name for p in keys)
    raise RepeatedKey(
        f"{what} no identifica a cada fila: en {name}, {cqvd.format_number(rows)} filas comparten su valor con otra. Por ejemplo, "
        f"{example} aparece {cqvd.format_number(times)} veces. Agregá otro campo a la clave."
    )


# ----------------------------------------------------------------------------
# Exportar
# ----------------------------------------------------------------------------


def export(
    res: Comparison, path: Path, whole_rows: bool = False, cancel: Optional[threading.Event] = None,
    progress: Optional[Progress] = None, compression: str = "zstd", csv_sep: str = ";", csv_quoting: str = "needed",
    csv_extras: Iterable[str] = (),
) -> consultas.Exported:
    """Guarda todas las diferencias.

    Por defecto, un renglón por valor que cambió, como en la pantalla, y uno por fila nueva o eliminada. Con `whole_rows`,
    un renglón por fila, con cada campo antes y después.
    """
    start, cancel = time.perf_counter(), cancel or threading.Event()
    progress, check = progress or (lambda _t: None), _checker(cancel)
    kind, csv_compression = consultas.output_kind(path)
    if kind == "duckdb":
        raise CompareError("Las diferencias se guardan en Parquet, CSV o Excel.")
    tables = consultas.make_tables([res.old, res.new])
    if [t.rows for t in tables] != [res.old_rows, res.new_rows]:
        raise CompareError("Uno de los archivos cambió desde que se comparó. Volvé a comparar.")
    with consultas._replacing(path, tables) as partial, _opened(tables, res.columns, check, progress) as (a, b):
        schema = _export_schema(res, a, b, whole_rows)
        inner = path.name[: -len(".zip")] + ".csv" if csv_compression == "zip" else path.name
        writer = escritores.open_writer(partial, schema, kind, compression, inner, csv_sep, csv_compression, csv_quoting,
                                        zip_threads=cqvd.plan_parallelism().zip_threads, csv_extras=csv_extras)
        total = len(res.changed_new) + len(res.added) + len(res.removed)

        def batches() -> Iterator[pa.RecordBatch]:
            done = 0
            for state, old_rows, new_rows in ((CHANGED, res.changed_old, res.changed_new), (NEW, None, res.added), (REMOVED, res.removed, None)):
                size = len(new_rows if old_rows is None else old_rows)
                for at in range(0, size, BLOCK):
                    check()
                    part = slice(at, at + BLOCK)
                    before, after = (None if r is None else pa.Table.from_batches(side.batches(r[part]))
                                     for side, r in ((a, old_rows), (b, new_rows)))
                    marks = res.marks[part] if state == CHANGED else None
                    batch = (_whole if whole_rows else _listed)(res, state, before, after, marks, schema)
                    yield from batch.to_batches()
                    done += min(BLOCK, size - at)
                    progress(f"Guardando {path.name}: {cqvd.format_number(done)} de {cqvd.format_number(total)} filas con diferencias")

        rows = consultas.write_batches(writer, batches())
    notices = excel.describe_changes(writer.changes) if kind == "xlsx" else []
    return consultas.Exported(path, rows, len(schema), path.stat().st_size, time.perf_counter() - start, notices, [], [])


def _export_schema(res: Comparison, a: _Side, b: _Side, whole_rows: bool) -> pa.Schema:
    taken: set[str] = set()
    name = lambda text: consultas._unique(text, taken)  # noqa: E731
    fields = [pa.field(name("ESTADO"), pa.string())]
    for p in res.key:
        same = a.types[p.old] == b.types[p.new]
        fields.append(pa.field(name(p.name), b.types[p.new] if same else pa.string()))
    if not whole_rows:
        return pa.schema(fields + [pa.field(name(n), pa.string()) for n in ("CAMPO", "ANTES", "DESPUES")])
    fields.append(pa.field(name("CAMPOS_CAMBIADOS"), pa.string()))
    for p in res.fields:
        fields += [pa.field(name(f"{p.name}_ANTES"), a.types[p.old]), pa.field(name(f"{p.name}_DESPUES"), b.types[p.new])]
    return pa.schema(fields)


def _text(value: Any) -> Optional[str]:
    return None if value is None else analisis.format_value(value, thousands=False)


def _key_columns(res: Comparison, table: pa.Table, schema: pa.Schema) -> list[pa.ChunkedArray]:
    """Las columnas de la clave; si cambiaron de tipo entre versiones, como texto."""
    columns = []
    for i in range(len(res.key)):
        values, kind = table.column(i), schema.field(1 + i).type
        columns.append(values if values.type == kind else pa.chunked_array([pa.array([_text(v) for v in values.to_pylist()], kind)]))
    return columns


def _whole(res: Comparison, state: str, before: Optional[pa.Table], after: Optional[pa.Table], marks: Optional[np.ndarray], schema: pa.Schema) -> pa.Table:
    source = after if after is not None else before
    n, k = source.num_rows, len(res.key)
    names = np.array([p.name for p in res.fields], dtype=object)
    changed = [None] * n if marks is None else [", ".join(names[m]) for m in marks]
    columns = [pa.array([STATE_NAMES[state]] * n, pa.string()), *_key_columns(res, source, schema), pa.array(changed, pa.string())]
    for i in range(len(res.fields)):
        for table in (before, after):
            kind = schema.field(len(columns)).type
            columns.append(table.column(k + i) if table is not None else pa.nulls(n, kind))
    return pa.Table.from_arrays(columns, schema=schema)


def _listed(res: Comparison, state: str, before: Optional[pa.Table], after: Optional[pa.Table], marks: Optional[np.ndarray], schema: pa.Schema) -> pa.Table:
    source = after if after is not None else before
    k = len(res.key)
    if marks is None:
        n, empty = source.num_rows, pa.nulls(source.num_rows, pa.string())
        return pa.Table.from_arrays([pa.array([STATE_NAMES[state]] * n, pa.string()), *_key_columns(res, source, schema), empty, empty, empty], schema=schema)
    at, which = np.nonzero(marks)  # por fila y, en cada una, por campo
    olds, news = ([t.column(k + i).to_pylist() if marks[:, i].any() else [] for i in range(len(res.fields))] for t in (before, after))
    taken = pa.array(at)
    return pa.Table.from_arrays([
        pa.array([STATE_NAMES[state]] * len(at), pa.string()), *(c.take(taken) for c in _key_columns(res, source, schema)),
        pa.array([res.fields[i].name for i in which], pa.string()),
        pa.array([_text(olds[i][r]) for r, i in zip(at, which)], pa.string()),
        pa.array([_text(news[i][r]) for r, i in zip(at, which)], pa.string()),
    ], schema=schema)
