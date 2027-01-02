"""Análisis de un QVD sin convertirlo: estadísticas por campo, vista previa y tamaño estimado de la salida.

Un QVD guarda una sola vez cada valor distinto de un campo (tabla de símbolos) y, por fila, solo el índice
de ese valor. Por eso alcanza con contar cuántas veces aparece cada índice y mirar una vez cada valor.
Todas las funciones abren el .qvd en modo lectura.
"""

from __future__ import annotations

import csv
import dataclasses
import datetime
import gc
import html
import io
import math
import mmap
import os
import re
import shutil
import threading
import zlib
from decimal import Decimal
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

import conversor_qvd as cqvd
import escritores
import lector
import limpieza

_CHUNK_ROWS = 500_000
_CHUNK_TEXT_BYTES = 32 * 1024 * 1024
_BIG_TABLE_BYTES = 8 * 1024 * 1024
_SLOW_TABLE_BYTES = 256 * 1024 * 1024
_CLEAN_MAX_BYTES = 200 * 1024 * 1024
_SAMPLE_TARGET_BYTES = 4 * 1024 * 1024
_SAMPLE_MAX_ROWS = 20_000
_SAMPLE_SPOTS = 64  # muchas zonas chicas: el largo de los textos varía a lo largo del archivo
PREVIEW_ROWS = 100
TOP_VALUES = 20  # valores más frecuentes que se guardan de cada campo
_TOP_CHARS = 300
_BARS = 18  # barras que se buscan en un histograma


# ============================================================================
# 1. Estadísticas por campo
# ============================================================================


@dataclass(frozen=True)
class Bar:
    """Un tramo del histograma."""

    label: str          # corto, para el eje
    detail: str         # tramo completo, para leerlo
    count: int
    tail: bool = False  # junta los valores alejados del resto


@dataclass(frozen=True)
class Box:
    """Diagrama de caja: la mitad central de las filas, hasta dónde llegan los valores usuales y los atípicos."""

    q1: float
    median: float
    q3: float
    low: float               # último valor usual hacia cada lado (a 1,5 veces el ancho de la caja, como máximo)
    high: float
    below: int               # filas atípicas, por debajo y por encima
    above: int
    points: tuple[float, ...]  # valores atípicos distintos para dibujar; si son muchos, una muestra

    @property
    def outliers(self) -> int:
        return self.below + self.above


@dataclass
class FieldStats:
    """Estadísticas de un campo, calculadas sobre todas las filas (no sobre una muestra)."""

    name: str
    kind: str                       # 'numero' | 'fecha' | 'texto' | 'vacio'
    rows: int
    nulls: int = 0
    distinct: int = 0               # valores distintos que aparecen en alguna fila, sin contar nulos
    minimum: Any = None             # número o fecha
    maximum: Any = None
    median: Optional[float] = None
    mean: Optional[float] = None
    zeros: Optional[int] = None
    negatives: Optional[int] = None
    len_min: Optional[int] = None   # largo en caracteres
    len_max: Optional[int] = None
    len_mean: Optional[float] = None
    empties: Optional[int] = None   # filas con texto vacío o solo con espacios, como en Filtrar y Calidad (no son nulos)
    top_value: Any = None           # None si ningún valor se repite
    top_count: int = 0
    top: list[tuple[Any, int]] = field(default_factory=list)  # más frecuentes; vacío si ningún valor se repite
    sample: list[Any] = field(default_factory=list)  # algunos valores, repartidos por el campo
    bars: list[Bar] = field(default_factory=list)  # solo números y fechas
    length_bars: list[Bar] = field(default_factory=list)  # filas por largo del texto
    box: Optional[Box] = None  # solo números continuos
    source: str = ""  # de una columna _LIMPIO, el campo original
    clean: tuple[str, ...] = ()  # y las limpiezas con que se calculó
    bad_dates: int = 0  # filas con una fecha fuera de los años 1 a 9999; están contadas en `nulls`

    @property
    def repeated(self) -> list[tuple[Any, int]]:
        """Los más frecuentes que aparecen en más de una fila."""
        return [(v, n) for v, n in self.top if n > 1]

    @property
    def icon_kind(self) -> str:
        """Clase de dato para el ícono: distingue las fechas con hora."""
        return "fecha_hora" if isinstance(self.minimum, datetime.datetime) else self.kind

    @property
    def null_pct(self) -> float:
        return 100.0 * self.nulls / self.rows if self.rows else 0.0

    @property
    def used(self) -> int:
        """Filas con dato. Los porcentajes de los valores se calculan sobre ellas; las vacías tienen el suyo."""
        return self.rows - self.nulls

    @property
    def top_pct(self) -> float:
        return 100.0 * self.top_count / self.used if self.used else 0.0

    @property
    def used_note(self) -> str:
        """Sobre qué filas se calculan los porcentajes, o "" si no hay vacías."""
        if not self.nulls or not self.used:
            return ""
        share = "menos de 0,1" if self.null_pct < 0.1 else "más de 99,9" if self.null_pct > 99.9 else cqvd.format_number(self.null_pct, 1)
        return f"Sobre {cqvd.format_number(self.used)} filas con dato; {cqvd.format_number(self.nulls)} vacías ({share}\u00a0%)"

    @property
    def notice(self) -> str:
        if not self.rows:
            return ""
        if self.bad_dates:
            return "Fechas fuera de rango"
        if self.nulls == self.rows:
            return "Vacío"
        if self.rows > 1 and self.distinct == 1:
            return "Un solo valor" if self.nulls else "Constante"
        if self.rows > 1 and self.distinct == self.rows:
            return "Posible clave"
        return ""


def _weighted_median(values: np.ndarray, counts: np.ndarray) -> float:
    """Mediana de `values` repetidos `counts` veces (promedio de los dos centrales si la cantidad es par)."""
    order = np.argsort(values, kind="stable")
    acc = np.cumsum(counts[order])
    total = int(acc[-1])
    lo = values[order[np.searchsorted(acc, (total - 1) // 2, side="right")]]
    hi = values[order[np.searchsorted(acc, total // 2, side="right")]]
    return (float(lo) + float(hi)) / 2.0


_BOX_POINTS = 200
_CONTINUOUS_DISTINCT = 30  # un entero con menos valores distintos es más una categoría que una medida
_CODE_NAME = re.compile(
    r"(?:^|[_\W])(?:id|cod(?:igo)?|nro|num(?:ero)?|cuit|cuil|cdi|dni|legajo|cp|tel(?:efono)?|anio|año|mes|dia|periodo|clave)(?:[_\W]|$)",
    re.IGNORECASE,
)


def is_continuous(name: str, values: np.ndarray, rows: int) -> bool:
    """Si un número es una medida (importe, cantidad) y no un código, una clave o una categoría."""
    if values.size < 10:
        return False
    if bool((values != np.floor(values)).any()):
        return True
    return values.size >= _CONTINUOUS_DISTINCT and values.size < rows and not _CODE_NAME.search(name)


def _box(values: np.ndarray, counts: np.ndarray) -> Optional[Box]:
    """Cuartiles sobre todas las filas, con interpolación lineal. None si la mitad central es un solo valor."""
    order = np.argsort(values, kind="stable")
    ordered, acc = values[order].astype(np.float64), np.cumsum(counts[order], dtype=np.int64)
    total = int(acc[-1])

    def quantile(q: float) -> float:
        pos = q * (total - 1)
        lo, hi = (float(ordered[np.searchsorted(acc, int(p), side="right")]) for p in (np.floor(pos), np.ceil(pos)))
        return lo + (hi - lo) * (pos - np.floor(pos))

    q1, q2, q3 = quantile(0.25), quantile(0.5), quantile(0.75)
    reach = 1.5 * (q3 - q1)
    if not reach > 0 or not np.isfinite(reach):
        return None
    usual = (ordered >= q1 - reach) & (ordered <= q3 + reach)
    sizes = np.diff(acc, prepend=0)
    inside = ordered[usual]
    far = ordered[~usual]
    if far.size > _BOX_POINTS:  # repartidos en todo el rango, con los dos extremos
        far = far[np.unique(np.linspace(0, far.size - 1, _BOX_POINTS).astype(np.int64))]
    return Box(
        q1, q2, q3, float(inside[0]), float(inside[-1]), int(sizes[ordered < q1 - reach].sum()),
        int(sizes[ordered > q3 + reach].sum()), tuple(far.tolist()),
    )


def _is_date_type(t: pa.DataType) -> bool:
    return pa.types.is_date32(t) or pa.types.is_timestamp(t)


def _numeric_stats(st: FieldStats, values: np.ndarray, counts: np.ndarray, date_type: Optional[pa.DataType]) -> None:
    if values.dtype.kind == "f":
        ok = np.isfinite(values)
        if not ok.all():
            values, counts = values[ok], counts[ok]
    if values.size == 0:
        return
    lo, hi = values.min(), values.max()
    if date_type is not None:
        conv = cqvd._serial_days_to_date if pa.types.is_date32(date_type) else cqvd._serial_days_to_datetime
        st.minimum, st.maximum = conv(float(lo)), conv(float(hi))
        st.bars = _date_bars(np.floor(values.astype(np.float64)).astype(np.int64) - cqvd.QLIK_EPOCH_OFFSET_DAYS, counts)
        return
    st.minimum, st.maximum = lo.item(), hi.item()
    st.median = _weighted_median(values, counts)
    st.mean = float(np.dot(values.astype(np.float64), counts.astype(np.float64)) / counts.sum())
    st.zeros = int(counts[values == 0].sum())
    st.negatives = int(counts[values < 0].sum())
    st.bars = _number_bars(values, counts)
    if is_continuous(st.name, values, st.rows - st.nulls):
        st.box = _box(values, counts)


def _bar_window(values: np.ndarray, counts: np.ndarray) -> tuple[float, float]:
    """Tramo que muestra el histograma: todo o, si hay valores muy alejados, donde está el 99 % de las filas."""
    order = np.argsort(values, kind="stable")
    acc = np.cumsum(counts[order], dtype=np.int64)
    lo, hi = float(values[order[0]]), float(values[order[-1]])
    a = float(values[order[np.searchsorted(acc, 0.005 * acc[-1], side="right")]])
    b = float(values[order[min(np.searchsorted(acc, 0.995 * acc[-1], side="left"), len(order) - 1)]])
    return (a, b) if b > a and hi - lo > 5 * (b - a) else (lo, hi)


def _bin_counts(bins: np.ndarray, counts: np.ndarray, first: int, last: int) -> tuple[int, np.ndarray, int]:
    """Filas por tramo, y las que quedan antes y después."""
    inside = (bins >= first) & (bins <= last)
    main = np.bincount((bins[inside] - first).astype(np.int64), weights=counts[inside], minlength=last - first + 1)
    return int(counts[bins < first].sum()), main.astype(np.int64), int(counts[bins > last].sum())


def _number_bars(values: np.ndarray, counts: np.ndarray) -> list[Bar]:
    lo, hi = _bar_window(values, counts)
    if not hi > lo or not np.isfinite(hi - lo):
        return []
    raw = (hi - lo) / _BARS
    power = 10.0 ** np.floor(np.log10(raw))
    whole = values.dtype.kind in "iu" or bool((values == np.floor(values)).all())
    step = next(m * power for m in (1, 2, 5, 10) if m * power >= raw * 0.999)
    if whole:
        step = max(1.0, round(step))
    # Fuera de estos límites, las etiquetas saldrían todas iguales o con cientos de cifras.
    if step < 1e-9 or max(abs(lo), abs(hi)) >= 1e18:
        return []
    first, last = int(np.floor(lo / step + 1e-9)), int(np.floor(hi / step + 1e-9))
    # Con números enormes y casi iguales, los tramos no se distinguen.
    if last - first > 3 * _BARS or first * step + step == first * step:
        return []
    before, main, after = _bin_counts(np.floor(values / step + 1e-9), counts, first, last)

    def text(edge: int) -> str:
        return format_value(round(edge * step, 10))

    def detail(edge: int) -> str:
        if whole and step == 1:
            return text(edge)
        if whole:
            return f"de {text(edge)} a {format_value(int(edge * step + step - 1))}"
        return f"desde {text(edge)} hasta menos de {text(edge + 1)}"

    bars = [Bar(text(first + i), detail(first + i), int(n)) for i, n in enumerate(main)]
    if before:
        bars.insert(0, Bar(f"< {text(first)}", f"menores que {text(first)}", before, True))
    if after:
        bars.append(Bar(f"≥ {text(last + 1)}", f"desde {text(last + 1)}", after, True))
    return bars


def _date_bars(days: np.ndarray, counts: np.ndarray) -> list[Bar]:
    """Filas por día, mes, año o grupo de años, según cuánto abarcan. `days` se cuenta desde 1970."""
    lo, hi = _bar_window(days, counts)
    if not hi > lo:
        return []
    dates = days.astype("datetime64[D]")
    limits = np.array([int(lo), int(hi)]).astype("datetime64[D]")
    if hi - lo <= 31:
        unit, step = "D", 1
    elif hi - lo <= 366 * 3:
        unit, step = "M", 1
    else:
        years = (hi - lo) / 365.25
        unit, step = "Y", next((m for m in (1, 2, 5, 10, 20, 50, 100, 500) if years / m <= 2 * _BARS), 1000)
    base = 1970 if unit == "Y" else 0

    def number(values: np.ndarray) -> np.ndarray:
        return (values.astype(f"datetime64[{unit}]").astype(np.int64) + base) // step

    first, last = (int(v) for v in number(limits))
    before, main, after = _bin_counts(number(dates), counts, first, last)

    def text(edge: int) -> str:
        if unit == "Y":
            return str(edge * step)
        iso = str(np.datetime64(edge, unit))
        return "/".join(reversed(iso.split("-")))

    def detail(edge: int) -> str:
        return f"{edge * step} a {edge * step + step - 1}" if step > 1 else text(edge)

    bars = [Bar(text(first + i), detail(first + i), int(n)) for i, n in enumerate(main)]
    if before:
        bars.insert(0, Bar(f"< {text(first)}", f"antes de {text(first)}", before, True))
    if after:
        bars.append(Bar(f"> {text(last)}", f"después de {detail(last).split(' a ')[-1]}", after, True))
    return bars


def top_indices(counts: np.ndarray, limit: int, at_least: int = 1) -> np.ndarray:
    """Posiciones de los valores más repetidos; entre iguales, el que aparece primero."""
    found = np.flatnonzero(counts >= at_least)
    if found.size > limit:
        edge = np.partition(counts[found], found.size - limit)[found.size - limit]
        above = found[counts[found] > edge]
        found = np.concatenate([above, found[counts[found] == edge][: limit - above.size]])
    return found[np.argsort(-counts[found].astype(np.int64), kind="stable")]


def read_values(col: cqvd.PreparedColumn, indices: np.ndarray, chars: int = _TOP_CHARS) -> list[Any]:
    """Valores de la tabla de símbolos, con los textos recortados."""
    values = cqvd.materialize_column_chunk(col, indices.astype(np.int64)).to_pylist()
    return [v[:chars] + "…" if isinstance(v, str) and len(v) > chars else v for v in values]


def _blank_texts(texts: pa.Array) -> np.ndarray:
    """Textos sin caracteres o solo con espacios."""
    return pc.or_(pc.equal(pc.utf8_length(texts), 0), pc.utf8_is_space(texts)).to_numpy(zero_copy_only=False)


def _length_stats(st: FieldStats, chunks: Iterable[tuple[np.ndarray, np.ndarray, np.ndarray]]) -> None:
    """Cada bloque: largos, filas de cada uno y cuáles son textos vacíos."""
    total = chars = 0
    st.empties = 0
    by_length: dict[int, int] = {}
    for lengths, counts, blank in chunks:
        used = counts > 0
        if not used.any():
            continue
        st.empties += int(counts[blank].sum())
        lengths, counts = lengths[used].astype(np.int64), counts[used].astype(np.int64)
        lo, hi = int(lengths.min()), int(lengths.max())
        st.len_min = lo if st.len_min is None else min(st.len_min, lo)
        st.len_max = hi if st.len_max is None else max(st.len_max, hi)
        chars += int(np.dot(lengths, counts))
        total += int(counts.sum())
        sizes, where = np.unique(lengths, return_inverse=True)
        for size, rows in zip(sizes.tolist(), np.bincount(where, weights=counts).astype(np.int64).tolist()):
            by_length[size] = by_length.get(size, 0) + rows
    st.len_mean = chars / total if total else None
    if len(by_length) > 1:
        st.length_bars = _number_bars(np.array(list(by_length)), np.array(list(by_length.values())))


def _text_lengths(
    col: cqvd.PreparedColumn, counts: np.ndarray, cancelled: Callable[[], bool], tick: Callable[[int], None]
) -> Iterable[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Largo en caracteres de cada símbolo de texto, sus filas y si está vacío, por bloques de unos 32 MB."""
    offsets = np.asarray(col.str_offsets, dtype=np.int64)
    nsym, lo = len(offsets) - 1, 0
    while lo < nsym and not cancelled():
        hi = int(np.searchsorted(offsets, offsets[lo] + _CHUNK_TEXT_BYTES, side="left"))
        hi = min(max(hi, lo + 1), nsym)
        tags = None if col.str_tags is None else col.str_tags[lo:hi]
        idx = pa.array(np.arange(lo, hi, dtype=np.int64))
        texts = cqvd._materialize_str_slice(col.str_array, idx, [False], chunk_tags=tags)
        yield pc.utf8_length(texts).to_numpy(zero_copy_only=False), counts[lo:hi], _blank_texts(texts)
        tick(int(offsets[hi] - offsets[lo]))
        lo = hi


def _close_map(mm: mmap.mmap) -> None:
    """Cierra el mapeo. Si un error dejó una vista en uso, se libera sola al descartarse, sin tapar ese error."""
    gc.collect()
    try:
        mm.close()
    except BufferError:
        pass


def _index_blocks(mm: mmap.mmap, hdr: cqvd.QvdHeader) -> Iterable[np.ndarray]:
    size = hdr.record_byte_size
    for start in range(0, hdr.no_of_records, _CHUNK_ROWS):
        yield _records(mm, hdr, start, min(_CHUNK_ROWS, hdr.no_of_records - start), size)


def _records(mm: mmap.mmap, hdr: cqvd.QvdHeader, start: int, rows: int, size: Optional[int] = None) -> np.ndarray:
    size = hdr.record_byte_size if size is None else size
    if size == 0:  # todos los campos son constantes: no hay tabla de índices
        return np.empty((rows, 0), dtype=np.uint8)
    flat = np.frombuffer(mm, dtype=np.uint8, count=rows * size, offset=hdr.record_offset + start * size)
    return flat.reshape(rows, size)


def _count_values(ix: np.ndarray, fh: cqvd.QvdFieldHeader, counts: np.ndarray) -> int:
    """Suma en `counts` las apariciones de cada índice y devuelve cuántas filas son nulas."""
    valid = ix[ix >= 0]
    if valid.size:
        partial = np.bincount(valid)
        if partial.size > counts.size:
            raise cqvd.QvdCorruptError(
                f"Índice fuera de rango en '{fh.name}': {partial.size - 1} >= {counts.size}"
            )
        counts[: partial.size] += partial.astype(counts.dtype, copy=False)
    return ix.size - valid.size


_MERGE_MAX_BYTES = 512 * 1024 * 1024


def same_values(col: cqvd.PreparedColumn) -> Optional[np.ndarray]:
    """Para cada valor de la tabla del QVD, la posición del primero que se exporta igual. None si no hay repetidos.

    QlikView puede guardar dos veces lo que en la salida es un solo valor: un 1 como número y otro como texto, o dos
    números distintos con el mismo texto. Un campo guardado de una sola manera no los tiene. En uno de más de
    `_MERGE_MAX_BYTES` no se buscan: habría que tener todos los textos en memoria.
    """
    tags = set(col.sym_tag_counts)
    if col.storage_kind == "empty" or (len(tags) < 2 and not tags & {5, 6}) or col.header.length > _MERGE_MAX_BYTES:
        return None
    values = cqvd.materialize_column_chunk(col, np.arange(col.header.no_of_symbols, dtype=np.int64))
    if pa.types.is_floating(values.type):
        values = pc.add(values, 0.0)  # -0 y 0 son el mismo número
    found = pc.dictionary_encode(values, null_encoding="encode")
    if len(found.dictionary) == len(values):
        return None
    codes = found.indices.to_numpy(zero_copy_only=False)
    _codes, first = np.unique(codes, return_index=True)
    return first[codes]


def merge_counts(counts: np.ndarray, same: Optional[np.ndarray]) -> np.ndarray:
    """Suma en la primera posición las filas de los valores iguales; las demás quedan en cero."""
    if same is None:
        return counts
    merged = np.zeros_like(counts)
    np.add.at(merged, same, counts)
    return merged


def compute_field_stats(
    qvd_path: Path,
    cancel_event: Optional[threading.Event] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    clean: Iterable[str] | limpieza.Specs = (),
) -> Optional[list[FieldStats]]:
    """Calcula las estadísticas de todos los campos. Devuelve None si se canceló.

    Después de cada campo de `clean` van las de su columna `_LIMPIO`, salvo si su texto ocupa más de `_CLEAN_MAX_BYTES`
    y sigue siendo texto: habría que retener todos los valores limpios en memoria.
    """
    specs = limpieza.specs(clean)

    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    rec_bytes = hdr.no_of_records * hdr.record_byte_size
    total = (rec_bytes + sum(fh.length for fh in hdr.fields)) or 1
    done = 0

    def tick(n: int, label: str = "") -> None:
        nonlocal done
        done += n
        if progress is not None:
            progress(min(done / total, 1.0), label)

    out: list[FieldStats] = []
    dtype = np.int32 if hdr.no_of_records < 2**31 else np.int64
    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            counts = [np.zeros(max(fh.no_of_symbols, 0), dtype=dtype) for fh in hdr.fields]
            nulls = [0] * len(hdr.fields)
            for rec in _index_blocks(mm, hdr):
                if cancelled():
                    del rec
                    return None
                for i, fh in enumerate(hdr.fields):
                    nulls[i] += _count_values(cqvd.unpack_field_indices(rec, fh), fh, counts[i])
                tick(rec.size, "Contando valores y nulos")
                del rec
            names = {fh.name.casefold() for fh in hdr.fields}
            for i, fh in enumerate(hdr.fields):
                if cancelled():
                    return None
                if progress is not None:
                    progress(min(done / total, 1.0), f"Analizando {fh.name}")
                cnt, counts[i] = counts[i], np.empty(0, dtype=dtype)
                st = FieldStats(fh.name, "vacio", hdr.no_of_records, nulls[i], int(np.count_nonzero(cnt)))
                out.append(st)
                ops = specs.get(fh.name)
                if f"{fh.name}{limpieza.SUFFIX}".casefold() in names:  # el motor también la omite
                    ops = None
                if st.distinct == 0 and not ops:
                    tick(fh.length, fh.name)
                    continue
                col = cqvd.prepare_symbol_column(mm, hdr, fh)
                before = done
                try:
                    if col.bad_dates is not None:  # se exportan vacías
                        st.bad_dates = int(cnt[col.bad_dates].sum())
                        st.nulls += st.bad_dates
                        cnt[col.bad_dates] = 0
                        st.distinct = int(np.count_nonzero(cnt))
                    cnt = merge_counts(cnt, same_values(col))
                    st.distinct = int(np.count_nonzero(cnt))
                    if st.distinct:
                        _fill_stats(st, col, cnt, cancelled, lambda n, name=fh.name: tick(n, f"Analizando {name}"))
                    if ops and not limpieza.problem(ops, col.arrow_type) and (
                        limpieza.result_type(ops, col.arrow_type) != "string" or fh.length <= _CLEAN_MAX_BYTES
                    ):
                        nulls_now = st.nulls
                        ops_done = _resolved(col, cnt, ops)
                        if limpieza.PREVIOUS in ops:
                            cnt, nulls_now = _carried_counts(mm, hdr, col, ops_done, cancelled)
                        cleaned = _clean_stats(st, col, cnt, ops, ops_done, nulls_now, cancelled) if cnt is not None else None
                        if cleaned is not None:
                            out.append(cleaned)
                finally:
                    cqvd.release_prepared_columns([col])
                    del col
                tick(max(0, fh.length - (done - before)), f"Analizando {fh.name}")
            return None if cancelled() else out
        finally:
            _close_map(mm)


def _clean_stats(
    st: FieldStats, col: cqvd.PreparedColumn, cnt: np.ndarray, user_ops: tuple[str, ...], ops: tuple[str, ...], nulls: int,
    cancelled: Callable[[], bool],
) -> Optional[FieldStats]:
    """Estadísticas de la columna limpia: valores distintos del original pueden pasar a ser el mismo.

    `ops`: las limpiezas ya calculadas; `user_ops`, las que eligió la persona.
    """
    found: dict[Any, int] = {}
    used = np.flatnonzero(cnt)
    fill = limpieza.fill_value(ops)
    if fill is not None and nulls:
        found[fill], nulls = nulls, 0
    for start in range(0, used.size, 50_000):
        if cancelled():
            return None
        part = used[start : start + 50_000]
        values = cqvd.materialize_column_chunk(col, part.astype(np.int64)).to_pylist()
        for value, times in zip(limpieza.clean_batch(values, ops), cnt[part].tolist()):
            if value is None:
                nulls += times
            else:
                found[value] = found.get(value, 0) + times
    out = FieldStats(f"{st.name}{limpieza.SUFFIX}", "vacio", st.rows, nulls, len(found), source=st.name, clean=user_ops)
    if not found:
        return out
    pairs = list(found.items())
    counts = np.array([c for _, c in pairs], dtype=np.int64)
    kind = limpieza.result_type(ops, col.arrow_type)
    if kind == "bool":
        pairs = [(format_value(v), n) for v, n in pairs]
    if kind in ("string", "bool"):
        out.kind = "texto"
        blank = _blank_texts(pa.array([v for v, _ in pairs], pa.string()))
        _length_stats(out, [(np.array([len(v) for v, _ in pairs]), counts, blank)])
    elif kind in ("date32", "timestamp"):
        out.kind = "fecha"
        _date_stats(out, pairs)
    else:
        out.kind = "numero"
        _numeric_stats(out, np.array([v for v, _ in pairs]), counts, None)
    if counts.max() > 1:
        out.top = [(pairs[i][0], int(counts[i])) for i in top_indices(counts, TOP_VALUES)]
        out.top_value, out.top_count = out.top[0]
    return out


def _carried_counts(
    mm: mmap.mmap, hdr: cqvd.QvdHeader, col: cqvd.PreparedColumn, ops: tuple[str, ...], cancelled: Callable[[], bool]
) -> tuple[Optional[np.ndarray], int]:
    """En cuántas filas queda cada símbolo cuando las vacías toman el valor anterior, y cuántas siguen vacías."""
    import filas

    def check() -> None:
        if cancelled():
            raise InterruptedError

    try:
        filled = filas.carry_forward(mm, hdr, col, ops, None, check)
    except InterruptedError:
        return None, 0
    counts = np.zeros(max(col.header.no_of_symbols, 0), dtype=np.int64)
    return counts, _count_values(filled, col.header, counts)


def _resolved(col: cqvd.PreparedColumn, cnt: np.ndarray, ops: tuple[str, ...]) -> tuple[str, ...]:
    """Las operaciones con lo que depende de todo el campo ya calculado. `cnt`: en cuántas filas está cada símbolo."""
    if not limpieza.CALCULATED & set(ops):
        return limpieza.resolve(ops, col.arrow_type)
    used = np.flatnonzero(cnt)
    values = (
        v for start in range(0, used.size, 50_000)
        for v in cqvd.materialize_column_chunk(col, used[start : start + 50_000].astype(np.int64)).to_pylist()
    )
    return limpieza.resolve(ops, col.arrow_type, values, cnt[used].tolist())


def resolve_cleaning(
    mm: mmap.mmap, hdr: cqvd.QvdHeader, specs: limpieza.Specs, check: Callable[[], None] = lambda: None
) -> limpieza.Specs:
    """Las limpiezas de cada campo, con el promedio, la moda o los límites calculados sobre todas las filas del archivo.

    `check` puede lanzar una excepción para cancelar.
    """
    fields = {fh.name: fh for fh in hdr.fields}
    counted = [name for name, ops in specs.items() if limpieza.CALCULATED & set(ops)]
    counts = {name: np.zeros(max(fields[name].no_of_symbols, 0), dtype=np.int64) for name in counted}
    if counted:
        for rec in _index_blocks(mm, hdr):
            check()
            for name in counted:
                _count_values(cqvd.unpack_field_indices(rec, fields[name]), fields[name], counts[name])
            del rec
    out: limpieza.Specs = {}
    for name, ops in specs.items():
        check()
        if name not in counts and not any(op.startswith("completar=") for op in ops):
            out[name] = ops
            continue
        col = cqvd.prepare_symbol_column(mm, hdr, fields[name])
        try:
            out[name] = _resolved(col, counts.get(name, np.empty(0, dtype=np.int64)), ops)
        finally:
            cqvd.release_prepared_columns([col])
            del col
    return out


def resolve_file(qvd_path: Path, specs: limpieza.Specs, cancel_event: Optional[threading.Event] = None) -> Optional[limpieza.Specs]:
    """`resolve_cleaning` de un archivo. None si se canceló."""

    def check() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError

    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    types = lector.guess_types(hdr)
    fits = {name: ops for name, ops in specs.items() if not limpieza.problem(ops, types[name])}
    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            return {**specs, **resolve_cleaning(mm, hdr, fits, check)}
        except InterruptedError:
            return None
        finally:
            _close_map(mm)


def _date_stats(st: FieldStats, pairs: list[tuple[Any, int]]) -> None:
    st.minimum, st.maximum = min(v for v, _ in pairs), max(v for v, _ in pairs)
    days = np.array([v.toordinal() - datetime.date(1970, 1, 1).toordinal() for v, _ in pairs], dtype=np.int64)
    st.bars = _date_bars(days, np.array([c for _, c in pairs], dtype=np.int64))


def _fill_stats(
    st: FieldStats, col: cqvd.PreparedColumn, cnt: np.ndarray, cancelled: Callable[[], bool], tick: Callable[[int], None]
) -> None:
    used = cnt > 0
    date_type = col.arrow_type if _is_date_type(col.arrow_type) else None
    if col.numeric_values is not None:
        st.kind = "fecha" if date_type is not None else "numero"
        _numeric_stats(st, np.asarray(col.numeric_values)[used], cnt[used], date_type)
    elif col.fallback_values is not None:
        pairs = [(v, int(c)) for v, c in zip(col.fallback_values, cnt) if c and v is not None]
        if pa.types.is_string(col.arrow_type):
            st.kind = "texto"
            _length_stats(st, [(
                np.array([len(v) for v, _ in pairs]), np.array([c for _, c in pairs]),
                _blank_texts(pa.array([v for v, _ in pairs], pa.string())),
            )] if pairs else [])
        elif date_type is not None:
            st.kind = "fecha"
            if pairs:
                _date_stats(st, pairs)
        elif pairs:
            st.kind = "numero"
            _numeric_stats(st, np.array([v for v, _ in pairs]), np.array([c for _, c in pairs]), None)
    else:
        st.kind = "texto"
        _length_stats(st, _text_lengths(col, cnt, cancelled, tick))
    present = np.flatnonzero(used)
    st.sample = [v for v in read_values(col, present[:: max(1, present.size // 20)][:20]) if v is not None]
    top = int(cnt.argmax())
    if cnt[top] > 1:
        st.top_count = int(cnt[top])
        st.top_value = cqvd.materialize_column_chunk(col, np.array([top], dtype=np.int64))[0].as_py()
        best = top_indices(cnt, TOP_VALUES)
        st.top = [(v, int(cnt[i])) for v, i in zip(read_values(col, best), best) if v is not None]


# ============================================================================
# Comparación de estadísticas entre dos archivos
# ============================================================================


@dataclass
class FieldDiff:
    """Un campo en dos archivos. `first` o `second` es None si en ese archivo no está."""

    name: str
    first: Optional[FieldStats]
    second: Optional[FieldStats]
    notes: list[str] = field(default_factory=list)  # qué cambió; vacío si las estadísticas son iguales
    notable: bool = False  # conviene mirarlo

    @property
    def status(self) -> str:
        if self.first is None or self.second is None:
            return "Solo en el segundo" if self.first is None else "Solo en el primero"
        return "Revisar" if self.notable else "Cambió" if self.notes else "Igual"


def _relative_change(a: Optional[float], b: Optional[float]) -> float:
    if a is None or b is None or a == b:
        return 0.0
    if not (np.isfinite(a) and np.isfinite(b)):
        return 1.0
    return abs(b - a) / max(abs(a), abs(b))


def compare_stats(first: list[FieldStats], second: list[FieldStats]) -> list[FieldDiff]:
    """Compara campo por campo. Estadísticas iguales no aseguran que los datos lo sean."""
    others = {s.name: s for s in second}
    out: list[FieldDiff] = []
    for a in first:
        b = others.pop(a.name, None)
        diff = FieldDiff(a.name, a, b)
        out.append(diff)
        if b is None:
            diff.notes.append("No está en el segundo archivo")
            diff.notable = True
            continue
        if a.kind != b.kind:
            diff.notes.append(f"Tipo: {KIND_LABELS[a.kind]} → {KIND_LABELS[b.kind]}")
            diff.notable = True
        if (a.nulls, a.rows) != (b.nulls, b.rows) and round(a.null_pct, 2) != round(b.null_pct, 2):
            diff.notes.append(f"Nulos: {format_value(round(a.null_pct, 2))} % → {format_value(round(b.null_pct, 2))} %")
            diff.notable |= abs(a.null_pct - b.null_pct) >= 5
        if a.distinct != b.distinct:
            diff.notes.append(f"Distintos: {format_value(a.distinct)} → {format_value(b.distinct)}")
        if a.kind == b.kind:
            for label, va, vb in (("Mínimo", a.minimum, b.minimum), ("Máximo", a.maximum, b.maximum)):
                if va != vb:
                    diff.notes.append(f"{label}: {format_value(va) or '—'} → {format_value(vb) or '—'}")
            if a.mean != b.mean:
                diff.notes.append(f"Promedio: {format_value(a.mean) or '—'} → {format_value(b.mean) or '—'}")
                diff.notable |= _relative_change(a.mean, b.mean) >= 0.5
            if (a.len_min, a.len_max) != (b.len_min, b.len_max):
                diff.notes.append(
                    f"Largo: {format_value(a.len_min)} a {format_value(a.len_max)} → "
                    f"{format_value(b.len_min)} a {format_value(b.len_max)}"
                )
    out += [FieldDiff(b.name, None, b, ["No está en el primer archivo"], True) for b in others.values()]
    return out


# ============================================================================
# Información técnica
# ============================================================================


@dataclass
class TechnicalInfo:
    """Lo que el encabezado del QVD dice de sí mismo."""

    general: list[tuple[str, str]]
    fields: list[tuple[str, ...]]  # en el orden de TECH_HEADERS
    lineage: list[tuple[str, str]]  # origen y sentencia con que se cargó


TECH_HEADERS = ("Campo", "Formato", "Valores distintos", "Peso de los valores", "% del archivo", "Bits por fila", "Etiquetas", "Comentario")


def technical_info(path: Path) -> TechnicalInfo:
    hdr = cqvd.parse_qvd_header(Path(path))
    root = lector.parse_header_xml(Path(path), lector.read_header_xml(Path(path)))

    def text(tag: str, node: Any = root) -> str:
        return (node.findtext(tag) or "").strip()

    number, rows_bytes = cqvd.format_number, hdr.no_of_records * hdr.record_byte_size
    general = [
        ("Archivo", str(hdr.path)), ("Tabla", hdr.table_name),
        ("Creado (UTC)", text("CreateUtcTime")), ("Versión de QlikView o Qlik Sense", text("QvBuildNo")),
        ("Documento que lo generó", text("CreatorDoc")), ("Comentario", text("Comment")),
        ("Tamaño", f"{cqvd._format_size(hdr.file_size)} ({number(hdr.file_size)} bytes)"),
        ("Filas", number(hdr.no_of_records)), ("Campos", number(len(hdr.fields))), *(("Aviso", text) for text in hdr.notices),
        ("Bytes por fila", number(hdr.record_byte_size)),
        ("Peso de las filas", cqvd._format_size(rows_bytes)),
        ("Peso de los valores distintos", cqvd._format_size(sum(f.length for f in hdr.fields))),
    ]
    comments = [text("Comment", node) for node in root.findall(".//QvdFieldHeader")]
    fields = [
        (
            f.name, f.number_format_type, number(f.no_of_symbols), cqvd._format_size(f.length),
            number(100 * f.length / max(1, hdr.file_size), 1), number(f.bit_width), ", ".join(f.tags), comment,
        )
        for f, comment in zip(hdr.fields, comments)
    ]
    lineage = [(text("Discriminator", n), text("Statement", n)) for n in root.findall(".//LineageInfo")]
    return TechnicalInfo([(k, v) for k, v in general if v], fields, [pair for pair in lineage if any(pair)])


# ============================================================================
# 2. Vista previa de las primeras filas
# ============================================================================


@dataclass
class Preview:
    """Primeras filas de un QVD, por columna y con los textos completos."""

    names: list[str]
    columns: list[list[Any]]
    rows: int
    total_rows: int
    types: list[str] = field(default_factory=list)  # nombres de Arrow
    numbers: dict[str, tuple[list[Any], str]] = field(default_factory=dict)  # número de los campos con número y texto
    skipped: list[str] = field(default_factory=list)  # campos que no se leyeron porque tardarían mucho
    carried: dict[str, list[Any]] = field(default_factory=dict)  # con los vacíos ya completados con el valor anterior


def _prefix_header(mm: mmap.mmap, hdr: cqvd.QvdHeader, fh: cqvd.QvdFieldHeader, needed: int) -> cqvd.QvdFieldHeader:
    """Encabezado recortado a los primeros `needed` símbolos, para no indexar tablas de varios GB."""
    start = hdr.symbol_base_offset + fh.offset
    end, pos = start + fh.length, start
    for _ in range(needed):
        tag = mm[pos] if pos < end else 0
        if tag in (1, 2):
            pos += 5 if tag == 1 else 9
            continue
        if tag not in (4, 5, 6):
            raise cqvd.QvdCorruptError(f"Símbolo desconocido ({tag}) en '{fh.name}'.")
        nul = mm.find(b"\0", pos + {4: 1, 5: 5, 6: 9}[tag], end)
        if nul < 0:
            raise cqvd.QvdCorruptError(f"Texto sin cierre en '{fh.name}'.")
        pos = nul + 1
    return dataclasses.replace(fh, no_of_symbols=needed, length=pos - start)


def _materialize_rows(
    mm: mmap.mmap, hdr: cqvd.QvdHeader, fh: cqvd.QvdFieldHeader, ix: np.ndarray, number: bool = False
) -> pa.Array:
    """Valores de un campo en las filas de `ix`. `number`: el número, si el campo guarda número y texto."""
    needed = int(ix.max()) + 1 if ix.size else 0
    if needed > fh.no_of_symbols:
        raise cqvd.QvdCorruptError(f"Índice fuera de rango en '{fh.name}': {needed - 1} >= {fh.no_of_symbols}")
    uniform = fh.length in (5 * fh.no_of_symbols, 9 * fh.no_of_symbols)
    whole = fh
    if fh.length > _BIG_TABLE_BYTES and not uniform and 0 < needed <= 2_000_000:
        # Los símbolos se guardan por orden de aparición: para las primeras filas alcanzan los primeros.
        fh = _prefix_header(mm, hdr, fh, needed)
    cols = [cqvd.prepare_symbol_column(mm, hdr, fh)]
    try:
        if number:
            try:
                cols.append(lector.dual_number_column(mm, hdr, cols[0]))
            except ValueError as exc:
                if fh is whole or not pa.types.is_string(cols[0].arrow_type):
                    raise cqvd.SelectionError(f"No se puede exportar el número: {exc}") from None
                return pa.nulls(ix.size, pa.float64())  # hay números más adelante, pero no en estas filas
        return cqvd.materialize_column_chunk(cols[-1], ix)
    finally:
        cqvd.release_prepared_columns(cols)


def _is_slow(fh: cqvd.QvdFieldHeader, ix: np.ndarray) -> bool:
    """Para llegar a esos valores habría que recorrer cientos de MB de textos."""
    if fh.length <= _SLOW_TABLE_BYTES or fh.length in (5 * fh.no_of_symbols, 9 * fh.no_of_symbols):
        return False
    return fh.length * (int(ix.max(initial=-1)) + 1) / max(1, fh.no_of_symbols) > _SLOW_TABLE_BYTES


def preview_rows(
    qvd_path: Path,
    limit: int = PREVIEW_ROWS,
    cancel_event: Optional[threading.Event] = None,
    row_numbers: Optional[np.ndarray] = None,
    numbers: Iterable[str] = (),
    quick: Optional[Iterable[str]] = None,
    carry: Optional[limpieza.Specs] = None,
) -> Optional[Preview]:
    """Lee las primeras `limit` filas de todos los campos. Devuelve None si se canceló.

    Con `row_numbers` (las filas que cumplen un filtro) lee las primeras de esas. `numbers`: campos con número y
    texto de los que también se lee el número. `quick`: los únicos campos que se leen aunque tarden; de los demás se
    saltean los textos de varios MB que habría que recorrer casi enteros, y quedan en `skipped`. `carry`: limpiezas ya
    calculadas de los campos que se completan con el valor anterior, que puede estar en una fila que no se ve.
    """
    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    wanted = None if quick is None else set(quick)
    total = hdr.no_of_records if row_numbers is None else len(row_numbers)
    rows = min(limit, total)
    prev = Preview([fh.name for fh in hdr.fields], [], rows, total)
    if rows == 0:
        prev.columns = [[] for _ in hdr.fields]
        prev.types = list(lector.guess_types(hdr).values())
        prev.numbers = {name: ([], "double") for name in numbers}
        return prev
    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            if row_numbers is None:
                rec = _records(mm, hdr, 0, rows).copy()
            else:
                rec = np.concatenate([_records(mm, hdr, int(r), 1) for r in row_numbers[:rows]])
            for fh in hdr.fields:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                ix = cqvd.unpack_field_indices(rec, fh)
                if wanted is not None and fh.name not in wanted and _is_slow(fh, ix):
                    prev.skipped.append(fh.name)
                    continue
                values = _materialize_rows(mm, hdr, fh, ix)
                prev.columns.append(values.to_pylist())
                prev.types.append(str(values.type))
                if fh.name in numbers:
                    values = _materialize_rows(mm, hdr, fh, ix, number=True)
                    prev.numbers[fh.name] = values.to_pylist(), str(values.type)
                if carry and fh.name in carry:
                    prev.carried[fh.name] = _carried_values(mm, hdr, fh, carry[fh.name], rows, row_numbers, cancel_event)
            prev.names = [name for name in prev.names if name not in prev.skipped]
            return prev
        finally:
            _close_map(mm)


def _carried_values(mm, hdr, fh, ops, rows: int, row_numbers: Optional[np.ndarray], cancel_event) -> list[Any]:
    """Lo que hay que limpiar en cada una de las primeras filas cuando las vacías toman el valor anterior."""
    import filas

    def check() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise cqvd.ConversionCancelledError("Cancelado.")

    col = cqvd.prepare_symbol_column(mm, hdr, fh)
    try:
        wanted = np.arange(rows, dtype=np.int64) if row_numbers is None else np.asarray(row_numbers[:rows])
        if limpieza.problem(ops, col.arrow_type):
            return []
        symbols = filas.carry_forward(mm, hdr, col, ops, wanted, check)
        return cqvd.materialize_column_chunk(col, symbols.astype(np.int64)).to_pylist()
    finally:
        cqvd.release_prepared_columns([col])


def output_columns(
    prev: Preview, excluded: Iterable[str], clean: Iterable[str] | limpieza.Specs, renames: dict[str, str], duals: dict[str, str]
) -> list[tuple[str, list[Any], str]]:
    """Las columnas que genera la conversión, en su orden: nombre, valores y tipo.

    `prev` tiene que traer en `numbers` los campos de `duals`.
    """
    out: list[tuple[str, list[Any], str]] = []
    clean = limpieza.specs(clean)
    for name, values, kind in zip(prev.names, prev.columns, prev.types):
        new = renames.get(name, name)
        mode = "texto" if name in excluded else duals.get(name, "texto")
        if name not in excluded and mode != "numero":
            out.append((new, values, kind))
        if name in clean and not limpieza.problem(clean[name], kind):
            out.append((f"{new}_LIMPIO", limpieza.clean_batch(prev.carried.get(name, values), clean[name]), limpieza.result_type(clean[name], kind)))
        if mode != "texto":
            out.append((new if mode == "numero" else f"{new}{cqvd.NUMBER_SUFFIX}", *prev.numbers[name]))
    return out


# ============================================================================
# 3. Tamaño estimado de la salida y espacio en disco
# ============================================================================


def _sample_big_text(
    mm: mmap.mmap, hdr: cqvd.QvdHeader, fh: cqvd.QvdFieldHeader, ix: np.ndarray, spots: int
) -> Optional[pa.Array]:
    """Textos tomados de `spots` zonas de una tabla de símbolos grande, sin indexarla completa.

    No son los de esas filas, pero respetan nulos y repeticiones: alcanza para estimar el tamaño.
    Devuelve None si la tabla no es de texto simple.
    """
    start, end = hdr.symbol_base_offset + fh.offset, hdr.symbol_base_offset + fh.offset + fh.length
    if mm[start] != 4:
        return None
    uniq, inverse = np.unique(ix[ix >= 0], return_inverse=True)
    if uniq.size == 0:
        return pa.nulls(ix.size, pa.string())
    per_spot = -(-uniq.size // spots)
    texts: list[str] = []
    for s in range(spots):
        pos = start + fh.length * s // spots
        if s:
            found = mm.find(b"\0\x04", pos, end)
            if found < 0:
                break
            pos = found + 1
        for _ in range(per_spot):
            if pos >= end or mm[pos] != 4:
                break
            nul = mm.find(b"\0", pos + 1, end)
            if nul < 0:
                break
            texts.append(mm[pos + 1 : nul].decode("utf-8", errors="replace"))
            pos = nul + 1
    if not texts:
        return None
    out: list[Optional[str]] = [None] * ix.size
    for row, u in zip(np.flatnonzero(ix >= 0), inverse.ravel()):
        out[int(row)] = texts[int(u) % len(texts)]
    return pa.array(out, pa.string())


@dataclass
class Sample:
    """Algunos valores distintos de un campo, para mostrar qué le hace una limpieza."""

    values: list[Any]  # si puede haber filas vacías, el primero es None
    kind: str = "string"  # tipo de Arrow
    html: bool = False
    alone: str = ""  # «vacía» si la columna no tiene datos, «casi» si casi no tiene, «única» si tiene un solo valor
    empty: float = 0.0  # qué parte de las filas miradas no tiene dato
    partial: bool = False  # si se miró una parte de las filas


def sample_values(qvd_path: Path, limit: int = 400, cancel_event: Optional[threading.Event] = None) -> Optional[dict[str, Sample]]:
    """Hasta `limit` valores distintos de cada campo. None si se canceló.

    Si puede haber vacíos, y si la columna tiene un solo valor, sale de la cabecera. Cuántas filas están vacías se mira en
    tramos repartidos por el archivo.
    """
    texts = sample_texts(qvd_path, limit, cancel_event)
    if texts is None:
        return None
    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    types = lector.guess_types(hdr)
    out: dict[str, Sample] = {}
    if hdr.file_size == 0:
        return out
    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            for fh in hdr.fields:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                gaps = [None] if fh.bias < 0 else []
                if fh.no_of_symbols <= 0:
                    out[fh.name] = Sample([None], types[fh.name], alone="vacía")
                    continue
                if fh.name in texts:
                    values, html = texts[fh.name]
                    out[fh.name] = Sample([*gaps, *values], html=html)
                    if len(values) == fh.no_of_symbols and not any(v and v.strip() for v in values):
                        out[fh.name].alone = "vacía"
                else:
                    ix = np.arange(min(limit, fh.no_of_symbols), dtype=np.int64)
                    found = _materialize_rows(mm, hdr, _prefix_header(mm, hdr, fh, ix.size) if fh.length > _BIG_TABLE_BYTES else fh, ix)
                    out[fh.name] = Sample([*gaps, *(v for v in dict.fromkeys(found.to_pylist()) if v is not None)], str(found.type))
                if fh.no_of_symbols == 1 and not out[fh.name].alone and hdr.no_of_records > 1:
                    out[fh.name].alone = "única"
            _mark_sparse(mm, hdr, out, limit)
            return out
        finally:
            _close_map(mm)


def value_counts(
    qvd_path: Path, name: str, ops: tuple[str, ...] = (), limit: int = 5000, cancel_event: Optional[threading.Event] = None
) -> Optional[tuple[list[tuple[str, int]], int]]:
    """Los valores de un campo de texto, ya limpios con `ops`, del más al menos frecuente, y cuántos hay. None si se canceló."""
    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    fh = next(f for f in hdr.fields if f.name == name)
    found: dict[str, int] = {}
    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            counts = np.zeros(max(fh.no_of_symbols, 0), dtype=np.int64)
            for rec in _index_blocks(mm, hdr):
                if cancel_event is not None and cancel_event.is_set():
                    del rec
                    return None
                _count_values(cqvd.unpack_field_indices(rec, fh), fh, counts)
                del rec
            col = cqvd.prepare_symbol_column(mm, hdr, fh)
            try:
                used = np.flatnonzero(counts)
                for start in range(0, used.size, 50_000):
                    if cancel_event is not None and cancel_event.is_set():
                        return None
                    part = used[start : start + 50_000]
                    values = cqvd.materialize_column_chunk(col, part).to_pylist()
                    for value, times in zip(limpieza.clean_batch(values, ops) if ops else values, counts[part].tolist()):
                        if value is not None and str(value).strip():
                            found[value] = found.get(value, 0) + times
            finally:
                cqvd.release_prepared_columns([col])
                del col
        finally:
            _close_map(mm)
    return sorted(found.items(), key=lambda p: (-p[1], p[0]))[:limit], len(found)


_SPARSE, _SPARSE_ROWS, _SPARSE_SPOTS = 0.99, 200_000, 100


def _mark_sparse(mm: mmap.mmap, hdr: cqvd.QvdHeader, samples: dict[str, Sample], limit: int) -> None:
    """Anota en qué campos casi todas las filas están sin dato."""
    total, each = hdr.no_of_records, max(1, _SPARSE_ROWS // _SPARSE_SPOTS)
    fields = [fh for fh in hdr.fields if fh.no_of_symbols > 0 and not samples[fh.name].alone]
    if total < 50 or not fields:
        return
    partial = total > _SPARSE_ROWS
    starts = [(total - each) * s // (_SPARSE_SPOTS - 1) for s in range(_SPARSE_SPOTS)] if partial else [0]
    rec = np.concatenate([_records(mm, hdr, start, min(each, total) if partial else total) for start in starts])
    for fh in fields:
        ix = cqvd.unpack_field_indices(rec, fh)
        empty = ix < 0
        values = samples[fh.name].values
        if fh.no_of_symbols <= limit and limpieza.kind_of(samples[fh.name].kind) == "texto" and any(v is not None and not v.strip() for v in values):
            texts = _materialize_rows(mm, hdr, fh, np.arange(fh.no_of_symbols, dtype=np.int64)).to_pylist()
            blank = np.array([v is None or not v.strip() for v in texts] + [True])
            empty = blank[np.where(empty, -1, ix)]
        sample = samples[fh.name]
        sample.empty, sample.partial = float(np.count_nonzero(empty)) / len(rec), partial
        if sample.empty >= _SPARSE:
            sample.alone = "casi"


def sample_texts(
    qvd_path: Path, limit: int = 400, cancel_event: Optional[threading.Event] = None
) -> Optional[dict[str, tuple[list[str], bool]]]:
    """Por cada campo de texto, hasta `limit` valores distintos y si tienen HTML. None si se canceló."""
    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    types = lector.guess_types(hdr)
    out: dict[str, tuple[list[str], bool]] = {}
    with Path(qvd_path).open("rb") as fp:
        if hdr.file_size == 0:
            return out
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            for fh in hdr.fields:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                if types[fh.name] != "string" or fh.no_of_symbols <= 0:
                    continue
                if fh.length > _BIG_TABLE_BYTES:
                    count = min(limit, fh.no_of_symbols)
                    arr = _sample_big_text(mm, hdr, fh, np.arange(count, dtype=np.int64), _SAMPLE_SPOTS)
                    if arr is not None:
                        texts = list(dict.fromkeys(arr.to_pylist()))
                        out[fh.name] = texts, cqvd.texts_have_html(texts)
                        continue
                    fh = _prefix_header(mm, hdr, fh, count)
                col = cqvd.prepare_symbol_column(mm, hdr, fh)
                try:
                    if pa.types.is_string(col.arrow_type):
                        texts = cqvd._sample_symbol_strings(col, limit)
                        out[fh.name] = texts, cqvd.texts_have_html(texts)
                finally:
                    cqvd.release_prepared_columns([col])
                    del col
            return out
        finally:
            _close_map(mm)


def _sample_table(
    mm: mmap.mmap,
    hdr: cqvd.QvdHeader,
    clean_cols: Iterable[str],
    cancelled: Callable[[], bool],
    export_cols: Optional[Iterable[str]] = None,
    row_numbers: Optional[np.ndarray] = None,
    dual_modes: Optional[dict[str, str]] = None,
    marks: int = 0,
) -> Optional[pa.Table]:
    n = hdr.no_of_records if row_numbers is None else len(row_numbers)
    clean = limpieza.specs(clean_cols)
    export = {fh.name for fh in hdr.fields} if export_cols is None else set(export_cols)
    fields = [fh for fh in hdr.fields if fh.name in export or fh.name in clean]
    row_bytes = sum(8 if fh.no_of_symbols == 0 else min(fh.length / fh.no_of_symbols, 1e6) for fh in fields)
    rows = min(n, _SAMPLE_MAX_ROWS, max(200, int(_SAMPLE_TARGET_BYTES / max(row_bytes, 1.0))))
    spots = _SAMPLE_SPOTS if n > rows else 1
    each = max(1, rows // spots)
    starts = [(n - each) * s // max(spots - 1, 1) for s in range(spots)]
    if row_numbers is None:
        rec = np.concatenate([_records(mm, hdr, start, each) for start in starts])
    else:
        rec = np.concatenate([_records(mm, hdr, int(r), 1) for start in starts for r in row_numbers[start : start + each]])
    names: list[str] = []
    arrays: list[pa.Array] = []
    for fh in fields:
        if cancelled():
            return None
        ix = cqvd.unpack_field_indices(rec, fh)
        arr = number = None
        mode = (dual_modes or {}).get(fh.name, "texto") if fh.name in export else "texto"
        if mode == "texto" and fh.length > _BIG_TABLE_BYTES and fh.length not in (5 * fh.no_of_symbols, 9 * fh.no_of_symbols):
            arr = _sample_big_text(mm, hdr, fh, ix, spots)
        if arr is None:
            col = cqvd.prepare_symbol_column(mm, hdr, fh)
            try:
                arr = cqvd.materialize_column_chunk(col, ix)
                if mode != "texto":
                    number = cqvd.materialize_column_chunk(cqvd.dual_number_column(mm, hdr, col), ix)
            finally:
                cqvd.release_prepared_columns([col])
        if fh.name in export and mode != "numero":
            names.append(fh.name)
            arrays.append(arr)
        if number is not None:
            names.append(f"{fh.name}{cqvd.NUMBER_SUFFIX}")
            arrays.append(number)
        if fh.name in clean:
            names.append(f"{fh.name}_LIMPIO")
            arrays.append(pa.array(limpieza.clean_batch(arr.to_pylist(), clean[fh.name]), cqvd.clean_arrow_type(clean[fh.name], arr.type)))
    for i in range(marks):  # las columnas que dicen qué filas son repetidas o tienen atípicos
        names.append(f"__marca_{i}")
        arrays.append(pa.array(np.zeros(len(rec), dtype=bool)))
    return pa.table(arrays, names=names)


def estimate_output_size(
    qvd_path: Path,
    output_format: str = "parquet",
    compression: str = "zstd",
    csv_sep: str = ";",
    csv_compression: str = "none",
    csv_quoting: str = "needed",
    csv_extras: Iterable[str] = (),
    clean_cols: Iterable[str] = (),
    cancel_event: Optional[threading.Event] = None,
    export_cols: Optional[Iterable[str]] = None,
    row_numbers: Optional[np.ndarray] = None,
    dual_modes: Optional[dict[str, str]] = None,
    marks: int = 0,
) -> Optional[int]:
    """Estima los bytes de la salida escribiendo en memoria una muestra de filas con el formato elegido.

    `export_cols` y `row_numbers` limitan los campos y las filas que se van a exportar (None: todos).
    """

    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    if not isinstance(clean_cols, Mapping):
        clean_cols = list(clean_cols)
    export_cols = None if export_cols is None else list(export_cols)
    hdr = cqvd.parse_qvd_header(Path(qvd_path))
    total = hdr.no_of_records if row_numbers is None else len(row_numbers)
    if total == 0 or (export_cols is not None and not list(export_cols) and not list(clean_cols)):
        return 0
    with Path(qvd_path).open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            table = _sample_table(mm, hdr, clean_cols, cancelled, export_cols, row_numbers, dual_modes, marks)
        finally:
            _close_map(mm)
    if table is None or cancelled():
        return None
    buf = io.BytesIO()
    if output_format == "parquet":
        pq.write_table(table, buf, compression=None if compression == "none" else compression)
        # El esquema y el pie se escriben una vez por archivo: no se multiplican por la cantidad de filas.
        meta = pq.read_metadata(io.BytesIO(buf.getvalue()))
        body = sum(
            meta.row_group(g).column(c).total_compressed_size
            for g in range(meta.num_row_groups)
            for c in range(meta.num_columns)
        )
        return int(body * total / table.num_rows) + (buf.tell() - body)
    if output_format == "xlsx":
        import excel

        try:
            data = b"".join(bytes(excel.render(b, 2, {})) for b in table.to_batches())
        except excel.ExcelError:
            return None
        return int(len(zlib.compress(data, 6)) * total / table.num_rows)
    if output_format != "csv":
        raise ValueError(f"Formato de salida no soportado: {output_format}")
    opts = pacsv.WriteOptions(
        include_header=False, delimiter=cqvd.normalize_csv_delimiter(csv_sep), quoting_style=csv_quoting
    )
    if csv_extras:
        table = pa.Table.from_batches([escritores.csv_batch(b, csv_extras) for b in table.to_batches()])
    pacsv.write_csv(table, buf, write_options=opts)
    data = buf.getvalue()
    size = len(data)
    if csv_compression in ("zip", "gzip"):
        size = len(zlib.compress(data, 6))
    elif csv_compression == "zstd":
        size = pa.compress(data, codec="zstd", asbytes=True).__len__()
    return int(size * total / table.num_rows)


def free_space(folder: Path) -> Optional[tuple[str, int]]:
    """Unidad y bytes libres donde está (o se va a crear) `folder`; None si no se puede saber."""
    p = Path(os.path.abspath(folder))
    for candidate in (p, *p.parents):
        if candidate.exists():
            try:
                return (p.anchor.rstrip("\\/") or str(p.anchor)), shutil.disk_usage(candidate).free
            except OSError:
                return None
    return None


# ============================================================================
# 4. Presentación y exportación
# ============================================================================

KIND_LABELS = {"numero": "Número", "logico": "Booleano", "fecha": "Fecha", "texto": "Texto", "vacio": "Sin datos"}


def format_value(v: Any, thousands: bool = True) -> str:
    """Texto legible de un valor: miles con punto y coma decimal, fechas día/mes/año."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Verdadero" if v else "Falso"
    if isinstance(v, datetime.datetime):
        return v.strftime("%d/%m/%Y %H:%M:%S") if v.time() != datetime.time() else v.strftime("%d/%m/%Y")
    if isinstance(v, datetime.date):
        return v.strftime("%d/%m/%Y")
    if isinstance(v, int):
        return cqvd.format_number(v) if thousands else str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        if v == int(v) and abs(v) < 1e15:
            return cqvd.format_number(v) if thousands else str(int(v))
        if abs(v) >= 1e15 or abs(v) < 1e-15:
            return f"{v:.6g}".replace(".", ",")
        if thousands:  # un número chico no puede verse como cero: se ven al menos cuatro cifras
            return cqvd.format_number(v, max(4, 3 - math.floor(math.log10(abs(v))))).rstrip("0").rstrip(",")
        return format(Decimal(repr(v)), "f").replace(".", ",")
    return str(v)


EXPORT_HEADERS = [
    "Campo", "Tipo", "Aviso", "Filas", "Distintos", "Nulos", "% nulos", "Mínimo", "Mediana", "Promedio", "Máximo",
    "Ceros", "Negativos", "Largo mínimo", "Largo promedio", "Largo máximo", "Textos vacíos", "Más frecuente",
    "Apariciones", "% del más frecuente (sobre filas con dato)",
]


def safe_cell(value: Any) -> Any:
    """Un texto que Excel tomaría como fórmula, con un apóstrofo adelante. Solo para informes: los datos no se tocan."""
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def _export_row(s: FieldStats, thousands: bool) -> list[str]:
    values = [
        s.rows, s.distinct, s.nulls, round(s.null_pct, 2), s.minimum, s.median, s.mean, s.maximum, s.zeros,
        s.negatives, s.len_min, None if s.len_mean is None else round(s.len_mean, 1), s.len_max, s.empties,
        s.top_value, s.top_count or None, round(s.top_pct, 2) if s.top_count else None,
    ]
    return [s.name, KIND_LABELS[s.kind], s.notice, *(format_value(v, thousands) for v in values)]


def _safe_stats(s: FieldStats) -> FieldStats:
    return replace(s, name=safe_cell(s.name), top_value=safe_cell(s.top_value))


def export_stats_csv(stats: list[FieldStats], out_path: Path) -> None:
    """CSV con punto y coma, coma decimal y marca UTF-8, para abrir con doble clic en Excel en español."""
    with escritores.saving(out_path, newline="", encoding="utf-8-sig") as fp:
        writer = csv.writer(fp, delimiter=";")
        writer.writerow(EXPORT_HEADERS)
        writer.writerows(_export_row(_safe_stats(s), thousands=False) for s in stats)


def export_diff_csv(diffs: list[FieldDiff], out_path: Path, first: str, second: str) -> None:
    """La comparación, con el valor de cada archivo en columnas separadas."""
    metrics = list(range(1, len(EXPORT_HEADERS)))
    with escritores.saving(out_path, newline="", encoding="utf-8-sig") as fp:
        writer = csv.writer(fp, delimiter=";")
        writer.writerow(["Primer archivo", safe_cell(first)])
        writer.writerow(["Segundo archivo", safe_cell(second)])
        writer.writerow([])
        writer.writerow(
            ["Campo", "Resultado", "Qué cambió", *(f"{EXPORT_HEADERS[i]} ({n}.º)" for i in metrics for n in (1, 2))]
        )
        for d in diffs:
            rows = [_export_row(_safe_stats(s), thousands=False) if s is not None else [""] * len(EXPORT_HEADERS) for s in (d.first, d.second)]
            writer.writerow([safe_cell(d.name), d.status, "; ".join(d.notes), *(row[i] for i in metrics for row in rows)])


def _export_details(stats: list[FieldStats]) -> str:
    """Los gráficos de cada campo como tablas con barras, que se leen igual sin color."""
    esc, parts = html.escape, []

    def block(title: str, rows: list[tuple[str, int]], total: int) -> str:
        top = max((n for _t, n in rows), default=0) or 1
        lines = "".join(
            f'<tr class="d"><td class="v">{esc(t if len(t) <= 80 else t[:80] + "…") or "(vacío)"}</td><td class="b"><i style="width:{100 * n / top:.1f}%"></i></td>'
            f"<td class=n>{cqvd.format_number(n)}</td><td class=n>{cqvd.format_number(100 * n / max(1, total), 1)} %</td></tr>"
            for t, n in rows
        )
        return f'<div><h3>{title}</h3><table class="g">{lines}</table></div>'

    for s in stats:
        used = s.used
        blocks = []
        if s.bars:
            title = "Filas por fecha" if s.kind == "fecha" else "Distribución de los valores"
            blocks.append(block(title, [(b.detail, b.count) for b in s.bars], used))
        if s.repeated:
            title = "Valores más frecuentes" + (f"<br><small>{esc(s.used_note)}</small>" if s.used_note else "")
            blocks.append(block(title, [(format_value(v), n) for v, n in s.repeated[:10]], used))
        if blocks:
            parts.append(f'<details><summary>{esc(s.name)}</summary><div class="gs">{"".join(blocks)}</div></details>')
    return "<h2>Detalle por campo</h2>\n" + "\n".join(parts) if parts else ""


def export_stats_html(stats: list[FieldStats], out_path: Path, title: str) -> None:
    """Página autónoma, sin recursos externos, para documentar o compartir."""
    esc = html.escape
    head = "".join(f"<th>{esc(h)}</th>" for h in EXPORT_HEADERS)
    left = {0, 1, 2, 17}
    body = "\n".join(
        "<tr>" + "".join(
            f'<td{"" if i in left else " class=n"}>{esc(v if len(v) <= 200 else v[:200] + "…")}</td>'
            for i, v in enumerate(_export_row(s, thousands=True))
        ) + "</tr>"
        for s in stats
    )
    rows = cqvd.format_number(stats[0].rows) if stats else "0"
    page = (
        f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><title>Estadísticas de {esc(title)}</title>
<style>
body {{ font: 14px "Segoe UI", sans-serif; color: #14211B; margin: 24px; }}
h1 {{ font-size: 20px; color: #175236; margin: 0 0 4px; }}
p {{ color: #52605A; margin: 0 0 16px; }}
.tabla {{ overflow-x: auto; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid #D5DBD8; padding: 5px 9px; text-align: left; vertical-align: top; }}
th {{ background: #E3EFE8; white-space: nowrap; }}
td.n {{ text-align: right; white-space: nowrap; }}
tr:nth-child(even) td {{ background: #F6F8F7; }}
h2 {{ font-size: 16px; color: #175236; margin: 24px 0 8px; }}
h3 {{ font-size: 13px; margin: 8px 0 6px; }}
summary {{ cursor: pointer; padding: 5px 0; font-weight: 600; }}
.gs {{ display: flex; flex-wrap: wrap; gap: 32px; padding: 0 0 16px 16px; }}
table.g td {{ border: 0; padding: 2px 8px 2px 0; background: none; }}
td.v {{ max-width: 280px; overflow-wrap: anywhere; }}
td.b {{ width: 220px; }}
td.b i {{ display: block; height: 14px; min-width: 2px; background: #2F8A5B; border-radius: 0 4px 4px 0; }}
</style></head><body>
<h1>Estadísticas de {esc(title)}</h1>
<p>{rows} filas · {len(stats)} campos · ConversorQVD {esc(cqvd.__version__)} · {datetime.datetime.now():%d/%m/%Y %H:%M}</p>
<div class="tabla"><table><thead><tr>{head}</tr></thead><tbody>
{body}
</tbody></table></div>
{_export_details(stats)}
</body></html>
"""
    )
    with escritores.saving(out_path) as fp:
        fp.write(page)
