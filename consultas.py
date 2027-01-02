"""Consultas SQL sobre uno o varios QVD, sin convertirlos antes.

Cada QVD es una tabla. Solo se abren los archivos y los campos que la consulta usa, y se leen por lotes. DuckDB resuelve
la consulta sin acceso a otros archivos y, si le falta memoria, usa una carpeta temporal propia que se borra al terminar.

    tablas = make_tables([Path("VENTAS.qvd"), Path("CLIENTES.qvd")])
    vista = preview(tablas, "SELECT CLIENTE, count(*) FROM VENTAS GROUP BY ALL")
    export(tablas, "SELECT * FROM VENTAS JOIN CLIENTES USING (CLIENTE)", Path("cruce.parquet"))
"""

from __future__ import annotations

import ctypes
import gc
import json
import re
import shutil
import sys
import tempfile
import threading
import time
import weakref
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from itertools import chain, combinations
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

import conversor_qvd as cqvd
import corrector
import escritores
import excel
import filtros
import lector
import terminal

PREVIEW_ROWS = 1000
CHUNK_MB = 32  # lotes más chicos que al convertir: DuckDB retiene varios a la vez
RESULT_TABLE = "RESULTADO"
CSV_SUFFIXES = {".csv": "none", ".zip": "zip", ".csv.gz": "gzip", ".csv.zst": "zstd"}
MIN_FREE = 2**30  # lugar que siempre queda libre al reservar un resultado
_CHANGING_WORDS = frozenset((
    "current_date", "current_time", "current_timestamp", "localtime", "localtimestamp", "tablesample", "limit", "fetch", "offset",
))
_CHANGING_TEXTS = frozenset(("'now'", "'today'", "'yesterday'", "'tomorrow'"))
_SAFE_NAME = re.compile(r"[^\W\d]\w*\Z")

Progress = Callable[[str], None]


class QueryError(ValueError):
    """La consulta no se puede resolver; el mensaje explica por qué. `problem`: dónde está el error y cómo corregirlo."""

    def __init__(self, message: str, problem: Optional[corrector.Problem] = None) -> None:
        super().__init__(message)
        self.problem = problem


# ----------------------------------------------------------------------------
# Tablas y campos
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    """Columna de una tabla: un campo del QVD o, si `number`, el número de un campo que guarda número y texto."""

    name: str
    source: str
    number: bool = False
    type: str = "string"  # probable, según el comienzo del campo; el del resultado es exacto


@dataclass
class Table:
    name: str
    path: Path
    header: lector.QvdHeader
    columns: list[Column]
    row_filter: Optional[filtros.RowFilter] = None  # filas que ven las consultas (None: todas)

    @property
    def rows(self) -> int:
        return self.header.no_of_records

    def symbols(self, source: str) -> int:
        return next(f.no_of_symbols for f in self.header.fields if f.name == source)

    def unique(self, source: str) -> bool:
        """Si el campo parece no repetirse ni tener vacíos: hay al menos un valor distinto por fila."""
        return self.rows > 0 and self.symbols(source) >= self.rows


def _unique(name: str, taken: set[str], suffix: str = "") -> str:
    """SQL no distingue mayúsculas: dos nombres que solo difieren en eso necesitan un sufijo, que es `suffix` o un número."""
    if suffix and name.casefold() in taken:
        name = f"{name}_{suffix}"
    base, n = name, 2
    while name.casefold() in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name.casefold())
    return name


def table_name(path: Path) -> str:
    name = re.sub(r"\W+", "_", path.stem).strip("_") or "TABLA"
    return f"T_{name}" if name[0].isdigit() else name


def table_names(paths: Iterable[Path], suffix: str = "", taken: Optional[set[str]] = None) -> list[str]:
    """Los nombres que `make_tables` les da a esos archivos. `taken`: los que ya están en uso; se completa con estos."""
    taken = set() if taken is None else taken
    return [_unique(table_name(p) + suffix, taken) for p in paths]


def make_tables(
    sources: Iterable[Path | lector.QvdHeader], row_filters: Optional[dict[Path, filtros.RowFilter]] = None
) -> list[Table]:
    """Una tabla por QVD, con nombres que no se repiten. Lee solo las cabeceras."""
    row_filters = row_filters or {}
    tables, taken = [], set()
    for source in sources:
        header = source if isinstance(source, lector.QvdHeader) else lector.parse_qvd_header(source)
        names: set[str] = set()
        duals, types = lector.find_dual_fields(header), lector.guess_types(header)
        columns = [
            Column(_unique(f.name, names), f.name, type="string" if f.name in duals else types[f.name]) for f in header.fields
        ]
        for col in list(columns):
            extra = f"{col.name}{cqvd.NUMBER_SUFFIX}"
            if col.source in duals and extra.casefold() not in names:
                names.add(extra.casefold())
                columns.insert(columns.index(col) + 1, Column(extra, col.source, number=True, type="double"))
        tables.append(Table(_unique(table_name(header.path), taken), header.path, header, columns, row_filters.get(header.path)))
    return tables


@lru_cache(maxsize=1)
def _keywords() -> frozenset[str]:
    con = duckdb.connect()
    try:
        found = con.execute("SELECT keyword_name FROM duckdb_keywords() WHERE keyword_category <> 'unreserved'").fetchall()
    finally:
        con.close()
    return frozenset(k.casefold() for (k,) in found)


def ident(name: str) -> str:
    """Nombre listo para usar en SQL: con comillas solo si las necesita."""
    if _SAFE_NAME.match(name) and name.casefold() not in _keywords():
        return name
    return '"' + name.replace('"', '""') + '"'


# ----------------------------------------------------------------------------
# Qué archivos y campos usa la consulta
# ----------------------------------------------------------------------------

_FROM_TYPES = {"BASE_TABLE", "SUBQUERY", "JOIN", "EMPTY", "EXPRESSION_LIST", "TABLE_FUNCTION", "CTE"}


class _Usage:
    """Recorre el árbol de la consulta. Ante la duda incluye de más: un campo de más solo cuesta tiempo."""

    def __init__(self, tree: Any) -> None:
        self.tables: dict[str, set[str]] = {}  # tabla -> alias
        self.names: set[str] = set()
        self.alone: set[str] = set()  # nombres escritos sin tabla
        self.whole: set[str] = set()  # tablas de las que hacen falta todos los campos
        self.stars: set[str] = set()  # «alias.*»
        self._walk(tree, [])

    def _walk(self, node: Any, scope: list[str]) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk(item, scope)
            return
        if not isinstance(node, dict):
            return
        kind = node.get("type")
        if kind == "SELECT_NODE":
            scope = []
            self._from(node.get("from_table"), scope)
        elif kind == "BASE_TABLE":
            name = node.get("table_name", "").casefold()
            aliases = self.tables.setdefault(name, set())
            aliases.update({name, (node.get("alias") or name).casefold()})
            if node.get("column_name_alias"):
                self.whole.add(name)  # «FROM T AS t(a, b)» nombra los campos por su posición
        elif kind == "STAR":
            relation = (node.get("relation_name") or "").casefold()
            if relation:
                self.stars.add(relation)
            else:
                self.whole.update(scope)
        elif kind == "POSITIONAL_REFERENCE":
            self.whole.update(scope)
        elif kind == "COLUMN_REF":
            parts = [str(n).casefold() for n in node.get("column_names", ())]
            self.names.update(parts)
            if len(parts) == 1:
                self.alone.add(parts[0])
        elif kind == "JOIN":
            self.names.update(str(n).casefold() for n in node.get("using_columns") or ())
            if node.get("ref_type") == "NATURAL":
                self.whole.update(scope)
        for value in node.values():
            if isinstance(value, (dict, list)):
                self._walk(value, scope)

    def _from(self, node: Any, scope: list[str]) -> None:
        """Tablas nombradas directamente en este FROM; las subconsultas tienen el suyo."""
        if not isinstance(node, dict):
            return
        kind = node.get("type")
        if kind == "BASE_TABLE":
            scope.append(node.get("table_name", "").casefold())
        elif kind == "JOIN":
            self._from(node.get("left"), scope)
            self._from(node.get("right"), scope)
        elif kind not in _FROM_TYPES:  # PIVOT y otros: puede usar cualquier campo
            for value in node.values():
                self._from(value, scope)
            self.whole.update(scope)

    def columns(self, table: Table) -> Optional[set[str]]:
        """Columnas que hacen falta de la tabla, o None si la consulta no la usa."""
        aliases = self.tables.get(table.name.casefold())
        if aliases is None:
            return None
        # Nombrar la tabla donde va un campo («SELECT v FROM VENTAS v») pide la fila completa.
        if table.name.casefold() in self.whole or aliases & (self.stars | self.alone):
            return {c.name for c in table.columns}
        return {c.name for c in table.columns if c.name.casefold() in self.names}


def _statement(con: duckdb.DuckDBPyConnection, sql: str) -> str:
    """Comprueba que sea una sola consulta de lectura."""
    found = con.extract_statements(sql)
    if not found:
        raise QueryError("Escribí una consulta. Con «Ejemplos» podés empezar por una ya armada.")
    if len(found) > 1:
        raise QueryError("Escribí una sola consulta por vez.")
    if found[0].type != duckdb.StatementType.SELECT:
        raise QueryError("Solo se admiten consultas de lectura, que empiezan con SELECT, WITH o FROM.")
    return found[0].query


def _mentioned(tables: list[Table], sql: str) -> list[Table]:
    words = {w.casefold() for w in re.findall(r"\w+", sql)}
    return [t for t in tables if t.name.casefold() in words]


def _tree(con: duckdb.DuckDBPyConnection, sql: str) -> Any:
    return json.loads(con.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchall()[0][0])


def plan(con: duckdb.DuckDBPyConnection, tables: list[Table], sql: str) -> dict[str, set[str]]:
    """Por cada tabla que usa la consulta, las columnas que hay que leer."""
    tree = _tree(con, sql)
    if tree.get("error"):  # DESCRIBE, SUMMARIZE y otras formas que DuckDB no describe
        return {t.name: {c.name for c in t.columns} for t in _mentioned(tables, sql)}
    usage = _Usage(tree)
    found = {}
    for t in tables:
        columns = usage.columns(t)
        if columns is not None:
            found[t.name] = columns
    return found


def _origins(tree: Any, tables: list[Table]) -> list[tuple[str, str]]:
    """Nombre y tabla de cada columna del resultado, en orden; la tabla es '' si es un cálculo. [] si no se puede saber."""
    fields = {t.name.casefold(): (t.name, [c.name for c in t.columns]) for t in tables}
    sources: list[tuple[str, str, list[str]]] = []  # alias, tabla y columnas
    merged: dict[str, set[str]] = {}  # por alias, las de USING, que con «*» ya salieron de la primera tabla

    def add(part: dict[str, Any], defined: set[str]) -> None:
        if part["type"] == "JOIN" and part.get("ref_type") != "NATURAL":
            add(part["left"], defined)
            first = len(sources)
            add(part["right"], defined)
            for alias, _name, _names in sources[first:]:
                merged.setdefault(alias, set()).update(str(c).casefold() for c in part.get("using_columns") or ())
            return
        if part["type"] != "BASE_TABLE" or part["table_name"].casefold() in defined or part.get("column_name_alias"):
            raise LookupError
        name, names = fields[part["table_name"].casefold()]
        sources.append(((part.get("alias") or name).casefold(), name, names))

    def label(alias: str) -> str:
        name = next((n for a, n, _names in sources if a == alias), "")
        # La misma tabla dos veces se distingue por el alias.
        return alias if sum(n == name for _a, n, _names in sources) > 1 else name

    try:
        node = tree["statements"][0]["node"]
        add(node["from_table"], {str(entry["key"]).casefold() for entry in (node.get("cte_map") or {}).get("map", ())})
        out: list[tuple[str, str]] = []
        for item in node["select_list"]:
            if item["type"] != "STAR":
                parts = item.get("column_names") or [""]
                out.append((item.get("alias") or parts[-1], label(parts[0].casefold()) if len(parts) == 2 else ""))
                continue
            if item.get("columns") or item.get("expr") or item.get("rename_list"):
                return []
            wanted = (item.get("relation_name") or "").casefold()
            skip = {("", str(n).casefold()) for n in item.get("exclude_list") or ()}
            skip |= {(n.get("table", "").casefold(), n["column"].casefold()) for n in item.get("qualified_exclude_list") or ()}
            for alias, _name, names in sources:
                if wanted in ("", alias):
                    gone = {c for t, c in skip if t in ("", alias)} | (set() if wanted else merged.get(alias, set()))
                    out += [(n, label(alias)) for n in names if n.casefold() not in gone]
        return out
    except (LookupError, TypeError, AttributeError):
        return []


# ----------------------------------------------------------------------------
# Lectura
# ----------------------------------------------------------------------------


class _Source:
    """QVD abierto como tabla. DuckDB pide un lector nuevo en cada lectura.

    Con un lector de un solo uso, una consulta que usa dos veces la misma tabla recibiría la segunda vacía y daría un
    resultado incompleto sin ningún error.
    """

    def __init__(
        self, table: Table, wanted: set[str], check: Callable[[], None], progress: Progress,
        matched: Optional[np.ndarray] = None,
    ) -> None:
        self.table, self._check, self._progress = table, check, progress
        self._matched = matched  # números de las filas que cumplen el filtro (None: todas)
        self.rows = table.rows if matched is None else len(matched)
        chosen = [c for c in table.columns if c.name in wanted]
        if not chosen and table.columns:  # «count(*)» no nombra campos: alcanza con el más liviano
            size = {f.name: f.length for f in table.header.fields}
            chosen = [min((c for c in table.columns if not c.number), key=lambda c: size[c.source])]

        def on_field(i: int, total: int, name: str) -> None:
            check()
            progress(f"Preparando {table.name}: campo {i + 1} de {total} ({name})")

        self.reader = lector.QvdReader(table.path, {c.source for c in chosen}, table.header, on_field, check)
        self._numbers: dict[str, lector.PreparedColumn] = {}
        self._emit: dict[str, tuple[bool, bool]] = {}
        try:
            fields = []
            for col in self.reader.columns:
                source = col.header.name
                mine = [c for c in chosen if c.source == source]
                self._emit[source] = (any(not c.number for c in mine), any(c.number for c in mine))
                for c in mine:
                    kind = col.arrow_type
                    if c.number:
                        check()
                        self._numbers[source] = lector.dual_number_column(self.reader.mm, table.header, col)
                        kind = self._numbers[source].arrow_type
                    fields.append(pa.field(c.name, kind))
            self.schema = pa.schema(fields)
        except BaseException:
            self.close()
            raise

    def _derive(self, col: lector.PreparedColumn, arr: pa.Array, idx: Any) -> Iterator[pa.Array]:
        text, number = self._emit[col.header.name]
        if text:
            yield arr
        if number:
            yield lector.materialize_column_chunk(self._numbers[col.header.name], idx)

    def batches(self) -> Iterator[pa.RecordBatch]:
        done, total = 0, self.rows
        size = lector.choose_chunk_rows(self.reader.columns, CHUNK_MB)
        for batch in self.reader.batches(self._matched, chunk_rows=size, schema=self.schema, derive=self._derive):
            self._check()
            yield batch
            done += batch.num_rows
            self._progress(f"Leyendo {self.table.name}: {cqvd.format_number(done)} de {cqvd.format_number(total)} filas")

    def __arrow_c_schema__(self) -> Any:
        return self.schema.__arrow_c_schema__()

    def __arrow_c_stream__(self, requested_schema: Any = None) -> Any:
        return pa.RecordBatchReader.from_batches(self.schema, self.batches()).__arrow_c_stream__(requested_schema)

    def close(self) -> None:
        lector.release_prepared_columns(list(self._numbers.values()))
        self._numbers.clear()
        self.reader.close()


def memory_limit() -> int:
    """La cuarta parte de la memoria de la PC, entre 1 y 4 GiB. Lo que no entra va a la carpeta temporal.

    No cuenta los lotes que se están leyendo ni los índices de los textos: el proceso ocupa algo más.
    """
    class Status(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("total", "free", "ptotal", "pfree", "vtotal", "vfree", "ext")
        ]

    total = 0
    try:
        status = Status()
        status.size = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            total = status.total
    except (AttributeError, OSError):
        pass
    return max(2**30, min(4 * 2**30, total // 4))


TEMP_PREFIX, IN_USE = "cqvd_sql_", "en_uso"


def _clean_leftovers(parent: Path) -> None:
    """Borra las carpetas temporales de un programa que se cortó sin poder limpiarlas.

    Windows no deja borrar un archivo abierto: si `en_uso` se puede borrar, nadie está usando la carpeta.
    """
    try:
        for folder in parent.glob(f"{TEMP_PREFIX}*"):
            try:
                (folder / IN_USE).unlink()
            except OSError:
                continue
            shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass


@contextmanager
def _temp_folder(parent: Optional[Path] = None) -> Iterator[Path]:
    """Carpeta temporal nueva. Si el programa se corta, la borra el próximo que use la misma ubicación."""
    _clean_leftovers(parent or Path(tempfile.gettempdir()))
    temp = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX, dir=parent))
    try:
        with (temp / IN_USE).open("w"):
            yield temp
    finally:
        shutil.rmtree(temp, ignore_errors=True)


@contextmanager
def _sandbox(temp_parent: Optional[Path] = None) -> Iterator[duckdb.DuckDBPyConnection]:
    """Conexión en memoria sin acceso a archivos, a internet ni a las variables del programa.

    DuckDB deja usar su carpeta temporal aun con el acceso bloqueado: por eso es una nueva y vacía.
    """
    with _temp_folder(temp_parent) as temp:
        con = duckdb.connect(config={"temp_directory": str(temp), "memory_limit": f"{memory_limit() >> 20}MiB"})
        try:
            for option in (
                "autoinstall_known_extensions=false", "autoload_known_extensions=false", "allow_community_extensions=false",
                "python_enable_replacements=false", "enable_external_access=false", "lock_configuration=true",
            ):
                con.execute(f"SET {option}")
            yield con
        finally:
            con.close()


def _matching_rows(table: Table, cancel: threading.Event, progress: Progress) -> Optional[np.ndarray]:
    """Filas que cumplen el filtro de la tabla, o None si no tiene. Un filtro inválido corta la consulta."""
    if table.row_filter is None:
        return None
    try:
        rows = filtros.count_rows(
            table.path, table.row_filter, cancel, lambda _f, text: progress(f"Filtrando {table.name}: {text}")
        )
    except filtros.FilterError as exc:
        raise QueryError(f"No se pudo aplicar el filtro de {table.name}. {exc}") from exc
    if rows is None:
        raise cqvd.ConversionCancelledError("Consulta cancelada.")
    return rows


@dataclass
class _Running:
    reader: Any
    schema: pa.Schema
    bigints: list[int]  # posiciones de los totales de 128 bits que se entregan como enteros de 64
    notices: list[str]
    filtered: list[str]  # tablas usadas a las que se les aplicó un filtro

    def batches(self) -> Iterator[pa.RecordBatch]:
        for batch in self.reader:
            if self.bigints or batch.schema != self.schema:
                arrays = list(batch.columns)
                for i in self.bigints:
                    arrays[i] = pc.cast(arrays[i], pa.int64())
                batch = pa.RecordBatch.from_arrays(arrays, schema=self.schema)
            yield batch


def _fits(values: pa.Array) -> bool:
    """Si todos los valores entran en un entero de 64 bits."""
    try:
        pc.cast(values, pa.int64())
    except pa.ArrowInvalid:
        return False
    return True


def _type_notices(sources: list[_Source]) -> list[str]:
    """Un mismo campo guardado como número en un archivo y como texto en otro no siempre se cruza bien."""
    def kind(t: pa.DataType) -> str:
        if pa.types.is_string(t):
            return "texto"
        return "número" if pa.types.is_integer(t) or pa.types.is_floating(t) else "fecha"

    seen: dict[str, dict[str, str]] = {}
    for s in sources:
        for f in s.schema:
            seen.setdefault(f.name.casefold(), {})[s.table.name] = f"{f.name}|{kind(f.type)}"
    notices = []
    for by_table in seen.values():
        kinds = {t: v.rsplit("|", 1) for t, v in by_table.items()}
        if len({k for _n, k in kinds.values()}) > 1:
            name = next(iter(kinds.values()))[0]
            where = ", ".join(f"{k} en {t}" for t, (_n, k) in kinds.items())
            notices.append(f"«{name}» no tiene el mismo tipo en todos los archivos ({where}). Al cruzarlos o unirlos, "
                           "puede haber valores iguales que no coincidan.")
    for s in sources:
        notices += [f"{s.table.name}: {text}" for text in s.reader.header.notices]
        bad = [c.header.name for c in s.reader.columns if c.bad_dates is not None]
        if bad:
            notices.append(f"{s.table.name} tiene fechas fuera de rango (antes del año 1 o después del 9999), que se leen "
                           f"vacías: {', '.join(bad)}.")
    return notices


@contextmanager
def _running(
    tables: list[Table], sql: str, cancel: Optional[threading.Event], progress: Optional[Progress],
    temp_parent: Optional[Path] = None,
) -> Iterator[_Running]:
    cancel = cancel or threading.Event()
    progress = progress or (lambda _text: None)

    def check() -> None:
        if cancel.is_set():
            raise cqvd.ConversionCancelledError("Consulta cancelada.")

    sources: list[_Source] = []
    run, written, rest, head = None, sql, None, None
    try:
        with _sandbox(temp_parent) as con:
            try:
                sql = _statement(con, sql)
                needed = plan(con, tables, sql)
                by_name = {t.name: t for t in tables}
                with cqvd._interrupt_on_cancel(con, cancel):
                    for name, columns in needed.items():
                        matched = _matching_rows(by_name[name], cancel, progress)
                        sources.append(_Source(by_name[name], columns, check, progress, matched))
                        if len(needed) == 1:
                            con.register(name, sources[-1])
                            continue
                        # DuckDB supone que un origen de Python tiene una sola fila y, al cruzar, puede cargar en
                        # memoria el archivo más grande. Aparearlo con un rango del mismo largo le dice cuántas tiene.
                        raw = _unique(f"__qvd_{len(sources)}", {t.name.casefold() for t in tables})
                        con.register(raw, sources[-1])
                        con.execute(
                            f"CREATE TEMP VIEW {ident(name)} AS SELECT s.* FROM {raw} s "
                            f"POSITIONAL JOIN (SELECT NULL::BOOLEAN AS __z FROM range({sources[-1].rows}))"
                        )
                    progress("Resolviendo la consulta…")
                    tree = _tree(con, sql)
                    relation = con.sql(sql)
                    kinds = [str(t).upper() for t in relation.types]
                    reader = (getattr(relation, "to_arrow_reader", None) or relation.fetch_record_batch)(100_000)
                    taken: set[str] = set()
                    # De qué tabla es cada columna. Si no coincide con lo que entregó DuckDB, a las repetidas se les pone un número.
                    origins = _origins(tree, tables)
                    if [n.casefold() for n, _t in origins if _t] != [f.name.casefold() for f, (_n, t) in zip(reader.schema, origins) if t] or (
                            len(origins) != len(reader.schema)):
                        origins = [("", "")] * len(reader.schema)
                    # Un total es de 128 bits: se entrega como entero común, salvo que no entre.
                    head = next(iter(reader), None)
                    bigints = [i for i, k in enumerate(kinds) if k == "HUGEINT" and (head is None or _fits(head.column(i)))]
                    fields = [
                        pa.field(_unique(f.name, taken, origins[i][1]), pa.int64() if i in bigints else f.type)
                        for i, f in enumerate(reader.schema)
                    ]
                    rest = reader if head is None else chain((head,), reader)
                    run = _Running(rest, pa.schema(fields), bigints, _type_notices(sources),
                                   [s.table.name for s in sources if s.table.row_filter is not None])
                    yield run
            finally:
                # El lector del resultado retiene los archivos: se suelta antes de cerrar la conexión y los QVD.
                if run is not None:
                    run.reader = None
                reader = relation = rest = head = None
    except cqvd.ConversionCancelledError:
        raise
    except (duckdb.Error, pa.ArrowException, MemoryError) as exc:
        if cancel.is_set():
            raise cqvd.ConversionCancelledError("Consulta cancelada.") from None
        raise _query_error(tables, written, exc) from exc
    finally:
        gc.collect()
        for source in sources:
            source.close()


def explain_error(exc: BaseException) -> str:
    """Errores que dependen de los datos o del equipo; los del texto de la consulta los explica `corrector`."""
    text = str(exc).strip()
    first = re.sub(r"^[\w ]*Error: ", "", text.split("\n\n")[0].split("\nLINE")[0]).strip()
    if "Permission Error" in text or isinstance(exc, duckdb.PermissionException):
        return "La consulta solo puede usar los archivos de la lista: no tiene acceso a otros archivos ni a internet."
    if isinstance(exc, (duckdb.OutOfMemoryException, MemoryError)):
        return "No alcanzó la memoria o el espacio temporal. Probá con menos campos o filtrando antes con WHERE."
    found = re.search(r"Could not convert string '(.*?)' to (\w+)", first)
    if found:
        return (f"El texto «{found[1][:80]}» no se puede convertir a {found[2]}. Con TRY_CAST(campo AS {found[2]}) "
                "esos valores quedan vacíos.")
    return f"DuckDB no pudo resolver la consulta: {first[:600]}"


def _query_error(tables: list[Table], sql: str, exc: BaseException) -> QueryError:
    problem = None
    if isinstance(exc, duckdb.Error) and not isinstance(exc, (duckdb.PermissionException, duckdb.OutOfMemoryException)):
        checker = corrector.Checker(tables, ident)
        try:
            problem = checker.explain(sql, str(exc))
        finally:
            checker.close()
    return QueryError(problem.message, problem) if problem else QueryError(explain_error(exc))


# ----------------------------------------------------------------------------
# Resultados
# ----------------------------------------------------------------------------


@dataclass
class Preview:
    names: list[str]
    types: list[str]
    rows: list[tuple]
    more: bool  # hay más filas que las que se muestran
    seconds: float
    notices: list[str] = field(default_factory=list)
    filtered: list[str] = field(default_factory=list)
    kept: Optional["Kept"] = None  # el resultado completo, para guardar lo mismo que se vio


@lru_cache(maxsize=1)
def _changing_functions() -> frozenset[str]:
    """Funciones que pueden dar otra cosa la próxima vez: azar, hora actual y similares."""
    con = duckdb.connect()
    try:
        found = con.execute("SELECT DISTINCT function_name FROM duckdb_functions() WHERE stability <> 'CONSISTENT'").fetchall()
    finally:
        con.close()
    return frozenset(name.casefold() for (name,) in found if name) | {"age"}


def may_change(sql: str) -> bool:
    """Si la misma consulta, con los mismos datos, puede dar otras filas al repetirla.

    Mira azar, hora actual, muestras y LIMIT. Ante la duda dice que sí: solo cuesta guardar el resultado de más.
    """
    toks = [t.low for t in corrector.tokens(sql)]
    for word, after in zip(toks, toks[1:] + [""]):
        if word in _CHANGING_WORDS or word in _CHANGING_TEXTS or (word == "using" and after == "sample"):
            return True
        if after == "(" and word.strip('"') in _changing_functions():
            return True
    return False


class Kept:
    """El resultado completo de una consulta, para guardarlo sin ejecutarla otra vez.

    Si es corto queda en memoria; si no, en una carpeta temporal que se borra con `close`, al descartarlo o al salir.
    """

    def __init__(self, run: _Running) -> None:
        self.schema, self.notices, self.filtered = run.schema, run.notices, run.filtered
        self.rows = 0
        self._batches: list[pa.RecordBatch] = []
        self._folder = ExitStack()
        self._path: Optional[Path] = None
        self._writer: Any = None
        self._cleanup = weakref.finalize(self, self._folder.close)

    def add(self, batch: pa.RecordBatch) -> None:
        self.rows += batch.num_rows
        if self._path is None and self.rows <= PREVIEW_ROWS:
            self._batches.append(batch)
            return
        if self._path is None:
            self._path = self._folder.enter_context(_temp_folder()) / "resultado.arrow"
            # Nada de lo que se cierra al final apunta a este objeto: si no, nunca se descartaría solo.
            self._sink = self._folder.enter_context(pa.OSFile(str(self._path), "wb"))
            self._writer = pa.ipc.new_file(self._sink, self.schema, options=pa.ipc.IpcWriteOptions(compression="zstd"))
            for earlier in self._batches:
                self._writer.write_batch(earlier)
            self._batches = []
        if shutil.disk_usage(self._path.parent).free < MIN_FREE:
            raise QueryError("No hay lugar en el disco para reservar el resultado completo. Esta consulta puede dar algo distinto "
                             "cada vez, y hay que guardarlo para no cambiarlo. Probá con menos filas o menos campos.")
        self._writer.write_batch(batch)

    def finish(self) -> None:
        """Ya están todas las filas: se puede leer."""
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.close()
            self._sink.close()

    def _read(self) -> Iterator[pa.RecordBatch]:
        if self._path is None:
            yield from self._batches
            return
        with pa.OSFile(str(self._path), "rb") as source:
            reader = pa.ipc.open_file(source)
            for i in range(reader.num_record_batches):
                yield reader.get_batch(i)

    @contextmanager
    def running(self) -> Iterator[_Running]:
        batches = self._read()
        try:
            yield _Running(batches, self.schema, [], self.notices, self.filtered)
        finally:
            batches.close()

    def close(self) -> None:
        self._cleanup()


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def preview(
    tables: list[Table], sql: str, limit: int = PREVIEW_ROWS, cancel: Optional[threading.Event] = None,
    progress: Optional[Progress] = None, keep: bool = False,
) -> Preview:
    """Primeras `limit` filas del resultado.

    `keep`: conserva el resultado completo si entra en esas filas, o si repetir la consulta podría cambiarlo.
    """
    start = time.perf_counter()
    whole = keep and may_change(sql)
    kept: Optional[Kept] = None
    try:
        with _running(tables, sql, cancel, progress) as run:
            rows: list[tuple] = []
            kept = Kept(run) if keep else None
            for batch in run.batches():
                if len(rows) <= limit:
                    part = batch.slice(0, limit + 1 - len(rows))
                    rows.extend(zip(*([_plain(v) for v in c.to_pylist()] for c in part.columns)))
                if len(rows) > limit and not whole:
                    kept = None
                    break
                if kept is not None:
                    if cancel is not None and cancel.is_set():
                        raise cqvd.ConversionCancelledError("Consulta cancelada.")
                    kept.add(batch)
                    if len(rows) > limit and progress is not None:
                        progress(f"Reservando el resultado completo: {cqvd.format_number(kept.rows)} filas")
            if kept is not None:
                kept.finish()
            names, types, notices = run.schema.names, [str(f.type) for f in run.schema], run.notices
            filtered = run.filtered
    except BaseException:
        if kept is not None:
            kept.close()
        raise
    return Preview(names, types, rows[:limit], len(rows) > limit, time.perf_counter() - start, notices, filtered, kept)


def count(tables: list[Table], sql: str, cancel: Optional[threading.Event] = None) -> int:
    """Cuántas filas da la consulta completa."""
    with _sandbox() as con:
        query = _statement(con, sql)
    # Sin el punto y coma ni los comentarios del final, que no pueden ir entre paréntesis.
    last = [t for t in corrector.tokens(query) if t.text != ";"][-1]
    query = query[: last.end]
    return int(preview(tables, f"SELECT count(*) FROM (\n{query}\n)", 1, cancel).rows[0][0])


@dataclass
class Exported:
    path: Path
    rows: int
    columns: int
    size: int
    seconds: float
    notices: list[str] = field(default_factory=list)
    filtered: list[str] = field(default_factory=list)
    fields: list[tuple[str, str, int]] = field(default_factory=list)  # nombre, tipo y vacíos de cada columna


class _DuckWriter:
    """Escribe tablas en un archivo .duckdb nuevo."""

    def __init__(self, path: Path) -> None:
        self.con = duckdb.connect(str(path), config={"memory_limit": f"{memory_limit() >> 20}MiB"})

    def write(self, name: str, schema: pa.Schema, batches: Iterable[pa.RecordBatch]) -> int:
        target = ident(name)
        if not len(schema):
            raise QueryError(f"{name} no tiene ningún campo: no se puede guardar como tabla.")
        self.con.register("__lote_actual", pa.Table.from_batches([], schema=schema))
        self.con.execute(f"CREATE TABLE {target} AS SELECT * FROM __lote_actual")
        # La suma de las huellas de las filas, antes y después de guardar, detecta cualquier valor cambiado.
        names = [f"c{i}" for i in range(len(schema))]
        alias = f"t({', '.join(names)})"
        summary = f"SELECT count(*), coalesce(sum(hash({', '.join(names)})::HUGEINT), 0) FROM"
        rows = marks = 0
        for batch in batches:
            self.con.register("__lote_actual", pa.Table.from_batches([batch]))
            self.con.execute(f"INSERT INTO {target} SELECT * FROM __lote_actual")
            marks += int(self.con.execute(f"{summary} __lote_actual AS {alias}").fetchall()[0][1])
            rows += batch.num_rows
        self.con.unregister("__lote_actual")
        stored, stored_marks = self.con.execute(f"{summary} {target} AS {alias}").fetchall()[0]
        if stored != rows:
            raise QueryError(f"{name}: se guardaron {stored} filas de {rows}.")
        if int(stored_marks) != marks:
            raise QueryError(f"{name}: lo guardado no coincide con lo leído. No se guardó la base.")
        return rows

    def close(self) -> None:
        self.con.close()


def output_kind(path: Path) -> tuple[str, str]:
    """('parquet' | 'csv' | 'xlsx' | 'duckdb', compresión del CSV) según la extensión."""
    name = path.name.lower()
    if name.endswith(".parquet"):
        return "parquet", "none"
    if name.endswith(".duckdb"):
        return "duckdb", "none"
    if name.endswith(".xlsx"):
        return "xlsx", "none"
    for suffix in sorted(CSV_SUFFIXES, key=len, reverse=True):
        if name.endswith(suffix):
            return "csv", CSV_SUFFIXES[suffix]
    raise QueryError("El archivo tiene que terminar en .parquet, .csv, .zip, .csv.gz, .csv.zst, .xlsx o .duckdb.")


def write_batches(writer: Any, batches: Iterable[pa.RecordBatch]) -> int:
    """Escribe y cierra. Devuelve cuántas filas fueron. Lo que Excel no admite es un `QueryError`."""
    rows = 0
    try:
        for batch in batches:
            writer.write_batch(batch)
            rows += batch.num_rows
        writer.close()
    except BaseException as exc:
        getattr(writer, "abort", writer.close)()
        if isinstance(exc, excel.ExcelError):
            raise QueryError(str(exc)) from None
        raise
    return rows


@contextmanager
def _replacing(path: Path, tables: list[Table]) -> Iterator[Path]:
    """Escribe en un archivo provisorio y reemplaza al destino solo si todo salió bien."""
    if any(path.resolve() == t.path.resolve() for t in tables):
        raise QueryError("La salida no puede reemplazar a uno de los QVD.")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".duckdb" and path.with_name(path.name + ".wal").exists() and path.exists():
        # Un .wal ajeno se aplicaría sobre la base nueva y la dañaría.
        raise QueryError(f"{path.name} tiene cambios sin terminar de guardar. Cerrala en el programa que la usa.")
    try:  # se sabe ahora y no después de escribir todo
        escritores.check_replaceable(path)
    except PermissionError:
        raise QueryError(escritores.blocked_text(path)) from None
    partial = escritores.temp_path(path, ".parcial")
    leftovers = (partial, partial.with_name(partial.name + ".wal"))
    try:
        yield partial
        try:
            escritores.replace_file(partial, path)
        except PermissionError:
            raise QueryError(escritores.blocked_text(path)) from None
    finally:
        for p in leftovers:
            p.unlink(missing_ok=True)


def export(
    tables: list[Table], sql: str, path: Path, cancel: Optional[threading.Event] = None,
    progress: Optional[Progress] = None, compression: str = "zstd", csv_sep: str = ";", csv_quoting: str = "needed",
    csv_extras: Iterable[str] = (), kept: Optional[Kept] = None,
) -> Exported:
    """Guarda el resultado completo. El formato sale de la extensión de `path`. Con `kept`, no ejecuta la consulta."""
    start = time.perf_counter()
    progress = progress or (lambda _text: None)
    kind, csv_compression = output_kind(path)
    with _replacing(path, tables) as partial:
        with kept.running() if kept is not None else _running(tables, sql, cancel, progress, path.parent) as run:
            nested = [f.name for f in run.schema if pa.types.is_nested(f.type)]
            if kind in ("csv", "xlsx") and nested:
                raise QueryError(f"Un {cqvd.FORMAT_NAMES[kind]} no admite listas: convertí a texto {', '.join(nested)} o guardá en Parquet.")
            columns, notices, filtered = len(run.schema), run.notices, run.filtered
            nulls = [0] * columns
            schema = run.schema

            def counted() -> Iterator[pa.RecordBatch]:
                done = 0
                for batch in run.batches():
                    if cancel is not None and cancel.is_set():
                        raise cqvd.ConversionCancelledError("Consulta cancelada.")
                    for i, values in enumerate(batch.columns):
                        nulls[i] += values.null_count
                    yield batch
                    done += batch.num_rows
                    progress(f"Guardando {path.name}: {cqvd.format_number(done)} filas")

            if kind == "duckdb":
                out = _DuckWriter(partial)
                try:
                    rows = out.write(RESULT_TABLE, run.schema, counted())
                finally:
                    out.close()
            else:
                inner = path.name[: -len(".zip")] + ".csv" if csv_compression == "zip" else path.name
                writer = escritores.open_writer(
                    partial, run.schema, kind, compression, inner, csv_sep, csv_compression, csv_quoting,
                    zip_threads=cqvd.plan_parallelism().zip_threads, csv_extras=csv_extras,
                )
                rows = write_batches(writer, counted())
                if kind == "csv" and columns == 1 and nulls[0]:
                    notices = [*notices, cqvd.describe_blank_lines(schema.names[0], nulls[0])]
                if kind == "xlsx":
                    notices = [*notices, *excel.describe_changes(writer.changes)]
                if kind == "parquet" and pq.read_metadata(partial).num_rows != rows:
                    raise QueryError("El Parquet no tiene la cantidad de filas esperada: no se guardó.")
    fields = [(f.name, str(f.type), n) for f, n in zip(schema, nulls)]
    return Exported(path, rows, columns, path.stat().st_size, time.perf_counter() - start, notices, filtered, fields)


def export_database(
    tables: list[Table], path: Path, cancel: Optional[threading.Event] = None, progress: Optional[Progress] = None
) -> Exported:
    """Guarda cada QVD completo, sin filtros, como una tabla de un archivo .duckdb."""
    start = time.perf_counter()
    if output_kind(path)[0] != "duckdb":
        raise QueryError("El archivo tiene que terminar en .duckdb.")

    def check() -> None:
        if cancel is not None and cancel.is_set():
            raise cqvd.ConversionCancelledError("Exportación cancelada.")

    rows = columns = 0
    with _replacing(path, tables) as partial:
        out = _DuckWriter(partial)
        try:
            for t in tables:
                source = _Source(t, {c.name for c in t.columns}, check, progress or (lambda _text: None))
                try:
                    done = out.write(t.name, source.schema, source.batches())
                    if done != t.rows:
                        raise QueryError(f"{t.name}: se leyeron {done} filas de {t.rows}.")
                    rows, columns = rows + done, columns + len(source.schema)
                finally:
                    gc.collect()
                    source.close()
        except (duckdb.Error, pa.ArrowException, MemoryError) as exc:
            raise QueryError(explain_error(exc)) from exc
        finally:
            out.close()
    return Exported(path, rows, columns, path.stat().st_size, time.perf_counter() - start)


# ----------------------------------------------------------------------------
# Consultas de ejemplo y cruces sugeridos
# ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Join:
    """Campo que dos tablas tienen en común. `unique_*`: parece no repetirse, según la cabecera del QVD."""

    a: str
    b: str
    field: str
    unique_a: bool
    unique_b: bool

    def describe(self) -> str:
        if self.unique_a and self.unique_b:
            detail = "parece no repetirse en ninguna"
        elif self.unique_a or self.unique_b:
            detail = f"parece no repetirse en {self.a if self.unique_a else self.b}"
        else:
            detail = "se repite en las dos: el cruce puede multiplicar filas"
        return f"{self.a} y {self.b} por {self.field} ({detail})"


def suggest_joins(tables: list[Table]) -> list[Join]:
    """Pares de tablas con un campo en común, primero los que parecen una clave. No lee los datos."""
    ranked = []
    for a, b in combinations(tables, 2):
        others = {c.name.casefold(): c for c in b.columns if not c.number}
        for col in a.columns:
            twin = others.get(col.name.casefold())
            if col.number or twin is None:
                continue
            na, nb = a.symbols(col.source), b.symbols(twin.source)
            if min(na, nb) < 2:  # vacío o con un solo valor: no relaciona nada
                continue
            join = Join(a.name, b.name, col.name, a.unique(col.source), b.unique(twin.source))
            ranked.append((not (join.unique_a or join.unique_b), -min(na, nb), len(ranked), join))
    return [r[-1] for r in sorted(ranked)]


@dataclass(frozen=True)
class Key:
    """Posible clave: `PK` si identifica cada fila, `FK` si apunta a la posible PK de otras tablas."""

    kind: str
    detail: str


LONG_TEXT = 64  # bytes promedio por valor: un texto así no es un código, aunque no se repita


def guess_keys(tables: list[Table]) -> dict[tuple[str, str], Key]:
    """Posibles claves por (tabla, columna), según la cantidad de valores distintos y los nombres. No lee los datos."""
    primary: dict[str, list[tuple[Table, Column]]] = {}
    found: dict[tuple[str, str], Key] = {}
    for t in tables:
        size = {f.name: f.length for f in t.header.fields}
        for c in t.columns:
            if t.rows < 2 or c.number or c.type not in ("int64", "string") or not t.unique(c.source):
                continue
            if size[c.source] > LONG_TEXT * t.symbols(c.source):
                continue
            primary.setdefault(c.name.casefold(), []).append((t, c))
            found[t.name, c.name] = Key("PK", "Posible clave primaria (PK): no parece repetirse ni tener vacíos.")
    for t in tables:
        for c in t.columns:
            if c.number or (t.name, c.name) in found or t.symbols(c.source) == 0:
                continue
            targets = [(o, k) for o, k in primary.get(c.name.casefold(), ()) if o is not t and k.type == c.type]
            if targets:
                detail = "Posible clave foránea (FK) de " + ", ".join(o.name for o, _ in targets) + "."
                if t.symbols(c.source) > max(o.symbols(k.source) for o, k in targets):
                    detail += "\nTiene más valores distintos que esa tabla: algunos no van a coincidir."
                found[t.name, c.name] = Key("FK", detail)
    return found


def same_structure(tables: list[Table]) -> list[list[Table]]:
    """Grupos de dos o más tablas con los mismos campos, aunque estén en otro orden."""
    groups: dict[frozenset[str], list[Table]] = {}
    for t in tables:
        groups.setdefault(frozenset(c.name.casefold() for c in t.columns if not c.number), []).append(t)
    return [g for g in groups.values() if len(g) > 1]


def sql_first_rows(table: Table) -> str:
    return f"SELECT *\nFROM {ident(table.name)}\nLIMIT 100"


def sql_count_by(table: Table, column: str) -> str:
    return f"SELECT {ident(column)}, count(*) AS FILAS\nFROM {ident(table.name)}\nGROUP BY ALL\nORDER BY FILAS DESC"


def sql_duplicates(table: Table, column: str) -> str:
    c = ident(column)
    return (f"-- Valores de {column} que aparecen en más de una fila\nSELECT {c}, count(*) AS FILAS\n"
            f"FROM {ident(table.name)}\nWHERE {c} IS NOT NULL\nGROUP BY ALL\nHAVING count(*) > 1\nORDER BY FILAS DESC")


def sql_types(table: Table, column: str) -> str:
    c = ident(column)
    return (f"-- CAST cambia el tipo y se detiene si un valor no se puede convertir. TRY_CAST lo deja vacío.\n"
            f"SELECT {c},\n    CAST({c} AS VARCHAR) AS TEXTO,\n    TRY_CAST(CAST({c} AS VARCHAR) AS DOUBLE) AS NUMERO,\n"
            f"    TRY_CAST(CAST({c} AS VARCHAR) AS BIGINT) AS ENTERO\nFROM {ident(table.name)}\nLIMIT 100")


def sql_text_to_number(table: Table, column: str) -> str:
    c = ident(column)
    return (f"-- Para textos como «$ 1.234,56»: saca lo que no es número, saca los puntos y cambia la coma por un punto\n"
            f"SELECT {c},\n    TRY_CAST(replace(replace(regexp_replace(CAST({c} AS VARCHAR), '[^0-9,.-]', '', 'g'), '.', ''), "
            f"',', '.') AS DOUBLE) AS NUMERO\nFROM {ident(table.name)}\nWHERE {c} IS NOT NULL\nLIMIT 100")


def sql_text_to_date(table: Table, column: str) -> str:
    c = ident(column)
    return (f"-- Para textos como «31/12/2024». Otros formatos: '%Y-%m-%d' o '%Y%m%d'. Lo que no coincide queda vacío\n"
            f"SELECT {c},\n    CAST(try_strptime(CAST({c} AS VARCHAR), '%d/%m/%Y') AS DATE) AS FECHA_CONVERTIDA\n"
            f"FROM {ident(table.name)}\nWHERE {c} IS NOT NULL\nLIMIT 100")


def _pick_column(table: Table, column: str, types: tuple[str, ...]) -> str:
    """Otro campo de la tabla, del primero de `types` que haya; si no hay ninguno, el mismo."""
    others = [c for c in table.columns if c.name != column]
    return ident(next((c.name for t in types for c in others if c.type == t), others[0].name if others else column))


def _when(table: Table, column: str) -> str:
    return _pick_column(table, column, ("timestamp", "date32", "int64", "double"))


def _amount(table: Table, column: str) -> str:
    """Qué sumar: un campo numérico o, si no hay, la cantidad de filas."""
    kinds = {c.type for c in table.columns if c.name != column}
    return f"sum({_pick_column(table, column, ('double', 'int64'))})" if kinds & {"double", "int64"} else "count(*)"


def sql_number_rows(table: Table, column: str) -> str:
    c = ident(column)
    return (f"-- Numera las filas de cada {column}. PARTITION BY arma los grupos y ORDER BY decide el orden\n"
            f"SELECT *,\n    row_number() OVER (PARTITION BY {c} ORDER BY {_when(table, column)}) AS NRO_EN_GRUPO\n"
            f"FROM {ident(table.name)}\nLIMIT 100")


def sql_last_of_group(table: Table, column: str) -> str:
    c = ident(column)
    return (f"-- Una fila por cada {column}: la última según el ORDER BY. QUALIFY filtra por una función de ventana\n"
            f"SELECT *\nFROM {ident(table.name)}\n"
            f"QUALIFY row_number() OVER (PARTITION BY {c} ORDER BY {_when(table, column)} DESC) = 1\nLIMIT 100")


def sql_share(table: Table, column: str) -> str:
    c, total = ident(column), _amount(table, column)
    return (f"-- Total de cada {column}, su puesto y qué porcentaje es del total general\nSELECT {c},\n    {total} AS TOTAL,\n"
            f"    rank() OVER (ORDER BY {total} DESC) AS PUESTO,\n"
            f"    round(100.0 * {total} / sum({total}) OVER (), 2) AS PORCENTAJE\n"
            f"FROM {ident(table.name)}\nGROUP BY {c}\nORDER BY PUESTO")


def sql_running_total(table: Table, column: str) -> str:
    c, when = ident(column), _when(table, column)
    total = _amount(table, column)
    previous = f",\n    lag({total[4:-1]}) OVER (PARTITION BY {c} ORDER BY {when}) AS ANTERIOR" if total != "count(*)" else ""
    shown = f", {total[4:-1]}" if total != "count(*)" and total[4:-1] != when else ""
    return (f"-- Acumulado fila por fila dentro de cada {column}; lag trae el valor de la fila anterior\nSELECT {c}, {when}{shown},\n"
            f"    {total} OVER (PARTITION BY {c} ORDER BY {when} ROWS UNBOUNDED PRECEDING) AS ACUMULADO{previous}\n"
            f"FROM {ident(table.name)}\nORDER BY {c}, {when}\nLIMIT 100")


def sql_join(join: Join) -> str:
    a, b, c = ident(join.a), ident(join.b), ident(join.field)
    return (f"-- Con LEFT JOIN en lugar de JOIN quedan también las filas de {join.a} sin coincidencia\n"
            f"SELECT a.*, b.* EXCLUDE ({c})\nFROM {a} a\nJOIN {b} b ON a.{c} = b.{c}")


def sql_union(tables: list[Table]) -> str:
    """Une por nombre de campo, no por posición. ORIGEN dice de qué archivo salió cada fila."""
    names = {c.name.casefold() for t in tables for c in t.columns}
    options = ("ORIGEN", "ARCHIVO_ORIGEN", "TABLA_ORIGEN_QVD")
    origin = next((n for n in options if n.casefold() not in names), "") or _unique("ORIGEN", set(names))
    parts = [f"SELECT '{t.name}' AS {origin}, *\nFROM {ident(t.name)}" for t in tables]
    return "\nUNION ALL BY NAME\n".join(parts)


# ----------------------------------------------------------------------------
# Línea de comandos
# ----------------------------------------------------------------------------


def run_cli(args: Any) -> int:
    """`--query`: 0 si salió bien, 1 si la consulta falló y 2 si no pudo empezar."""
    import analisis
    import recetas

    sql, compression, raw_sep, quoting = args.query, args.compression, args.csv_sep, args.csv_quoting
    extras = cqvd.csv_extras_of(args)
    rules: dict[Path, filtros.RowFilter] = {}
    try:
        if sql.strip().lower().endswith(".sql"):
            sql = Path(sql.strip()).read_text(encoding="utf-8-sig")
        recipe = recetas.load(args.recipe) if args.recipe is not None else None
        if recipe is not None:
            compression, raw_sep, quoting = recipe.compression, recipe.csv_sep, recipe.csv_quoting
            extras = recipe.csv_extras
        if recipe is not None and not args.inputs:
            files, missing = recipe.sources()
            if missing:
                raise recetas.RecipeError(f"No se encontró {', '.join(missing)}, que está en la receta.")
        else:
            files = cqvd.resolve_inputs([str(p) for p in args.inputs], recursive=args.recursive)
        if recipe is not None:
            ignored = [p.name for p in files if recipe.match(p) is None]
            files = [p for p in files if recipe.match(p) is not None]
            if ignored:
                print(f"[AVISO] No están en la receta y no se pueden consultar: {', '.join(ignored)}.")
            rules = {p: rows for p in files if (part := recipe.match(p)).row_filter is not None and (rows := part.row_filter.rows_only) is not None}
        elif args.filter:
            for p in files:
                try:
                    rules[p] = cqvd._selection_from_args(args, p)[1]
                except cqvd.SelectionError as exc:
                    raise QueryError(f"{p.name}: {exc} El filtro se aplica a todos los archivos; para uno distinto en cada "
                                     "archivo, usá una receta.") from None
        if not files:
            raise QueryError("No hay ningún archivo .qvd para consultar.")
        csv_sep = escritores.normalize_csv_delimiter(raw_sep)
        if args.output_dir is not None:
            output_kind(args.output_dir)
        tables = make_tables(files, rules)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    print("Tablas: " + ", ".join(f"{t.name} ({cqvd.format_number(t.rows)} filas)" for t in tables))
    for t in tables:
        if t.row_filter is not None:
            print(f"Filtro de {t.name}: {'; '.join(filtros.describe(t.row_filter, filtros.field_kinds(t.header)))}")
    try:
        if args.output_dir is not None:
            res = export(tables, sql, args.output_dir, compression=compression, csv_sep=csv_sep,
                         csv_quoting=quoting, csv_extras=extras, cancel=terminal.stop, progress=terminal.on_text)
            print(f"{res.path}: {cqvd.format_number(res.rows)} filas, {cqvd._format_size(res.size)}, en {res.seconds:.1f} s.")
        else:
            res = preview(tables, sql, limit=100, cancel=terminal.stop, progress=terminal.on_text)
            cells = [res.names] + [["" if v is None else analisis.format_value(v, thousands=False) for v in r] for r in res.rows]
            cells = [[" ".join(c.split())[:60] for c in row] for row in cells]
            widths = [max(map(len, column)) for column in zip(*cells)]
            for i, row in enumerate(cells):
                cqvd.print_values(" | ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip(), None if i else " | ".join(row))
                if i == 0:
                    print("-+-".join("-" * w for w in widths))
            print("Primeras 100 filas. Con -o se guardan todas." if res.more else "1 fila." if len(res.rows) == 1 else f"{len(res.rows)} filas.")
        for notice in res.notices:
            print(f"[AVISO] {notice}")
    except (QueryError, OSError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    return 0
