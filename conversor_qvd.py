#!/usr/bin/env python3
"""ConversorQVD: conversor streaming de archivos QlikView (.qvd) a Apache Parquet, CSV o Excel.

Estructura binaria de un archivo QVD (sin compresión):
    [Cabecera XML UTF-8] + [byte NUL \x00] + [Tablas de símbolos] + [Tabla de registros]

1. Cabecera XML:
   Describe la tabla (NoOfRecords, RecordByteSize, Offset) y cada columna
   (FieldName, BitOffset, BitWidth, Bias, NoOfSymbols, Offset, Length, NumberFormat).
2. Tablas de símbolos (una por columna, contiguas tras el NUL de la cabecera):
   Contienen los valores únicos de la columna codificados con un byte de tag:
   - Tag 1: int32 little-endian (5 bytes totales).
   - Tag 2: float64 little-endian (9 bytes totales).
   - Tag 4: string UTF-8 terminado en \x00 (1 + len + 1 bytes).
   - Tag 5: dual_int = int32 + string UTF-8 terminado en \x00 (1 + 4 + len + 1 bytes).
   - Tag 6: dual_flt = float64 + string UTF-8 terminado en \x00 (1 + 8 + len + 1 bytes).
3. Tabla de registros:
   Arreglo de filas de ancho fijo (RecordByteSize bytes por fila). Cada celda guarda un
   índice empaquetado a nivel de bits (BitOffset, BitWidth). Al sumar Bias (que suele ser
   -2 o 0), un resultado negativo representa NULL y >= 0 indexa la tabla de símbolos.

Características principales:
- Acepta una carpeta, un archivo .qvd, múltiples archivos .qvd o modo interactivo.
- Exporta a Apache Parquet (.parquet), CSV (.csv / .zip / .csv.gz / .csv.zst) o Excel (.xlsx) en streaming
  con memoria acotada, protegiendo textos con saltos de línea mediante comillas RFC-4180.
- Determina tipos mirando símbolos binarios reales + XML (evita pérdida silenciosa cuando
  el XML dice FIX pero la columna contiene texto).
- Opcionalmente genera columnas <COL>_LIMPIO sin HTML ni entidades, conservando párrafos.
- Verifica el archivo generado contra los bytes crudos del QVD y perfila columnas/tipos.
"""

from __future__ import annotations

__version__ = "1.10.1"

import argparse
import csv
import datetime
import errno
import gzip
import html
import io
import json
import mmap
import os
import re
import shlex
import struct
import sys
import threading
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

import constancia
import escritores
import excel
import limpieza
import terminal
from escritores import (  # noqa: F401 - también se usan desde afuera como conversor_qvd.X
    UTF8_BOM, VALID_CSV_QUOTING, ParallelZipStream, normalize_csv_delimiter, open_writer,
)
from lector import (  # noqa: F401 - también se usan desde afuera como conversor_qvd.X
    QLIK_EPOCH_DATE, QLIK_EPOCH_DT, QLIK_EPOCH_OFFSET_DAYS, US_PER_DAY, PreparedColumn, QvdCorruptError,
    QvdFieldHeader, QvdHeader, QvdReader, _decode_utf8, _format_tag_counts, _materialize_str_slice, _serial_days_to_date,
    _serial_days_to_datetime, choose_chunk_rows, dual_number_column, find_dual_fields, materialize_column_chunk,
    parse_qvd_header, prepare_symbol_column, release_prepared_columns, unpack_field_indices,
)

VALID_FORMATS = ("parquet", "csv", "xlsx")
FORMAT_NAMES = {"parquet": "Parquet", "csv": "CSV", "xlsx": "Excel", "duckdb": "DuckDB"}
DATABASE = "duckdb"  # una sola base con una tabla por archivo: la arma `base_duckdb.py`
VALID_COMPRESSIONS = ("zstd", "snappy", "gzip", "none")
VALID_CSV_COMPRESSIONS = ("none", "zip", "gzip", "zstd")
DUAL_MODES = ("texto", "numero", "ambos")  # qué exportar de un campo que guarda número y texto
NUMBER_SUFFIX = "_NUMERO"  # columna que se agrega con «ambos»


# ============================================================================
# 0. Aprovechamiento de los núcleos de la PC
# ============================================================================

# La limpieza HTML se reparte en procesos solo desde esta cantidad de textos nuevos por lote:
# por debajo, el costo de enviarlos a otro proceso supera la ganancia.
PARALLEL_CLEAN_MIN_TEXTS = 2000
MAX_CLEAN_PROCESSES = 8


@dataclass(frozen=True)
class ParallelPlan:
    """Cuántos núcleos usa una conversión: hilos para comprimir el ZIP y procesos para limpiar HTML."""

    cpus: int
    workers: int
    zip_threads: int
    clean_processes: int

    def describe(self) -> str:
        limpieza = (
            f"limpieza HTML en {self.clean_processes} procesos"
            if self.clean_processes
            else "limpieza HTML en 1 núcleo"
        )
        hilos = "1 hilo" if self.zip_threads == 1 else f"{self.zip_threads} hilos"
        return f"{self.workers} de {self.cpus} núcleos lógicos: compresión en {hilos}, {limpieza}"


def plan_parallelism(workers: Optional[int] = None) -> ParallelPlan:
    """Reparte los núcleos disponibles. `workers` limita cuántos usar (None o 0: todos).

    Con 1 a 3 núcleos la limpieza HTML queda en el proceso principal, como en versiones anteriores:
    en esas PC, los procesos extra competirían con la compresión y no ganarían tiempo.
    """
    cpus = max(1, os.cpu_count() or 1)
    usar = cpus if not workers or workers <= 0 else max(1, min(int(workers), cpus))
    procesos = min(MAX_CLEAN_PROCESSES, usar // 2) if usar >= 4 else 0
    return ParallelPlan(cpus=cpus, workers=usar, zip_threads=usar, clean_processes=procesos)


class ConversionCancelledError(Exception):
    """Se lanza cuando el usuario solicita cancelar una conversión en curso."""


class SelectionError(ValueError):
    """Campos o filtro de filas mal elegidos. El mensaje ya está escrito para la persona."""


def describe_error(exc: BaseException) -> str:
    """Explica un error en palabras del usuario; el detalle técnico queda en el registro."""
    if isinstance(exc, (QvdCorruptError, IndexError, struct.error)):
        return "El archivo está dañado o incompleto. Volvé a copiarlo o a generarlo desde QlikView."
    if isinstance(exc, SelectionError):
        return str(exc)
    if isinstance(exc, escritores.ProtectedFileError):
        return str(exc.strerror)
    if isinstance(exc, NotImplementedError):
        return "El QVD está comprimido y este conversor no lo admite. Generalo sin compresión desde QlikView."
    if isinstance(exc, PermissionError):
        return (
            "No se pudo acceder al archivo o a la carpeta de salida. "
            "Puede estar en uso por otro programa o faltar permisos."
        )
    if isinstance(exc, MemoryError):
        return "No alcanzó la memoria disponible. Cerrá otros programas y volvé a intentar."
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112):
            return "No hay espacio suficiente en el disco de la carpeta de salida."
        if isinstance(exc, FileNotFoundError):
            return "No se encontró el archivo o la carpeta. Revisá que la ruta exista y la unidad esté conectada."
        return "No se pudo leer el archivo o escribir la salida. Revisá la ruta, el disco y la conexión de red."
    return "Ocurrió un error al procesar el archivo. El detalle está en el registro de ejecución."


# ============================================================================
# 1. Informe por columna (la lectura del QVD está en lector.py)
# ============================================================================


@dataclass
class ColumnProfile:
    """Resultado de inspección o perfilado DuckDB con la recomendación de tipo."""

    name: str
    xml_format: str
    symbol_summary: str
    parquet_type: str
    total_rows: int
    null_count: int      # -1 cuando se ejecuta en modo --inspect-only
    recommendation: str
    notes: str = ""


# ============================================================================
# 2. Limpieza opcional de HTML (<COL>_LIMPIO) y autodetección de columnas
# ============================================================================

_RE_HTML_STYLE_SCRIPT = re.compile(
    r"<(?:style|script)\b[^>]*>.*?</(?:style|script)>", re.IGNORECASE | re.DOTALL
)
_RE_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_RE_HTML_BLOCK_BREAK = re.compile(
    r"<(?:br\s*/?|/(?:p|div|li|tr|h[1-6]|blockquote))>", re.IGNORECASE
)
# Como en un navegador, una etiqueta empieza pegada al «<»: en «a < b y c > d» no hay ninguna.
_RE_HTML_TAG = re.compile(r"</?[A-Za-z][^>]*>|<[!?][^>]*>")
_RE_HORIZ_WS = re.compile(r"[ \t]+")
_RE_NL_SURROUND_WS = re.compile(r"[ \t]*\r?\n[ \t]*")
_RE_MULTI_NL = re.compile(r"\n{3,}")

# Regex estrictos para autodetección (exigen '>' de cierre y etiquetas/entidades HTML conocidas
# para no confundir cadenas ofuscadas ni expresiones como 'a < b' o 'x & y').
_RE_HTML_DETECT_TAG = re.compile(
    r"</?(?:p|br|div|span|b|i|u|strong|em|ul|ol|li|table|tr|td|th|a|font|html|body|style|script|blockquote|h[1-6])(?:\s[^>]*)?/?>",
    re.IGNORECASE,
)
_RE_HTML_DETECT_ENT = re.compile(
    r"&(?:nbsp|aacute|eacute|iacute|oacute|uacute|Aacute|Eacute|Iacute|Oacute|Uacute|"
    r"ntilde|Ntilde|uuml|Uuml|quot|amp|lt|gt|ldquo|rdquo|lsquo|rsquo|mdash|ndash|"
    r"deg|ordm|ordf|iquest|iexcl|bull|hellip|middot|#[0-9]{2,5}|#x[0-9a-fA-F]{2,4});"
)


def clean_html_text(text: Optional[str]) -> Optional[str]:
    """Quita etiquetas HTML, decodifica entidades y normaliza espacios conservando párrafos."""
    if text is None:
        return None
    s = text
    # Eliminamos estilos/comentarios/tags antes de html.unescape para no borrar texto literal en &lt;tag&gt;.
    if "<" in s:
        if "<!--" in s:
            s = _RE_HTML_COMMENT.sub("", s)
        if "<s" in s or "<S" in s:
            s = _RE_HTML_STYLE_SCRIPT.sub("", s)
        s = _RE_HTML_BLOCK_BREAK.sub("\n", s)
        if "<" in s:
            s = _RE_HTML_TAG.sub("", s)
    if "&" in s:
        s = html.unescape(s)
    # html.unescape convierte &nbsp; / &#160; en U+00A0; lo pasamos a espacio ASCII común.
    if "\xa0" in s:
        s = s.replace("\xa0", " ")
    # split()/join() en C es mucho más rápido que regex de espacios y preserva párrafos (\n / \n\n).
    if "\n" in s or "\r" in s:
        if "\r" in s:
            s = s.replace("\r\n", "\n").replace("\r", "\n")
        lines: list[str] = []
        blank_run = 0
        for ln in s.split("\n"):
            cleaned_ln = " ".join(ln.split())
            if cleaned_ln:
                lines.append(cleaned_ln)
                blank_run = 0
            elif lines and blank_run == 0:
                lines.append("")
                blank_run = 1
        if lines and not lines[-1]:
            lines.pop()
        return "\n".join(lines)
    if "  " in s or "\t" in s:
        return " ".join(s.split())
    return s.strip(" \t")


class HtmlCleanPool:
    """Limpia lotes de textos HTML repartiéndolos en varios procesos.

    Los procesos se crean recién cuando un lote tiene muchos textos nuevos. Si no se pueden crear o fallan,
    la limpieza sigue en el proceso principal, con el mismo resultado: `fallback_reason` explica por qué.
    """

    def __init__(self, processes: int) -> None:
        self.processes = max(0, int(processes))
        self.used = False
        self.fallback_reason: Optional[str] = None
        self._pool: Optional[ProcessPoolExecutor] = None

    def clean(self, values: list[Optional[str]], ops: tuple[str, ...] = limpieza.HTML) -> list[Any]:
        # Las otras limpiezas son tan rápidas que repartirlas no conviene.
        if "html" not in ops or self.processes < 2 or self.fallback_reason is not None or len(values) < PARALLEL_CLEAN_MIN_TEXTS:
            return limpieza.clean_batch(values, ops)
        step = -(-len(values) // (self.processes * 2))
        parts = [values[i : i + step] for i in range(0, len(values), step)]
        try:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(self.processes, initializer=terminal.ignore_ctrl_c)
            out = [v for part in self._pool.map(limpieza.clean_batch, parts, [ops] * len(parts)) for v in part]
            self.used = True
            return out
        except Exception as exc:  # noqa: BLE001 - p. ej. BrokenProcessPool o permisos para crear procesos
            self.fallback_reason = f"{type(exc).__name__}: {exc}".strip(": ")
            self.close()
            return limpieza.clean_batch(values, ops)

    def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)


def clean_arrow_type(ops: Iterable[str], source: Any = "string") -> pa.DataType:
    """Tipo de la columna limpia de un campo de tipo `source`."""
    types = {"double": pa.float64(), "date32": pa.date32(), "int64": pa.int64(), "timestamp": pa.timestamp("us"), "bool": pa.bool_()}
    return types.get(limpieza.result_type(ops, source), pa.string())


def clean_html_arrow_array(arr: pa.Array) -> pa.Array:
    """Genera el pa.Array limpio correspondiente a un lote pa.string()."""
    return pa.array([clean_html_text(v) for v in arr.to_pylist()], type=pa.string())


def clean_html_chunk_from_indices(
    arr: pa.Array,
    idx: np.ndarray,
    cache: Optional[dict[int, str]] = None,
    max_cache_size: int = 100_000,
    cleaner: Optional[HtmlCleanPool] = None,
    ops: tuple[str, ...] = limpieza.HTML,
    failed: Optional[set[int]] = None,
) -> pa.Array:
    """Limpia un lote deduplicando índices de símbolo repetidos y reutilizando caché.

    Con `cleaner`, los textos nuevos del lote se limpian en varios procesos; el resultado es el mismo. En `failed` se
    anotan los símbolos que no se pudieron convertir al tipo pedido.
    """
    out_type = clean_arrow_type(ops, arr.type)
    fill = limpieza.fill_value(ops)
    n_rows = int(idx.shape[0])
    if n_rows == 0:
        return pa.array([], type=out_type)

    neg_mask = idx < 0
    has_nulls = bool(np.any(neg_mask))
    if has_nulls and bool(np.all(neg_mask)):
        return pa.nulls(n_rows, type=out_type) if fill is None else pa.repeat(pa.scalar(fill, out_type), n_rows)

    valid_positions = np.flatnonzero(~neg_mask) if has_nulls else None
    valid_syms = idx[valid_positions] if valid_positions is not None else idx

    # En QVD muchas filas comparten el mismo índice de símbolo; limpiamos cada símbolo único 1 vez.
    uniq_sym, first_rel, inv = np.unique(valid_syms, return_index=True, return_inverse=True)
    n_uniq = int(uniq_sym.shape[0])
    uniq_cleaned: list[Any] = [None] * n_uniq

    if cache is not None:
        uncached_k: list[int] = []
        uncached_pos: list[int] = []
        for k in range(n_uniq):
            sym_id = int(uniq_sym[k])
            cached = cache.get(sym_id)
            if cached is not None:
                uniq_cleaned[k] = cached
            else:
                uncached_k.append(k)
                abs_pos = int(valid_positions[first_rel[k]]) if valid_positions is not None else int(first_rel[k])
                uncached_pos.append(abs_pos)
    else:
        uncached_k = list(range(n_uniq))
        uncached_pos = [
            int(valid_positions[first_rel[k]]) if valid_positions is not None else int(first_rel[k])
            for k in uncached_k
        ]

    if uncached_k:
        raw_vals = pc.take(arr, pa.array(uncached_pos, type=pa.int64())).to_pylist()
        cleaned_vals = cleaner.clean(raw_vals, ops) if cleaner is not None else limpieza.clean_batch(raw_vals, ops)
        for k, raw, cleaned in zip(uncached_k, raw_vals, cleaned_vals):
            uniq_cleaned[k] = cleaned
            if failed is not None and limpieza.not_converted(raw, cleaned, ops):
                failed.add(int(uniq_sym[k]))
            if (
                cache is not None
                and cleaned is not None
                and len(cache) < max_cache_size
                and (not isinstance(cleaned, str) or len(cleaned) <= 8192)
            ):
                cache[int(uniq_sym[k])] = cleaned

    uniq_pa = pa.array(uniq_cleaned, type=out_type)
    if has_nulls:
        full_inv = np.zeros(n_rows, dtype=np.int64)
        full_inv[valid_positions] = inv
        pa_inv = pa.array(full_inv, mask=neg_mask, type=pa.int64())
    else:
        pa_inv = pa.array(inv, type=pa.int64())
    out = pc.take(uniq_pa, pa_inv)
    return out if fill is None or not out.null_count else pc.fill_null(out, pa.scalar(fill, out_type))


def _parse_clean_html_spec(raw: Optional[str]) -> tuple[bool, list[str], dict[str, list[str]]]:
    """Interpreta --clean-html ('auto', 'COL', 'TABLA:COL') -> (auto, global_cols, per_file_cols)."""
    if raw is None or not raw.strip():
        return False, [], {}
    auto_detect = False
    global_cols: list[str] = []
    per_file_cols: dict[str, list[str]] = {}
    seen_global: set[str] = set()
    seen_per_file: dict[str, set[str]] = {}

    for part in raw.split(","):
        tok = part.strip().strip('"').strip("'")
        if not tok:
            continue
        if ":" in tok:
            file_part, col_part = tok.split(":", 1)
            file_tok = file_part.strip().strip('"').strip("'")
            col_tok = col_part.strip().strip('"').strip("'")
            if not file_tok or not col_tok:
                continue
            fkey = file_tok.lower()
            if fkey.endswith(".qvd"):
                fkey = fkey[:-4]
            col_low = col_tok.lower()
            bucket_seen = seen_per_file.setdefault(fkey, set())
            if col_low not in bucket_seen:
                bucket_seen.add(col_low)
                per_file_cols.setdefault(fkey, []).append(col_tok)
            continue

        low = tok.lower()
        if low == "auto":
            auto_detect = True
        elif low not in seen_global:
            seen_global.add(low)
            global_cols.append(tok)

    return auto_detect, global_cols, per_file_cols


def get_explicit_clean_cols_for_file(
    qvd_path: Path,
    global_cols: list[str],
    per_file_cols: Optional[dict[str, list[str]]] = None,
) -> list[str]:
    """Combina columnas globales y específicas de un archivo QVD sin duplicar (case-insensitive)."""
    combined: list[str] = []
    seen_lower: set[str] = set()

    def _add(col_name: str) -> None:
        low = col_name.lower()
        if low not in seen_lower:
            seen_lower.add(low)
            combined.append(col_name)

    for c in global_cols:
        _add(c)
    if per_file_cols:
        stem_low = qvd_path.stem.lower()
        name_low = qvd_path.name.lower()
        for key in (stem_low, name_low):
            for c in per_file_cols.get(key, []):
                _add(c)
    return combined


def _sample_symbol_strings(col: PreparedColumn, max_samples: int = 500) -> list[str]:
    """Obtiene hasta `max_samples` strings distribuidos de la tabla de símbolos sin retener mmap."""
    nsym = col.header.no_of_symbols
    if not pa.types.is_string(col.arrow_type) or nsym <= 0:
        return []
    count = min(nsym, max_samples)
    raw_idxs = np.linspace(0, nsym - 1, num=count, dtype=np.int64)
    seen_idx: set[int] = set()
    indices: list[int] = []
    for x in raw_idxs:
        ix = int(x)
        if ix not in seen_idx:
            seen_idx.add(ix)
            indices.append(ix)

    samples: list[str] = []
    if (
        col.storage_kind == "large_binary_str"
        and col.str_mv is not None
        and col.str_offsets is not None
    ):
        for sym_i in indices:
            s_off = int(col.str_offsets[sym_i])
            e_off = int(col.str_offsets[sym_i + 1])
            prefix = 1 if col.str_tags is None else {4: 1, 5: 5, 6: 9}[int(col.str_tags[sym_i])]
            raw = bytes(col.str_mv[s_off + prefix : e_off - 1])
            s, _ = _decode_utf8(raw)
            samples.append(s)
    elif col.storage_kind == "fallback_list" and col.fallback_values is not None:
        for sym_i in indices:
            v = col.fallback_values[sym_i]
            if isinstance(v, str):
                samples.append(v)
    return samples


def find_numeric_fields(header: QvdHeader) -> set[str]:
    """Nombres de los campos con todos sus símbolos numéricos puros (no admiten limpieza HTML).

    Lee solo el tag de hasta 1000 símbolos por campo. Ante la duda no incluye el campo.
    """
    numeric: set[str] = set()
    with header.path.open("rb") as fp:
        for fh in header.fields:
            size = {5 * fh.no_of_symbols: 5, 9 * fh.no_of_symbols: 9}.get(fh.length)
            if fh.no_of_symbols <= 0 or size is None:
                continue
            tag = b"\x01" if size == 5 else b"\x02"
            start = header.symbol_base_offset + fh.offset
            for i in np.linspace(0, fh.no_of_symbols - 1, num=min(fh.no_of_symbols, 1000), dtype=np.int64):
                fp.seek(start + int(i) * size)
                if fp.read(1) != tag:
                    break
            else:
                numeric.add(fh.name)
    return numeric


def texts_have_html(samples: list[str]) -> bool:
    n = len(samples)
    if n == 0:
        return False
    tag_hits = sum(1 for s in samples if "<" in s and _RE_HTML_DETECT_TAG.search(s))
    ent_hits = sum(1 for s in samples if "&" in s and _RE_HTML_DETECT_ENT.search(s))
    # En tablas pequeñas/sintéticas alcanza 1 tag; en grandes exigimos >=2% tags o >=5% entidades.
    return tag_hits >= (1 if n <= 20 else max(2, int(n * 0.02))) or ent_hits >= max(2, int(n * 0.05))


def detect_html_columns(cols: list[PreparedColumn], sample_limit: int = 500) -> list[str]:
    """Detecta columnas string con presencia real de etiquetas o entidades HTML."""
    return [c.header.name for c in cols if texts_have_html(_sample_symbol_strings(c, max_samples=sample_limit))]


def resolve_clean_html_columns(
    cols: list[PreparedColumn],
    auto_detect: bool,
    explicit_cols: list[str],
    file_label: str,
    ops: Optional[limpieza.Specs] = None,
) -> list[str]:
    """Las columnas que se pueden limpiar. `ops`: las operaciones de cada una, en minúsculas; sin ellas, quitar el HTML."""
    if not auto_detect and not explicit_cols:
        return []

    by_lower = {c.header.name.lower(): c for c in cols}
    existing_lower = set(by_lower.keys())
    selected_lower: set[str] = set()

    for req in explicit_cols:
        req_low = req.lower()
        col = by_lower.get(req_low)
        if col is None:
            print(f"[INFO] {file_label}: columna '{req}' no existe en este QVD; omitida para _LIMPIO.")
            continue
        selected_lower.add(req_low)

    if auto_detect:
        for det_name in detect_html_columns(cols):
            selected_lower.add(det_name.lower())

    resolved: list[str] = []
    for col in cols:
        name = col.header.name
        if name.lower() not in selected_lower:
            continue
        wrong = limpieza.problem((ops or {}).get(name.lower(), limpieza.HTML), col.arrow_type)
        if wrong:
            print(f"[AVISO] {file_label}: no se limpia '{name}'. {wrong}.")
            continue
        clean_name = f"{name}_LIMPIO"
        if clean_name.lower() in existing_lower:
            print(
                f"[AVISO] {file_label}: ya existe la columna '{clean_name}'; "
                f"se omite limpieza de '{name}' para evitar colisión."
            )
            continue
        resolved.append(name)

    return resolved


# ============================================================================
# 3. Separador CSV y ruta de salida (la escritura está en escritores.py)
# ============================================================================


# Separadores que se pueden sugerir, en orden de preferencia. Todos pasan `normalize_csv_delimiter`.
CSV_DELIMITER_CANDIDATES = ";,\t|~^#@$%*!?=/&_<>()[]{}`\\"
# Los que se cuentan valor por valor; del resto solo se averigua si aparecen (mucho más rápido).
CSV_DELIMITERS_COUNTED = ";,\t|"
_SCAN_CHUNK_BYTES = 64 * 1024 * 1024


@dataclass
class DelimiterScan:
    """Dónde aparece cada separador posible dentro de los textos de un QVD.

    `hits[sep][columna]` cuenta valores distintos (de la tabla de símbolos), no filas: un mismo texto
    repetido en muchas filas cuenta una vez. Solo es exacto para los separadores de `counted`; para el
    resto vale 1 si el carácter aparece en esa columna. `header_hits` lista columnas cuyo nombre lleva el
    separador y `newline_hits`, los valores con saltos de línea por columna.
    """

    path: Path
    text_columns: int = 0
    hits: dict[str, dict[str, int]] = field(default_factory=dict)
    header_hits: dict[str, list[str]] = field(default_factory=dict)
    newline_hits: dict[str, int] = field(default_factory=dict)
    counted: str = CSV_DELIMITERS_COUNTED

    def values_with(self, sep: str) -> int:
        return sum(self.hits.get(sep, {}).values())

    def is_clean(self, sep: str) -> bool:
        return not self.hits.get(sep) and not self.header_hits.get(sep)


def _count_symbols_with_byte(
    mm: mmap.mmap, base: int, offsets: np.ndarray, prefix: np.ndarray | int, lo: int, hi: int, byte: int
) -> int:
    """Cuenta los símbolos [lo, hi) cuyo texto (sin tag ni parte numérica) contiene `byte`."""
    start, end = int(offsets[lo]), int(offsets[hi])
    data = np.frombuffer(mm, dtype=np.uint8, count=end - start, offset=base + start)
    pos = np.flatnonzero(data == byte) + start
    del data
    if pos.size == 0:
        return 0
    idx = np.searchsorted(offsets, pos, side="right") - 1
    pre = prefix if isinstance(prefix, int) else prefix[idx]
    idx = idx[(pos - offsets[idx]) >= pre]
    if idx.size == 0:
        return 0
    return int(np.count_nonzero(np.diff(idx))) + 1


def scan_csv_delimiters(
    qvd_path: Path,
    candidates: str = CSV_DELIMITER_CANDIDATES,
    cancel_event: Optional[threading.Event] = None,
    progress: Optional[Callable[[float], None]] = None,
) -> Optional[DelimiterScan]:
    """Revisa en qué textos del QVD aparece cada separador posible y si hay saltos de línea.

    Lee solo la tabla de símbolos (valores distintos), por bloques de 64 MB. Para cada bloque busca
    primero si el carácter está (búsqueda rápida) y solo entonces cuenta los valores. Devuelve None si
    se canceló.
    """
    qvd_path = Path(qvd_path)
    hdr = parse_qvd_header(qvd_path)
    scan = DelimiterScan(path=qvd_path)
    checks = list(dict.fromkeys(candidates + "\n\r"))
    exact = set(CSV_DELIMITERS_COUNTED + "\n\r")
    for fh in hdr.fields:
        for sep in candidates:
            if sep in fh.name:
                scan.header_hits.setdefault(sep, []).append(fh.name)
    total = sum(fh.length for fh in hdr.fields) or 1
    done = 0
    with qvd_path.open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            for fh in hdr.fields:
                if cancel_event is not None and cancel_event.is_set():
                    return None
                cols = [prepare_symbol_column(mm, hdr, fh)]
                try:
                    col = cols[0]
                    if not pa.types.is_string(col.arrow_type):
                        pass
                    elif col.storage_kind == "fallback_list" and col.fallback_values is not None:
                        scan.text_columns += 1
                        textos = [v for v in col.fallback_values if isinstance(v, str)]
                        for ch in checks:
                            n = sum(1 for v in textos if ch in v) if ch in exact else int(any(ch in v for v in textos))
                            if n:
                                scan.hits.setdefault(ch, {})[fh.name] = n
                    elif col.storage_kind == "large_binary_str" and col.str_offsets is not None:
                        scan.text_columns += 1
                        base = hdr.symbol_base_offset + fh.offset
                        offsets = np.asarray(col.str_offsets, dtype=np.int64)
                        if col.str_tags is None:
                            prefix: np.ndarray | int = 1
                        else:
                            prefix = np.array([0, 0, 0, 0, 1, 5, 9], dtype=np.int64)[col.str_tags]
                        nsym = len(offsets) - 1
                        counts: dict[str, int] = {}
                        lo = 0
                        while lo < nsym:
                            if cancel_event is not None and cancel_event.is_set():
                                return None
                            hi = int(np.searchsorted(offsets, offsets[lo] + _SCAN_CHUNK_BYTES, side="left"))
                            hi = min(max(hi, lo + 1), nsym)
                            a, b = base + int(offsets[lo]), base + int(offsets[hi])
                            for ch in checks:
                                if ch not in exact and ch in counts:
                                    continue
                                code = ord(ch)
                                if mm.find(bytes((code,)), a, b) != -1:
                                    if ch not in exact:
                                        # El byte está en el bloque; confirmamos que cae en el texto y no en
                                        # el tag o la parte numérica de un dual antes de marcarlo.
                                        if col.str_tags is None or _count_symbols_with_byte(
                                            mm, base, offsets, prefix, lo, hi, code
                                        ):
                                            counts[ch] = 1
                                        continue
                                    n = _count_symbols_with_byte(mm, base, offsets, prefix, lo, hi, code)
                                    if n:
                                        counts[ch] = counts.get(ch, 0) + n
                            done += b - a
                            if progress is not None:
                                progress(min(done / total, 1.0))
                            lo = hi
                        for ch, n in counts.items():
                            scan.hits.setdefault(ch, {})[fh.name] = n
                finally:
                    release_prepared_columns(cols)
                    del cols
                if not (pa.types.is_string(col.arrow_type) and col.storage_kind == "large_binary_str"):
                    done += fh.length
                    if progress is not None:
                        progress(min(done / total, 1.0))
        finally:
            mm.close()
    for ch in "\n\r":
        for name, n in scan.hits.pop(ch, {}).items():
            scan.newline_hits[name] = max(scan.newline_hits.get(name, 0), n)
    return scan


def suggest_csv_delimiter(scans: list[DelimiterScan], candidates: str = CSV_DELIMITER_CANDIDATES) -> Optional[str]:
    """Primer separador de la lista que no aparece en ningún texto ni nombre de columna de `scans`."""
    for sep in candidates:
        if all(s.is_clean(sep) for s in scans):
            return sep
    return None


def resolve_output_path(
    qvd_path: Path,
    out_base: Path,
    output_format: str = "parquet",
    csv_compression: str = "none",
    output_stem: Optional[str] = None,
) -> Path:
    """Determina la ruta final de salida según el formato y la compresión."""
    stem = output_stem or qvd_path.stem
    fmt = output_format.lower()
    if fmt == "parquet":
        return out_base / f"{stem}.parquet"
    if fmt == "csv":
        comp = csv_compression.lower()
        if comp == "none":
            return out_base / f"{stem}.csv"
        if comp == "zip":
            return out_base / f"{stem}.zip"
        if comp == "gzip":
            return out_base / f"{stem}.csv.gz"
        if comp == "zstd":
            return out_base / f"{stem}.csv.zst"
        raise ValueError(f"Compresión CSV no soportada: {csv_compression}")
    if fmt == "xlsx":
        return out_base / f"{stem}.xlsx"
    raise ValueError(f"Formato de salida no soportado: {output_format}")


# ============================================================================
# 4. Verificación de integridad valor-a-valor (QVD vs Parquet)
# ============================================================================


VERIFY_SAMPLE, VERIFY_ALL, VERIFY_NONE = "muestra", "todas las filas", "sin verificar"


def verification_level(verification: Optional[dict[str, Any]]) -> str:
    """Qué tanto se comparó de la salida. En un archivo chico, la muestra ya abarca todas las filas."""
    if not verification:
        return VERIFY_NONE
    return VERIFY_ALL if verification["checked_rows"] >= verification["output_rows"] else VERIFY_SAMPLE


def merge_verifications(sample: dict[str, Any], full: dict[str, Any]) -> dict[str, Any]:
    """Une la muestra (decodificación independiente) con la comparación de todas las filas."""
    return {
        **sample,
        "status": "OK" if sample["status"] == full["status"] == "OK" else "FAIL",
        "output_rows": full["checked_rows"],
        "checked_rows": full["checked_rows"],
        "mismatches": max(sample["mismatches"], full["mismatches"]),
        "details": full["details"] or sample["details"],
    }


def read_output_batches(
    path: Path, schema: pa.Schema, output_format: str, csv_sep: str, csv_compression: str, inner_csv_name: str
) -> Iterator[pa.RecordBatch]:
    """Relee la salida ya escrita, en lotes y con los tipos con los que se escribió."""
    if output_format == "parquet":
        with pq.ParquetFile(path) as pf:
            yield from pf.iter_batches(batch_size=65_536)
        return
    if output_format != "csv":
        raise ValueError(f"Formato de salida no soportado: {output_format}")
    comp = csv_compression.lower()
    zf = zipfile.ZipFile(path) if comp == "zip" else None
    raw = None
    stream = None
    try:
        if zf is not None:
            raw = zf.open(inner_csv_name)
            stream = pa.PythonFile(raw, mode="r")
        else:
            stream = pa.input_stream(str(path), compression=None if comp == "none" else comp)
        with pacsv.open_csv(
            stream,
            # Cada bloque tiene que contener al menos una fila entera, por larga que sea.
            read_options=pacsv.ReadOptions(block_size=64 * 1024 * 1024),
            parse_options=pacsv.ParseOptions(
                delimiter=normalize_csv_delimiter(csv_sep), newlines_in_values=True, ignore_empty_lines=False
            ),
            # Una celda vacía sin comillas es un nulo; con comillas, un texto vacío.
            convert_options=pacsv.ConvertOptions(
                column_types=schema, null_values=[""], strings_can_be_null=True, quoted_strings_can_be_null=False
            ),
        ) as reader:
            yield from reader
    finally:
        for f in (stream, raw, zf):
            if f is not None:
                f.close()


def _different_rows(expected: pa.Array, actual: pa.Array) -> np.ndarray:
    """Posiciones donde dos columnas difieren. Dos nulos, o dos NaN, son iguales."""
    if expected.equals(actual):
        return np.empty(0, dtype=np.int64)
    same = pc.fill_null(pc.equal(expected, actual), False)
    same = pc.or_(same, pc.and_(pc.is_null(expected), pc.is_null(actual)))
    if pa.types.is_floating(expected.type):
        nan = pc.and_(pc.fill_null(pc.is_nan(expected), False), pc.fill_null(pc.is_nan(actual), False))
        same = pc.or_(same, nan)
    return np.flatnonzero(~same.to_numpy(zero_copy_only=False))


def compare_all_rows(
    expected: Iterable[pa.RecordBatch],
    actual: Iterable[pa.RecordBatch],
    label: str,
    on_rows: Optional[Callable[[int], None]] = None,
) -> dict[str, Any]:
    """Compara fila por fila dos secuencias de lotes, aunque estén cortadas en lugares distintos."""
    actual = iter(actual)
    pending: Optional[pa.RecordBatch] = None
    done = mismatches = 0
    details: list[str] = []
    for exp in expected:
        start = 0
        while start < exp.num_rows:
            while pending is None or pending.num_rows == 0:
                pending = next(actual, None)
                if pending is None:
                    raise AssertionError(f"A la salida le faltan filas: {label} tiene {done}.")
                if pending.schema.names != exp.schema.names:
                    raise AssertionError(f"Columnas distintas: {label}={pending.schema.names}")
            n = min(exp.num_rows - start, pending.num_rows)
            left, right = exp.slice(start, n), pending.slice(0, n)
            for name, a, b in zip(exp.schema.names, left.columns, right.columns):
                bad = _different_rows(a, b)
                mismatches += len(bad)
                for i in bad[: 10 - len(details)].tolist():
                    details.append(f"Fila {done + i}, col '{name}': QVD={a[i].as_py()!r} vs {label}={b[i].as_py()!r}")
            pending = pending.slice(n)
            start += n
            done += n
            if on_rows is not None:
                on_rows(done)
    extra = (pending.num_rows if pending is not None else 0) + sum(b.num_rows for b in actual)
    if extra:
        raise AssertionError(f"La salida tiene {extra} filas de más: {label}={done + extra}, QVD={done}.")
    return {
        "status": "FAIL" if mismatches else "OK", "checked_rows": done, "mismatches": mismatches, "details": details
    }


def _output_names(
    cols: list[PreparedColumn], clean_set: Iterable[str], hidden: frozenset[str] = frozenset()
) -> list[str]:
    """Columnas de la salida, en orden. `hidden`: originales que solo se leen para generar su versión _LIMPIO."""
    names: list[str] = []
    for c in cols:
        if c.header.name not in hidden:
            names.append(c.header.name)
        if c.header.name in clean_set:
            names.append(f"{c.header.name}_LIMPIO")
    return names


def _decode_single_symbol_at_row(col: PreparedColumn, row_bytes: bytes) -> Any:
    """Decodifica el valor esperado de un único registro QVD directo desde sus bytes crudos."""
    if col.storage_kind == "empty":
        return None
    fh = col.header
    if fh.bit_width == 0:
        idx = fh.bias
    else:
        byte_start = fh.bit_offset // 8
        bit_shift = fh.bit_offset % 8
        num_bytes = (bit_shift + fh.bit_width + 7) // 8
        raw_int = int.from_bytes(row_bytes[byte_start : byte_start + num_bytes], "little")
        idx = ((raw_int >> bit_shift) & ((1 << fh.bit_width) - 1)) + fh.bias

    if idx < 0:
        return None
    if idx >= fh.no_of_symbols:
        raise ValueError(f"Índice fuera de rango en verificación: {fh.name} idx={idx}")
    if col.null_symbols is not None and col.null_symbols[idx]:
        return None

    if col.storage_kind == "int32":
        v = int(col.numeric_values[idx])
        if pa.types.is_date32(col.arrow_type):
            return _serial_days_to_date(v)
        if pa.types.is_timestamp(col.arrow_type):
            return _serial_days_to_datetime(v)
        return v

    if col.storage_kind == "float64":
        v = float(col.numeric_values[idx])
        if pa.types.is_timestamp(col.arrow_type):
            return _serial_days_to_datetime(v)
        if pa.types.is_date32(col.arrow_type):
            return _serial_days_to_date(v)
        return v

    if col.storage_kind == "large_binary_str":
        s_off = int(col.str_offsets[idx])
        e_off = int(col.str_offsets[idx + 1])
        prefix = 1 if col.str_tags is None else {4: 1, 5: 5, 6: 9}[int(col.str_tags[idx])]
        raw = bytes(col.str_mv[s_off + prefix : e_off - 1])
        s, _ = _decode_utf8(raw)
        return s

    return col.fallback_values[idx]


def _values_equal(qvd_val: Any, pq_val: Any) -> bool:
    """Compara un valor decodificado del QVD contra el leído del Parquet (maneja None, NaN y ±1ms)."""
    if qvd_val is None and pq_val is None:
        return True
    if qvd_val is None or pq_val is None:
        return False
    if isinstance(qvd_val, datetime.datetime) and isinstance(pq_val, datetime.datetime):
        # Tolerancia de 1 ms para fechas guardadas como float64 en QlikView.
        return abs((qvd_val - pq_val).total_seconds()) <= 0.001
    if isinstance(qvd_val, float) and isinstance(pq_val, float):
        if np.isnan(qvd_val) and np.isnan(pq_val):
            return True
        return qvd_val == pq_val
    return qvd_val == pq_val


def _sample_indices(n_records: int, max_samples: int) -> list[int]:
    """Elige índices de filas a verificar: 100% hasta 5.000 filas; sino inicio + centro + fin."""
    if n_records <= 0:
        return []
    if n_records <= 5_000 or n_records <= max_samples:
        return list(range(n_records))
    head = min(200, max_samples // 3)
    tail = min(200, max_samples // 3)
    mid_count = max(0, max_samples - head - tail)
    idxs = set(range(head))
    idxs.update(range(n_records - tail, n_records))
    if mid_count > 0 and n_records > head + tail:
        mid_vals = np.linspace(head, n_records - tail - 1, num=mid_count, dtype=np.int64)
        idxs.update(int(x) for x in mid_vals)
    return sorted(idxs)


def _carried_value(col: PreparedColumn, row: int, carried: Optional[dict[str, np.ndarray]], value: Any) -> Any:
    """El valor que se limpia en una fila de la salida: el propio o, si se completa con el anterior, el que le toca."""
    if not carried or col.header.name not in carried:
        return value
    return materialize_column_chunk(col, carried[col.header.name][row : row + 1].astype(np.int64)).to_pylist()[0]


def verify_parquet_vs_qvd(
    header: QvdHeader,
    mm: mmap.mmap,
    cols: list[PreparedColumn],
    parquet_path: Path,
    max_samples: int = 1000,
    clean_html_cols: Optional[list[str] | limpieza.Specs] = None,
    hidden: frozenset[str] = frozenset(),
    rows: Optional[np.ndarray] = None,
    carried: Optional[dict[str, np.ndarray]] = None,
    marks: Optional[dict[str, np.ndarray]] = None,
) -> dict[str, Any]:
    """Verifica metadatos y paridad valor-a-valor del Parquet contra los bytes del QVD.

    Con `rows` (filas del QVD exportadas), cada fila de la salida se compara con su fila original. `marks`: las columnas
    agregadas que dicen qué filas son repetidas o tienen atípicos.
    """
    marks = marks or {}
    n_records = header.no_of_records if rows is None else len(rows)
    pf = pq.ParquetFile(parquet_path)
    meta = pf.metadata
    if meta.num_rows != n_records:
        raise AssertionError(
            f"Cantidad de filas distinta en {parquet_path.name}: Parquet={meta.num_rows}, QVD={n_records}"
        )
    clean_set = limpieza.specs(clean_html_cols)
    pq_names = pf.schema_arrow.names
    expected_names = [*_output_names(cols, clean_set, hidden), *marks]
    if pq_names != expected_names:
        raise AssertionError(
            f"Columnas distintas en {parquet_path.name}: Parquet={pq_names}, Esperadas={expected_names}"
        )

    sample_rows = _sample_indices(n_records, max_samples)
    if not sample_rows:
        return {
            "status": "OK",
            "parquet_rows": meta.num_rows,
            "output_rows": meta.num_rows,
            "checked_rows": 0,
            "mismatches": 0,
            "details": [],
        }

    # Agrupamos los índices globales por row_group para leer solo los grupos necesarios del Parquet.
    rg_ranges: list[tuple[int, int, int]] = []
    offset = 0
    for rg_i in range(meta.num_row_groups):
        n = meta.row_group(rg_i).num_rows
        rg_ranges.append((rg_i, offset, offset + n))
        offset += n

    by_rg: dict[int, list[tuple[int, int]]] = {}
    rg_ptr = 0
    for global_row in sample_rows:
        while rg_ptr < len(rg_ranges) and global_row >= rg_ranges[rg_ptr][2]:
            rg_ptr += 1
        rg_i, rg_start, _ = rg_ranges[rg_ptr]
        by_rg.setdefault(rg_i, []).append((global_row, global_row - rg_start))

    mismatches = 0
    details: list[str] = []
    rec_sz = header.record_byte_size
    rec_off = header.record_offset

    for rg_i, pairs in by_rg.items():
        rg_table = pf.read_row_group(rg_i)
        # De a pocas filas por vez: con textos muy largos, la muestra entera ocuparía tanto como varios lotes.
        picked = (
            row for k in range(0, len(pairs), 100) for row in rg_table.take([p[1] for p in pairs[k : k + 100]]).to_pylist()
        )
        for (global_row, _), pq_row in zip(pairs, picked):
            row_start = rec_off + (global_row if rows is None else int(rows[global_row])) * rec_sz
            raw_rec = mm[row_start : row_start + rec_sz]
            for col in cols:
                qvd_val = _decode_single_symbol_at_row(col, raw_rec)
                pq_val = None if col.header.name in hidden else pq_row[col.header.name]
                if col.header.name not in hidden and not _values_equal(qvd_val, pq_val):
                    mismatches += 1
                    if len(details) < 10:
                        details.append(
                            f"Fila {global_row}, col '{col.header.name}': QVD={qvd_val!r} vs Parquet={pq_val!r}"
                        )
                if col.header.name in clean_set:
                    clean_name = f"{col.header.name}_LIMPIO"
                    exp_clean = limpieza.limpiar(_carried_value(col, global_row, carried, qvd_val), clean_set[col.header.name])
                    pq_clean = pq_row[clean_name]
                    if not _values_equal(exp_clean, pq_clean):
                        mismatches += 1
                        if len(details) < 10:
                            details.append(
                                f"Fila {global_row}, col '{clean_name}': Esperado={exp_clean!r} vs Parquet={pq_clean!r}"
                            )
            for name, mark in marks.items():
                if pq_row[name] is not bool(mark[global_row]):
                    mismatches += 1
                    if len(details) < 10:
                        details.append(f"Fila {global_row}, col '{name}': Esperado={bool(mark[global_row])} vs Parquet={pq_row[name]!r}")

    return {
        "status": "OK" if mismatches == 0 else "FAIL",
        "parquet_rows": meta.num_rows,
        "output_rows": meta.num_rows,
        "checked_rows": len(sample_rows),
        "mismatches": mismatches,
        "details": details,
    }


@contextmanager
def _open_csv_bytes(csv_path: Path, comp: str, inner_name: str) -> Iterator[Any]:
    """El CSV descomprimido, para leerlo por bloques."""
    if comp == "none":
        with csv_path.open("rb") as fp:
            yield fp
    elif comp == "gzip":
        with gzip.open(csv_path, "rb") as fp:
            yield fp
    elif comp == "zip":
        with zipfile.ZipFile(csv_path) as zf, zf.open(inner_name) as fp:
            yield fp
    elif comp == "zstd":
        with pa.CompressedInputStream(str(csv_path), "zstd") as fp:
            yield fp
    else:
        raise ValueError(f"Compresión CSV no soportada para verificar: {comp}")


def _quoted_cells(line: str, delimiter: str) -> list[bool]:
    """Qué celdas de un renglón van entre comillas: así se escribe un texto vacío, y sin comillas un nulo."""
    d = re.escape(delimiter)
    return [m[1].startswith('"') for m in re.finditer(rf'(?:^|{d})("(?:[^"]|"")*"|[^{d}"]*)', line.rstrip("\r\n"))]


def _scan_csv_rows(
    stream: Any, wanted: list[int], check: Optional[Callable[[], None]] = None, block_size: int = 1 << 19
) -> tuple[int, dict[int, bytes]]:
    """Cuántos renglones tiene un CSV y el contenido de los pedidos (en orden; el 0 es el encabezado).

    Un salto de línea entre comillas es parte del valor. Las comillas duplicadas se anulan de a pares.
    """
    row, inside, pending = 0, 0, bytearray()
    found: dict[int, bytes] = {}
    k, tail = 0, False
    while block := stream.read(block_size):
        if check is not None:
            check()
        data = np.frombuffer(block, dtype=np.uint8)
        quotes = (np.cumsum(data == 34, dtype=np.uint8) + np.uint8(inside)) & 1
        ends = np.flatnonzero((data == 10) & (quotes == 0))
        inside = int(quotes[-1])
        while k < len(wanted) and wanted[k] < row + ends.size:
            i = wanted[k] - row
            start = int(ends[i - 1]) + 1 if i else 0
            found[wanted[k]] = (bytes(pending) if i == 0 else b"") + block[start : int(ends[i]) + 1]
            k += 1
        if ends.size:
            pending.clear()
            row += int(ends.size)
        last = int(ends[-1]) + 1 if ends.size else 0
        tail = last < len(block)
        if k < len(wanted) and wanted[k] == row:
            pending += block[last:]
    if tail:  # el último renglón no termina con un salto
        if k < len(wanted) and wanted[k] == row:
            found[row] = bytes(pending)
        row += 1
    return row, found


def _csv_value_matches(qvd_val: Any, csv_str: str, extras: Iterable[str] = ()) -> bool:
    """Compara un valor decodificado del QVD contra la celda serializada en texto CSV."""
    if extras and isinstance(qvd_val, float) and escritores.DECIMAL_COMMA in extras:
        if "." in csv_str:
            return False
        csv_str = csv_str.replace(",", ".")
    if extras and isinstance(qvd_val, str) and escritores.SAFE_FORMULAS in extras:
        qvd_val = escritores.protect_text(qvd_val)
    if qvd_val is None:
        return csv_str == ""
    if isinstance(qvd_val, bool):
        return csv_str.lower() == str(qvd_val).lower()
    if isinstance(qvd_val, int):
        return csv_str == str(qvd_val)
    if isinstance(qvd_val, float):
        if np.isnan(qvd_val):
            return csv_str == "" or csv_str.lower() == "nan"
        try:
            return float(csv_str) == qvd_val if np.isinf(qvd_val) else abs(float(csv_str) - qvd_val) <= 1e-9
        except ValueError:
            return False
    if isinstance(qvd_val, datetime.datetime):
        if not csv_str:
            return False
        try:
            parsed = datetime.datetime.fromisoformat(csv_str.replace(" ", "T"))
            return abs((qvd_val - parsed).total_seconds()) <= 0.001
        except ValueError:
            return False
    if isinstance(qvd_val, datetime.date):
        return csv_str == qvd_val.isoformat()
    return csv_str == str(qvd_val)


def verify_csv_vs_qvd(
    header: QvdHeader,
    mm: mmap.mmap,
    cols: list[PreparedColumn],
    csv_path: Path,
    csv_sep: str,
    csv_compression: str,
    inner_csv_name: str,
    max_samples: int = 1000,
    clean_html_cols: Optional[list[str] | limpieza.Specs] = None,
    hidden: frozenset[str] = frozenset(),
    rows: Optional[np.ndarray] = None,
    check: Optional[Callable[[], None]] = None,
    carried: Optional[dict[str, np.ndarray]] = None,
    marks: Optional[dict[str, np.ndarray]] = None,
    extras: Iterable[str] = (),
) -> dict[str, Any]:
    """Verifica encabezado, estructura con saltos de línea y valores del CSV contra el QVD."""
    marks = marks or {}
    csv.field_size_limit(min(sys.maxsize, 128 * 1024 * 1024))
    delim = normalize_csv_delimiter(csv_sep)
    comp = csv_compression.lower()
    clean_set = limpieza.specs(clean_html_cols)

    expected_names = [*_output_names(cols, clean_set, hidden), *marks]
    if escritores.SAFE_FORMULAS in extras:
        expected_names = [escritores.protect_text(n) for n in expected_names]
    n_records = header.no_of_records if rows is None else len(rows)
    # Se cuentan todas las filas, y se interpretan el encabezado y las de la muestra: comienzo, centro y final.
    sample = _sample_indices(n_records, max_samples)
    with _open_csv_bytes(csv_path, comp, inner_csv_name) as stream:
        row_count, found = _scan_csv_rows(stream, [0, *(i + 1 for i in sample)], check)
    row_count -= 1  # el encabezado
    if 0 not in found:
        raise AssertionError(f"El archivo CSV {csv_path.name} está vacío (sin encabezado).")
    texts = [found[k].decode("utf-8-sig" if k == 0 else "utf-8") for k in sorted(found)]
    del found

    def cells(text: str) -> list[str]:
        return next(csv.reader([text], delimiter=delim, quotechar='"', doublequote=True), [])

    csv_header = cells(texts[0])
    if csv_header != expected_names:
        raise AssertionError(
            f"Columnas distintas en {csv_path.name}: CSV={csv_header}, Esperadas={expected_names}"
        )

    if n_records == 0:
        if row_count != 0:
            raise AssertionError(f"Se esperaban 0 filas en {csv_path.name} y hay {row_count}.")
        return {
            "status": "OK",
            "parquet_rows": 0,
            "output_rows": 0,
            "checked_rows": 0,
            "mismatches": 0,
            "details": [],
        }

    if row_count != n_records:
        raise AssertionError(
            f"Cantidad de filas distinta en {csv_path.name}: CSV={row_count}, QVD={n_records}"
        )

    mismatches = 0
    details: list[str] = []
    checked = 0
    rec_sz = header.record_byte_size
    rec_off = header.record_offset

    for idx_r, text in zip(sample, texts[1:]):
        csv_row = cells(text)
        quoted: list[bool] = []

        def matches(value: Any, pos: int) -> bool:
            cell = csv_row[pos]
            if cell == "" and (value is None or value == ""):
                quoted[:] = quoted or _quoted_cells(text, delim)
                return quoted[pos] == (value == "")
            return _csv_value_matches(value, cell, extras)

        checked += 1
        if not csv_row and len(expected_names) == 1:
            csv_row = [""]  # con un solo campo, un nulo es una línea vacía
        if len(csv_row) != len(expected_names):
            mismatches += 1
            if len(details) < 10:
                details.append(
                    f"Fila {idx_r}: cantidad de columnas CSV={len(csv_row)} != {len(expected_names)}"
                )
            continue
        row_start = rec_off + (idx_r if rows is None else int(rows[idx_r])) * rec_sz
        raw_rec = mm[row_start : row_start + rec_sz]
        pos_c = 0
        for col in cols:
            qvd_val = _decode_single_symbol_at_row(col, raw_rec)
            if col.header.name not in hidden:
                if not matches(qvd_val, pos_c):
                    mismatches += 1
                    if len(details) < 10:
                        details.append(
                            f"Fila {idx_r}, col '{col.header.name}': QVD={qvd_val!r} vs CSV={csv_row[pos_c]!r}"
                        )
                pos_c += 1
            if col.header.name in clean_set:
                exp_clean = limpieza.limpiar(_carried_value(col, idx_r, carried, qvd_val), clean_set[col.header.name])
                if not matches(exp_clean, pos_c):
                    mismatches += 1
                    if len(details) < 10:
                        details.append(
                            f"Fila {idx_r}, col '{col.header.name}_LIMPIO': Esperado={exp_clean!r} vs CSV={csv_row[pos_c]!r}"
                        )
                pos_c += 1
        for name, mark in marks.items():
            if not matches(bool(mark[idx_r]), pos_c):
                mismatches += 1
                if len(details) < 10:
                    details.append(f"Fila {idx_r}, col '{name}': Esperado={bool(mark[idx_r])} vs CSV={csv_row[pos_c]!r}")
            pos_c += 1

    return {
        "status": "OK" if mismatches == 0 else "FAIL",
        "parquet_rows": n_records,
        "output_rows": row_count,
        "checked_rows": checked,
        "mismatches": mismatches,
        "details": details,
    }


def verify_excel_vs_qvd(
    header: QvdHeader,
    mm: mmap.mmap,
    cols: list[PreparedColumn],
    path: Path,
    max_samples: int = 1000,
    clean_html_cols: Optional[list[str] | limpieza.Specs] = None,
    hidden: frozenset[str] = frozenset(),
    rows: Optional[np.ndarray] = None,
    check: Optional[Callable[[], None]] = None,
    carried: Optional[dict[str, np.ndarray]] = None,
    marks: Optional[dict[str, np.ndarray]] = None,
) -> dict[str, Any]:
    """Verifica los títulos, la cantidad de filas y una muestra de valores del libro de Excel contra los bytes del QVD."""
    marks = marks or {}
    clean_set = limpieza.specs(clean_html_cols)
    names = [*_output_names(cols, clean_set, hidden), *marks]
    n_records = header.no_of_records if rows is None else len(rows)
    sample = _sample_indices(n_records, max_samples)
    count, found = excel.read_rows(path, [0, *(i + 1 for i in sample)], check)
    count -= 1  # los títulos
    titles = [cell and cell[1] for cell in excel.parse_row(found[0], len(names))] if 0 in found else []
    if titles != names:
        raise AssertionError(f"Columnas distintas en {path.name}: Excel={titles}, Esperadas={names}")
    if count != n_records:
        raise AssertionError(f"Cantidad de filas distinta en {path.name}: Excel={count}, QVD={n_records}")
    mismatches = 0
    details: list[str] = []
    for idx in sample:
        cells = iter(excel.parse_row(found[idx + 1], len(names)))
        start = header.record_offset + (idx if rows is None else int(rows[idx])) * header.record_byte_size
        raw = mm[start : start + header.record_byte_size]
        expected: list[tuple[str, Any]] = []
        for col in cols:
            name, value = col.header.name, _decode_single_symbol_at_row(col, raw)
            if name not in hidden:
                expected.append((name, value))
            if name in clean_set:
                expected.append((f"{name}_LIMPIO", limpieza.limpiar(_carried_value(col, idx, carried, value), clean_set[name])))
        expected += [(name, bool(mark[idx])) for name, mark in marks.items()]
        for (name, value), cell in zip(expected, cells):
            if not excel.cell_matches(value, cell):
                mismatches += 1
                if len(details) < 10:
                    details.append(f"Fila {idx}, col '{name}': QVD={value!r} vs Excel={cell and cell[1]!r}")
    return {
        "status": "OK" if mismatches == 0 else "FAIL", "parquet_rows": n_records, "output_rows": count,
        "checked_rows": len(sample), "mismatches": mismatches, "details": details,
    }


# ============================================================================
# 5. Perfilado de tipos reales con DuckDB e inspección sin conversión
# ============================================================================


def _quote_ident(name: str) -> str:
    """Escapa un nombre de columna SQL con comillas dobles para DuckDB."""
    return '"' + name.replace('"', '""') + '"'


def _sql_str(path: Path) -> str:
    """Escapa una ruta como literal de cadena SQL entre comillas simples."""
    return "'" + str(path).replace("'", "''") + "'"


def _build_xml_fmt_label(fh: QvdFieldHeader) -> str:
    """Genera una etiqueta compacta del NumberFormat declarado en el XML del QVD."""
    if fh.number_format_type == "FIX":
        return f"FIX(nDec={fh.n_dec})"
    return fh.number_format_type


# Límite de texto distinto que se agrupa en memoria al perfilar una columna.
_PROFILE_GROUP_MAX_BYTES = 64 * 1024 * 1024


@contextmanager
def _interrupt_on_cancel(
    con: duckdb.DuckDBPyConnection, cancel_event: Optional[threading.Event]
) -> Iterator[None]:
    """Interrumpe la consulta DuckDB en curso si se pide cancelar."""
    if cancel_event is None:
        yield
        return
    done = threading.Event()

    def _watch() -> None:
        while not done.wait(0.1):
            if cancel_event.is_set():
                con.interrupt()

    watcher = threading.Thread(target=_watch, daemon=True)
    watcher.start()
    try:
        yield
    except duckdb.InterruptException as exc:
        raise ConversionCancelledError("Conversión cancelada por el usuario durante el perfilado.") from exc
    finally:
        done.set()
        watcher.join()


# Cuántos valores de texto cumplen cada formato. Una recomendación distinta de VARCHAR exige que cumplan todos.
_VARCHAR_STATS = """
            COALESCE(SUM(n) FILTER (WHERE v IS NOT NULL), 0) AS non_null,
            COALESCE(MIN(LENGTH(v)), 0) AS min_len,
            COALESCE(MAX(LENGTH(v)), 0) AS max_len,
            SUM(n) FILTER (WHERE v IS NOT NULL AND TRIM(v) = '') AS empty_cnt,
            SUM(n) FILTER (
                WHERE v IS NOT NULL AND LENGTH(TRIM(v)) <= 32
                  AND LOWER(TRIM(v)) IN ('0','1','s','n','si','no','sí','y','yes','true','false','t','f')
            ) AS bool_cnt,
            SUM(n) FILTER (
                WHERE v IS NOT NULL AND LENGTH(TRIM(v)) <= 20
                  AND regexp_matches(TRIM(v), '^[+-]?[0-9]+$')
            ) AS int_cnt,
            SUM(n) FILTER (
                WHERE v IS NOT NULL AND LENGTH(TRIM(v)) BETWEEN 2 AND 20
                  AND regexp_matches(TRIM(v), '^[+-]?0[0-9]+$')
            ) AS lead_zero_cnt,
            MIN(CASE WHEN LENGTH(TRIM(v)) <= 20 THEN TRY_CAST(TRIM(v) AS HUGEINT) END) AS min_int,
            MAX(CASE WHEN LENGTH(TRIM(v)) <= 20 THEN TRY_CAST(TRIM(v) AS HUGEINT) END) AS max_int,
            SUM(n) FILTER (
                WHERE v IS NOT NULL AND LENGTH(TRIM(v)) <= 32
                  AND regexp_matches(TRIM(v), '^[+-]?([0-9]+([.,][0-9]+)?|[.,][0-9]+)$')
            ) AS dec_cnt,
            SUM(n) FILTER (
                WHERE v IS NOT NULL AND LENGTH(TRIM(v)) <= 32
                  AND (
                    TRY_STRPTIME(TRIM(v), ['%Y-%m-%d', '%d/%m/%Y', '%Y/%m/%d', '%d-%m-%Y']) IS NOT NULL
                  )
            ) AS date_cnt,
            SUM(n) FILTER (
                WHERE v IS NOT NULL AND LENGTH(TRIM(v)) <= 32
                  AND (
                    TRY_CAST(TRIM(v) AS TIMESTAMP) IS NOT NULL
                    OR TRY_STRPTIME(TRIM(v), ['%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S']) IS NOT NULL
                  )
            ) AS ts_cnt
"""
_VARCHAR_COLUMNS = re.split(r",\n {12}(?=\S)", _VARCHAR_STATS.strip())
# Posición en ese resultado de: booleano, entero, decimal, fecha y fecha/hora.
_VARCHAR_TYPE_COUNTS = (4, 5, 9, 10, 11)
_VARCHAR_INT, _VARCHAR_INT_DETAILS = 5, (6, 7, 8)  # ceros a la izquierda, mínimo y máximo
_VARCHAR_SAMPLE_ROWS = (500, 20_000)


def _varchar_stats_sql(formats: Iterable[int]) -> str:
    """El SELECT con esos formatos. El resto da 0: probar las fechas en un campo que no las tiene es lo más lento."""
    wanted = {0, 1, 2, 3, *formats}
    if _VARCHAR_INT in wanted:
        wanted.update(_VARCHAR_INT_DETAILS)
    return "SELECT " + ", ".join(text if i in wanted else "0" for i, text in enumerate(_VARCHAR_COLUMNS))


def _classify_varchar_column(
    con: duckdb.DuckDBPyConnection, pq_sql: str, col_name: str, total_rows: int, group_values: bool = False
) -> tuple[int, str, str]:
    """Analiza una columna VARCHAR en Parquet con DuckDB y recomienda si puede tiparse mejor.

    Orden de precedencia: BOOLEAN > INTEGER/BIGINT (cuidando ceros a la izquierda) >
    DOUBLE/DECIMAL > DATE > TIMESTAMP > VARCHAR.

    Con `group_values=True` evalúa cada valor distinto una sola vez y lo pondera por su cantidad
    de filas. El resultado es el mismo y evita repetir conversiones sobre textos repetidos.
    """
    src = f"read_parquet({pq_sql})"
    q = _quote_ident(col_name)
    if group_values:
        con.execute(
            f"CREATE OR REPLACE TEMP TABLE perfil_valores AS SELECT {q} AS v, COUNT(*) AS n FROM {src} GROUP BY 1"
        )
    else:
        con.execute(f"CREATE OR REPLACE TEMP VIEW perfil_filas AS SELECT {q} AS v, 1 AS n FROM {src}")
    src, q = ("perfil_valores" if group_values else "perfil_filas"), "v"
    # Los textos libres se descartan sin intentar convertir millones de valores: alcanza con que uno solo no
    # cumpla un formato para descartarlo. El análisis completo queda para los formatos que pasan la muestra.
    formats: Iterable[int] = _VARCHAR_TYPE_COUNTS
    for rows in _VARCHAR_SAMPLE_ROWS:
        sample = con.execute(
            f"{_varchar_stats_sql(formats)} FROM (SELECT v, n FROM {src} WHERE v IS NOT NULL LIMIT {rows})"
        ).fetchone()
        formats = [i for i in formats if sample[i] == sample[0]]
        if not formats:
            break
    lengths = con.execute(
        f"SELECT COALESCE(SUM(n) FILTER (WHERE v IS NOT NULL), 0), COALESCE(MIN(LENGTH(v)), 0), "
        f"COALESCE(MAX(LENGTH(v)), 0) FROM {src}"
    ).fetchone()
    may_convert = bool(formats)
    if may_convert and lengths[2] > 32:
        # Ningún formato admite más de 32 caracteres sin contar los espacios de los extremos.
        may_convert = not con.execute(f"SELECT COUNT(*) FROM {src} WHERE LENGTH(TRIM(v)) > 32").fetchone()[0]
    if may_convert:
        stats = con.execute(f"{_varchar_stats_sql(formats)} FROM {src}").fetchone()
    else:
        stats = (*lengths, 0, 0, 0, 0, None, None, 0, 0, 0)
    (
        non_null,
        min_len,
        max_len,
        empty_cnt,
        bool_cnt,
        int_cnt,
        lead_zero_cnt,
        min_int,
        max_int,
        dec_cnt,
        date_cnt,
        ts_cnt,
    ) = [0 if i not in (7, 8) and v is None else v for i, v in enumerate(stats)]

    null_count = total_rows - non_null
    if non_null == 0:
        return null_count, "100% NULL", "Sin valores no nulos"

    distinct_sample = None
    approx_distinct = None
    if max_len <= 64:
        approx_distinct = con.execute(
            f"SELECT APPROX_COUNT_DISTINCT({q}) FROM {src}"
        ).fetchone()[0]
        if approx_distinct <= 12:
            rows = con.execute(
                f"SELECT DISTINCT {q} FROM {src} WHERE {q} IS NOT NULL ORDER BY 1 LIMIT 10"
            ).fetchall()
            distinct_sample = [r[0] for r in rows]

    extra_detail = (
        f"valores={distinct_sample}"
        if distinct_sample is not None
        else f"~{approx_distinct} distintos"
        if approx_distinct is not None
        else ""
    )
    sample_note = extra_detail or f"len={min_len}..{max_len}"

    if empty_cnt > 0 and empty_cnt < non_null:
        notes_extra = f"({empty_cnt} vacíos '') "
    else:
        notes_extra = ""

    # Orden de especificidad: booleano > entero > decimal > fecha > timestamp > texto
    if bool_cnt == non_null:
        if int_cnt == non_null and lead_zero_cnt == 0:
            return (
                null_count,
                "BOOLEAN (o TINYINT/INTEGER)",
                f"{notes_extra}{sample_note}",
            )
        return null_count, "BOOLEAN (mapeando flags)", f"{notes_extra}{sample_note}"

    if int_cnt == non_null:
        # Si hay ceros iniciales (ej. '00123' o códigos postales/CUIT), no conviene castear a entero.
        if lead_zero_cnt > 0:
            return (
                null_count,
                "VARCHAR (mantener: tiene ceros a la izquierda)",
                f"{lead_zero_cnt} filas con prefijo '0', {sample_note}",
            )
        if min_int is not None and max_int is not None:
            if -2_147_483_648 <= min_int and max_int <= 2_147_483_647:
                return null_count, "INTEGER (int32)", f"rango=[{min_int}, {max_int}]"
            if -9_223_372_036_854_775_808 <= min_int and max_int <= 9_223_372_036_854_775_807:
                return null_count, "BIGINT (int64)", f"rango=[{min_int}, {max_int}]"
        return null_count, "VARCHAR / HUGEINT (excede int64)", f"rango=[{min_int}, {max_int}]"

    if dec_cnt == non_null:
        return null_count, "DOUBLE / DECIMAL", f"numérico en texto, {sample_note}"

    if date_cnt == non_null:
        return null_count, "DATE", f"fechas en texto, {sample_note}"

    if ts_cnt == non_null:
        return null_count, "TIMESTAMP", f"fecha/hora en texto, {sample_note}"

    varchar_note = f"len={min_len}..{max_len}" + (f", {extra_detail}" if extra_detail else "")
    return null_count, "VARCHAR (óptimo)", varchar_note


def profile_parquet_types(
    cols: list[PreparedColumn],
    parquet_path: Path,
    clean_html_cols: Optional[list[str] | limpieza.Specs] = None,
    cancel_event: Optional[threading.Event] = None,
    on_column: Optional[Callable[[int, int, str], None]] = None,
    hidden: frozenset[str] = frozenset(),
) -> list[ColumnProfile]:
    """Perfila los datos reales del Parquet con DuckDB y recomienda tipos más óptimos.

    Recorre cada columna leyendo directamente el Parquet (lectura columnar):
    - `string`: evalúa si es flag booleano, entero/decimal, fecha o texto libre.
    - `integer`: verifica si es 0/1 (BOOLEAN) o entra en SMALLINT.
    - `floating`: detecta si no tiene decimales (INTEGER/BIGINT) ni NaN.
    - `timestamp`: detecta si todas las horas son 00:00:00 (DATE).
    - `date`: reporta rango mínimo y máximo.
    """
    clean_set = limpieza.specs(clean_html_cols)
    pq_sql = _sql_str(parquet_path)
    con = duckdb.connect()
    try:
        with _interrupt_on_cancel(con, cancel_event):
            total_rows = con.execute(f"SELECT COUNT(*) FROM read_parquet({pq_sql})").fetchone()[0]
            profiles: list[ColumnProfile] = []

            by_name = {c.header.name: c for c in cols}

            def _can_group(src_name: str) -> bool:
                # La tabla de símbolos acota cuántos valores distintos puede haber y cuánto ocupan.
                c = by_name[src_name]
                nsym = c.header.no_of_symbols
                return nsym * 4 <= total_rows and nsym * c.avg_bytes_per_symbol <= _PROFILE_GROUP_MAX_BYTES

            def _append_clean_profile(src_name: str) -> None:
                if src_name not in clean_set:
                    return
                clean_name = f"{src_name}_LIMPIO"
                kind = limpieza.result_type(clean_set[src_name], by_name[src_name].arrow_type)
                about = f"columna generada: {limpieza.describe(clean_set[src_name])}"
                if total_rows == 0:
                    profiles.append(
                        ColumnProfile(
                            name=clean_name,
                            xml_format="(derivada)",
                            symbol_summary=f"Limpieza de {src_name}",
                            parquet_type=kind,
                            total_rows=0,
                            null_count=0,
                            recommendation="Sin filas",
                            notes=about,
                        )
                    )
                    return
                if kind == "string":
                    c_nulls, c_rec, c_note = _classify_varchar_column(
                        con, pq_sql, clean_name, total_rows, group_values=_can_group(src_name)
                    )
                else:
                    column = '"' + clean_name.replace('"', '""') + '"'
                    c_nulls = total_rows - con.execute(f"SELECT count({column}) FROM read_parquet({pq_sql})").fetchone()[0]
                    c_rec, c_note = {"double": "DOUBLE", "date32": "DATE", "int64": "BIGINT", "bool": "BOOLEAN"}.get(kind, kind.upper()), ""
                c_notes = about + (f"; {c_note}" if c_note else "")
                profiles.append(
                    ColumnProfile(
                        name=clean_name,
                        xml_format="(derivada)",
                        symbol_summary=f"Limpieza de {src_name}",
                        parquet_type=kind,
                        total_rows=total_rows,
                        null_count=c_nulls,
                        recommendation=c_rec,
                        notes=c_notes,
                    )
                )

            for col_idx, col in enumerate(cols):
                name = col.header.name
                if cancel_event is not None and cancel_event.is_set():
                    raise ConversionCancelledError("Conversión cancelada por el usuario durante el perfilado.")
                if on_column is not None:
                    on_column(col_idx, len(cols), name)
                if name in hidden:
                    _append_clean_profile(name)
                    continue
                q = _quote_ident(name)
                xml_fmt = _build_xml_fmt_label(col.header)
                sym_summary = _format_tag_counts(col.sym_tag_counts)
                pq_type = str(col.arrow_type)

                extra_notes: list[str] = []
                if col.xml_mismatch:
                    extra_notes.append(col.xml_mismatch)
                if col.is_dual:
                    extra_notes.append(_dual_note(col))
                extra_notes.extend(col.warnings)

                if total_rows == 0:
                    profiles.append(
                        ColumnProfile(
                            name=name,
                            xml_format=xml_fmt,
                            symbol_summary=sym_summary,
                            parquet_type=pq_type,
                            total_rows=0,
                            null_count=0,
                            recommendation="Sin filas",
                            notes="; ".join(extra_notes),
                        )
                    )
                    _append_clean_profile(name)
                    continue

                if pa.types.is_string(col.arrow_type):
                    null_cnt, rec, data_note = _classify_varchar_column(
                        con, pq_sql, name, total_rows, group_values=_can_group(name)
                    )
                    if col.loses_number and rec == "VARCHAR (óptimo)":
                        rec = "VARCHAR (revisar: es un número con formato o una etiqueta)"
                    note_parts = extra_notes + ([data_note] if data_note else [])
                    profiles.append(
                        ColumnProfile(
                            name=name,
                            xml_format=xml_fmt,
                            symbol_summary=sym_summary,
                            parquet_type=pq_type,
                            total_rows=total_rows,
                            null_count=null_cnt,
                            recommendation=rec,
                            notes="; ".join(note_parts),
                        )
                    )
                    _append_clean_profile(name)
                elif pa.types.is_integer(col.arrow_type):
                    non_null, min_v, max_v, non_bool = con.execute(
                        f"""
                        SELECT
                            COUNT({q}),
                            MIN({q}),
                            MAX({q}),
                            COUNT(*) FILTER (WHERE {q} IS NOT NULL AND {q} NOT IN (0, 1))
                        FROM read_parquet({pq_sql})
                        """
                    ).fetchone()
                    null_cnt = total_rows - non_null
                    if non_null == 0:
                        rec = "100% NULL"
                        data_note = ""
                    elif non_bool == 0:
                        rec = "INTEGER (óptimo; opcional BOOLEAN si es flag 0/1)"
                        data_note = f"rango=[{min_v}, {max_v}]"
                    elif -32768 <= min_v and max_v <= 32767:
                        rec = "INTEGER (óptimo; opcional SMALLINT)"
                        data_note = f"rango=[{min_v}, {max_v}]"
                    else:
                        rec = "INTEGER (óptimo)"
                        data_note = f"rango=[{min_v}, {max_v}]"
                    note_parts = extra_notes + ([data_note] if data_note else [])
                    profiles.append(
                        ColumnProfile(
                            name=name,
                            xml_format=xml_fmt,
                            symbol_summary=sym_summary,
                            parquet_type=pq_type,
                            total_rows=total_rows,
                            null_count=null_cnt,
                            recommendation=rec,
                            notes="; ".join(note_parts),
                        )
                    )
                elif pa.types.is_floating(col.arrow_type):
                    non_null, min_v, max_v, frac_cnt, nan_cnt = con.execute(
                        f"""
                        SELECT
                            COUNT({q}),
                            MIN({q}) FILTER (WHERE NOT isnan({q})),
                            MAX({q}) FILTER (WHERE NOT isnan({q})),
                            COUNT(*) FILTER (WHERE {q} IS NOT NULL AND NOT isnan({q}) AND {q} != trunc({q})),
                            COUNT(*) FILTER (WHERE {q} IS NOT NULL AND isnan({q}))
                        FROM read_parquet({pq_sql})
                        """
                    ).fetchone()
                    null_cnt = total_rows - non_null
                    if non_null == 0:
                        rec = "100% NULL"
                        data_note = ""
                    elif frac_cnt == 0 and nan_cnt == 0 and min_v is not None and max_v is not None:
                        if -2_147_483_648 <= min_v and max_v <= 2_147_483_647:
                            rec = "INTEGER (int32 sin decimales)"
                        elif -9_007_199_254_740_992 <= min_v and max_v <= 9_007_199_254_740_992:
                            rec = "BIGINT (int64 sin decimales)"
                        else:
                            rec = "DOUBLE (óptimo)"
                        data_note = f"rango=[{min_v}, {max_v}]"
                    else:
                        rec = "DOUBLE (óptimo)"
                        data_note = f"rango=[{min_v}, {max_v}]"
                    note_parts = extra_notes + ([data_note] if data_note else [])
                    profiles.append(
                        ColumnProfile(
                            name=name,
                            xml_format=xml_fmt,
                            symbol_summary=sym_summary,
                            parquet_type=pq_type,
                            total_rows=total_rows,
                            null_count=null_cnt,
                            recommendation=rec,
                            notes="; ".join(note_parts),
                        )
                    )
                elif pa.types.is_timestamp(col.arrow_type):
                    non_null, min_v, max_v, has_time_cnt = con.execute(
                        f"""
                        SELECT
                            COUNT({q}),
                            MIN({q}),
                            MAX({q}),
                            COUNT(*) FILTER (WHERE {q} IS NOT NULL AND {q} != date_trunc('day', {q}))
                        FROM read_parquet({pq_sql})
                        """
                    ).fetchone()
                    null_cnt = total_rows - non_null
                    if non_null == 0:
                        rec = "100% NULL"
                        data_note = ""
                    elif has_time_cnt == 0:
                        rec = "DATE (todas las horas son 00:00:00)"
                        data_note = f"rango=[{min_v}, {max_v}]"
                    else:
                        rec = "TIMESTAMP (óptimo)"
                        data_note = f"rango=[{min_v}, {max_v}]"
                    note_parts = extra_notes + ([data_note] if data_note else [])
                    profiles.append(
                        ColumnProfile(
                            name=name,
                            xml_format=xml_fmt,
                            symbol_summary=sym_summary,
                            parquet_type=pq_type,
                            total_rows=total_rows,
                            null_count=null_cnt,
                            recommendation=rec,
                            notes="; ".join(note_parts),
                        )
                    )
                elif pa.types.is_date(col.arrow_type):
                    non_null, min_v, max_v = con.execute(
                        f"SELECT COUNT({q}), MIN({q}), MAX({q}) FROM read_parquet({pq_sql})"
                    ).fetchone()
                    null_cnt = total_rows - non_null
                    rec = "100% NULL" if non_null == 0 else "DATE (óptimo)"
                    data_note = "" if non_null == 0 else f"rango=[{min_v}, {max_v}]"
                    note_parts = extra_notes + ([data_note] if data_note else [])
                    profiles.append(
                        ColumnProfile(
                            name=name,
                            xml_format=xml_fmt,
                            symbol_summary=sym_summary,
                            parquet_type=pq_type,
                            total_rows=total_rows,
                            null_count=null_cnt,
                            recommendation=rec,
                            notes="; ".join(note_parts),
                        )
                    )
                else:
                    non_null = con.execute(f"SELECT COUNT({q}) FROM read_parquet({pq_sql})").fetchone()[0]
                    profiles.append(
                        ColumnProfile(
                            name=name,
                            xml_format=xml_fmt,
                            symbol_summary=sym_summary,
                            parquet_type=pq_type,
                            total_rows=total_rows,
                            null_count=total_rows - non_null,
                            recommendation=f"{pq_type} (óptimo)",
                            notes="; ".join(extra_notes),
                        )
                    )

            return profiles
    finally:
        con.close()


def _dual_note(col: PreparedColumn) -> str:
    return f"campo dual Qlik ({'se exporta el texto; el número se pierde' if col.loses_number else 'texto preservado'})"


def inspect_only_qvd(header: QvdHeader, cols: list[PreparedColumn]) -> list[ColumnProfile]:
    """Genera resumen de esquema y recomendaciones preliminares desde símbolos sin escribir Parquet."""
    profiles: list[ColumnProfile] = []
    for col in cols:
        fh = col.header
        xml_fmt = _build_xml_fmt_label(fh)
        sym_summary = _format_tag_counts(col.sym_tag_counts)
        pq_type = str(col.arrow_type)
        notes: list[str] = []
        if col.xml_mismatch:
            notes.append(col.xml_mismatch)
        if col.is_dual:
            notes.append(_dual_note(col))
        notes.extend(col.warnings)

        rec = f"{pq_type} (destino Parquet)"
        if col.storage_kind == "int32" and col.numeric_values is not None:
            mn, mx = int(col.numeric_values.min()), int(col.numeric_values.max())
            notes.append(f"símbolos=[{mn}, {mx}]")
            if mn >= 0 and mx <= 1 and fh.no_of_symbols <= 2:
                rec = "int32 (opcional BOOLEAN/TINYINT)"
            else:
                rec = "int32 (óptimo)"
        elif col.storage_kind == "float64" and col.numeric_values is not None:
            finite = col.numeric_values[np.isfinite(col.numeric_values)]
            if finite.size > 0:
                if pa.types.is_timestamp(col.arrow_type):
                    if bool(np.all(finite == np.trunc(finite))):
                        rec = "timestamp[us] (solo fechas 00:00:00 -> opcional DATE)"
                    else:
                        rec = "timestamp[us] (óptimo)"
                elif bool(np.all(finite == np.trunc(finite))):
                    rec = "double (sin decimales -> opcional INTEGER/BIGINT)"
                else:
                    rec = "double (óptimo)"
        # En --inspect-only solo decodificamos textos si hay <= 1000 símbolos para mantener respuesta rápida.
        elif col.storage_kind == "large_binary_str" and col.str_mv is not None and col.str_offsets is not None and fh.no_of_symbols <= 1000:
            uniq_vals: list[str] = []
            seen_s: set[str] = set()
            for sym_i in range(fh.no_of_symbols):
                s_off = int(col.str_offsets[sym_i])
                e_off = int(col.str_offsets[sym_i + 1])
                prefix = 1 if col.str_tags is None else {4: 1, 5: 5, 6: 9}[int(col.str_tags[sym_i])]
                s, _ = _decode_utf8(bytes(col.str_mv[s_off + prefix : e_off - 1]))
                if s not in seen_s:
                    seen_s.add(s)
                    uniq_vals.append(s)
            uniq = sorted(uniq_vals)
            if len(uniq) <= 10:
                notes.append(f"símbolos={uniq}")
            if uniq and all(u.lower() in ("0", "1", "s", "n", "si", "no", "sí", "true", "false") for u in uniq):
                rec = f"{pq_type} (convertible a BOOLEAN)"
        elif col.storage_kind == "fallback_list" and col.fallback_values is not None and fh.no_of_symbols <= 1000:
            uniq = sorted({str(v) for v in col.fallback_values})
            if len(uniq) <= 10:
                notes.append(f"símbolos={uniq}")
            if all(u.lower() in ("0", "1", "s", "n", "si", "no", "true", "false") for u in uniq):
                rec = f"{pq_type} (convertible a BOOLEAN)"

        if fh.bias < 0:
            notes.append(f"admite nulos (Bias={fh.bias})")

        profiles.append(
            ColumnProfile(
                name=fh.name,
                xml_format=xml_fmt,
                symbol_summary=sym_summary,
                parquet_type=pq_type,
                total_rows=header.no_of_records,
                null_count=-1,
                recommendation=rec,
                notes="; ".join(notes),
            )
        )
    return profiles


def build_profiles_from_symbols_and_nulls(
    header: QvdHeader,
    cols: list[PreparedColumn],
    null_counts: dict[str, int],
    clean_html_cols: Optional[list[str] | limpieza.Specs] = None,
    hidden: frozenset[str] = frozenset(),
    total_rows: Optional[int] = None,
    text_label: str = "string (CSV UTF-8)",
) -> list[ColumnProfile]:
    """Construye la tabla de perfiles para salidas CSV y Excel usando símbolos + nulos exactos del lote."""
    base_profiles = inspect_only_qvd(header, cols)
    clean_set = limpieza.specs(clean_html_cols)
    out_profiles: list[ColumnProfile] = []
    for p in base_profiles:
        p.null_count = int(null_counts.get(p.name, 0))
        if total_rows is not None:
            p.total_rows = total_rows
        if p.parquet_type == "string":
            p.recommendation = text_label
        if p.name not in hidden:
            out_profiles.append(p)
        if p.name in clean_set:
            clean_name, kind = f"{p.name}_LIMPIO", limpieza.result_type(clean_set[p.name], p.parquet_type)
            out_profiles.append(
                ColumnProfile(
                    name=clean_name,
                    xml_format="(derivada)",
                    symbol_summary=f"Limpieza de {p.name}",
                    parquet_type=kind,
                    total_rows=header.no_of_records if total_rows is None else total_rows,
                    null_count=int(null_counts.get(clean_name, 0)),
                    recommendation=text_label if kind == "string" else kind,
                    notes=f"columna generada: {limpieza.describe(clean_set[p.name])}",
                )
            )
    return out_profiles


def format_number(value: float, decimals: int = 0) -> str:
    """Formatea un número con punto de miles y coma decimal (1.081 / 37,26)."""
    return f"{value:,.{decimals}f}".translate(str.maketrans(",.", ".,"))


def _format_size(num_bytes: int) -> str:
    """Formatea una cantidad de bytes en una unidad legible (B, KB, MB, GB, TB)."""
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(num_bytes)
    for u in units:
        if val < 1024.0 or u == units[-1]:
            return f"{format_number(val, 0 if u == 'B' else 2)} {u}"
        val /= 1024.0
    return f"{num_bytes} B"


def _format_duration(seconds: float) -> str:
    """Formatea una duración en segundos a texto legible (`s`, `m s` o `h m s`)."""
    if seconds < 60.0:
        return f"{format_number(seconds, 2)}s"
    total_m, s = divmod(seconds, 60.0)
    if total_m < 60.0:
        return f"{int(total_m)}m {format_number(s, 2)}s ({format_number(seconds, 2)}s)"
    h, m = divmod(int(total_m), 60)
    return f"{h}h {m}m {format_number(s, 2)}s ({format_number(seconds, 2)}s)"


def _print_profiles_table(profiles: list[ColumnProfile], inspect_mode: bool) -> None:
    """Imprime en consola la tabla alineada de tipos QVD, tipos Parquet y recomendaciones."""
    headers = ["Columna", "Formato en el QVD", "Valores guardados", "Parquet", "Nulos", "Recomendación / Notas"]
    rows: list[list[str]] = []
    for p in profiles:
        null_str = "N/A (inspección)" if p.null_count < 0 else (
            f"{format_number(p.null_count)} ({format_number(p.null_count / p.total_rows * 100, 1)}%)" if p.total_rows > 0 else "0"
        )
        rec_full = p.recommendation if not p.notes else f"{p.recommendation} | {p.notes}"
        rows.append([p.name, p.xml_format, p.symbol_summary, p.parquet_type, null_str, rec_full])

    widths = [len(h) for h in headers]
    for r in rows:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], len(cell))
    widths[-1] = min(widths[-1], 95)

    def fmt_row(vals: list[str]) -> str:
        return " | ".join(v.ljust(widths[i]) for i, v in enumerate(vals))

    sep = "-+-".join("-" * w for w in widths)
    print(fmt_row(headers))
    print(sep)
    for r in rows:
        print(fmt_row(r))


# ============================================================================
# 6. Orquestación por archivo, resolución de entradas y CLI
# ============================================================================


PARTIAL_SUFFIX = "_filtrado"
DIFF_SUFFIX = ".con_diferencias"  # salida que no coincide con el QVD: nunca ocupa el lugar de la buena


def assign_output_stems(
    qvd_paths: list[Path], output_dir: Optional[Path], partial: Optional[list[bool]] = None
) -> list[str]:
    """Asigna un nombre base de salida único a cada QVD del lote.

    `partial` marca los que exportan solo una parte: llevan el sufijo `_filtrado` para no reemplazar a la salida
    completa.

    Si varios QVD homónimos comparten carpeta de salida, se les agrega la carpeta de origen
    (`MISMO__a`, `MISMO__b`) para que no se reemplacen entre sí. El resto conserva su nombre.
    """
    def _key(p: Path, stem: str) -> str:
        base = output_dir if output_dir is not None else p.parent
        return os.path.normcase(os.path.abspath(base / stem))

    bases = [p.stem + (PARTIAL_SUFFIX if part else "") for p, part in zip(qvd_paths, partial or [False] * len(qvd_paths))]
    counts: dict[str, int] = {}
    for p, base in zip(qvd_paths, bases):
        counts[_key(p, base)] = counts.get(_key(p, base), 0) + 1

    # Los nombres que no se repiten quedan reservados para que ningún sufijo los pise.
    used = {k for k, n in counts.items() if n == 1}
    stems: list[str] = []
    for p, base in zip(qvd_paths, bases):
        if counts[_key(p, base)] == 1:
            stems.append(base)
            continue
        base_stem = f"{base}__{p.resolve().parent.name or 'raiz'}"
        stem, n = base_stem, 2
        while _key(p, stem) in used:
            stem, n = f"{base_stem}_{n}", n + 1
        used.add(_key(p, stem))
        stems.append(stem)
    return stems


def _output_columns(
    clean_set: limpieza.Specs,
    hidden: frozenset[str],
    caches: dict[str, dict[int, Any]],
    cleaner: Optional[HtmlCleanPool],
    timings: Optional[dict[str, float]] = None,
    failed: Optional[dict[str, set[int]]] = None,
    bad_dates: Optional[dict[str, int]] = None,
    reader: Optional[QvdReader] = None,
    carried: Optional[dict[str, np.ndarray]] = None,
) -> Callable[[PreparedColumn, pa.Array, np.ndarray], list[pa.Array]]:
    """Qué columnas de salida genera cada campo leído: el original, su versión `_LIMPIO` o ambas.

    `carried`: en los campos que se completan con el valor anterior, qué símbolo le toca a cada fila de la salida.
    """

    def derive(col: PreparedColumn, arr: pa.Array, idx: np.ndarray) -> list[pa.Array]:
        name = col.header.name
        out = [] if name in hidden else [arr]
        if bad_dates is not None and col.bad_dates is not None:
            bad_dates[name] = bad_dates.get(name, 0) + int(col.bad_dates[idx[idx >= 0]].sum())
        if name in clean_set:
            t_clean = time.perf_counter()
            if carried and name in carried:
                idx = carried[name][reader.position : reader.position + len(idx)].astype(np.int64)
                arr = materialize_column_chunk(col, idx)
            out.append(clean_html_chunk_from_indices(
                arr, idx, cache=caches.get(name), cleaner=cleaner, ops=clean_set[name],
                failed=failed.setdefault(name, set()) if failed is not None else None,
            ))
            if timings is not None:
                timings["clean"] = timings.get("clean", 0.0) + time.perf_counter() - t_clean
        return out

    return derive


def _mark_profiles(marks: dict[str, np.ndarray], about: dict[str, str]) -> list[ColumnProfile]:
    """El resumen de las columnas que dicen qué filas son repetidas o tienen atípicos."""
    return [
        ColumnProfile(
            name=name, xml_format="(derivada)", symbol_summary="Marca de filas", parquet_type="bool", total_rows=len(mark), null_count=0,
            recommendation="BOOLEAN", notes=f"{about[name]}; verdadero en {format_number(int(np.count_nonzero(mark)))} filas",
        )
        for name, mark in marks.items()
    ]


def _with_marks(batches: Iterator[pa.RecordBatch], schema: pa.Schema, marks: dict[str, np.ndarray]) -> Iterator[pa.RecordBatch]:
    """Los mismos lotes con las columnas de `marks`, que traen un valor por fila de la salida."""
    done = 0
    with closing(batches):
        for batch in batches:
            extra = [pa.array(mark[done : done + batch.num_rows]) for mark in marks.values()]
            done += batch.num_rows
            yield pa.RecordBatch.from_arrays([*batch.columns, *extra], schema=schema)


def output_field_names(
    names: Iterable[str], renames: dict[str, str], dual_modes: dict[str, str], clean: Iterable[str] = (),
    export: Optional[Iterable[str]] = None,
) -> dict[str, list[str]]:
    """Columnas que genera cada campo. Lanza `SelectionError` si un nombre nuevo está vacío o se repite."""
    names = list(names)
    # Si el archivo ya trae la versión _LIMPIO, el motor omite esa limpieza y lo avisa.
    clean = {c.lower() for c in clean if f"{c}_LIMPIO".lower() not in {n.lower() for n in names}}
    chosen = set(names if export is None else export)
    out: dict[str, list[str]] = {}
    for name in names:
        new = renames.get(name, name)
        if name in renames and (not new.strip() or new != new.strip() or any(ord(ch) < 32 for ch in new)):
            raise SelectionError(f"El nombre nuevo de «{name}» no es válido.")
        cleaned, mode = name.lower() in clean, dual_modes.get(name, "texto")
        if cleaned and mode == "numero":
            raise SelectionError(f"De «{name}» se exporta solo el número: no se puede limpiar su texto.")
        out[name] = [new] if name in chosen else []
        if name in chosen and mode == "ambos":
            out[name].append(f"{new}{NUMBER_SUFFIX}")
        if cleaned:
            out[name].append(f"{new}_LIMPIO")
    # DuckDB y otros programas no distinguen mayúsculas en los nombres. Lo que ya venía repetido en el QVD no se toca.
    owners: dict[str, list[tuple[str, str]]] = {}
    for name, columns in out.items():
        for column in columns:
            owners.setdefault(column.lower(), []).append((name, column))
    for repeated in owners.values():
        if len(repeated) > 1 and any(column != name for name, column in repeated):
            raise SelectionError(f"Habría más de una columna «{repeated[0][1]}» en la salida: elegí otro nombre.")
    return out


def describe_only_text(counts: dict[str, int]) -> str:
    """Aviso para los campos de los que se pidió el número y tienen valores que son solo texto."""
    detail = ", ".join(f"{name} ({format_number(n)})" for name, n in counts.items())
    return f"Hay valores que son solo texto, sin número, y quedan vacíos en: {detail}. Entre paréntesis, cuántos distintos."


def describe_not_converted(counts: dict[str, int]) -> str:
    """Aviso para las limpiezas a número o a fecha con valores que no se pudieron convertir."""
    detail = ", ".join(f"{name}{limpieza.SUFFIX} ({format_number(n)})" for name, n in counts.items())
    return f"Hay valores que no se pudieron convertir en: {detail}. Quedan vacíos, salvo que hayas elegido completarlos. Entre paréntesis, cuántos distintos."


def describe_bad_dates(counts: dict[str, int]) -> str:
    """Aviso para los campos con fechas que no se pueden representar."""
    detail = ", ".join(f"{name} ({format_number(n)})" for name, n in counts.items())
    return (f"Hay fechas fuera de rango (antes del año 1 o después del 9999) y quedan vacías en: {detail}. "
            "Entre paréntesis, cuántas filas.")


def _apply_field_changes(
    reader: QvdReader, renames: dict[str, str], dual_modes: dict[str, str], hidden: frozenset[str]
) -> list[PreparedColumn]:
    """Pone los nombres de salida y, donde se pidió, cambia el texto por el número o agrega el número.

    Desde acá, la escritura, la verificación y el perfilado trabajan solo con los nombres de salida.
    """
    columns: list[PreparedColumn] = []
    for col in reader.columns:
        name = col.header.name
        out, mode = renames.get(name, name), dual_modes.get(name, "texto")
        number = None
        if mode != "texto" and name not in hidden:
            try:
                number = dual_number_column(reader.mm, reader.header, col)
            except ValueError as exc:
                raise SelectionError(f"No se puede exportar el número: {exc}") from None
            number.header.name = out if mode == "numero" else f"{out}{NUMBER_SUFFIX}"
        if mode == "numero" and number is not None:
            if number.numeric_values is not col.numeric_values:
                release_prepared_columns([col])  # el texto ya no hace falta
        else:
            col.header = replace(col.header, name=out)
            col.loses_number = col.loses_number and number is None
            columns.append(col)
        if number is not None:
            columns.append(number)
    reader.columns = columns
    return columns


def describe_dual_text(names: list[str]) -> str:
    """Aviso para los campos que guardan un número y un texto distinto, de los que se exporta el texto."""
    return (
        f"Se exporta el texto y se pierde el número de: {', '.join(names)}. En el QVD, cada valor de "
        f"{'ese campo' if len(names) == 1 else 'esos campos'} tiene un número y un texto con otro formato."
    )


def describe_blank_lines(name: str, count: int) -> str:
    return (f"{name} tiene {format_number(count)} {'valor nulo' if count == 1 else 'valores nulos'}. En un CSV de un solo campo, cada "
            "nulo es una línea vacía, y algunos programas la saltean. Agregá otro campo, o elegí Parquet o Excel.")


def _space_warning(qvd_path: Path, folder: Path, factor: float, **options: Any) -> str:
    """Aviso si la salida puede no entrar en el disco, o ''. No frena: el tamaño es una estimación."""
    import analisis

    found = analisis.free_space(folder)
    if found is None or found[1] > 30 * factor * qvd_path.stat().st_size:  # sobra lugar: no hace falta estimar
        return ""
    try:
        size = analisis.estimate_output_size(qvd_path, **options)
    except (ValueError, OSError, pa.ArrowException):
        return ""
    if size is None or size * factor <= found[1]:
        return ""
    return (f"Puede no alcanzar el espacio en {found[0]}: harían falta unos {_format_size(int(size * factor))} "
            f"y hay {_format_size(found[1])} libres.")


def process_qvd_file(
    qvd_path: Path,
    output_dir: Optional[Path],
    compression: str,
    target_chunk_mb: int,
    inspect_only: bool,
    skip_existing: bool,
    skip_verify: bool,
    skip_profile: bool,
    verify_samples: int,
    save_report: bool,
    clean_html_auto: bool = False,
    clean_html_cols: Optional[list[str] | limpieza.Specs] = None,
    progress_callback: Optional[Callable[[dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    output_format: str = "parquet",
    csv_sep: str = ";",
    csv_compression: str = "none",
    csv_quoting: str = "needed",
    output_stem: Optional[str] = None,
    workers: Optional[int] = None,
    export_cols: Optional[list[str]] = None,
    row_filter: Optional[Any] = None,
    renames: Optional[dict[str, str]] = None,
    dual_modes: Optional[dict[str, str]] = None,
    only_changed: bool = False,
    save_receipt: bool = False,
    recipe_name: str = "",
    verify_full: bool = False,
    csv_extras: Iterable[str] = (),
    include_values: bool = False,
    space_needed: float = 0,
) -> dict[str, Any]:
    """Orquesta el flujo completo de un archivo QVD: cabecera, conversión (Parquet, CSV o Excel), verificación e informe.

    `workers` limita cuántos núcleos usar (None: todos los de la PC; 1: un solo núcleo).
    `export_cols` son los campos a escribir (None: todos) y `row_filter`, un `filtros.RowFilter`. Un campo que no se
    exporta se puede limpiar (sale solo su `_LIMPIO`) o usar en el filtro. Si ninguna fila cumple, el estado es
    `NO_ROWS` y no se crea ni se modifica ningún archivo.

    La verificación compara una muestra de filas (`verify_samples`) decodificándolas de forma independiente. Con
    `verify_full`, además relee la salida y compara todas las filas y todos los campos.

    `clean_html_cols` son los campos de texto a limpiar: una lista de nombres quita el HTML, y un mapa indica las
    operaciones de cada uno (ver `limpieza.py`). Lo que no se puede convertir queda vacío y se informa en
    `clean_not_converted`.

    `csv_extras` son las opciones de `escritores.CSV_EXTRAS`. El reporte y la constancia que se guardan no llevan valores
    de los datos, salvo con `include_values`; lo que devuelve esta función los tiene siempre.

    Con `space_needed`, avisa antes de escribir si en el disco no entraría la salida estimada, multiplicada por ese número.

    `renames` cambia nombres de campos ({original: nuevo}); el resto de los argumentos usa siempre los originales.
    `dual_modes` indica, para los campos que guardan número y texto, si exportar "texto", "numero" o "ambos".
    `save_receipt` deja una constancia junto a la salida (ver `constancia.py`). `only_changed` omite el archivo si su
    constancia dice que la salida ya corresponde a este QVD y a estas opciones (`SKIPPED`, `skip_reason="unchanged"`).
    Lo comprueba con las huellas: lee enteros el QVD y la salida.

    Si `inspect_only=True`, analiza únicamente cabeceras y símbolos sin escribir archivo de salida.
    Al escribir, usa un archivo temporal `.tmp` y lo renombra con `os.replace` recién después de
    verificar y perfilar: ante un fallo o una cancelación, la salida anterior queda intacta. Si la verificación
    encuentra diferencias (`VERIFY_FAIL`), la salida se guarda aparte, con `DIFF_SUFFIX` en el nombre.
    """
    def _check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise ConversionCancelledError(f"Conversión cancelada por el usuario ({qvd_path.name}).")

    def _emit(stage: str, pct: float, message: str, **extra: Any) -> None:
        if progress_callback is None:
            return
        payload: dict[str, Any] = {
            "file": qvd_path.name,
            "stage": stage,
            "pct": max(0.0, min(1.0, float(pct))),
            "message": message,
        }
        payload.update(extra)
        progress_callback(payload)

    fmt = output_format.lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(f"Formato no soportado: {output_format}")

    if output_stem is None and (export_cols is not None or row_filter is not None):
        output_stem = qvd_path.stem + PARTIAL_SUFFIX

    t_start = time.perf_counter()
    out_base = output_dir if output_dir is not None else qvd_path.parent
    output_path = resolve_output_path(
        qvd_path, out_base, output_format=fmt, csv_compression=csv_compression, output_stem=output_stem
    )
    final_stem = output_stem or qvd_path.stem
    tmp_output_path = escritores.temp_path(output_path, ".tmp")
    tmp_pending = False
    inner_csv_name = f"{final_stem}.csv"

    report: dict[str, Any] = {
        "qvd_path": str(qvd_path),
        "output_path": str(output_path),
        "parquet_path": str(output_path),  # alias retrocompatible para UI/reportes
        "output_format": fmt,
        "status": "OK",
        "inspect_only": inspect_only,
    }
    extras = tuple(e for e in escritores.CSV_EXTRAS if e in tuple(csv_extras)) if fmt == "csv" else ()
    if fmt == "csv":
        report["csv_options"] = {
            "delimiter": normalize_csv_delimiter(csv_sep),
            "compression": csv_compression.lower(),
            "quoting": csv_quoting.lower(),
            **({"extras": list(extras)} if extras else {}),
        }

    def _check_size(rows: int, columns: int) -> None:
        problem = excel.size_problem(rows, columns) if fmt == "xlsx" and not inspect_only else ""
        if problem:
            raise SelectionError(problem)

    renames, dual_modes = dict(renames or {}), {k: v for k, v in (dual_modes or {}).items() if v != "texto"}
    if not set(dual_modes.values()) <= set(DUAL_MODES):
        raise SelectionError(f"Un campo con texto y número se puede exportar como {', '.join(DUAL_MODES)}.")
    clean_ops = {name.lower(): ops for name, ops in limpieza.specs(clean_html_cols).items()}
    clean_html_cols = list(limpieza.specs(clean_html_cols))
    source_stat = qvd_path.stat()
    # Lo que define la salida: si algo de esto cambia, hay que volver a convertir.
    import filas

    request: dict[str, Any] = {
        "formato": fmt,
        "opciones": [compression] if fmt == "parquet" else [] if fmt == "xlsx" else [normalize_csv_delimiter(csv_sep), csv_compression, csv_quoting, *extras],
        "exportar": sorted(export_cols) if export_cols is not None else None,
        "limpiar_html": sorted(c for c, ops in clean_ops.items() if ops == limpieza.HTML),
        "detectar_html": clean_html_auto,
        "filtro": row_filter.as_request() if row_filter is not None else None,
        "renombrar": renames,
        "numero_o_texto": dual_modes,
    }
    other_ops = {c: ops for c, ops in clean_ops.items() if ops != limpieza.HTML}
    if other_ops:  # sin esto el pedido es igual al de las versiones anteriores, y sus constancias siguen sirviendo
        request["limpieza"] = dict(sorted(other_ops.items()))
    wanted_level = VERIFY_NONE if skip_verify else VERIFY_ALL if verify_full else VERIFY_SAMPLE

    cols: list[PreparedColumn] = []
    active_clean_cols: list[str] = []
    clean_caches: dict[str, dict[int, Any]] = {}
    not_converted: dict[str, set[int]] = {}
    bad_dates: dict[str, int] = {}
    cleaner: Optional[HtmlCleanPool] = None
    plan = plan_parallelism(workers)
    null_counts: dict[str, int] = {}
    verification: Optional[dict[str, Any]] = None
    profiles: list[ColumnProfile] = []
    hidden: frozenset[str] = frozenset()
    rows: Optional[np.ndarray] = None  # filas del QVD a exportar; None: todas
    found = filas.Findings()
    marks: dict[str, np.ndarray] = {}  # columnas que dicen qué filas son repetidas o tienen atípicos
    mark_notes: dict[str, str] = {}

    def _hashing(message: str, start: float) -> Callable[[float], None]:
        def on_block(frac: float) -> None:
            _check_cancel()
            _emit("receipt", start + 0.004 * frac, message)
        return on_block

    try:
        if not inspect_only and skip_existing and output_path.exists():
            print(f"[OMITIDO] {qvd_path.name} -> {output_path.name} ya existe (--skip-existing).")
            report["status"] = "SKIPPED"
            report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
            _emit("done", 1.0, "Omitido (ya existe)")
            return report

        if not inspect_only and only_changed and constancia.is_current(
            constancia.find(output_path, final_stem), qvd_path, output_path, request,
            [VERIFY_NONE, VERIFY_SAMPLE, VERIFY_ALL], wanted_level, _hashing("Comprobando si el QVD cambió", 0.0),
        ):
            print(f"[SIN CAMBIOS] {qvd_path.name}: {output_path.name} ya corresponde a este QVD y a estas opciones.")
            report["status"], report["skip_reason"] = "SKIPPED", "unchanged"
            report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
            _emit("done", 1.0, "Sin cambios")
            return report

        _check_cancel()
        if not inspect_only:
            out_base.mkdir(parents=True, exist_ok=True)
        _emit("header", 0.02, "Leyendo cabecera XML...")

        print(f"\n{'=' * 78}")
        print(f"Archivo: {qvd_path} ({_format_size(qvd_path.stat().st_size)})")
        header = parse_qvd_header(qvd_path)
        print(
            f"Tabla='{header.table_name}' | Filas={format_number(header.no_of_records)} | "
            f"Columnas={len(header.fields)} | RecordByteSize={header.record_byte_size}"
        )
        report["qvd_size_bytes"] = header.file_size
        if header.notices:
            report["header_notices"] = list(header.notices)
            for text in header.notices:
                print(f"[AVISO] {text}")
        report["no_of_records"] = header.no_of_records
        if row_filter is None:  # con filtro, recién se sabe después de buscar las filas
            _check_size(header.no_of_records, 1)
        if not inspect_only:
            try:  # mejor saberlo ahora que después de escribir todo
                escritores.check_replaceable(output_path)
            except PermissionError:
                raise SelectionError(escritores.blocked_text(output_path)) from None

        fields = header.fields
        filter_only: set[str] = set()
        if not inspect_only and (export_cols is not None or row_filter is not None):
            names = [fh.name for fh in fields]
            unknown = [c for c in export_cols or [] if c not in names]
            if unknown:
                raise SelectionError(f"El archivo no tiene estos campos: {', '.join(unknown)}.")
            if row_filter is not None:
                import filtros

                filtros.validate(row_filter, {n: filtros._loose_kind(row_filter, n) for n in names})
            wanted = set(names if export_cols is None else export_cols)
            to_clean = {n for n in names if n.lower() in {c.lower() for c in clean_html_cols or []}}
            if not wanted and not to_clean:
                raise SelectionError("No hay ningún campo para exportar.")
            in_filter = set(row_filter.fields(names)) if row_filter is not None else set()
            hidden = frozenset(to_clean - wanted)
            filter_only = in_filter - wanted - to_clean
            fields = [fh for fh in fields if fh.name in wanted | to_clean | in_filter]
            report["excluded_columns"] = [n for n in names if n not in wanted]
            if report["excluded_columns"]:
                print(f"Campos que no se exportan: {', '.join(report['excluded_columns'])}")
        if not inspect_only and (renames or dual_modes or clean_html_cols):
            names = [fh.name for fh in header.fields]
            unknown = [c for c in (*renames, *dual_modes) if c not in names]
            if unknown:
                raise SelectionError(f"El archivo no tiene estos campos: {', '.join(dict.fromkeys(unknown))}.")
            output_field_names(names, renames, dual_modes, clean_html_cols or (), export_cols)
        out_rows = header.no_of_records

        def _on_field(i: int, n: int, name: str) -> None:
            _check_cancel()
            _emit("symbols", 0.03 + 0.10 * (i / n), f"Leyendo símbolos ({i + 1}/{n}): {name}")

        t_prep = time.perf_counter()
        with QvdReader(qvd_path, [fh.name for fh in fields], header=header, on_field=_on_field, check=_check_cancel) as reader:
            mm, cols = reader.mm, reader.columns
            try:
                _check_cancel()
                if row_filter is not None and not inspect_only:
                    t_filter = time.perf_counter()
                    by_name = {c.header.name: c for c in cols}
                    rows = filtros.find_rows(
                        mm,
                        header,
                        row_filter,
                        by_name.__getitem__,
                        cancelled=lambda: cancel_event is not None and cancel_event.is_set(),
                        progress=lambda f, label: _emit("filtering", 0.13 + 0.01 * f, f"Filtrando filas: {label}"),
                        found=found,
                    )
                    _check_cancel()
                    out_rows = len(rows)
                    lines = filtros.describe(row_filter, {n: filtros._real_kind(c) for n, c in by_name.items()})
                    report["row_filter"] = {
                        "conditions": [asdict(c) for c in row_filter.conditions],
                        "mode": row_filter.mode,
                        "formula": row_filter.formula if row_filter.mode == "formula" else "",
                        "description": lines,
                    }
                    report["source_rows"] = header.no_of_records
                    report["no_of_records"] = out_rows
                    if row_filter.drop is not None and row_filter.drop.only_removes is not None:
                        report["dropped_rows"] = {"filtered": found.filtered, "outliers": found.outlier_rows if row_filter.drop.drop_outliers else 0,
                                                  "duplicates": found.extra if row_filter.drop.duplicates else 0, "rules": found.rejected}
                    report["filter_seconds"] = round(time.perf_counter() - t_filter, 3)
                    print("Filtro de filas: " + " | ".join(lines))
                    print(
                        f"{'Cumplen' if row_filter.conditions else 'Salen'} {format_number(out_rows)} de {format_number(header.no_of_records)} filas "
                        f"({format_number(report['filter_seconds'], 2)}s)"
                    )
                    if out_rows == 0:
                        print("[AVISO] Ninguna fila cumple el filtro: no se creó el archivo de salida.")
                        report["status"] = "NO_ROWS"
                        report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
                        _emit("done", 1.0, "Ninguna fila cumple el filtro")
                        return report
                    if filter_only:
                        # Ya no hacen falta: se libera su memoria antes de escribir.
                        by_name.clear()
                        reader.drop(filter_only)
                        cols = reader.columns

                if clean_html_auto:
                    _emit("symbols", 0.14, "Detectando columnas HTML...")
                active_clean_cols = resolve_clean_html_columns(
                    cols,
                    auto_detect=clean_html_auto,
                    explicit_cols=clean_html_cols or [],
                    file_label=qvd_path.name,
                    ops=clean_ops,
                )
                active_ops = [clean_ops.get(c.lower(), limpieza.HTML) for c in active_clean_cols]
                source_names = list(active_clean_cols)
                resolved_lower = {c.lower() for c in active_clean_cols}
                report["clean_html_skipped"] = [
                    c for c in clean_html_cols or [] if c.lower() not in resolved_lower
                ]
                if (renames or dual_modes or active_clean_cols) and not inspect_only:
                    # Con la detección automática, recién acá se sabe qué campos se limpian.
                    output_field_names(
                        [c.header.name for c in cols], renames, dual_modes, active_clean_cols,
                        [c.header.name for c in cols if c.header.name not in hidden],
                    )
                if (renames or dual_modes) and not inspect_only:
                    cols = _apply_field_changes(reader, renames, dual_modes, hidden)
                    active_clean_cols = [renames.get(c, c) for c in active_clean_cols]
                    hidden = frozenset(renames.get(c, c) for c in hidden)
                    applied = {a: b for a, b in renames.items() if a != b and a not in report.get("excluded_columns", [])}
                    if applied:
                        report["renamed_columns"] = applied
                        print("Campos renombrados: " + ", ".join(f"{a} -> {b}" for a, b in applied.items()))
                    for c in cols:
                        if c.null_symbols is not None:
                            report.setdefault("dual_only_text", {})[c.header.name] = int(c.null_symbols.sum())
                    if report.get("dual_only_text"):
                        print(f"[AVISO] {describe_only_text(report['dual_only_text'])}")
                clean_set = dict(zip(active_clean_cols, active_ops))
                report["clean_operations"] = {name: list(ops) for name, ops in clean_set.items()}
                if not inspect_only and any(set(ops) & limpieza.CALCULATED or limpieza.base(ops[-1]) == "completar" for ops in active_ops):
                    import analisis

                    _emit("symbols", 0.14, "Calculando con qué completar los vacíos...")
                    done_ops = analisis.resolve_cleaning(mm, header, dict(zip(source_names, active_ops)), _check_cancel)
                    clean_set = {name: done_ops[source] for name, source in zip(active_clean_cols, source_names)}
                    for name, ops in clean_set.items():
                        if ops != tuple(report["clean_operations"][name]):
                            print_values(f"Limpieza de {name}: {limpieza.describe(ops)}", f"Limpieza de {name}: (valor oculto)")
                            report.setdefault("clean_values", {})[name] = limpieza.describe(ops)
                carried: dict[str, np.ndarray] = {}
                if not inspect_only:
                    for c in cols:
                        if limpieza.PREVIOUS in clean_set.get(c.header.name, ()):
                            _emit("symbols", 0.145, f"Buscando el valor anterior de {c.header.name}...")
                            carried[c.header.name] = filas.carry_forward(mm, header, c, clean_set[c.header.name], rows, _check_cancel)
                clean_caches = {name: {} for name in active_clean_cols}
                report["clean_html_columns"] = active_clean_cols
                prep_secs = time.perf_counter() - t_prep

                report["dual_text_columns"] = [c.header.name for c in cols if c.loses_number and c.header.name not in hidden]
                if report["dual_text_columns"]:
                    print(f"[AVISO] {describe_dual_text(report['dual_text_columns'])}")

                if inspect_only:
                    print(f"Inspección de símbolos completada en {format_number(prep_secs, 2)}s (sin escribir salida).")
                    if active_clean_cols:
                        print(
                            "Limpieza (se generarían): "
                            + ", ".join(f"{c}_LIMPIO" for c in active_clean_cols)
                        )
                    elif clean_html_auto:
                        print("Limpieza HTML (auto): no se detectaron columnas con etiquetas/entidades HTML.")
                    profiles = inspect_only_qvd(header, cols)
                    _print_profiles_table(profiles, inspect_mode=True)
                    report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
                    report["profiles"] = [asdict(p) for p in profiles]
                    _emit("done", 1.0, "Inspección completada")
                    return report

                schema_fields: list[pa.Field] = []
                for c in cols:
                    if c.header.name not in hidden:
                        schema_fields.append(pa.field(c.header.name, c.arrow_type, nullable=True))
                    if c.header.name in clean_set:
                        schema_fields.append(pa.field(f"{c.header.name}_LIMPIO", clean_arrow_type(clean_set[c.header.name], c.arrow_type), nullable=True))
                if not schema_fields:
                    raise SelectionError("No hay ningún campo para exportar.")
                schema = plain_schema = pa.schema(schema_fields)
                if row_filter is not None:
                    names_of = filas.mark_names(row_filter.drop, schema.names)
                    marks = {name: found.marks[mark] for mark, name in names_of.items()}
                    mark_notes = {name: {filas.REPEATED: "repetidas de más", filas.OUTLIER: "filas con valores atípicos"}.get(mark, "filas que no cumplen las reglas") for mark, name in names_of.items()}
                if marks:
                    schema = pa.schema([*schema_fields, *(pa.field(name, pa.bool_()) for name in marks)])
                    report["mark_columns"] = {name: int(np.count_nonzero(mark)) for name, mark in marks.items()}
                    print("Columnas agregadas: " + ", ".join(f"{name} (verdadero en {format_number(n)} filas)" for name, n in report["mark_columns"].items()))
                _check_size(out_rows, len(schema))
                if space_needed:
                    warning = _space_warning(
                        qvd_path, out_base, space_needed, output_format=fmt, compression=compression, csv_sep=csv_sep,
                        csv_compression=csv_compression, csv_quoting=csv_quoting, csv_extras=extras, export_cols=export_cols,
                        clean_cols=dict(zip(source_names, active_ops)), row_numbers=rows, dual_modes=dual_modes, marks=len(marks),
                        cancel_event=cancel_event,
                    )
                    if warning:
                        report["space_warning"] = warning
                        print(f"[AVISO] {warning}")
                chunk_rows = choose_chunk_rows(cols, target_chunk_mb, clean_html_set=clean_set)
                clean_msg = (
                    f" | +limpieza: {', '.join(f'{c}_LIMPIO' for c in active_clean_cols)}"
                    if active_clean_cols
                    else ""
                )
                if fmt == "parquet":
                    fmt_desc = f"compresión={compression}"
                    stage_verb = "Escribiendo Parquet"
                elif fmt == "xlsx":
                    fmt_desc, stage_verb = "Excel", "Escribiendo Excel"
                else:
                    delim_disp = "TAB" if normalize_csv_delimiter(csv_sep) == "\t" else normalize_csv_delimiter(csv_sep)
                    fmt_desc = f"CSV sep={delim_disp!r}, comp={csv_compression}"
                    stage_verb = "Escribiendo CSV"
                print(
                    f"Símbolos listos en {format_number(prep_secs, 2)}s | Escribiendo {output_path.name} "
                    f"({fmt_desc}, lote={format_number(chunk_rows)} filas{clean_msg})..."
                )
                uses_zip = fmt == "xlsx" or (fmt == "csv" and csv_compression.lower() in ("zip", "gzip"))
                with_html = any("html" in ops for ops in clean_set.values())
                if with_html and plan.clean_processes:
                    cleaner = HtmlCleanPool(plan.clean_processes)
                if uses_zip or with_html:
                    print(f"Recursos: {plan.describe()}.")
                report["parallel"] = {
                    "cpus": plan.cpus,
                    "workers": plan.workers,
                    "zip_threads": plan.zip_threads if uses_zip else 0,
                    "clean_processes": plan.clean_processes if cleaner is not None else 0,
                    "zlib_ng": escritores._zlib_fast is not None,
                }

                timings: dict[str, float] = {}
                _emit("writing", 0.15, f"{stage_verb}...", rows_done=0, total_rows=out_rows)
                t_write = time.perf_counter()
                tmp_pending = True

                writer = open_writer(
                    tmp_output_path,
                    schema,
                    fmt,
                    compression=compression,
                    inner_csv_name=inner_csv_name,
                    csv_sep=csv_sep,
                    csv_compression=csv_compression,
                    csv_quoting=csv_quoting,
                    zip_threads=plan.zip_threads,
                    csv_extras=extras,
                )

                try:
                    total_chunks = max(1, (out_rows + chunk_rows - 1) // chunk_rows)
                    done = 0
                    derive = _output_columns(clean_set, hidden, clean_caches, cleaner, timings, not_converted, bad_dates, reader, carried)
                    with closing(_with_marks(reader.batches(rows, chunk_rows, plain_schema, derive), schema, marks)) as batches:
                        _check_cancel()
                        for batch in batches:
                            writer.write_batch(batch)
                            if fmt != "parquet":
                                for name, arr in zip(schema.names, batch.columns):
                                    null_counts[name] = null_counts.get(name, 0) + arr.null_count
                            done += batch.num_rows
                            del batch
                            if out_rows == 0:
                                _emit("writing", 0.85, "Tabla vacía escrita (0 filas)", rows_done=0, total_rows=0)
                                continue
                            chunk_idx = (done + chunk_rows - 1) // chunk_rows
                            _emit(
                                "writing",
                                0.15 + 0.70 * done / out_rows,
                                f"{stage_verb} (lote {chunk_idx}/{total_chunks} · {format_number(done)}/{format_number(out_rows)} filas)",
                                rows_done=done,
                                total_rows=out_rows,
                                chunk_idx=chunk_idx,
                                total_chunks=total_chunks,
                                clean_seconds=timings.get("clean", 0.0),
                            )
                            _check_cancel()
                    writer.close()
                except BaseException as exc:
                    getattr(writer, "abort", writer.close)()
                    if isinstance(exc, excel.ExcelError):
                        raise SelectionError(str(exc)) from None
                    raise
                clean_caches.clear()
                if cleaner is not None:
                    cleaner.close()
                    if cleaner.fallback_reason:
                        print(
                            "[AVISO] No se pudo limpiar el HTML en varios procesos; se terminó en un solo núcleo "
                            f"({cleaner.fallback_reason})."
                        )
                        report["parallel"]["clean_fallback"] = cleaner.fallback_reason
                write_secs = time.perf_counter() - t_write
                out_size = tmp_output_path.stat().st_size
                print(
                    f"Convertido en {format_number(write_secs, 2)}s -> {output_path.name} "
                    f"({_format_size(out_size)}, ratio={format_number(out_size / max(1, header.file_size) * 100, 2)}%)"
                )
                report["output_size_bytes"] = out_size
                report["parquet_size_bytes"] = out_size
                report["write_seconds"] = round(write_secs, 3)
                if active_clean_cols:
                    report["clean_seconds"] = round(timings.get("clean", 0.0), 3)
                report["clean_not_converted"] = {name: len(found) for name, found in not_converted.items() if found}
                if report["clean_not_converted"]:
                    print(f"[AVISO] {describe_not_converted(report['clean_not_converted'])}")

                if any(bad_dates.values()):
                    report["bad_dates"] = {name: n for name, n in bad_dates.items() if n}
                    print(f"[AVISO] {describe_bad_dates(report['bad_dates'])}")

                if fmt == "csv" and len(schema) == 1 and null_counts.get(schema.names[0]):
                    text = describe_blank_lines(schema.names[0], null_counts[schema.names[0]])
                    report.setdefault("header_notices", []).append(text)
                    print(f"[AVISO] {text}")

                if fmt == "xlsx" and writer.changes:
                    report["excel_changes"] = writer.changes
                    for text in excel.describe_changes(writer.changes):
                        print(f"[AVISO] {text}")

                if not skip_verify:
                    _check_cancel()
                    _emit("verifying", 0.86, f"Verificando integridad QVD vs {fmt.upper()}...")
                    t_ver = time.perf_counter()
                    if fmt == "parquet":
                        verification = verify_parquet_vs_qvd(
                            header,
                            mm,
                            cols,
                            tmp_output_path,
                            max_samples=verify_samples,
                            clean_html_cols=clean_set,
                            hidden=hidden,
                            rows=rows,
                            carried=carried,
                            marks=marks,
                        )
                    elif fmt == "xlsx":
                        verification = verify_excel_vs_qvd(
                            header, mm, cols, tmp_output_path, max_samples=verify_samples, clean_html_cols=clean_set,
                            hidden=hidden, rows=rows, check=_check_cancel, carried=carried, marks=marks,
                        )
                    else:
                        verification = verify_csv_vs_qvd(
                            header,
                            mm,
                            cols,
                            tmp_output_path,
                            csv_sep=csv_sep,
                            csv_compression=csv_compression,
                            inner_csv_name=inner_csv_name,
                            max_samples=verify_samples,
                            clean_html_cols=clean_set,
                            hidden=hidden,
                            rows=rows,
                            check=_check_cancel,
                            carried=carried,
                            marks=marks,
                            extras=extras,
                        )
                    if verify_full:
                        if with_html and plan.clean_processes:
                            cleaner = HtmlCleanPool(plan.clean_processes)

                        def _on_rows(n: int) -> None:
                            _check_cancel()
                            _emit(
                                "verifying",
                                0.86 + 0.07 * n / max(1, out_rows),
                                f"Verificando todas las filas ({format_number(n)}/{format_number(out_rows)})...",
                                rows_done=n,
                                total_rows=out_rows,
                            )

                        derive = _output_columns(
                            clean_set, hidden, {name: {} for name in active_clean_cols}, cleaner, reader=reader, carried=carried)
                        with closing(_with_marks(reader.batches(rows, chunk_rows, plain_schema, derive), schema, marks)) as expected:
                            if fmt == "xlsx":
                                full = excel.compare_rows(tmp_output_path, expected, schema.names, _on_rows)
                            else:
                                with closing(read_output_batches(
                                    tmp_output_path, escritores.csv_schema(schema, extras), fmt, csv_sep, csv_compression, inner_csv_name
                                )) as actual:
                                    full = compare_all_rows((escritores.csv_batch(b, extras) for b in expected), actual, FORMAT_NAMES[fmt], _on_rows)
                        verification = merge_verifications(verification, full)
                    verification["level"] = verification_level(verification)
                    ver_secs = time.perf_counter() - t_ver
                    print(
                        f"Verificación QVD vs {fmt.upper()}: {verification['status']} | "
                        f"filas={format_number(verification['output_rows'])} | nivel={verification['level']} | comparadas={format_number(verification['checked_rows'])} | "
                        f"diferencias={verification['mismatches']} ({format_number(ver_secs, 2)}s)"
                    )
                    for d in verification["details"]:
                        print(f"  [DIFF] {d}")
                    report["verification"] = verification
                    if verification["mismatches"] > 0:
                        report["status"] = "VERIFY_FAIL"
                    _emit("verifying", 0.93, f"Verificación: {verification['status']}")

                if not skip_profile and fmt != "parquet":
                    _check_cancel()
                    _emit("profiling", 0.94, "Generando resumen de campos y nulos...")
                    t_prof = time.perf_counter()
                    profiles = build_profiles_from_symbols_and_nulls(
                        header, cols, null_counts, clean_html_cols=clean_set, hidden=hidden, total_rows=out_rows,
                        text_label="string (Excel)" if fmt == "xlsx" else "string (CSV UTF-8)",
                    ) + _mark_profiles(marks, mark_notes)
                    prof_secs = time.perf_counter() - t_prof
                    print(f"\nResumen de campos y nulos ({format_number(prof_secs, 2)}s):")
                    _print_profiles_table(profiles, inspect_mode=False)
                    report["profiles"] = [asdict(p) for p in profiles]
            finally:
                if cleaner is not None:
                    cleaner.close()
                clean_caches.clear()

        if not skip_profile and fmt == "parquet":
            _check_cancel()
            _emit("profiling", 0.94, "Analizando tipos de datos con DuckDB...")
            t_prof = time.perf_counter()
            profiles = profile_parquet_types(
                cols,
                tmp_output_path,
                clean_html_cols=clean_set,
                cancel_event=cancel_event,
                hidden=hidden,
                on_column=lambda i, n, name: _emit(
                    "profiling", 0.94 + 0.05 * i / n, f"Perfilando campos ({i + 1}/{n}): {name}"
                ),
            ) + _mark_profiles(marks, mark_notes)
            prof_secs = time.perf_counter() - t_prof
            print(f"\nInforme de tipos según datos reales ({format_number(prof_secs, 2)}s):")
            _print_profiles_table(profiles, inspect_mode=False)
            report["profiles"] = [asdict(p) for p in profiles]

        _check_cancel()
        if report["status"] == "VERIFY_FAIL":
            report["previous_output_kept"] = output_path.exists()
            final_stem += DIFF_SUFFIX
            output_path = resolve_output_path(
                qvd_path, out_base, output_format=fmt, csv_compression=csv_compression, output_stem=final_stem
            )
            report["output_path"] = report["parquet_path"] = str(output_path)
            print(f"La salida tiene diferencias con el QVD: se guarda aparte, como {output_path.name}.")
        write_receipt = save_receipt or only_changed or constancia.find(output_path, final_stem) is not None
        if write_receipt:
            # Antes de publicar la salida: si se cancela o el QVD cambió, la anterior queda intacta.
            source_hash = constancia.sha256(qvd_path, _hashing("Constancia: calculando la huella del QVD", 0.99))
            output_hash = constancia.sha256(tmp_output_path, _hashing("Constancia: calculando la huella de la salida", 0.995))
        after = qvd_path.stat()
        if (after.st_size, after.st_mtime_ns) != (source_stat.st_size, source_stat.st_mtime_ns):
            raise SelectionError("El QVD cambió mientras se convertía. Esperá a que termine de copiarse y volvé a convertirlo.")

        # Renombrado atómico: la salida definitiva aparece solo si todas las etapas terminaron.
        try:
            escritores.replace_file(tmp_output_path, output_path)
        except PermissionError:
            raise SelectionError(escritores.blocked_text(output_path)) from None
        tmp_pending = False
        shown = report if include_values else _without_values(report, row_filter)
        if write_receipt:
            ver = report.get("verification") or {}
            try:
                receipt_path = constancia.write(output_path, final_stem, {
                    "programa": f"ConversorQVD {__version__}",
                    "receta": recipe_name,
                    "origen": {
                        "archivo": qvd_path.name,
                        "tabla": header.table_name,
                        "filas": header.no_of_records,
                        "bytes": source_stat.st_size,
                        "modificado": constancia.local_time(source_stat),
                        "modificado_ns": source_stat.st_mtime_ns,
                        "sha256": source_hash,
                    },
                    "salida": {
                        "archivo": output_path.name,
                        "filas": out_rows,
                        "columnas": schema.names,
                        "bytes": out_size,
                        "sha256": output_hash,
                    },
                    "filtro": shown.get("row_filter", {}).get("description", []),
                    "campos_no_exportados": report.get("excluded_columns", []),
                    **({"fechas_fuera_de_rango": report["bad_dates"]} if report.get("bad_dates") else {}),
                    "verificacion": {
                        "estado": ver.get("status", "NO"),
                        "nivel": ver.get("level", VERIFY_NONE),
                        "filas_comparadas": ver.get("checked_rows", 0),
                        "diferencias": ver.get("mismatches", 0),
                    },
                    "pedido": request if include_values else constancia.sealed(request),
                })
                report["receipt_path"] = str(receipt_path)
                print(f"Constancia guardada en: {receipt_path}")
            except OSError as exc:
                report["receipt_error"] = str(exc)
                print(f"[AVISO] La salida se guardó, pero no se pudo escribir la constancia: {exc.strerror or exc}.")

        report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
        if save_report:
            rep_path = out_base / f"{final_stem}.report.json"
            shown = report if include_values else _without_values(report, row_filter)
            try:
                with escritores.saving(rep_path) as fp:
                    fp.write(json.dumps(shown, indent=2, ensure_ascii=False))
                print(f"Reporte JSON guardado en: {rep_path}")
            except OSError as exc:  # la salida ya está guardada
                report["report_error"] = str(exc)
                print(f"[AVISO] La salida se guardó, pero no se pudo escribir el reporte: {exc.strerror or exc}.")

        _emit("done", 1.0, "Completado")
        return report
    except ConversionCancelledError as exc:
        print(f"\n[CANCELADO] {exc}")
        report["status"] = "CANCELLED"
        report["error"] = str(exc)
        report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
        # No quedó salida nueva: quitamos los datos que la describen.
        for key in ("output_size_bytes", "parquet_size_bytes", "verification", "profiles"):
            report.pop(key, None)
        _emit("cancelled", 0.0, str(exc))
        return report
    finally:
        if tmp_pending:
            try:
                tmp_output_path.unlink(missing_ok=True)
            except OSError as exc:
                print(f"[AVISO] No se pudo borrar el temporal {tmp_output_path}: {exc}")


def _without_values(report: dict[str, Any], row_filter: Optional[Any]) -> dict[str, Any]:
    """El reporte sin valores de los datos: ni los del filtro, ni los de las limpiezas, ni los de los campos."""
    import filtros
    import registro

    out = dict(report)
    if "row_filter" in out:
        conditions = [{**c, **{k: registro.HIDDEN for k in ("value", "value2") if c[k]}} for c in out["row_filter"]["conditions"]]
        out["row_filter"] = {**out["row_filter"], "conditions": conditions, "description": filtros.describe(row_filter, values=False)}
    if "profiles" in out:
        out["profiles"] = [{**p, "notes": registro.hide_values(p["notes"])} for p in out["profiles"]]
    if out.get("verification"):
        details = [registro.hide_values(f"[DIFF] {d}").removeprefix("[DIFF] ") for d in out["verification"]["details"]]
        out["verification"] = {**out["verification"], "details": details}
    if "clean_values" in out:
        out["clean_values"] = dict.fromkeys(out["clean_values"], registro.HIDDEN)
    if "clean_operations" in out:
        out["clean_operations"] = {
            name: [f"{op.partition('=')[0]}={registro.HIDDEN}" if "=" in op else op for op in ops]
            for name, ops in out["clean_operations"].items()
        }
    return out


def resolve_inputs(raw_inputs: list[str], recursive: bool = False) -> list[Path]:
    """Resuelve carpetas y archivos individuales en una lista ordenada y deduplicada de rutas .qvd."""
    discovered: list[Path] = []
    seen: set[str] = set()

    for raw in raw_inputs:
        p = Path(raw).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"La ruta no existe: {raw}")
        if p.is_dir():
            iterator = p.rglob("*") if recursive else p.iterdir()
            candidates = sorted(
                (item for item in iterator if item.is_file() and item.suffix.lower() == ".qvd"),
                key=lambda x: str(x).lower(),
            )
            for item in candidates:
                # Normalizamos mayúsculas/rutas absolutas para no procesar dos veces el mismo archivo en Windows.
                key = os.path.normcase(os.path.abspath(item))
                if key not in seen:
                    seen.add(key)
                    discovered.append(item)
        elif p.is_file():
            if p.suffix.lower() != ".qvd":
                raise ValueError(f"El archivo no tiene extensión .qvd: {p}")
            key = os.path.normcase(os.path.abspath(p))
            if key not in seen:
                seen.add(key)
                discovered.append(p)
        else:
            raise ValueError(f"Ruta no válida: {raw}")

    return discovered


def _parse_interactive_paths(raw_text: str) -> list[str]:
    """Interpreta lo ingresado por teclado: una ruta con espacios, rutas por coma o separadas por espacio."""
    cleaned = raw_text.strip()
    if not cleaned:
        return []
    stripped_single = cleaned.strip('"').strip("'")
    # Si toda la cadena existe como ruta única (ej. carpeta con espacios sin comillas), la tomamos entera.
    if os.path.exists(stripped_single):
        return [stripped_single]
    if "," in cleaned:
        row = next(csv.reader([cleaned], skipinitialspace=True))
        return [item.strip().strip('"').strip("'") for item in row if item.strip()]
    tokens = shlex.split(cleaned, posix=False)
    return [tok.strip('"').strip("'") for tok in tokens if tok.strip()]


def _filter_help() -> str:
    import filtros

    return filtros.CLI_HELP.replace("%", "%%")


def _selection_from_args(
    args: argparse.Namespace, qvd_path: Path, clean: Optional[limpieza.Specs] = None
) -> tuple[Optional[list[str]], Optional[Any]]:
    """Campos a exportar y filas pedidas por línea de comandos, para un archivo. `clean`: con qué limpiezas se comparan."""
    import filas

    repeated, outliers = args.drop_duplicates or args.mark_duplicates, args.drop_outliers or args.mark_outliers
    if args.keep and not repeated:
        raise ValueError("--keep necesita --drop-duplicates o --mark-duplicates.")
    for what in ("duplicates", "outliers"):
        if getattr(args, f"drop_{what}") and getattr(args, f"mark_{what}"):
            raise ValueError(f"--drop-{what} y --mark-{what} no van juntas: las filas se quitan o se marcan.")
    if not (args.columns or args.exclude_columns or args.filter or args.filter_combine or repeated or outliers):
        return None, None
    import filtros

    names = [fh.name for fh in parse_qvd_header(qvd_path).fields]
    by_lower = {n.lower(): n for n in names}

    def resolve(raw: str) -> set[str]:
        asked = [c.strip() for c in raw.split(",") if c.strip()]
        unknown = [c for c in asked if c.lower() not in by_lower]
        if unknown:
            raise SelectionError(f"El archivo no tiene estos campos: {', '.join(unknown)}.")
        return {by_lower[c.lower()] for c in asked}

    export: Optional[list[str]] = None
    if args.columns or args.exclude_columns:
        wanted = resolve(args.columns) if args.columns else set(names)
        wanted -= resolve(args.exclude_columns) if args.exclude_columns else set()
        export = [n for n in names if n in wanted]
    drop = None
    if repeated or outliers:
        keep, _eq, by = args.keep.partition("=")
        in_order = lambda raw: tuple(n for n in names if n in resolve(raw))  # noqa: E731
        drop = filas.RowDrop(
            bool(args.drop_duplicates), in_order(repeated) if (repeated or "*") != "*" else (),
            keep.strip() or filas.FIRST, by_lower.get(by.strip().lower(), by.strip()),
            bool(args.drop_outliers), in_order(outliers) if outliers else (), tuple((clean or {}).items()),
            mark_duplicates=bool(args.mark_duplicates), mark_outliers=bool(args.mark_outliers),
        )
        wrong = filas.problem(drop, names)
        if wrong:
            raise SelectionError(wrong)
    if not args.filter:
        if args.filter_combine:
            raise ValueError("--filter-combine necesita al menos un --filter.")
        return export, filtros.RowFilter(drop=drop) if drop is not None else None
    conditions = tuple(filtros.parse_cli_condition(text, names) for text in args.filter)
    mode = "formula" if args.filter_combine else "all"
    return export, filtros.RowFilter(conditions, mode, args.filter_combine or "", drop)


def _pairs_from_args(raw: list[str], option: str, names: list[str]) -> dict[str, str]:
    """Interpreta pares CAMPO=valor. El campo se busca sin distinguir mayúsculas."""
    by_lower = {n.lower(): n for n in names}
    out: dict[str, str] = {}
    for text in raw:
        name, equal, value = text.partition("=")
        if not equal or not value.strip():
            raise SelectionError(f"{option} se escribe CAMPO=valor: no se entiende «{text}».")
        if name.strip().lower() not in by_lower:
            raise SelectionError(f"El archivo no tiene este campo: {name.strip()}.")
        out[by_lower[name.strip().lower()]] = value.strip()
    return out


def print_values(text: str, without: Optional[str]) -> None:
    """Muestra un renglón con valores de los datos. En el registro va `without` en su lugar, o nada si es None."""
    out = sys.stdout
    if getattr(out, "hides", False):
        out.write_apart(text + "\n", "" if without is None else without + "\n")
    else:
        print(text)


class _Tee(io.TextIOBase):
    """Escribe en la consola y en el archivo de registro. Con `hides`, el registro no lleva valores de los datos."""

    def __init__(self, console: Any, log: Any, hides: bool = False) -> None:
        self._console, self._log, self.hides, self._line = console, log, hides, ""

    def write(self, text: str) -> int:
        self.write_apart(text, text)
        return len(text)

    def write_apart(self, text: str, logged: str) -> None:
        if self._console is not None:
            self._console.write(text)
        if not self.hides:
            self._log.write(logged)
            return
        import registro

        *lines, self._line = (self._line + logged).split("\n")  # se oculta de a renglones completos
        for line in lines:
            self._log.write(registro.hide_values(line) + "\n")

    def finish(self) -> None:
        if self._line:
            self.write_apart("", "\n")

    def flush(self) -> None:
        for s in (self._console, self._log):
            if s is not None:
                s.flush()


def csv_extras_of(args: argparse.Namespace) -> tuple[str, ...]:
    return tuple(name for name, on in ((escritores.DECIMAL_COMMA, args.csv_decimal_comma), (escritores.SAFE_FORMULAS, args.csv_safe_formulas)) if on)


# Opciones que ya vienen en la receta: indicarlas además sería ambiguo.
_RECIPE_OWNED = (
    "format", "compression", "csv_sep", "csv_compression", "csv_quoting", "csv_decimal_comma", "csv_safe_formulas", "clean_html", "clean", "columns", "exclude_columns",
    "filter", "filter_combine", "rename", "dual", "inspect_only", "skip_verify", "skip_profile",
)


def build_arg_parser() -> argparse.ArgumentParser:
    """Construye el parser de argumentos CLI de ConversorQVD."""
    parser = argparse.ArgumentParser(
        description="ConversorQVD: convierte archivos QlikView (.qvd) a Apache Parquet, CSV o Excel en streaming, verifica integridad y perfila tipos."
    )
    parser.add_argument("--version", action="version", version=f"ConversorQVD {__version__}")
    parser.add_argument(
        "inputs",
        nargs="*",
        help="Carpeta(s), archivo .qvd o lista de archivos .qvd (si se omite, solicita interactivamente).",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=None,
        help="Carpeta destino para los archivos generados (por defecto: junto a cada .qvd). Con --format duckdb, la base.",
    )
    parser.add_argument(
        "--format",
        choices=(*VALID_FORMATS, DATABASE),
        default="parquet",
        help=(
            "Formato de salida: parquet, csv, xlsx (un libro de Excel por archivo, de hasta 1.048.575 filas) o duckdb, que guarda todos los archivos en una sola base, con una tabla por "
            "cada uno. Con duckdb, -o es el archivo .duckdb (default: parquet)."
        ),
    )
    parser.add_argument(
        "--compression",
        choices=VALID_COMPRESSIONS,
        default="zstd",
        help="Compresión Parquet (default: zstd). gzip tarda unas cuatro veces más y ocupa casi lo mismo.",
    )
    parser.add_argument(
        "--csv-sep",
        type=str,
        default=";",
        help="Separador CSV: un símbolo (no letras, números, comillas ni . + - :) o 'TAB' (default: ';').",
    )
    parser.add_argument(
        "--csv-compression",
        choices=VALID_CSV_COMPRESSIONS,
        default="none",
        help="Compresión CSV: none (.csv), zip (.zip), gzip (.csv.gz), zstd (.csv.zst). Default: none.",
    )
    parser.add_argument(
        "--csv-quoting",
        choices=VALID_CSV_QUOTING,
        default="needed",
        help="Comillas CSV: needed (texto con saltos/delimitadores) o all_valid (todos los valores). Default: needed.",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Buscar archivos .qvd recursivamente dentro de carpetas.",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Omitir archivos cuyo archivo de salida ya exista.",
    )
    parser.add_argument(
        "--inspect-only",
        action="store_true",
        help="Solo inspecciona headers y símbolos reales sin escribir archivos de salida.",
    )
    parser.add_argument(
        "--skip-verify",
        action="store_true",
        help="Omitir la verificación QVD vs archivo de salida después de convertir.",
    )
    parser.add_argument(
        "--skip-profile",
        action="store_true",
        help="Omitir el perfilado/resumen de tipos y nulos.",
    )
    parser.add_argument(
        "--verify-full",
        action="store_true",
        help="Comparar todas las filas y campos de la salida con el QVD, en lugar de una muestra (tarda más).",
    )
    parser.add_argument(
        "--verify-samples",
        type=int,
        default=1000,
        help="Cantidad de filas a muestrear en archivos grandes (>5000 filas). Default: 1000.",
    )
    parser.add_argument(
        "--target-chunk-mb",
        type=int,
        default=128,
        help="Tamaño objetivo de lote en memoria al escribir (MiB). Default: 128.",
    )
    parser.add_argument(
        "--clean-html",
        type=str,
        default=None,
        help=(
            "Agrega columna(s) <COL>_LIMPIO sin etiquetas/entidades HTML (preservando párrafos). "
            "Usar 'auto', nombres (ej: DETALLE) o por archivo (ej: NOTAS:DETALLE)."
        ),
    )
    parser.add_argument(
        "--clean", action="append", default=None, metavar="CAMPO=LIMPIEZA+LIMPIEZA",
        help=(
            "Agrega <CAMPO>_LIMPIO con el texto limpio o convertido a número o fecha. Limpiezas: "
            + ", ".join("completar=VALOR" if key == "completar" else key for key in limpieza.BY_KEY if key != "reemplazar")
            + ". Se puede repetir."
        ),
    )
    parser.add_argument(
        "--replace", action="append", default=None, metavar="CAMPO=TABLA.csv",
        help="Agrega <CAMPO>_LIMPIO con los valores cambiados según un CSV de dos columnas: dice y debe decir. Busca los valores "
             "como quedan después de las otras limpiezas de texto. Se puede repetir.",
    )
    parser.add_argument(
        "--drop-duplicates", default=None, metavar="CAMPO,CAMPO",
        help="Deja una sola de las filas que repiten esos campos. Con * se compara la fila completa.",
    )
    parser.add_argument(
        "--keep", default="", metavar="CUÁL",
        help="Con --drop-duplicates o --mark-duplicates, con cuál quedarse: primera (por defecto), ultima o mayor=CAMPO.",
    )
    parser.add_argument(
        "--drop-outliers", default=None, metavar="CAMPO,CAMPO",
        help="Quita las filas con valores atípicos en esos campos numéricos: más de 1,5 veces el rango entre cuartiles.",
    )
    parser.add_argument(
        "--mark-duplicates", default=None, metavar="CAMPO,CAMPO",
        help="No quita filas: agrega la columna REPETIDA, verdadera en las que sobran. Con * se compara la fila completa.",
    )
    parser.add_argument(
        "--mark-outliers", default=None, metavar="CAMPO,CAMPO",
        help="No quita filas: agrega la columna ATIPICO, verdadera en las que tienen un valor atípico en esos campos.",
    )
    parser.add_argument(
        "--drop-original", action="store_true",
        help="Busca repetidas y atípicos en los valores originales. Normalmente se usan los ya limpios con --clean y --replace.",
    )
    parser.add_argument(
        "--columns",
        type=str,
        default=None,
        help="Campos a exportar, separados por coma (por defecto, todos). La salida termina en _filtrado.",
    )
    parser.add_argument(
        "--exclude-columns",
        type=str,
        default=None,
        help="Campos que no se exportan, separados por coma. Se pueden usar igual en --filter y en --clean-html.",
    )
    parser.add_argument("--filter", action="append", default=None, metavar="CONDICIÓN", help=_filter_help())
    parser.add_argument(
        "--filter-combine",
        type=str,
        default=None,
        help="Cómo se combinan las condiciones, por número: \"1 AND NOT (2 OR 3)\". Por defecto se cumplen todas.",
    )
    parser.add_argument(
        "--rename", action="append", default=None, metavar="CAMPO=NUEVO", help="Cambia el nombre de un campo en la salida. Se puede repetir.",
    )
    parser.add_argument(
        "--dual",
        action="append",
        default=None,
        metavar="CAMPO=MODO",
        help=(
            "Qué exportar de un campo que guarda número y texto: texto (por defecto), numero o ambos "
            f"(agrega <CAMPO>{NUMBER_SUFFIX}). Se puede repetir."
        ),
    )
    parser.add_argument(
        "--recipe",
        type=Path,
        default=None,
        metavar="RECETA",
        help=(
            "Receta guardada desde la aplicación. Sin rutas, convierte los QVD que indica la receta; con rutas, busca ahí "
            "los que tienen el mismo nombre."
        ),
    )
    parser.add_argument(
        "--query",
        default=None,
        metavar="CONSULTA",
        help=(
            "Consulta SQL, o archivo .sql, sobre los QVD indicados: cada uno es una tabla con su nombre. Sin -o muestra las "
            "primeras filas. Con -o guarda el resultado en un archivo .parquet, .csv, .zip, .csv.gz, .csv.zst, .xlsx o .duckdb. "
            "Con --filter usa solo las filas que cumplen; con --recipe, los archivos y los filtros de la receta."
        ),
    )
    parser.add_argument(
        "--quality",
        type=Path,
        default=None,
        metavar="INFORME.html",
        help=(
            "Con --recipe: comprueba las reglas de calidad de la receta y guarda un informe, sin convertir. Termina con 1 si "
            "hay errores o reglas sin comprobar; los avisos no cuentan."
        ),
    )
    parser.add_argument(
        "--quality-examples",
        action="store_true",
        help="Con --quality: agrega al informe algunos valores que no cumplen. Sin esto, el informe no muestra datos.",
    )
    parser.add_argument(
        "--only-changed",
        action="store_true",
        help=(
            "Omitir los QVD que no cambiaron desde la última conversión con las mismas opciones. Usa la constancia: compara "
            "el contenido del QVD y de la salida, así que los lee enteros."
        ),
    )
    parser.add_argument(
        "--receipt",
        action="store_true",
        help="Guardar una constancia (<salida>.constancia.json) con SHA-256, filas, filtros y nivel de verificación.",
    )
    parser.add_argument(
        "--log", type=Path, default=None, metavar="ARCHIVO",
        help="Agregar todo lo que se muestra a este archivo de texto, sin los valores de los datos.",
    )
    parser.add_argument(
        "--include-values", action="store_true",
        help="Incluir valores de los datos (filtros, ejemplos, diferencias) en --log, --save-report y --receipt. Sin esto se ocultan.",
    )
    parser.add_argument(
        "--csv-decimal-comma", action="store_true", help="En el CSV, escribir los decimales con coma (1234,5), como los espera Excel en español.",
    )
    parser.add_argument(
        "--csv-safe-formulas", action="store_true",
        help="En el CSV, poner un apóstrofo delante de los textos que Excel tomaría por una fórmula: los que empiezan con =, +, - o @.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=0,
        help=(
            "Cantidad máxima de núcleos a usar (0: todos los de la PC; 1: un solo núcleo). "
            "Acelera la compresión ZIP o GZIP y la limpieza HTML."
        ),
    )
    parser.add_argument(
        "--save-report",
        action="store_true",
        help="Guardar un archivo <nombre>.report.json junto a cada salida.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """Punto de entrada de la línea de comandos.

    Devuelve 0 si todo salió bien, 1 si algo falló, 2 si no pudo empezar y 130 si se detuvo con Ctrl+C.
    """
    for stream in (sys.stdout, sys.stderr):
        # Un nombre de campo que la consola no puede mostrar no debe frenar la conversión.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    with terminal.live():
        return _main(argv)


def _run_stoppable(args: argparse.Namespace) -> int:
    with terminal.ctrl_c():
        try:
            code = _run_cli(args)
        except BaseException:
            if not terminal.stop.is_set():
                raise
        if terminal.stop.is_set():
            print("\n[CANCELADO] Se detuvo con Ctrl+C. Lo que estaba en curso no se guardó; lo que ya había terminado, sí.", file=sys.stderr)
            return terminal.CANCELLED_CODE
        return code


def _main(argv: Optional[list[str]]) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.recipe is not None:
        repeated = [n for n in _RECIPE_OWNED if getattr(args, n) != parser.get_default(n)]
        if repeated:
            parser.error("con --recipe no se usa " + ", ".join("--" + n.replace("_", "-") for n in repeated) + ": ya lo indica la receta")
    if args.skip_verify and args.verify_full:
        parser.error("--skip-verify y --verify-full se contradicen: elegí una")
    if args.filter_combine and not args.filter:
        parser.error("--filter-combine necesita al menos un --filter")
    if args.quality_examples and args.quality is None:
        parser.error("--quality-examples necesita --quality")
    if args.format == DATABASE and args.query is None:
        no_base = ("skip_existing", "only_changed", "receipt", "save_report", "inspect_only", "compression", "csv_sep",
                   "csv_compression", "csv_quoting", "csv_decimal_comma", "csv_safe_formulas", "include_values")
        extra = [n for n in no_base if getattr(args, n) != parser.get_default(n)]
        if extra:
            parser.error("con --format duckdb no se usa " + ", ".join("--" + n.replace("_", "-") for n in extra))
        if not args.inputs or args.output_dir is None or args.output_dir.suffix.lower() != ".duckdb":
            parser.error("con --format duckdb hay que indicar los archivos .qvd y, en -o, la base: por ejemplo, -o ventas.duckdb")
    if args.query is not None:
        used = ("output_dir", "csv_sep", "csv_quoting", "csv_decimal_comma", "csv_safe_formulas", "include_values", "compression", "recursive", "query", "log", "inputs", "recipe",
                "filter", "filter_combine")
        extra = [n for n, v in vars(args).items() if n not in used and v != parser.get_default(n)]
        if extra:
            parser.error("con --query no se usa " + ", ".join("--" + n.replace("_", "-") for n in extra))
        if not args.inputs and args.recipe is None:
            parser.error("con --query hay que indicar los archivos .qvd o su carpeta, o una receta")
    if args.quality is not None:
        used = ("recipe", "quality", "quality_examples", "log", "include_values", "inputs", "recursive")
        extra = [n for n, v in vars(args).items() if n not in used and v != parser.get_default(n)]
        if args.recipe is None:
            parser.error("--quality necesita --recipe: las reglas de calidad se guardan en la receta")
        if extra:
            parser.error("con --quality no se usa " + ", ".join("--" + n.replace("_", "-") for n in extra))
        if args.quality.suffix.lower() not in (".html", ".htm"):
            parser.error("el informe de --quality tiene que terminar en .html")
    if args.log is None:
        return _run_stoppable(args)
    try:
        escritores.protect_qvd(args.log)
        args.log.parent.mkdir(parents=True, exist_ok=True)
        if args.log.exists() and args.log.stat().st_nlink > 1:
            raise OSError("comparte su contenido con otro archivo; elegí otro nombre")
        log = args.log.open("a", encoding="utf-8")
    except OSError as exc:
        print(f"[ERROR] No se pudo abrir el registro {args.log}: {exc.strerror or exc}.", file=sys.stderr)
        return 2
    with log:
        log.write(f"\n##### {datetime.datetime.now():%d/%m/%Y %H:%M:%S} · ConversorQVD {__version__}\n")
        out, err = (_Tee(s, log, hides=not args.include_values) for s in (sys.stdout, sys.stderr))
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = _run_stoppable(args)
            except Exception as exc:
                print(f"[ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
                code = 1
        out.finish()
        err.finish()
        log.write(f"Código de salida: {code}\n")
    return code


def _run_quality(recipe: Any, qvd_files: list[Path], out_path: Path, incomplete: bool, examples: bool) -> int:
    """Comprueba las reglas de calidad de la receta y guarda el informe."""
    import calidad

    reports, failed = [], incomplete
    for qvd_path in qvd_files:
        rules = recipe.match(qvd_path).rules
        if not rules:
            print(f"[AVISO] La receta no tiene reglas de calidad para {qvd_path.name}.")
            continue
        try:
            report = calidad.check_file(qvd_path, rules)
        except Exception as exc:
            print(f"[ERROR] {qvd_path.name}: {describe_error(exc)}", file=sys.stderr)
            failed = True
            continue
        reports.append(report)
        failed = failed or report.has_errors
        print(f"\n{qvd_path.name}: {report.summary}")
        for res in report.results:
            print_values(*(
                f"  [{calidad.STATE_LABELS[res.state]}] {res.rule.field} {calidad.describe(res.rule, res.kind, values)}: "
                f"{calidad.result_text(res, report.rows)}" for values in (True, False)
            ))
    if not reports:
        print("No se comprobó ninguna regla de calidad.", file=sys.stderr)
        return 1
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        calidad.export_html(reports, out_path, examples=examples)
    except OSError as exc:
        print(f"[ERROR] No se pudo guardar el informe: {describe_error(exc)}", file=sys.stderr)
        return 1
    print(f"\nInforme: {out_path}")
    return 1 if failed else 0


def _build_database(path: Path, qvd_files: list[Path], convert: Callable[..., dict[str, Any]]) -> list[dict[str, Any]]:
    """Todos los archivos a una sola base, con una tabla por cada uno."""
    import base_duckdb
    import consultas

    options = {
        "output_format": "parquet", "compression": "snappy", "skip_existing": False, "only_changed": False,
        "save_receipt": False, "save_report": False, "space_needed": 2,  # el Parquet temporal y la base
    }
    results = base_duckdb.build(
        path, consultas.table_names(qvd_files),
        lambda i, folder: {
            **convert(qvd_files[i], qvd_files[i].stem, output_dir=folder, **options), "qvd_path": str(qvd_files[i]),
        },
        lambda _i, _res: None, terminal.stop.is_set, lambda _i, _f, text: terminal.on_text(text),
    )
    for qvd_path, res in zip(qvd_files, results):
        res.setdefault("qvd_path", str(qvd_path))
    return results


def _run_cli(args: argparse.Namespace) -> int:
    """Resuelve las entradas, procesa el lote e informa el resultado."""
    if args.query is not None:
        import consultas

        return consultas.run_cli(args)
    recipe = None
    recipe_missing: list[str] = []
    if args.recipe is not None:
        import recetas

        try:
            recipe = recetas.load(args.recipe)
            if not args.inputs:
                found, recipe_missing = recipe.sources()
                args.inputs = [str(p) for p in found]
        except (SelectionError, OSError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2
        args.format, args.compression, args.csv_sep = recipe.output_format, recipe.compression, recipe.csv_sep
        args.csv_compression, args.csv_quoting = recipe.csv_compression, recipe.csv_quoting
        args.csv_decimal_comma, args.csv_safe_formulas = (name in recipe.csv_extras for name in escritores.CSV_EXTRAS)
        args.include_values = args.include_values or recipe.include_values
        args.skip_verify, args.skip_profile = not (recipe.verify or args.verify_full), not recipe.profile
        args.verify_full = args.verify_full or recipe.verify_full
        args.only_changed = args.only_changed or recipe.only_changed
        args.receipt = args.receipt or recipe.receipt
        if args.output_dir is None and recipe.output_dir:
            args.output_dir = Path(recipe.output_dir)
        if args.format == DATABASE and args.quality is None:
            unused = [n for n in ("skip_existing", "only_changed", "receipt", "save_report") if getattr(args, n)]
            if unused:
                print(f"[AVISO] En una base DuckDB no se usa {', '.join('--' + n.replace('_', '-') for n in unused)}: se arma de nuevo cada vez.")
        print(f"Receta: {recipe.name} ({args.recipe})")

    raw_inputs = list(args.inputs)
    output_dir = args.output_dir
    clean_html_raw = args.clean_html
    output_format = args.format
    csv_sep = args.csv_sep
    csv_compression = args.csv_compression
    csv_quoting = args.csv_quoting
    interactive_mode = not raw_inputs and recipe is None

    if interactive_mode:
        raw_prompt = input(
            "Ingresá una carpeta, un archivo .qvd o varios .qvd separados por coma: "
        )
        raw_inputs = _parse_interactive_paths(raw_prompt)
        if not raw_inputs:
            print("No se ingresó ninguna ruta.", file=sys.stderr)
            return 2
        if output_dir is None:
            raw_out = input(
                "Carpeta de salida [Enter = misma carpeta de cada .qvd]: "
            ).strip().strip('"').strip("'")
            if raw_out:
                output_dir = Path(raw_out)
        raw_fmt = input(
            "Formato de salida [Enter = parquet, o escribí 'csv' o 'xlsx']: "
        ).strip().lower()
        if raw_fmt in ("xlsx", "excel"):
            output_format = "xlsx"
        if raw_fmt == "csv":
            output_format = "csv"
            raw_sep = input("  Separador CSV [Enter = ; , o ej. ',' / '|' / TAB]: ").strip()
            if raw_sep:
                csv_sep = raw_sep
            raw_ccomp = input(
                "  Compresión CSV [Enter = none, o 'zip' / 'gzip' / 'zstd']: "
            ).strip().lower()
            if raw_ccomp in VALID_CSV_COMPRESSIONS:
                csv_compression = raw_ccomp

    try:
        normalize_csv_delimiter(csv_sep)
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    try:
        qvd_files = resolve_inputs(raw_inputs, recursive=args.recursive)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    if recipe is not None:
        if any(Path(raw).is_dir() for raw in raw_inputs):
            seen = {recipe.match(p).name for p in qvd_files if recipe.match(p) is not None}
            recipe_missing += [f.name for f in recipe.files if f.name not in seen]
        ignored = [p.name for p in qvd_files if recipe.match(p) is None]
        if ignored:
            print(f"[AVISO] No están en la receta y no se {'comprueban' if args.quality else 'convierten'}: {', '.join(ignored)}.")
        qvd_files = [p for p in qvd_files if recipe.match(p) is not None]
        for name in recipe_missing:
            print(f"[ERROR] No se encontró {name}, que está en la receta.", file=sys.stderr)

    if not qvd_files:
        print("No se encontraron archivos .qvd en las rutas indicadas.", file=sys.stderr)
        return 1

    print(f"Archivos QVD detectados ({len(qvd_files)}):")
    for f in qvd_files:
        print(f"  - {f}")

    if args.quality is not None:
        return _run_quality(recipe, qvd_files, args.quality, bool(recipe_missing), args.quality_examples)

    interactive_per_file_auto: set[str] = set()
    clean_html_auto, clean_global_cols, clean_per_file_cols = _parse_clean_html_spec(clean_html_raw)

    if interactive_mode and clean_html_raw is None:
        raw_clean = input(
            "Limpiar HTML en columnas de texto [Enter = no, 'auto' = detectar, 'p' = elegir por archivo, o ej. NOTAS:DETALLE]: "
        ).strip()
        if raw_clean.lower() == "p":
            for qvd_path in qvd_files:
                try:
                    hdr = parse_qvd_header(qvd_path)
                    cols_desc = ", ".join(f"{f.name}({f.number_format_type})" for f in hdr.fields)
                    print(f"\nCampos de {qvd_path.name}: {cols_desc}")
                    ans = input(
                        f"  Columnas HTML a limpiar en {qvd_path.name} [Enter = ninguna, 'auto', o separadas por coma]: "
                    ).strip()
                    if not ans:
                        continue
                    f_auto, f_gcols, _ = _parse_clean_html_spec(ans.replace(":", ","))
                    if f_auto:
                        interactive_per_file_auto.add(qvd_path.stem.lower())
                    if f_gcols:
                        clean_per_file_cols[qvd_path.stem.lower()] = f_gcols
                except Exception as exc:
                    print(f"  [AVISO] No se pudieron leer campos de {qvd_path.name}: {exc}")
        elif raw_clean:
            clean_html_auto, clean_global_cols, clean_per_file_cols = _parse_clean_html_spec(raw_clean)

    # Iniciamos el cronómetro después de los prompts para no medir la espera de teclado del usuario.
    t_total_start = time.perf_counter()

    results: list[dict[str, Any]] = []
    has_errors = bool(recipe_missing)
    results += [{"qvd_path": name, "status": "ERROR", "error": "No se encontró el archivo."} for name in recipe_missing]

    def convert(qvd_path: Path, output_stem: str, **changes: Any) -> dict[str, Any]:
        """Convierte un archivo. Un error queda en el resultado (ej. un QVD bloqueado), para no abortar el resto del lote."""
        terminal.check()
        file_auto = clean_html_auto or (qvd_path.stem.lower() in interactive_per_file_auto)
        file_explicit = get_explicit_clean_cols_for_file(
            qvd_path, clean_global_cols, clean_per_file_cols
        )
        try:
            if recipe is not None:
                file_recipe = recipe.match(qvd_path)
                header = parse_qvd_header(qvd_path)
                file_recipe.check(header)
                fresh = file_recipe.new_fields(fh.name for fh in header.fields)
                if fresh:
                    does = "se exportan" if file_recipe.export is None else "no se exportan"
                    print(f"[AVISO] {qvd_path.name} tiene campos que no estaban al guardar la receta; {does}: {', '.join(fresh)}.")
                selection = file_recipe.engine_options()
            else:
                selection: dict[str, Any] = {"clean_html_cols": file_explicit}
                if args.clean or args.replace:
                    names = [fh.name for fh in parse_qvd_header(qvd_path).fields]
                    wanted = {n: ops.split("+") for n, ops in _pairs_from_args(args.clean or [], "--clean", names).items()}
                    try:
                        for name, table in _pairs_from_args(args.replace or [], "--replace", names).items():
                            wanted.setdefault(name, []).append(limpieza.replacing(limpieza.read_table(Path(table))))
                        extra = {name: limpieza.normalize(op if op.startswith("reemplazar=") else op.strip() for op in ops)
                                 for name, ops in wanted.items()}
                    except ValueError as exc:
                        raise SelectionError(str(exc)) from None
                    selection["clean_html_cols"] = {**limpieza.specs(file_explicit), **extra}
                selection["export_cols"], selection["row_filter"] = _selection_from_args(
                    args, qvd_path, limpieza.specs(selection["clean_html_cols"]) if not args.drop_original else {})
                if args.rename or args.dual:
                    names = [fh.name for fh in parse_qvd_header(qvd_path).fields]
                    selection["renames"] = _pairs_from_args(args.rename or [], "--rename", names)
                    selection["dual_modes"] = _pairs_from_args(args.dual or [], "--dual", names)
            options: dict[str, Any] = {
                "output_dir": output_dir, "compression": args.compression, "output_format": output_format,
                "skip_existing": args.skip_existing, "only_changed": args.only_changed, "save_receipt": args.receipt,
                "save_report": args.save_report, "space_needed": 1, **changes,
            }
            return process_qvd_file(
                qvd_path=qvd_path,
                target_chunk_mb=args.target_chunk_mb,
                inspect_only=args.inspect_only,
                skip_verify=args.skip_verify,
                verify_full=args.verify_full,
                skip_profile=args.skip_profile,
                verify_samples=args.verify_samples,
                clean_html_auto=file_auto,
                csv_sep=csv_sep,
                csv_compression=csv_compression,
                csv_quoting=csv_quoting,
                csv_extras=csv_extras_of(args),
                include_values=args.include_values,
                output_stem=output_stem,
                workers=args.workers,
                recipe_name=recipe.name if recipe is not None else "",
                progress_callback=terminal.on_event(),
                cancel_event=terminal.stop,
                **options,
                **selection,
            )
        except SelectionError as exc:
            print(f"\n[ERROR] {qvd_path.name}: {exc}", file=sys.stderr)
            return {"qvd_path": str(qvd_path), "status": "ERROR", "error": str(exc)}
        except PermissionError as exc:
            reading = exc.filename is None or os.path.normcase(os.path.abspath(exc.filename)) == os.path.normcase(os.path.abspath(qvd_path))
            what = f"No se puede leer {qvd_path.name}" if reading else "No se puede escribir en la carpeta de salida"
            print(f"\n[ERROR PERMISOS] {what}: {exc}", file=sys.stderr)
            return {"qvd_path": str(qvd_path), "status": "PERMISSION_ERROR", "error": str(exc)}
        except Exception as exc:
            terminal.check()  # DuckDB puede convertir el Ctrl+C en un error propio
            print(f"\n[ERROR] Falló {qvd_path.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
            return {"qvd_path": str(qvd_path), "status": "ERROR", "error": f"{type(exc).__name__}: {exc}"}

    database: Optional[Path] = None
    if output_format == DATABASE:
        database = output_dir
        if recipe is not None and (database is None or database.suffix.lower() != ".duckdb"):
            database = (database or qvd_files[0].parent) / recipe.database
        if recipe_missing:  # a una base sin una de sus tablas no se le nota lo que falta
            print("[ERROR] No se armó la base: faltan archivos de la receta.", file=sys.stderr)
        else:
            results += _build_database(database, qvd_files, convert)
    else:
        partial = bool(args.columns or args.exclude_columns or args.filter or args.drop_duplicates or args.drop_outliers) and not args.inspect_only
        output_stems = assign_output_stems(
            qvd_files, output_dir, [recipe.match(p).is_partial if recipe is not None else partial for p in qvd_files]
        )
        for qvd_path, output_stem in zip(qvd_files, output_stems):
            if output_stem not in (qvd_path.stem, qvd_path.stem + PARTIAL_SUFFIX):
                print(f"[AVISO] Nombre repetido en el lote: {qvd_path} se guardará como '{output_stem}'.")
            results.append(convert(qvd_path, output_stem))
    has_errors = has_errors or any(r["status"] not in ("OK", "SKIPPED", "NO_ROWS") for r in results)

    print(f"\n{'=' * 78}")
    print("RESUMEN DEL LOTE:")
    for r in results:
        name = Path(r["qvd_path"]).name
        status = r["status"]
        dur_txt = _format_duration(float(r.get("elapsed_seconds", 0.0)))
        clean_cols = r.get("clean_html_columns") or []
        clean_tag = f" | limpieza={[f'{c}_LIMPIO' for c in clean_cols]}" if clean_cols else ""
        if r.get("database_table"):
            ver = r.get("verification") or {}
            print(
                f"  - {name}: OK [TABLA {r['database_table']}] ({format_number(r.get('no_of_records', 0))} "
                f"filas, {dur_txt} | verify={ver.get('status', VERIFY_NONE)}{clean_tag})"
            )
        elif status == "NOT_SAVED":
            print(f"  - {name}: SIN GUARDAR (la base no se guardó porque falló otro archivo)")
        elif status == "OK" and not r.get("inspect_only"):
            ver = r.get("verification")
            ver_txt = (
                f" | verify={ver['status']} ({ver['mismatches']} diff, {ver['level']})" if ver else f" | {VERIFY_NONE}"
            )
            out_sz = r.get("output_size_bytes", r.get("parquet_size_bytes", 0))
            fmt_tag = str(r.get("output_format", "parquet")).upper()
            print(
                f"  - {name}: OK [{fmt_tag}] ({format_number(r.get('no_of_records', 0))} filas, "
                f"{_format_size(out_sz)}, {dur_txt}{ver_txt}{clean_tag})"
            )
        elif status == "OK" and r.get("inspect_only"):
            print(f"  - {name}: INSPECCIONADO ({format_number(r.get('no_of_records', 0))} filas, {dur_txt}{clean_tag})")
        elif status == "VERIFY_FAIL":
            print(
                f"  - {name}: CON DIFERENCIAS ({r['verification']['mismatches']}). Se guardó aparte, como "
                f"{Path(r['output_path']).name}: no la uses sin revisarla."
            )
        elif status == "NO_ROWS":
            print(f"  - {name}: SIN FILAS (ninguna de {format_number(r.get('source_rows', 0))} cumple el filtro)")
        elif status == "SKIPPED":
            print(f"  - {name}: {'SIN CAMBIOS' if r.get('skip_reason') == 'unchanged' else 'OMITIDO (la salida ya existe)'}")
        else:
            print(f"  - {name}: {status} {r.get('user_message') or r.get('error', '')}".rstrip())
    if database is not None:
        if any(r.get("database_table") for r in results):
            print(f"Base guardada: {database} ({_format_size(database.stat().st_size)})")
        else:
            print(f"No se guardó la base{': la anterior quedó como estaba' if database.exists() else ''}.")

    total_secs = time.perf_counter() - t_total_start
    print(f"Tiempo total de ejecución: {_format_duration(total_secs)}")

    return 1 if has_errors else 0


if __name__ == "__main__":
    import multiprocessing

    # `filtros` importa este módulo por su nombre: que encuentre este mismo y no cargue otra copia.
    sys.modules.setdefault("conversor_qvd", sys.modules["__main__"])

    multiprocessing.freeze_support()
    raise SystemExit(main())
