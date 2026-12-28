#!/usr/bin/env python3
"""ConversorQVD: conversor streaming de archivos QlikView (.qvd) a Apache Parquet o CSV.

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
- Exporta a Apache Parquet (.parquet) o CSV (.csv / .zip / .csv.gz / .csv.zst) en streaming
  con memoria acotada, protegiendo textos con saltos de línea mediante comillas RFC-4180.
- Determina tipos mirando símbolos binarios reales + XML (evita pérdida silenciosa cuando
  el XML dice FIX pero la columna contiene texto).
- Opcionalmente genera columnas <COL>_LIMPIO sin HTML ni entidades, conservando párrafos.
- Verifica el archivo generado contra los bytes crudos del QVD y perfila columnas/tipos.
"""

from __future__ import annotations

__version__ = "0.7.1"

import argparse
import csv
import datetime
import errno
import gc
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
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import deque
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

try:
    # zlib-ng comprime deflate unas 2,5 veces más rápido que zlib, con el mismo formato y casi el mismo tamaño.
    from zlib_ng import zlib_ng as _zlib_fast
except Exception:  # noqa: BLE001 - sin zlib-ng se usa el zlib estándar, más lento pero igual de correcto
    _zlib_fast = None

# QlikView mide fechas/horas como días transcurridos desde 1899-12-30 (época OLE/Excel).
# Arrow/Parquet usan la época Unix (1970-01-01): la diferencia exacta es 25.569 días.
QLIK_EPOCH_DATE = datetime.date(1899, 12, 30)
QLIK_EPOCH_DT = datetime.datetime(1899, 12, 30)
QLIK_EPOCH_OFFSET_DAYS = (datetime.date(1970, 1, 1) - QLIK_EPOCH_DATE).days  # 25569
US_PER_DAY = 86_400_000_000

VALID_FORMATS = ("parquet", "csv")
VALID_COMPRESSIONS = ("zstd", "snappy", "gzip", "none")
VALID_CSV_COMPRESSIONS = ("none", "zip", "gzip", "zstd")
VALID_CSV_QUOTING = ("needed", "all_valid")
UTF8_BOM = b"\xef\xbb\xbf"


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
        return f"{self.workers} de {self.cpus} núcleos lógicos: compresión ZIP en {hilos}, {limpieza}"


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


class QvdCorruptError(ValueError):
    """El QVD está dañado o incompleto."""


def describe_error(exc: BaseException) -> str:
    """Explica un error en palabras del usuario; el detalle técnico queda en el registro."""
    if isinstance(exc, (QvdCorruptError, IndexError, struct.error)):
        return "El archivo está dañado o incompleto. Volvé a copiarlo o a generarlo desde QlikView."
    if isinstance(exc, SelectionError):
        return str(exc)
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
# 1. Modelos de datos (metadatos QVD, columnas preparadas e informe)
# ============================================================================


@dataclass
class QvdFieldHeader:
    """Metadatos XML de una columna dentro de <QvdFieldHeader>."""

    name: str
    bit_offset: int          # Desplazamiento en bits dentro de cada registro de fila
    bit_width: int           # Cantidad de bits usados para el índice de símbolo (0 = constante)
    bias: int                # Desplazamiento sumado al índice leído (< 0 tras sumar => NULL)
    number_format_type: str  # Formato declarado por Qlik: FIX, REAL, DATE, TIMESTAMP, UNKNOWN...
    n_dec: int               # Decimales declarados en NumberFormat
    no_of_symbols: int       # Cantidad total de símbolos únicos en la tabla de la columna
    offset: int              # Offset relativo al inicio de la sección de símbolos
    length: int              # Largo en bytes de la tabla de símbolos de esta columna
    tags: list[str]          # Etiquetas opcionales Qlik ($integer, $numeric, etc.)


@dataclass
class QvdHeader:
    """Metadatos generales del archivo QVD extraídos de <QvdTableHeader>."""

    path: Path
    file_size: int
    table_name: str
    compression: str              # Vacío si no está comprimido
    record_byte_size: int         # Largo fijo en bytes de cada fila en la tabla de bits
    no_of_records: int            # Cantidad total de filas
    record_offset: int            # Offset absoluto donde comienza la tabla de registros
    symbol_base_offset: int       # Offset absoluto donde comienzan las tablas de símbolos
    fields: list[QvdFieldHeader]


@dataclass
class PreparedColumn:
    """Representación en memoria / mmap de una columna lista para materializar en Parquet."""

    header: QvdFieldHeader
    arrow_type: pa.DataType
    # Estrategia de lectura elegida según los símbolos reales:
    # 'empty' | 'int32' | 'float64' | 'large_binary_str' | 'fallback_list'
    storage_kind: str
    sym_tag_counts: dict[int, int]
    is_dual: bool = False
    is_mixed: bool = False
    loses_number: bool = False  # se exporta el texto de un dual y con él no se recupera el número
    xml_mismatch: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    avg_bytes_per_symbol: float = 0.0
    # Buffers internos según storage_kind (deben liberarse explícitamente antes de cerrar mmap)
    numeric_values: Optional[np.ndarray] = None
    str_offsets: Optional[np.ndarray] = None
    str_tags: Optional[np.ndarray] = None
    str_mv: Optional[memoryview] = None
    str_pa_buf: Optional[pa.Buffer] = None
    str_array: Optional[pa.LargeBinaryArray] = None
    fallback_values: Optional[list[Any]] = None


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
# 2. Lectura de cabecera XML y utilidades de conversión de valores
# ============================================================================


def _xml_text(parent: ET.Element, tag: str, default: str = "") -> str:
    """Devuelve el texto recortado de un subelemento XML o un valor por defecto."""
    node = parent.find(tag)
    if node is None or node.text is None:
        return default
    return node.text.strip()


def parse_qvd_header(path: Path) -> QvdHeader:
    """Lee la cabecera XML terminada en byte NUL (\x00) del archivo QVD.

    Args:
        path: Ruta al archivo .qvd de origen.

    Returns:
        Instancia QvdHeader con los offsets absolutos de símbolos/registros y los campos.
    """
    file_size = path.stat().st_size
    hdr_bytes = bytearray()
    with path.open("rb") as fp:
        # Leemos en bloques de 64 KiB hasta hallar el \x00 que separa el XML de los símbolos.
        while True:
            chunk = fp.read(65536)
            if not chunk:
                raise QvdCorruptError(f"No se encontró terminador NUL de cabecera XML en {path}")
            nul_idx = chunk.find(b"\x00")
            if nul_idx != -1:
                hdr_bytes.extend(chunk[:nul_idx])
                break
            hdr_bytes.extend(chunk)
            if len(hdr_bytes) > 64 * 1024 * 1024:
                raise QvdCorruptError(f"Cabecera XML inesperadamente grande (>64 MiB) en {path}")

    # Inmediatamente después del \x00 comienzan las tablas de símbolos (offset base 0 en XML).
    symbol_base_offset = len(hdr_bytes) + 1
    try:
        root = ET.fromstring(hdr_bytes.decode("utf-8", errors="replace"))
    except ET.ParseError as exc:
        raise QvdCorruptError(f"Cabecera XML inválida en {path}: {exc}") from exc

    # Si <Compression> trae algún método, abortamos de forma explícita para no leer basura.
    compression = _xml_text(root, "Compression", "")
    if compression:
        raise NotImplementedError(
            f"El QVD {path.name} usa compresión '{compression}', no soportada por este lector."
        )

    record_byte_size = int(_xml_text(root, "RecordByteSize", "0"))
    no_of_records = int(_xml_text(root, "NoOfRecords", "0"))
    rel_record_offset = int(_xml_text(root, "Offset", "0"))
    table_name = _xml_text(root, "TableName", path.stem)

    fields: list[QvdFieldHeader] = []
    for fh in root.findall(".//QvdFieldHeader"):
        nf = fh.find("NumberFormat")
        nf_type = _xml_text(nf, "Type", "UNKNOWN") if nf is not None else "UNKNOWN"
        n_dec_raw = _xml_text(nf, "nDec", "0") if nf is not None else "0"
        n_dec = int(n_dec_raw) if n_dec_raw.lstrip("-").isdigit() else 0
        tags = [t.text.strip() for t in fh.findall(".//Tags/String") if t.text and t.text.strip()]
        fields.append(
            QvdFieldHeader(
                name=_xml_text(fh, "FieldName"),
                bit_offset=int(_xml_text(fh, "BitOffset", "0")),
                bit_width=int(_xml_text(fh, "BitWidth", "0")),
                bias=int(_xml_text(fh, "Bias", "0")),
                number_format_type=nf_type.upper(),
                n_dec=n_dec,
                no_of_symbols=int(_xml_text(fh, "NoOfSymbols", "0")),
                offset=int(_xml_text(fh, "Offset", "0")),
                length=int(_xml_text(fh, "Length", "0")),
                tags=tags,
            )
        )

    # Un archivo a medio copiar conserva la cabecera: comparamos lo que declara con su tamaño real.
    symbols_end = max((symbol_base_offset + f.offset + f.length for f in fields), default=0)
    records_end = symbol_base_offset + rel_record_offset + no_of_records * record_byte_size
    expected_size = max(symbols_end, records_end)
    if file_size < expected_size:
        raise QvdCorruptError(
            f"{path.name} está incompleto: mide {file_size} bytes y la cabecera declara al menos {expected_size}."
        )

    return QvdHeader(
        path=path,
        file_size=file_size,
        table_name=table_name,
        compression=compression,
        record_byte_size=record_byte_size,
        no_of_records=no_of_records,
        record_offset=symbol_base_offset + rel_record_offset,
        symbol_base_offset=symbol_base_offset,
        fields=fields,
    )


def _format_tag_counts(tag_counts: dict[int, int]) -> str:
    """Formatea un diccionario {tag_id: cantidad} en texto legible para los informes."""
    names = {1: "int32", 2: "float64", 4: "str", 5: "dual_int", 6: "dual_flt"}
    if not tag_counts:
        return "vacío"
    parts = [f"{names.get(k, f'tag{k}')}:{v}" for k, v in sorted(tag_counts.items())]
    return ", ".join(parts)


def _decode_utf8(raw: bytes) -> tuple[str, bool]:
    """Decodifica bytes UTF-8; si hay secuencias inválidas reemplaza y marca had_error=True."""
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), True


def _serial_days_to_date(val: float) -> Optional[datetime.date]:
    """Convierte días seriales desde la época Qlik (1899-12-30) a datetime.date."""
    if not np.isfinite(val):
        return None
    return QLIK_EPOCH_DATE + datetime.timedelta(days=int(round(val)))


def _serial_days_to_datetime(val: float) -> Optional[datetime.datetime]:
    """Convierte días seriales Qlik (enteros o con fracción) a datetime redondeado a µs."""
    if not np.isfinite(val):
        return None
    # Redondear a microsegundos evita errores de ±1 µs por representación binaria IEEE-754.
    us = int(round((float(val) - QLIK_EPOCH_OFFSET_DAYS) * US_PER_DAY))
    return datetime.datetime(1970, 1, 1) + datetime.timedelta(microseconds=us)


def _format_num_for_str(val: int | float) -> str:
    """Formatea un número para promoverlo sin pérdida a string en columnas heterogéneas."""
    if isinstance(val, int):
        return str(val)
    if not np.isfinite(val):
        return ""
    if val == int(val) and abs(val) < 1e15:
        return str(int(val))
    return repr(val)


# ============================================================================
# 3. Inspección e indexación de tablas de símbolos (fast paths + fallback)
# ============================================================================


def _try_uniform_int32(
    mm: mmap.mmap, sym_start: int, sym_len: int, nsym: int
) -> Optional[np.ndarray]:
    """Intenta leer en bloque una tabla compuesta 100% por símbolos int32 (tag 1, 5 bytes c/u).

    Returns:
        Array NumPy <i4 contiguo si todos los símbolos son tag 1, o None en caso contrario.
    """
    if nsym <= 0 or sym_len != 5 * nsym:
        return None
    view = np.frombuffer(mm, dtype=np.uint8, count=sym_len, offset=sym_start).reshape(nsym, 5)
    is_all_int32 = bool(np.all(view[:, 0] == 1))
    if not is_all_int32:
        del view
        return None
    # Copiar la porción numérica contigua libera la vista sobre mmap de inmediato.
    vals = np.ascontiguousarray(view[:, 1:5]).view("<i4").ravel().copy()
    del view
    return vals


def _try_uniform_float64(
    mm: mmap.mmap, sym_start: int, sym_len: int, nsym: int
) -> Optional[np.ndarray]:
    """Intenta leer en bloque una tabla compuesta 100% por símbolos float64 (tag 2, 9 bytes c/u).

    Returns:
        Array NumPy <f8 contiguo si todos los símbolos son tag 2, o None en caso contrario.
    """
    if nsym <= 0 or sym_len != 9 * nsym:
        return None
    view = np.frombuffer(mm, dtype=np.uint8, count=sym_len, offset=sym_start).reshape(nsym, 9)
    is_all_f64 = bool(np.all(view[:, 0] == 2))
    if not is_all_f64:
        del view
        return None
    vals = np.ascontiguousarray(view[:, 1:9]).view("<f8").ravel().copy()
    del view
    return vals


def _try_mixed_numeric(
    mm: mmap.mmap, sym_start: int, sym_len: int, nsym: int
) -> Optional[tuple[np.ndarray, dict[int, int]]]:
    """Lee corridas de símbolos int32 (1) y float64 (2) en bloque sin objetos Python.

    Es clave en columnas TIMESTAMP grandes (como FECHA_INGRESO) que combinan float64
    para fechas con hora e int32 para fechas exactas a las 00:00:00.
    """
    # Ecuación de longitud: sym_len = 5*n1 + 9*n2 = 5*nsym + 4*n2 => (sym_len - 5*nsym) debe ser múltiplo de 4.
    if (
        nsym <= 0
        or sym_len < 5 * nsym
        or sym_len > 9 * nsym
        or (sym_len - 5 * nsym) % 4 != 0
        or mm[sym_start] not in (1, 2)
    ):
        return None

    vals = np.empty(nsym, dtype=np.float64)
    raw_u8 = np.frombuffer(mm, dtype=np.uint8, count=sym_len, offset=sym_start)
    pos = 0
    sym_i = 0
    n1 = 0
    n2 = 0
    try:
        while sym_i < nsym and pos < sym_len:
            tag = int(raw_u8[pos])
            if tag == 2:
                # Procesamos corridas contiguas de hasta 4096 símbolos tag=2 vectorizadamente.
                max_run = min(4096, nsym - sym_i, (sym_len - pos) // 9)
                if max_run <= 0:
                    return None
                blk = raw_u8[pos : pos + max_run * 9].reshape(max_run, 9)
                tags = blk[:, 0]
                k = max_run if bool(np.all(tags == 2)) else int(np.argmax(tags != 2))
                f_vals = np.ascontiguousarray(blk[:k, 1:9]).view("<f8").ravel()
                vals[sym_i : sym_i + k] = f_vals
                del blk
                pos += k * 9
                sym_i += k
                n2 += k
            elif tag == 1:
                # Procesamos corridas contiguas de hasta 4096 símbolos tag=1 y promovemos a float64.
                max_run = min(4096, nsym - sym_i, (sym_len - pos) // 5)
                if max_run <= 0:
                    return None
                blk = raw_u8[pos : pos + max_run * 5].reshape(max_run, 5)
                tags = blk[:, 0]
                k = max_run if bool(np.all(tags == 1)) else int(np.argmax(tags != 1))
                i_vals = np.ascontiguousarray(blk[:k, 1:5]).view("<i4").ravel()
                vals[sym_i : sym_i + k] = i_vals.astype(np.float64)
                del blk
                pos += k * 5
                sym_i += k
                n1 += k
            else:
                return None
    finally:
        # Liberar la vista antes de devolver/abortar evita retener punteros sobre mmap.
        del raw_u8

    if sym_i != nsym or pos != sym_len:
        return None

    tag_counts: dict[int, int] = {}
    if n1:
        tag_counts[1] = n1
    if n2:
        tag_counts[2] = n2
    return vals, tag_counts


def _try_str_or_dual(
    mm: mmap.mmap, sym_start: int, sym_len: int, nsym: int
) -> Optional[
    tuple[np.ndarray, Optional[np.ndarray], dict[int, int], memoryview, pa.Buffer, pa.LargeBinaryArray]
]:
    """Indexa tablas de strings (4) o mezcla con duales (5, 6) de forma zero-copy sobre mmap.

    Evita decodificar millones de strings en objetos Python (fundamental en tablas de varios GB
    como DETALLE o URL_NOVEDAD): solo construye el índice de offsets y expone el buffer mmap
    como un pa.LargeBinaryArray para recortarlo por lotes al escribir Parquet.
    """
    if nsym <= 0 or sym_len < 2 * nsym or mm[sym_start] not in (4, 5, 6):
        return None
    if mm[sym_start + sym_len - 1] != 0:
        return None

    # Paso A: encontrar todos los bytes NUL (\x00) en bloques de 64 MiB con NumPy en C.
    nul_parts: list[np.ndarray] = []
    pos = 0
    block_size = 64 * 1024 * 1024
    while pos < sym_len:
        end = min(pos + block_size, sym_len)
        blk = np.frombuffer(mm, dtype=np.uint8, count=end - pos, offset=sym_start + pos)
        hits = np.flatnonzero(blk == 0)
        if hits.size:
            nul_parts.append(hits.astype(np.int64) + pos)
        del blk
        pos = end

    if not nul_parts:
        return None

    nul_positions = nul_parts[0] if len(nul_parts) == 1 else np.concatenate(nul_parts)
    n_nuls = int(nul_positions.size)
    if n_nuls < nsym or int(nul_positions[-1]) != sym_len - 1:
        return None

    raw_u8 = np.frombuffer(mm, dtype=np.uint8, count=sym_len, offset=sym_start)
    str_tags: Optional[np.ndarray] = None
    tag_counts: dict[int, int] = {}
    offsets: Optional[np.ndarray] = None

    try:
        # Paso B (atajo uniforme tag=4): si hay exactamente nsym ceros y cada símbolo arranca en 4,
        # no hace falta guardar str_tags por símbolo ni recorrer corridas.
        if n_nuls == nsym and raw_u8[0] == 4:
            all_tag4 = True
            if nsym > 1:
                next_starts = nul_positions[:-1] + 1
                step = 2_000_000
                for s in range(0, next_starts.size, step):
                    if not bool(np.all(raw_u8[next_starts[s : s + step]] == 4)):
                        all_tag4 = False
                        break
            if all_tag4:
                offsets = np.empty(nsym + 1, dtype=np.int64)
                offsets[0] = 0
                offsets[1:] = nul_positions + 1
                tag_counts = {4: nsym}

        # Paso C (corridas mixtas {4, 5, 6}): indexa offsets y guarda el tag de cada símbolo.
        if offsets is None:
            offsets = np.empty(nsym + 1, dtype=np.int64)
            offsets[0] = 0
            str_tags = np.empty(nsym, dtype=np.uint8)
            sym_i = 0
            pos = 0
            nul_cursor = 0

            while sym_i < nsym and pos < sym_len:
                tag = int(raw_u8[pos])
                if tag == 4:
                    # En tag=4 copiamos de golpe toda la racha consecutiva de strings puros.
                    block = min(4096, nsym - sym_i, n_nuls - nul_cursor)
                    if block <= 0:
                        return None
                    check_len = min(block - 1, n_nuls - 1 - nul_cursor)
                    if check_len <= 0:
                        k = 1
                    else:
                        next_tags = raw_u8[nul_positions[nul_cursor : nul_cursor + check_len] + 1]
                        is_t4 = next_tags == 4
                        m = check_len if bool(np.all(is_t4)) else int(np.argmax(~is_t4))
                        k = 1 + m
                    str_tags[sym_i : sym_i + k] = 4
                    offsets[sym_i + 1 : sym_i + 1 + k] = (
                        nul_positions[nul_cursor : nul_cursor + k] + 1
                    )
                    pos = int(offsets[sym_i + k])
                    nul_cursor += k
                    sym_i += k
                elif tag == 5:
                    # dual_int: [tag(1)] + [int32(4)] + [texto + \x00].
                    # Saltamos cualquier byte \x00 interno del int32 buscando >= pos + 5.
                    str_start = pos + 5
                    if str_start >= sym_len:
                        return None
                    while nul_cursor < n_nuls and int(nul_positions[nul_cursor]) < str_start:
                        nul_cursor += 1
                    if nul_cursor >= n_nuls:
                        return None
                    end_pos = int(nul_positions[nul_cursor]) + 1
                    str_tags[sym_i] = 5
                    offsets[sym_i + 1] = end_pos
                    pos = end_pos
                    nul_cursor += 1
                    sym_i += 1
                elif tag == 6:
                    # dual_flt: [tag(1)] + [float64(8)] + [texto + \x00].
                    # Saltamos los posibles bytes \x00 dentro del IEEE float64 buscando >= pos + 9.
                    str_start = pos + 9
                    if str_start >= sym_len:
                        return None
                    while nul_cursor < n_nuls and int(nul_positions[nul_cursor]) < str_start:
                        nul_cursor += 1
                    if nul_cursor >= n_nuls:
                        return None
                    end_pos = int(nul_positions[nul_cursor]) + 1
                    str_tags[sym_i] = 6
                    offsets[sym_i + 1] = end_pos
                    pos = end_pos
                    nul_cursor += 1
                    sym_i += 1
                else:
                    return None

            if sym_i != nsym or pos != sym_len:
                return None

            counts = np.bincount(str_tags, minlength=7)
            for t_id in (4, 5, 6):
                if counts[t_id]:
                    tag_counts[t_id] = int(counts[t_id])
    finally:
        del raw_u8

    # Construimos LargeBinaryArray directamente sobre el slice de mmap (sin copiar datos de texto).
    mv = memoryview(mm)[sym_start : sym_start + sym_len]
    pa_buf = pa.py_buffer(mv)
    offsets_buf = pa.py_buffer(offsets)
    str_arr = pa.LargeBinaryArray.from_buffers(
        pa.large_binary(), nsym, [None, offsets_buf, pa_buf]
    )
    return offsets, str_tags, tag_counts, mv, pa_buf, str_arr


def _text_is_number(text: str, number: float) -> bool:
    """True si el texto de un dual, leído como número, da el mismo valor ('007' y 7, pero no '1,5' y 1.5)."""
    try:
        return float(text) == float(number)
    except ValueError:
        return False


def _dual_loses_number(
    mv: memoryview, offsets: np.ndarray, str_tags: Optional[np.ndarray], max_samples: int = 1000
) -> bool:
    """Revisa una muestra repartida de los duales: ¿alguno tiene un texto del que no se recupera su número?

    Si la mayoría de los valores es solo texto, el campo es de texto: Qlik guarda como dual cualquier texto que
    parezca un número o una fecha, y perder ese número no importa.
    """
    if str_tags is None:
        return False
    duals = np.flatnonzero(str_tags != 4)
    if duals.size * 2 < str_tags.size:
        return False
    for i in duals[:: max(1, duals.size // max_samples)]:
        start, end = int(offsets[i]), int(offsets[i + 1]) - 1
        fmt, size = ("<i", 5) if str_tags[i] == 5 else ("<d", 9)
        number = struct.unpack_from(fmt, mv, start + 1)[0]
        if not _text_is_number(_decode_utf8(bytes(mv[start + size : end]))[0], number):
            return True
    return False


def _parse_mixed_symbols(
    mm: mmap.mmap, sym_start: int, sym_len: int, nsym: int, field_name: str
) -> tuple[list[Any], dict[int, int]]:
    """Parser secuencial de respaldo para tablas heterogéneas (ej. números + texto) o duales de fecha."""
    buf = memoryview(mm)[sym_start : sym_start + sym_len]
    pos = 0
    tag_counts: dict[int, int] = {}
    items: list[tuple[int, Any]] = []
    bad_utf8 = False
    try:
        for _ in range(nsym):
            if pos >= sym_len:
                raise ValueError(
                    f"Tabla de símbolos truncada en campo '{field_name}' ({len(items)}/{nsym})"
                )
            tag = buf[pos]
            pos += 1
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
            if tag == 1:
                val = struct.unpack_from("<i", buf, pos)[0]
                pos += 4
                items.append((1, val))
            elif tag == 2:
                val = struct.unpack_from("<d", buf, pos)[0]
                pos += 8
                items.append((2, val))
            elif tag == 4:
                end = mm.find(b"\x00", sym_start + pos, sym_start + sym_len)
                if end == -1:
                    raise ValueError(f"String sin terminador NUL en campo '{field_name}'")
                rel_end = end - sym_start
                s, had_err = _decode_utf8(bytes(buf[pos:rel_end]))
                bad_utf8 = bad_utf8 or had_err
                pos = rel_end + 1
                items.append((4, s))
            elif tag == 5:
                vi = struct.unpack_from("<i", buf, pos)[0]
                pos += 4
                end = mm.find(b"\x00", sym_start + pos, sym_start + sym_len)
                if end == -1:
                    raise ValueError(f"Dual int sin terminador NUL en campo '{field_name}'")
                rel_end = end - sym_start
                s, had_err = _decode_utf8(bytes(buf[pos:rel_end]))
                bad_utf8 = bad_utf8 or had_err
                pos = rel_end + 1
                items.append((5, (vi, s)))
            elif tag == 6:
                vf = struct.unpack_from("<d", buf, pos)[0]
                pos += 8
                end = mm.find(b"\x00", sym_start + pos, sym_start + sym_len)
                if end == -1:
                    raise ValueError(f"Dual float sin terminador NUL en campo '{field_name}'")
                rel_end = end - sym_start
                s, had_err = _decode_utf8(bytes(buf[pos:rel_end]))
                bad_utf8 = bad_utf8 or had_err
                pos = rel_end + 1
                items.append((6, (vf, s)))
            else:
                raise ValueError(f"Tag QVD desconocido ({tag}) en campo '{field_name}'")
    finally:
        buf.release()
    return items, tag_counts


def prepare_symbol_column(mm: mmap.mmap, header: QvdHeader, fh: QvdFieldHeader) -> PreparedColumn:
    """Inspecciona los símbolos binarios reales de un campo y elige la estrategia óptima.

    Orden de resolución:
    1. Sin símbolos (`nsym == 0`) -> columna vacía tipada según NumberFormat.
    2. `_try_uniform_int32` -> `int32` (o `date32`/`timestamp[us]` si el formato es fecha/hora).
    3. `_try_uniform_float64` -> `float64` (o `date32`/`timestamp[us]`).
    4. `_try_mixed_numeric` -> mezcla `{1, 2}` en `float64` / `date32` / `timestamp[us]`.
    5. `_try_str_or_dual` -> mezcla `{4, 5, 6}` zero-copy sobre `mmap` (se omite en DATE/TIMESTAMP
       para que los duales de fecha sigan conservando su parte numérica en el fallback).
    6. `_parse_mixed_symbols` -> respaldo general cuando se mezclan números puros con texto.
    """
    sym_start = header.symbol_base_offset + fh.offset
    sym_len = fh.length
    nsym = fh.no_of_symbols
    avg_b = (sym_len / nsym) if nsym > 0 else 0.0
    nf = fh.number_format_type

    if nsym == 0:
        if nf == "DATE":
            at = pa.date32()
        elif nf == "TIMESTAMP":
            at = pa.timestamp("us")
        elif nf == "FIX" and fh.n_dec == 0:
            at = pa.int32()
        elif nf in ("FIX", "REAL", "MONEY", "TIME", "INTERVAL"):
            at = pa.float64()
        else:
            at = pa.string()
        return PreparedColumn(
            header=fh,
            arrow_type=at,
            storage_kind="empty",
            sym_tag_counts={},
            avg_bytes_per_symbol=0.0,
        )

    # Fast path 1: int32 uniforme
    int_vals = _try_uniform_int32(mm, sym_start, sym_len, nsym)
    if int_vals is not None:
        if nf == "DATE":
            at = pa.date32()
        elif nf == "TIMESTAMP":
            at = pa.timestamp("us")
        else:
            at = pa.int32()
        return PreparedColumn(
            header=fh,
            arrow_type=at,
            storage_kind="int32",
            sym_tag_counts={1: nsym},
            avg_bytes_per_symbol=avg_b,
            numeric_values=int_vals,
        )

    # Fast path 2: float64 uniforme
    flt_vals = _try_uniform_float64(mm, sym_start, sym_len, nsym)
    if flt_vals is not None:
        if nf == "TIMESTAMP":
            at = pa.timestamp("us")
        elif nf == "DATE":
            finite = flt_vals[np.isfinite(flt_vals)]
            if finite.size == 0 or bool(np.all(finite == np.trunc(finite))):
                at = pa.date32()
            else:
                at = pa.timestamp("us")
        else:
            at = pa.float64()
        return PreparedColumn(
            header=fh,
            arrow_type=at,
            storage_kind="float64",
            sym_tag_counts={2: nsym},
            avg_bytes_per_symbol=avg_b,
            numeric_values=flt_vals,
        )

    # Fast path 2b: numéricos mixtos {1, 2} (ej. TIMESTAMP con int32 + float64)
    mixed_num = _try_mixed_numeric(mm, sym_start, sym_len, nsym)
    if mixed_num is not None:
        m_vals, m_tags = mixed_num
        if nf == "TIMESTAMP":
            at = pa.timestamp("us")
        elif nf == "DATE":
            finite = m_vals[np.isfinite(m_vals)]
            if finite.size == 0 or bool(np.all(finite == np.trunc(finite))):
                at = pa.date32()
            else:
                at = pa.timestamp("us")
        else:
            at = pa.float64()
        return PreparedColumn(
            header=fh,
            arrow_type=at,
            storage_kind="float64",
            sym_tag_counts=m_tags,
            avg_bytes_per_symbol=avg_b,
            numeric_values=m_vals,
        )

    # Fast path 3: string uniforme o mezcla string/dual {4, 5, 6} (zero-copy)
    if nf not in ("DATE", "TIMESTAMP"):
        str_res = _try_str_or_dual(mm, sym_start, sym_len, nsym)
        if str_res is not None:
            offsets, str_tags, tag_counts, mv, pa_buf, str_arr = str_res
            tags_set = set(tag_counts.keys())
            is_dual = bool(tags_set & {5, 6})
            is_mixed = len(tags_set) > 1
            mismatch = None
            if nf not in ("UNKNOWN", "ASCII", ""):
                if is_mixed:
                    mismatch = f"XML declara {nf}(nDec={fh.n_dec}) pero hay símbolos mixtos ({_format_tag_counts(tag_counts)})"
                else:
                    mismatch = f"XML declara {nf}(nDec={fh.n_dec}) pero los símbolos son 100% str"
            warnings: list[str] = []
            if is_mixed:
                warnings.append(
                    f"Columna con símbolos heterogéneos ({_format_tag_counts(tag_counts)}); promovida a string."
                )
            return PreparedColumn(
                header=fh,
                arrow_type=pa.string(),
                storage_kind="large_binary_str",
                sym_tag_counts=tag_counts,
                is_dual=is_dual,
                is_mixed=is_mixed,
                loses_number=_dual_loses_number(mv, offsets, str_tags),
                xml_mismatch=mismatch,
                warnings=warnings,
                avg_bytes_per_symbol=avg_b,
                str_offsets=offsets,
                str_tags=str_tags,
                str_mv=mv,
                str_pa_buf=pa_buf,
                str_array=str_arr,
            )

    # Fallback general: tipos mixtos o duales de fecha
    raw_items, tag_counts = _parse_mixed_symbols(mm, sym_start, sym_len, nsym, fh.name)
    tags_set = set(tag_counts.keys())
    warnings = []
    mismatch = None

    if tags_set <= {1, 2}:
        if nf == "TIMESTAMP":
            vals = [_serial_days_to_datetime(float(v)) for _, v in raw_items]
            at = pa.timestamp("us")
        elif nf == "DATE":
            all_int = all(t == 1 or (np.isfinite(v) and v == int(v)) for t, v in raw_items)
            if all_int:
                vals = [_serial_days_to_date(float(v)) for _, v in raw_items]
                at = pa.date32()
            else:
                vals = [_serial_days_to_datetime(float(v)) for _, v in raw_items]
                at = pa.timestamp("us")
        elif tags_set == {1}:
            vals = [int(v) for _, v in raw_items]
            at = pa.int32()
        else:
            vals = [float(v) for _, v in raw_items]
            at = pa.float64()
        return PreparedColumn(
            header=fh,
            arrow_type=at,
            storage_kind="fallback_list",
            sym_tag_counts=tag_counts,
            avg_bytes_per_symbol=avg_b,
            fallback_values=vals,
        )

    if tags_set <= {5, 6}:
        # Duales: si el formato es fecha/hora usamos la parte numérica; si no, preservamos el texto.
        if nf == "TIMESTAMP":
            vals = [_serial_days_to_datetime(float(v[0])) for _, v in raw_items]
            at = pa.timestamp("us")
        elif nf == "DATE":
            all_int = all(
                t == 5 or (np.isfinite(v[0]) and v[0] == int(v[0])) for t, v in raw_items
            )
            if all_int:
                vals = [_serial_days_to_date(float(v[0])) for _, v in raw_items]
                at = pa.date32()
            else:
                vals = [_serial_days_to_datetime(float(v[0])) for _, v in raw_items]
                at = pa.timestamp("us")
        else:
            vals = [v[1] for _, v in raw_items]
            at = pa.string()
        return PreparedColumn(
            header=fh,
            arrow_type=at,
            storage_kind="fallback_list",
            sym_tag_counts=tag_counts,
            is_dual=True,
            loses_number=pa.types.is_string(at) and not all(_text_is_number(v[1], v[0]) for _, v in raw_items),
            avg_bytes_per_symbol=avg_b,
            fallback_values=vals,
        )

    # Mezcla heterogénea (ej. int32/float64/dual + str): promover a string sin pérdida de valores
    is_mixed = len(tags_set) > 1
    if nf not in ("UNKNOWN", "ASCII", ""):
        mismatch = f"XML declara {nf}(nDec={fh.n_dec}) pero hay símbolos mixtos ({_format_tag_counts(tag_counts)})"
    if is_mixed:
        warnings.append(
            f"Columna con símbolos heterogéneos ({_format_tag_counts(tag_counts)}); promovida a string."
        )
    vals = []
    for t, v in raw_items:
        if t == 4:
            vals.append(v)
        elif t in (5, 6):
            vals.append(v[1])
        else:
            vals.append(_format_num_for_str(v))
    return PreparedColumn(
        header=fh,
        arrow_type=pa.string(),
        storage_kind="fallback_list",
        sym_tag_counts=tag_counts,
        is_dual=bool(tags_set & {5, 6}),
        is_mixed=is_mixed,
        loses_number=tag_counts.get(4, 0) * 2 <= len(raw_items)
        and any(t in (5, 6) and not _text_is_number(v[1], v[0]) for t, v in raw_items),
        xml_mismatch=mismatch,
        warnings=warnings,
        avg_bytes_per_symbol=avg_b,
        fallback_values=vals,
    )


def release_prepared_columns(cols: list[PreparedColumn]) -> None:
    """Libera buffers/memoryviews sobre mmap antes de cerrarlo.

    En Windows, `mmap.close()` lanza BufferError si aún existe algún buffer de PyArrow
    o memoryview exportado apuntando al mapeo; por eso limpiamos referencias y forzamos GC.
    """
    for c in cols:
        c.str_array = None
        c.str_pa_buf = None
        if c.str_mv is not None:
            try:
                c.str_mv.release()
            except Exception:
                pass
            c.str_mv = None
        c.str_offsets = None
        c.str_tags = None
        c.numeric_values = None
        c.fallback_values = None
    gc.collect()


# ============================================================================
# 3b. Limpieza opcional de HTML (<COL>_LIMPIO) y autodetección de columnas
# ============================================================================

_RE_HTML_STYLE_SCRIPT = re.compile(
    r"<(?:style|script)\b[^>]*>.*?</(?:style|script)>", re.IGNORECASE | re.DOTALL
)
_RE_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_RE_HTML_BLOCK_BREAK = re.compile(
    r"<(?:br\s*/?|/(?:p|div|li|tr|h[1-6]|blockquote))>", re.IGNORECASE
)
_RE_HTML_TAG = re.compile(r"<[^>]+>")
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


def _clean_html_batch(values: list[Optional[str]]) -> list[Optional[str]]:
    """Limpia una lista de textos. Corre en los procesos auxiliares: tiene que estar al nivel del módulo."""
    return [clean_html_text(v) for v in values]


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

    def clean(self, values: list[Optional[str]]) -> list[Optional[str]]:
        if self.processes < 2 or self.fallback_reason is not None or len(values) < PARALLEL_CLEAN_MIN_TEXTS:
            return _clean_html_batch(values)
        step = -(-len(values) // (self.processes * 2))
        parts = [values[i : i + step] for i in range(0, len(values), step)]
        try:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(self.processes)
            out = [v for part in self._pool.map(_clean_html_batch, parts) for v in part]
            self.used = True
            return out
        except Exception as exc:  # noqa: BLE001 - p. ej. BrokenProcessPool o permisos para crear procesos
            self.fallback_reason = f"{type(exc).__name__}: {exc}".strip(": ")
            self.close()
            return _clean_html_batch(values)

    def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)


def clean_html_arrow_array(arr: pa.Array) -> pa.Array:
    """Genera el pa.Array limpio correspondiente a un lote pa.string()."""
    return pa.array([clean_html_text(v) for v in arr.to_pylist()], type=pa.string())


def clean_html_chunk_from_indices(
    arr: pa.Array,
    idx: np.ndarray,
    cache: Optional[dict[int, str]] = None,
    max_cache_size: int = 100_000,
    cleaner: Optional[HtmlCleanPool] = None,
) -> pa.Array:
    """Limpia un lote HTML deduplicando índices de símbolo repetidos y reutilizando caché.

    Con `cleaner`, los textos nuevos del lote se limpian en varios procesos; el resultado es el mismo.
    """
    n_rows = int(idx.shape[0])
    if n_rows == 0:
        return pa.array([], type=pa.string())

    neg_mask = idx < 0
    has_nulls = bool(np.any(neg_mask))
    if has_nulls and bool(np.all(neg_mask)):
        return pa.nulls(n_rows, type=pa.string())

    valid_positions = np.flatnonzero(~neg_mask) if has_nulls else None
    valid_syms = idx[valid_positions] if valid_positions is not None else idx

    # En QVD muchas filas comparten el mismo índice de símbolo; limpiamos cada símbolo único 1 vez.
    uniq_sym, first_rel, inv = np.unique(valid_syms, return_index=True, return_inverse=True)
    n_uniq = int(uniq_sym.shape[0])
    uniq_cleaned: list[Optional[str]] = [None] * n_uniq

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
        cleaned_vals = cleaner.clean(raw_vals) if cleaner is not None else _clean_html_batch(raw_vals)
        for k, cleaned in zip(uncached_k, cleaned_vals):
            uniq_cleaned[k] = cleaned
            if (
                cache is not None
                and cleaned is not None
                and len(cache) < max_cache_size
                and len(cleaned) <= 8192
            ):
                cache[int(uniq_sym[k])] = cleaned

    uniq_pa = pa.array(uniq_cleaned, type=pa.string())
    if has_nulls:
        full_inv = np.zeros(n_rows, dtype=np.int64)
        full_inv[valid_positions] = inv
        pa_inv = pa.array(full_inv, mask=neg_mask, type=pa.int64())
    else:
        pa_inv = pa.array(inv, type=pa.int64())
    return pc.take(uniq_pa, pa_inv)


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


def detect_html_columns(cols: list[PreparedColumn], sample_limit: int = 500) -> list[str]:
    """Detecta columnas string con presencia real de etiquetas o entidades HTML."""
    detected: list[str] = []
    for col in cols:
        samples = _sample_symbol_strings(col, max_samples=sample_limit)
        n = len(samples)
        if n == 0:
            continue
        tag_hits = sum(1 for s in samples if "<" in s and _RE_HTML_DETECT_TAG.search(s))
        ent_hits = sum(1 for s in samples if "&" in s and _RE_HTML_DETECT_ENT.search(s))
        # En tablas pequeñas/sintéticas alcanza 1 tag; en grandes exigimos >=2% tags o >=5% entidades.
        tag_threshold = 1 if n <= 20 else max(2, int(n * 0.02))
        ent_threshold = max(2, int(n * 0.05))
        if tag_hits >= tag_threshold or ent_hits >= ent_threshold:
            detected.append(col.header.name)
    return detected


def resolve_clean_html_columns(
    cols: list[PreparedColumn],
    auto_detect: bool,
    explicit_cols: list[str],
    file_label: str,
) -> list[str]:
    """Resuelve las columnas origen a limpiar validando tipo string y ausencia de colisiones."""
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
        if not pa.types.is_string(col.arrow_type):
            print(
                f"[AVISO] {file_label}: columna '{name}' es {col.arrow_type} (no string); "
                "omitida para limpieza HTML."
            )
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
# 4. Desempaquetado de registros por bits y escritura streaming a Parquet
# ============================================================================


def unpack_field_indices(
    rec_view: np.ndarray, fh: QvdFieldHeader
) -> np.ndarray:
    """Desempaqueta de forma vectorizada los índices de símbolos (int64, <0 => NULL).

    Cada fila mide `RecordByteSize` bytes (little-endian). Para una columna leemos los
    bytes cubiertos por `[bit_offset, bit_offset + bit_width)` en `uint64`, desplazamos
    `bit_offset % 8` a la derecha, aplicamos máscara `(1 << bit_width) - 1` y sumamos `Bias`.
    """
    n_rows = rec_view.shape[0]
    if fh.bit_width == 0:
        # Columna constante (1 solo símbolo o todo NULL según Bias).
        return np.full(n_rows, fh.bias, dtype=np.int64)

    byte_start = fh.bit_offset // 8
    bit_shift = fh.bit_offset % 8
    num_bytes = (bit_shift + fh.bit_width + 7) // 8

    if num_bytes <= 8:
        # Reconstruimos el entero little-endian combinando byte a byte en uint64 vectorizado.
        val = rec_view[:, byte_start].astype(np.uint64)
        for k in range(1, num_bytes):
            val |= rec_view[:, byte_start + k].astype(np.uint64) << np.uint64(8 * k)
        if bit_shift:
            val >>= np.uint64(bit_shift)
        mask_u = (1 << fh.bit_width) - 1
        val &= np.uint64(mask_u)
        return val.astype(np.int64) + fh.bias

    # Fallback improbable (>64 bits combinados)
    out = np.empty(n_rows, dtype=np.int64)
    mask_int = (1 << fh.bit_width) - 1
    for i in range(n_rows):
        raw_int = int.from_bytes(rec_view[i, byte_start : byte_start + num_bytes].tobytes(), "little")
        out[i] = ((raw_int >> bit_shift) & mask_int) + fh.bias
    return out


def _materialize_str_slice(
    str_array: pa.LargeBinaryArray,
    pa_idx: pa.Array,
    warn_state: list[bool],
    chunk_tags: Optional[np.ndarray] = None,
) -> pa.Array:
    """Extrae strings desde LargeBinaryArray (tags 4/5/6 + texto + NUL) a pa.string()."""
    # `pc.take` arma solo las referencias del lote actual sin copiar la tabla entera de símbolos.
    taken = pc.take(str_array, pa_idx)
    # Por defecto recortamos byte 0 (tag 4) y el último byte (\x00).
    sliced = pc.binary_slice(taken, 1, -1)
    if chunk_tags is not None:
        # En duales (5 y 6) la parte de texto empieza tras el prefijo numérico (5 o 9 bytes).
        if bool(np.any(chunk_tags == 5)):
            sliced = pc.if_else(
                pa.array(chunk_tags == 5), pc.binary_slice(taken, 5, -1), sliced
            )
        if bool(np.any(chunk_tags == 6)):
            sliced = pc.if_else(
                pa.array(chunk_tags == 6), pc.binary_slice(taken, 9, -1), sliced
            )
    try:
        return sliced.cast(pa.string())
    except pa.ArrowInvalid:
        # Solo si existiera algún byte UTF-8 inválido en los datos reales
        warn_state[0] = True
        decoded = [
            None if v is None else v.decode("utf-8", errors="replace")
            for v in sliced.to_pylist()
        ]
        return pa.array(decoded, type=pa.string())


def materialize_column_chunk(col: PreparedColumn, idx: np.ndarray) -> pa.Array:
    """Materializa un pa.Array tipado a partir de los índices desempaquetados de un lote."""
    n_rows = idx.shape[0]
    if col.storage_kind == "empty":
        return pa.nulls(n_rows, type=col.arrow_type)

    # En QVD, cualquier índice < 0 tras sumar Bias significa NULL.
    neg_mask = idx < 0
    has_nulls = bool(np.any(neg_mask))
    # Reemplazamos índices negativos por 0 antes de indexar y pasamos `mask` a PyArrow.
    safe_idx = np.where(neg_mask, 0, idx) if has_nulls else idx

    if safe_idx.size > 0:
        max_idx = int(safe_idx.max())
        if max_idx >= col.header.no_of_symbols:
            raise QvdCorruptError(
                f"Índice fuera de rango en '{col.header.name}': {max_idx} >= {col.header.no_of_symbols}"
            )

    if col.storage_kind == "int32":
        vals = col.numeric_values[safe_idx]
        if pa.types.is_date32(col.arrow_type):
            d_vals = vals.astype(np.int32) - np.int32(QLIK_EPOCH_OFFSET_DAYS)
            return pa.array(d_vals, mask=neg_mask if has_nulls else None, type=pa.date32())
        if pa.types.is_timestamp(col.arrow_type):
            us_vals = (vals.astype(np.int64) - QLIK_EPOCH_OFFSET_DAYS) * US_PER_DAY
            return pa.array(us_vals, mask=neg_mask if has_nulls else None, type=pa.timestamp("us"))
        return pa.array(vals, mask=neg_mask if has_nulls else None, type=pa.int32())

    if col.storage_kind == "float64":
        vals = col.numeric_values[safe_idx]
        if pa.types.is_timestamp(col.arrow_type):
            finite_mask = np.isfinite(vals)
            full_null_mask = neg_mask | (~finite_mask)
            safe_vals = np.where(finite_mask, vals, float(QLIK_EPOCH_OFFSET_DAYS))
            us_vals = np.round((safe_vals - float(QLIK_EPOCH_OFFSET_DAYS)) * float(US_PER_DAY)).astype(
                np.int64
            )
            has_any_null = bool(np.any(full_null_mask))
            return pa.array(
                us_vals, mask=full_null_mask if has_any_null else None, type=pa.timestamp("us")
            )
        if pa.types.is_date32(col.arrow_type):
            finite_mask = np.isfinite(vals)
            full_null_mask = neg_mask | (~finite_mask)
            safe_vals = np.where(finite_mask, vals, float(QLIK_EPOCH_OFFSET_DAYS))
            d_vals = np.round(safe_vals).astype(np.int32) - np.int32(QLIK_EPOCH_OFFSET_DAYS)
            has_any_null = bool(np.any(full_null_mask))
            return pa.array(
                d_vals, mask=full_null_mask if has_any_null else None, type=pa.date32()
            )
        return pa.array(vals, mask=neg_mask if has_nulls else None, type=pa.float64())

    if col.storage_kind == "large_binary_str":
        pa_idx = pa.array(safe_idx, mask=neg_mask if has_nulls else None, type=pa.int64())
        chunk_tags = None
        if col.str_tags is not None:
            chunk_tags = col.str_tags[safe_idx]
            if has_nulls:
                chunk_tags = np.where(neg_mask, np.uint8(0), chunk_tags)
        warn_state = [False]
        arr = _materialize_str_slice(col.str_array, pa_idx, warn_state, chunk_tags=chunk_tags)
        if warn_state[0] and "UTF-8 inválido normalizado con reemplazo" not in col.warnings:
            col.warnings.append("UTF-8 inválido normalizado con reemplazo")
        return arr

    # fallback_list
    fb = col.fallback_values
    assert fb is not None
    if has_nulls:
        out = [None if bool(neg_mask[i]) else fb[int(safe_idx[i])] for i in range(n_rows)]
    else:
        out = [fb[int(i)] for i in safe_idx]
    return pa.array(out, type=col.arrow_type)


def normalize_csv_delimiter(sep: str) -> str:
    """Normaliza el separador CSV y rechaza los que generarían un archivo ilegible o ambiguo."""
    if sep in ("\\t", "\t", "tab", "TAB"):
        return "\t"
    if len(sep) != 1:
        raise ValueError("Escribí un solo carácter como separador (por ejemplo # o ~).")
    if not sep.isascii() or not sep.isprintable():
        raise ValueError("El separador no puede ser una letra con tilde, ñ ni un símbolo especial.")
    if sep == " " or sep.isalnum():
        raise ValueError("El separador no puede ser una letra, un número ni un espacio.")
    if sep in "\"'":
        raise ValueError("El separador no puede ser una comilla: se usa para encerrar textos.")
    if sep in ".+-:":
        raise ValueError(f"El separador no puede ser '{sep}': aparece en números y fechas.")
    return sep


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
    """Determina la ruta final de salida según formato (Parquet o CSV) y compresión."""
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
    raise ValueError(f"Formato de salida no soportado: {output_format}")


_ZIP_BLOCK_BYTES = 1 << 20
_DEFLATE_WINDOW = 32768


def _deflate_block(data: bytes, previous: bytes, level: int, use_fast: bool) -> tuple[bytes, Optional[int]]:
    """Comprime un bloque como deflate crudo. `previous` (los últimos 32 KB del bloque anterior) se usa
    como diccionario para que la compresión sea casi igual a la de un único flujo."""
    mod: Any = _zlib_fast if use_fast else zlib
    if previous:
        z = mod.compressobj(level, mod.DEFLATED, -15, zdict=previous)
    else:
        z = mod.compressobj(level, mod.DEFLATED, -15)
    # Z_SYNC_FLUSH cierra el bloque en un límite de byte: los bloques se pueden concatenar.
    comp = z.compress(data) + z.flush(mod.Z_SYNC_FLUSH)
    return comp, (_zlib_fast.crc32(data) if use_fast else None)


class ParallelZipStream:
    """Escribe un ZIP (ZIP64) con un único archivo, comprimiendo bloques de 1 MiB en varios hilos.

    Es la técnica de pigz: cada bloque se comprime por separado y se concatenan en orden. El resultado es
    un deflate estándar que abren Windows, Excel, 7-Zip y Python. Con 1 hilo funciona igual, sin paralelismo.
    Se usa como archivo de salida: write(), flush() y close().
    """

    def __init__(self, path: Path, inner_name: str, threads: int = 1, level: int = 6) -> None:
        self._name = inner_name.encode("utf-8")
        self._level = level
        self._fast = _zlib_fast is not None
        self._threads = max(1, int(threads))
        self._pool = ThreadPoolExecutor(self._threads, thread_name_prefix="zip")
        self._pending: deque[tuple[Future, bytes]] = deque()
        self._max_pending = self._threads * 3
        self._buf = bytearray()
        self._previous = b""
        self._crc = 0
        self._usize = 0
        self._csize = 0
        self._closed = False
        lt = time.localtime()
        self._dos_date = ((max(lt.tm_year, 1980) - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday
        self._dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2)
        self._fp = open(path, "wb")
        try:
            # Encabezado local con tamaños en ZIP64; CRC y tamaños reales se completan al cerrar.
            extra = struct.pack("<HHQQ", 1, 16, 0, 0)
            self._fp.write(
                struct.pack(
                    "<IHHHHHIIIHH", 0x04034B50, 45, 0x800, 8, self._dos_time, self._dos_date,
                    0, 0xFFFFFFFF, 0xFFFFFFFF, len(self._name), len(extra),
                )
                + self._name
                + extra
            )
        except BaseException:
            self._abort()
            raise

    @property
    def closed(self) -> bool:
        return self._closed

    def writable(self) -> bool:
        return True

    def flush(self) -> None:
        pass

    def write(self, data: Any) -> int:
        self._buf += data
        while len(self._buf) >= _ZIP_BLOCK_BYTES:
            self._submit(bytes(self._buf[:_ZIP_BLOCK_BYTES]))
            del self._buf[:_ZIP_BLOCK_BYTES]
        return len(data)

    def _submit(self, block: bytes) -> None:
        fut = self._pool.submit(_deflate_block, block, self._previous, self._level, self._fast)
        self._pending.append((fut, block))
        self._previous = block[-_DEFLATE_WINDOW:]
        self._drain(self._max_pending)

    def _drain(self, keep: int) -> None:
        while len(self._pending) > keep:
            fut, block = self._pending.popleft()
            comp, crc = fut.result()
            self._fp.write(comp)
            self._csize += len(comp)
            if crc is None:
                self._crc = zlib.crc32(block, self._crc)
            elif self._usize:
                self._crc = _zlib_fast.crc32_combine(self._crc, crc, len(block))
            else:
                self._crc = crc
            self._usize += len(block)

    def _abort(self) -> None:
        self._closed = True
        for fut, _block in self._pending:
            fut.cancel()
        self._pending.clear()
        self._pool.shutdown(wait=True)
        if not self._fp.closed:
            self._fp.close()

    def close(self) -> None:
        if self._closed:
            return
        try:
            if self._buf:
                self._submit(bytes(self._buf))
                self._buf = bytearray()
            self._drain(0)
            # Bloque final vacío con la marca de último bloque del flujo deflate.
            self._fp.write(b"\x03\x00")
            self._csize += 2
            data_end = self._fp.tell()
            self._fp.seek(14)
            self._fp.write(struct.pack("<I", self._crc))
            self._fp.seek(30 + len(self._name) + 4)
            self._fp.write(struct.pack("<QQ", self._usize, self._csize))
            self._fp.seek(data_end)
            extra = struct.pack("<HHQQQ", 1, 24, self._usize, self._csize, 0)
            central = (
                struct.pack(
                    "<IHHHHHHIIIHHHHHII", 0x02014B50, 45, 45, 0x800, 8, self._dos_time, self._dos_date,
                    self._crc, 0xFFFFFFFF, 0xFFFFFFFF, len(self._name), len(extra), 0, 0, 0, 0, 0xFFFFFFFF,
                )
                + self._name
                + extra
            )
            self._fp.write(central)
            central_end = self._fp.tell()
            self._fp.write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, 1, 1, len(central), data_end))
            self._fp.write(struct.pack("<IIQI", 0x07064B50, 0, central_end, 1))
            self._fp.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 1, 1, len(central), 0xFFFFFFFF, 0))
        finally:
            self._abort()


class _CsvWriterBundle:
    """Administra en streaming el CSVWriter de PyArrow junto a su stream comprimido o ZIP."""

    def __init__(
        self,
        tmp_path: Path,
        inner_csv_name: str,
        schema: pa.Schema,
        csv_sep: str,
        csv_compression: str,
        csv_quoting: str,
        zip_threads: int = 1,
    ) -> None:
        delim = normalize_csv_delimiter(csv_sep)
        comp = csv_compression.lower()
        quoting = csv_quoting.lower()
        if quoting not in VALID_CSV_QUOTING:
            raise ValueError(f"Estilo de comillas CSV inválido: {csv_quoting}")
        opts = pacsv.WriteOptions(
            include_header=True,
            delimiter=delim,
            quoting_style=quoting,
        )
        self._zf: Optional[zipfile.ZipFile] = None
        self._stream: Any = None
        try:
            if comp == "none":
                self._stream = pa.OSFile(str(tmp_path), "wb")
            elif comp in ("gzip", "zstd"):
                self._stream = pa.CompressedOutputStream(str(tmp_path), comp)
            elif comp == "zip":
                # ZIP64 admite CSV de más de 4 GB; los bloques se comprimen en `zip_threads` hilos.
                self._stream = ParallelZipStream(tmp_path, inner_csv_name, threads=zip_threads)
            else:
                raise ValueError(f"Compresión CSV no soportada: {csv_compression}")
            # Marca UTF-8 (BOM): sin ella, Excel abre el CSV con doble clic y muestra mal tildes y eñes.
            self._stream.write(UTF8_BOM)
            self._writer = pacsv.CSVWriter(self._stream, schema, write_options=opts)
        except Exception:
            self.close()
            raise

    def write_batch(self, batch: pa.RecordBatch) -> None:
        self._writer.write_batch(batch)

    def close(self) -> None:
        if getattr(self, "_writer", None) is not None:
            try:
                self._writer.close()
            finally:
                self._writer = None
        if self._stream is not None:
            try:
                self._stream.close()
            finally:
                self._stream = None
        if self._zf is not None:
            try:
                self._zf.close()
            finally:
                self._zf = None


def _write_range_with_split(
    writer: Any,
    schema: pa.Schema,
    rec_view: np.ndarray,
    cols: list[PreparedColumn],
    start: int,
    end: int,
    clean_html_set: set[str] | frozenset[str] = frozenset(),
    clean_caches: Optional[dict[str, dict[int, str]]] = None,
    null_counts: Optional[dict[str, int]] = None,
    cleaner: Optional[HtmlCleanPool] = None,
    timings: Optional[dict[str, float]] = None,
    hidden: frozenset[str] = frozenset(),
) -> None:
    """Escribe un subrango al writer (Parquet o CSV); si un lote excede 2 GiB, lo parte en dos."""
    sub_view = rec_view[start:end]
    try:
        arrays: list[pa.Array] = []
        col_names: list[str] = []
        for col in cols:
            idx = unpack_field_indices(sub_view, col.header)
            arr = materialize_column_chunk(col, idx)
            if col.header.name not in hidden:
                arrays.append(arr)
                col_names.append(col.header.name)
            if col.header.name in clean_html_set:
                col_cache = clean_caches.get(col.header.name) if clean_caches is not None else None
                t_clean = time.perf_counter()
                clean_arr = clean_html_chunk_from_indices(arr, idx, cache=col_cache, cleaner=cleaner)
                if timings is not None:
                    timings["clean"] = timings.get("clean", 0.0) + time.perf_counter() - t_clean
                arrays.append(clean_arr)
                col_names.append(f"{col.header.name}_LIMPIO")
        batch = pa.RecordBatch.from_arrays(arrays, schema=schema)
        writer.write_batch(batch)
        if null_counts is not None:
            for c_name, arr in zip(col_names, arrays):
                null_counts[c_name] = null_counts.get(c_name, 0) + int(arr.null_count)
    except pa.ArrowCapacityError:
        # pa.string() usa offsets int32 (máx 2 GiB por batch); dividimos recursivamente si se supera.
        if end - start <= 1:
            raise
        mid = (start + end) // 2
        _write_range_with_split(
            writer, schema, rec_view, cols, start, mid, clean_html_set, clean_caches, null_counts, cleaner, timings, hidden
        )
        _write_range_with_split(
            writer, schema, rec_view, cols, mid, end, clean_html_set, clean_caches, null_counts, cleaner, timings, hidden
        )


def choose_chunk_rows(
    cols: list[PreparedColumn],
    target_chunk_mb: int,
    clean_html_set: set[str] | frozenset[str] = frozenset(),
) -> int:
    """Calcula un tamaño de lote adaptativo (entre 5.000 y 250.000 filas) según el ancho estimado."""
    est_bytes_per_row = 0.0
    for c in cols:
        if c.storage_kind == "large_binary_str":
            col_bytes = max(4.0, c.avg_bytes_per_symbol - 2.0)
        elif c.storage_kind == "fallback_list" and pa.types.is_string(c.arrow_type):
            col_bytes = max(4.0, c.avg_bytes_per_symbol)
        else:
            col_bytes = 8.0
        est_bytes_per_row += col_bytes
        if c.header.name in clean_html_set:
            est_bytes_per_row += col_bytes
    est_bytes_per_row = max(est_bytes_per_row, 16.0)
    target_bytes = max(8, target_chunk_mb) * 1024 * 1024
    chunk_rows = int(target_bytes / est_bytes_per_row)
    return max(5_000, min(250_000, chunk_rows))


# ============================================================================
# 5. Verificación de integridad valor-a-valor (QVD vs Parquet)
# ============================================================================


def _output_names(
    cols: list[PreparedColumn], clean_set: set[str] | frozenset[str], hidden: frozenset[str] = frozenset()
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


def verify_parquet_vs_qvd(
    header: QvdHeader,
    mm: mmap.mmap,
    cols: list[PreparedColumn],
    parquet_path: Path,
    max_samples: int = 1000,
    clean_html_cols: Optional[list[str]] = None,
    hidden: frozenset[str] = frozenset(),
    rows: Optional[np.ndarray] = None,
) -> dict[str, Any]:
    """Verifica metadatos y paridad valor-a-valor del Parquet contra los bytes del QVD.

    Con `rows` (filas del QVD exportadas), cada fila de la salida se compara con su fila original.
    """
    n_records = header.no_of_records if rows is None else len(rows)
    pf = pq.ParquetFile(parquet_path)
    meta = pf.metadata
    if meta.num_rows != n_records:
        raise AssertionError(
            f"Cantidad de filas distinta en {parquet_path.name}: Parquet={meta.num_rows}, QVD={n_records}"
        )
    clean_set = set(clean_html_cols or ())
    pq_names = pf.schema_arrow.names
    expected_names = _output_names(cols, clean_set, hidden)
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
        local_idxs = [p[1] for p in pairs]
        pq_subset = rg_table.take(local_idxs).to_pylist()
        del rg_table
        for (global_row, _), pq_row in zip(pairs, pq_subset):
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
                    exp_clean = clean_html_text(qvd_val)
                    pq_clean = pq_row[clean_name]
                    if not _values_equal(exp_clean, pq_clean):
                        mismatches += 1
                        if len(details) < 10:
                            details.append(
                                f"Fila {global_row}, col '{clean_name}': Esperado={exp_clean!r} vs Parquet={pq_clean!r}"
                            )

    return {
        "status": "OK" if mismatches == 0 else "FAIL",
        "parquet_rows": meta.num_rows,
        "output_rows": meta.num_rows,
        "checked_rows": len(sample_rows),
        "mismatches": mismatches,
        "details": details,
    }


def _csv_value_matches(qvd_val: Any, csv_str: str) -> bool:
    """Compara un valor decodificado del QVD contra la celda serializada en texto CSV."""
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
            return abs(float(csv_str) - qvd_val) <= 1e-9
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
    clean_html_cols: Optional[list[str]] = None,
    hidden: frozenset[str] = frozenset(),
    rows: Optional[np.ndarray] = None,
) -> dict[str, Any]:
    """Verifica encabezado, estructura con saltos de línea y valores del CSV contra el QVD."""
    csv.field_size_limit(min(sys.maxsize, 128 * 1024 * 1024))
    delim = normalize_csv_delimiter(csv_sep)
    comp = csv_compression.lower()
    clean_set = set(clean_html_cols or ())

    expected_names = _output_names(cols, clean_set, hidden)

    zf: Optional[zipfile.ZipFile] = None
    raw_stream: Any = None
    text_stream: Any = None

    try:
        if comp == "none":
            text_stream = csv_path.open("r", encoding="utf-8-sig", newline="")
        elif comp == "gzip":
            text_stream = gzip.open(csv_path, "rt", encoding="utf-8-sig", newline="")
        elif comp == "zip":
            zf = zipfile.ZipFile(csv_path, "r")
            raw_stream = zf.open(inner_csv_name, "r")
            text_stream = io.TextIOWrapper(raw_stream, encoding="utf-8-sig", newline="")
        elif comp == "zstd":
            raw_stream = pa.CompressedInputStream(str(csv_path), "zstd")
            text_stream = io.TextIOWrapper(raw_stream, encoding="utf-8-sig", newline="")
        else:
            raise ValueError(f"Compresión CSV no soportada para verificar: {csv_compression}")

        reader = csv.reader(text_stream, delimiter=delim, quotechar='"', doublequote=True)
        try:
            csv_header = next(reader)
        except StopIteration as exc:
            raise AssertionError(f"El archivo CSV {csv_path.name} está vacío (sin encabezado).") from exc

        if csv_header != expected_names:
            raise AssertionError(
                f"Columnas distintas en {csv_path.name}: CSV={csv_header}, Esperadas={expected_names}"
            )

        n_records = header.no_of_records if rows is None else len(rows)
        if n_records == 0:
            extra_rows = sum(1 for _ in reader)
            if extra_rows != 0:
                raise AssertionError(f"Se esperaban 0 filas en {csv_path.name} y hay {extra_rows}.")
            return {
                "status": "OK",
                "parquet_rows": 0,
                "output_rows": 0,
                "checked_rows": 0,
                "mismatches": 0,
                "details": [],
            }

        # Para <=200k filas verificamos todo el stream (conteo + muestreo inicio/centro/fin);
        # en tablas de millones de filas muestreamos las primeras filas en O(1) para evitar descomprimir GBs.
        full_scan = n_records <= 200_000
        sample_set = (
            set(_sample_indices(n_records, max_samples))
            if full_scan
            else set(range(min(n_records, min(max_samples, 500))))
        )
        max_needed = max(sample_set) if not full_scan else n_records

        mismatches = 0
        details: list[str] = []
        checked = 0
        row_count = 0
        rec_sz = header.record_byte_size
        rec_off = header.record_offset

        for idx_r, csv_row in enumerate(reader):
            row_count += 1
            if idx_r in sample_set:
                checked += 1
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
                        if not _csv_value_matches(qvd_val, csv_row[pos_c]):
                            mismatches += 1
                            if len(details) < 10:
                                details.append(
                                    f"Fila {idx_r}, col '{col.header.name}': QVD={qvd_val!r} vs CSV={csv_row[pos_c]!r}"
                                )
                        pos_c += 1
                    if col.header.name in clean_set:
                        exp_clean = clean_html_text(qvd_val)
                        if not _csv_value_matches(exp_clean, csv_row[pos_c]):
                            mismatches += 1
                            if len(details) < 10:
                                details.append(
                                    f"Fila {idx_r}, col '{col.header.name}_LIMPIO': Esperado={exp_clean!r} vs CSV={csv_row[pos_c]!r}"
                                )
                        pos_c += 1

            if not full_scan and idx_r >= max_needed:
                break

        if full_scan and row_count != n_records:
            raise AssertionError(
                f"Cantidad de filas distinta en {csv_path.name}: CSV={row_count}, QVD={n_records}"
            )

        return {
            "status": "OK" if mismatches == 0 else "FAIL",
            "parquet_rows": n_records,
            "output_rows": row_count if full_scan else n_records,
            "checked_rows": checked,
            "mismatches": mismatches,
            "details": details,
        }
    finally:
        if text_stream is not None:
            try:
                text_stream.close()
            except Exception:
                pass
        if raw_stream is not None:
            try:
                raw_stream.close()
            except Exception:
                pass
        if zf is not None:
            try:
                zf.close()
            except Exception:
                pass


# ============================================================================
# 6. Perfilado de tipos reales con DuckDB e inspección sin conversión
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
_VARCHAR_STATS_SQL = """
        SELECT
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
# Posición en ese resultado de: booleano, entero, decimal, fecha y fecha/hora.
_VARCHAR_TYPE_COUNTS = (4, 5, 9, 10, 11)
_VARCHAR_SAMPLE_ROWS = 20_000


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
    # cumpla ningún formato. El análisis completo queda para los campos que pasan la muestra.
    sample = con.execute(
        f"{_VARCHAR_STATS_SQL} FROM (SELECT v, n FROM {src} WHERE v IS NOT NULL LIMIT {_VARCHAR_SAMPLE_ROWS})"
    ).fetchone()
    lengths = con.execute(
        f"SELECT COALESCE(SUM(n) FILTER (WHERE v IS NOT NULL), 0), COALESCE(MIN(LENGTH(v)), 0), "
        f"COALESCE(MAX(LENGTH(v)), 0) FROM {src}"
    ).fetchone()
    may_convert = any(sample[i] == sample[0] for i in _VARCHAR_TYPE_COUNTS)
    if may_convert and lengths[2] > 32:
        # Ningún formato admite más de 32 caracteres sin contar los espacios de los extremos.
        may_convert = not con.execute(f"SELECT COUNT(*) FROM {src} WHERE LENGTH(TRIM(v)) > 32").fetchone()[0]
    if may_convert:
        stats = con.execute(f"{_VARCHAR_STATS_SQL} FROM {src}").fetchone()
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
    clean_html_cols: Optional[list[str]] = None,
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
    clean_set = set(clean_html_cols or ())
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
                if total_rows == 0:
                    profiles.append(
                        ColumnProfile(
                            name=clean_name,
                            xml_format="(derivada)",
                            symbol_summary=f"HTML limpio de {src_name}",
                            parquet_type="string",
                            total_rows=0,
                            null_count=0,
                            recommendation="Sin filas",
                            notes="columna generada sin HTML",
                        )
                    )
                    return
                c_nulls, c_rec, c_note = _classify_varchar_column(
                    con, pq_sql, clean_name, total_rows, group_values=_can_group(src_name)
                )
                c_notes = "columna generada sin HTML" + (f"; {c_note}" if c_note else "")
                profiles.append(
                    ColumnProfile(
                        name=clean_name,
                        xml_format="(derivada)",
                        symbol_summary=f"HTML limpio de {src_name}",
                        parquet_type="string",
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
    clean_html_cols: Optional[list[str]] = None,
    hidden: frozenset[str] = frozenset(),
    total_rows: Optional[int] = None,
) -> list[ColumnProfile]:
    """Construye la tabla de perfiles para salidas CSV usando símbolos + nulos exactos del lote."""
    base_profiles = inspect_only_qvd(header, cols)
    clean_set = set(clean_html_cols or ())
    out_profiles: list[ColumnProfile] = []
    for p in base_profiles:
        p.null_count = int(null_counts.get(p.name, 0))
        if total_rows is not None:
            p.total_rows = total_rows
        if p.parquet_type == "string":
            p.recommendation = "string (CSV UTF-8)"
        if p.name not in hidden:
            out_profiles.append(p)
        if p.name in clean_set:
            clean_name = f"{p.name}_LIMPIO"
            out_profiles.append(
                ColumnProfile(
                    name=clean_name,
                    xml_format="(derivada)",
                    symbol_summary=f"HTML limpio de {p.name}",
                    parquet_type="string",
                    total_rows=header.no_of_records if total_rows is None else total_rows,
                    null_count=int(null_counts.get(clean_name, 0)),
                    recommendation="string (CSV UTF-8)",
                    notes="columna generada sin HTML",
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
    headers = ["Columna", "QVD XML", "Símbolos reales", "Parquet", "Nulos", "Recomendación / Notas"]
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
# 7. Orquestación por archivo, resolución de entradas y CLI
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


def describe_dual_text(names: list[str]) -> str:
    """Aviso para los campos que guardan un número y un texto distinto, de los que se exporta el texto."""
    return (
        f"Se exporta el texto y se pierde el número de: {', '.join(names)}. En el QVD, cada valor de "
        f"{'ese campo' if len(names) == 1 else 'esos campos'} tiene un número y un texto con otro formato."
    )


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
    clean_html_cols: Optional[list[str]] = None,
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
) -> dict[str, Any]:
    """Orquesta el flujo completo de un archivo QVD: cabecera, conversión (Parquet o CSV), verificación e informe.

    `workers` limita cuántos núcleos usar (None: todos los de la PC; 1: un solo núcleo).
    `export_cols` son los campos a escribir (None: todos) y `row_filter`, un `filtros.RowFilter`. Un campo que no se
    exporta se puede limpiar (sale solo su `_LIMPIO`) o usar en el filtro. Si ninguna fila cumple, el estado es
    `NO_ROWS` y no se crea ni se modifica ningún archivo.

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
    tmp_output_path = out_base / f"{output_path.name}.tmp"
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
    if fmt == "csv":
        report["csv_options"] = {
            "delimiter": normalize_csv_delimiter(csv_sep),
            "compression": csv_compression.lower(),
            "quoting": csv_quoting.lower(),
        }

    cols: list[PreparedColumn] = []
    active_clean_cols: list[str] = []
    clean_caches: dict[str, dict[int, str]] = {}
    cleaner: Optional[HtmlCleanPool] = None
    plan = plan_parallelism(workers)
    null_counts: dict[str, int] = {}
    verification: Optional[dict[str, Any]] = None
    profiles: list[ColumnProfile] = []
    hidden: frozenset[str] = frozenset()
    rows: Optional[np.ndarray] = None  # filas del QVD a exportar; None: todas

    try:
        if not inspect_only and skip_existing and output_path.exists():
            print(f"[OMITIDO] {qvd_path.name} -> {output_path.name} ya existe (--skip-existing).")
            report["status"] = "SKIPPED"
            report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
            _emit("done", 1.0, "Omitido (ya existe)")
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
        report["no_of_records"] = header.no_of_records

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
            in_filter = {c.field for c in row_filter.conditions} if row_filter is not None else set()
            hidden = frozenset(to_clean - wanted)
            filter_only = in_filter - wanted - to_clean
            fields = [fh for fh in fields if fh.name in wanted | to_clean | in_filter]
            report["excluded_columns"] = [n for n in names if n not in wanted]
            if report["excluded_columns"]:
                print(f"Campos que no se exportan: {', '.join(report['excluded_columns'])}")
        out_rows = header.no_of_records

        with qvd_path.open("rb") as fp:
            # Mapeamos el archivo en modo solo lectura para recorrer GBs con memoria acotada.
            mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                t_prep = time.perf_counter()
                n_fields = max(1, len(fields))
                for idx_f, fh in enumerate(fields):
                    _check_cancel()
                    _emit(
                        "symbols",
                        0.03 + 0.10 * (idx_f / n_fields),
                        f"Leyendo símbolos ({idx_f + 1}/{n_fields}): {fh.name}",
                    )
                    cols.append(prepare_symbol_column(mm, header, fh))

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
                    )
                    _check_cancel()
                    out_rows = len(rows)
                    lines = filtros.describe(row_filter)
                    report["row_filter"] = {
                        "conditions": [asdict(c) for c in row_filter.conditions],
                        "mode": row_filter.mode,
                        "formula": row_filter.formula if row_filter.mode == "formula" else "",
                        "description": lines,
                    }
                    report["source_rows"] = header.no_of_records
                    report["no_of_records"] = out_rows
                    report["filter_seconds"] = round(time.perf_counter() - t_filter, 3)
                    print("Filtro de filas: " + " | ".join(lines))
                    print(
                        f"Cumplen {format_number(out_rows)} de {format_number(header.no_of_records)} filas "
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
                        release_prepared_columns([c for c in cols if c.header.name in filter_only])
                        cols = [c for c in cols if c.header.name not in filter_only]

                if clean_html_auto:
                    _emit("symbols", 0.14, "Detectando columnas HTML...")
                active_clean_cols = resolve_clean_html_columns(
                    cols,
                    auto_detect=clean_html_auto,
                    explicit_cols=clean_html_cols or [],
                    file_label=qvd_path.name,
                )
                clean_set = set(active_clean_cols)
                clean_caches = {name: {} for name in active_clean_cols}
                report["clean_html_columns"] = active_clean_cols
                resolved_lower = {c.lower() for c in active_clean_cols}
                report["clean_html_skipped"] = [
                    c for c in clean_html_cols or [] if c.lower() not in resolved_lower
                ]
                prep_secs = time.perf_counter() - t_prep

                report["dual_text_columns"] = [c.header.name for c in cols if c.loses_number and c.header.name not in hidden]
                if report["dual_text_columns"]:
                    print(f"[AVISO] {describe_dual_text(report['dual_text_columns'])}")

                if inspect_only:
                    print(f"Inspección de símbolos completada en {format_number(prep_secs, 2)}s (sin escribir salida).")
                    if active_clean_cols:
                        print(
                            "Limpieza HTML (se generarían): "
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
                        schema_fields.append(pa.field(f"{c.header.name}_LIMPIO", pa.string(), nullable=True))
                if not schema_fields:
                    raise SelectionError("No hay ningún campo para exportar.")
                schema = pa.schema(schema_fields)
                chunk_rows = choose_chunk_rows(cols, target_chunk_mb, clean_html_set=clean_set)
                clean_msg = (
                    f" | +HTML limpio: {', '.join(f'{c}_LIMPIO' for c in active_clean_cols)}"
                    if active_clean_cols
                    else ""
                )
                if fmt == "parquet":
                    fmt_desc = f"compresión={compression}"
                    stage_verb = "Escribiendo Parquet"
                else:
                    delim_disp = "TAB" if normalize_csv_delimiter(csv_sep) == "\t" else normalize_csv_delimiter(csv_sep)
                    fmt_desc = f"CSV sep={delim_disp!r}, comp={csv_compression}"
                    stage_verb = "Escribiendo CSV"
                print(
                    f"Símbolos listos en {format_number(prep_secs, 2)}s | Escribiendo {output_path.name} "
                    f"({fmt_desc}, lote={format_number(chunk_rows)} filas{clean_msg})..."
                )
                uses_zip = fmt == "csv" and csv_compression.lower() == "zip"
                if active_clean_cols and plan.clean_processes:
                    cleaner = HtmlCleanPool(plan.clean_processes)
                if uses_zip or active_clean_cols:
                    print(f"Recursos: {plan.describe()}.")
                report["parallel"] = {
                    "cpus": plan.cpus,
                    "workers": plan.workers,
                    "zip_threads": plan.zip_threads if uses_zip else 0,
                    "clean_processes": plan.clean_processes if cleaner is not None else 0,
                    "zlib_ng": _zlib_fast is not None,
                }

                timings: dict[str, float] = {}
                _emit("writing", 0.15, f"{stage_verb}...", rows_done=0, total_rows=out_rows)
                t_write = time.perf_counter()
                if tmp_output_path.exists():
                    tmp_output_path.unlink()
                tmp_pending = True

                if fmt == "parquet":
                    comp_arg = None if compression == "none" else compression
                    writer: Any = pq.ParquetWriter(tmp_output_path, schema, compression=comp_arg)
                else:
                    writer = _CsvWriterBundle(
                        tmp_path=tmp_output_path,
                        inner_csv_name=inner_csv_name,
                        schema=schema,
                        csv_sep=csv_sep,
                        csv_compression=csv_compression,
                        csv_quoting=csv_quoting,
                        zip_threads=plan.zip_threads,
                    )

                try:
                    if header.no_of_records == 0:
                        empty_arrays: list[pa.Array] = []
                        for c in cols:
                            if c.header.name not in hidden:
                                empty_arrays.append(pa.array([], type=c.arrow_type))
                            if c.header.name in clean_set:
                                empty_arrays.append(pa.array([], type=pa.string()))
                        empty_batch = pa.RecordBatch.from_arrays(empty_arrays, schema=schema)
                        writer.write_batch(empty_batch)
                        _emit("writing", 0.85, "Tabla vacía escrita (0 filas)", rows_done=0, total_rows=0)
                    else:
                        # Vista zero-copy (NoOfRecords, RecordByteSize) sobre la tabla de bits de registros.
                        total_rec_bytes = header.no_of_records * header.record_byte_size
                        rec_u8 = np.frombuffer(
                            mm,
                            dtype=np.uint8,
                            count=total_rec_bytes,
                            offset=header.record_offset,
                        ).reshape(header.no_of_records, header.record_byte_size)
                        total_chunks = max(1, (out_rows + chunk_rows - 1) // chunk_rows)
                        try:
                            for chunk_idx, start in enumerate(range(0, out_rows, chunk_rows), start=1):
                                _check_cancel()
                                end = min(start + chunk_rows, out_rows)
                                # Con filtro, el lote se arma solo con las filas que cumplen.
                                view, first = (rec_u8, start) if rows is None else (rec_u8[rows[start:end]], 0)
                                _write_range_with_split(
                                    writer,
                                    schema,
                                    view,
                                    cols,
                                    first,
                                    first + end - start,
                                    clean_html_set=clean_set,
                                    clean_caches=clean_caches,
                                    null_counts=null_counts if fmt == "csv" else None,
                                    cleaner=cleaner,
                                    timings=timings,
                                    hidden=hidden,
                                )
                                del view
                                frac = end / out_rows
                                _emit(
                                    "writing",
                                    0.15 + 0.70 * frac,
                                    f"{stage_verb} (lote {chunk_idx}/{total_chunks} · {format_number(end)}/{format_number(out_rows)} filas)",
                                    rows_done=end,
                                    total_rows=out_rows,
                                    chunk_idx=chunk_idx,
                                    total_chunks=total_chunks,
                                    clean_seconds=timings.get("clean", 0.0),
                                )
                        finally:
                            view = None
                            del rec_u8
                except BaseException:
                    writer.close()
                    raise
                writer.close()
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
                            clean_html_cols=active_clean_cols,
                            hidden=hidden,
                            rows=rows,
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
                            clean_html_cols=active_clean_cols,
                            hidden=hidden,
                            rows=rows,
                        )
                    ver_secs = time.perf_counter() - t_ver
                    print(
                        f"Verificación QVD vs {fmt.upper()}: {verification['status']} | "
                        f"filas={format_number(verification['output_rows'])} | muestreadas={format_number(verification['checked_rows'])} | "
                        f"diferencias={verification['mismatches']} ({format_number(ver_secs, 2)}s)"
                    )
                    for d in verification["details"]:
                        print(f"  [DIFF] {d}")
                    report["verification"] = verification
                    if verification["mismatches"] > 0:
                        report["status"] = "VERIFY_FAIL"
                    _emit("verifying", 0.93, f"Verificación: {verification['status']}")

                if not skip_profile and fmt == "csv":
                    _check_cancel()
                    _emit("profiling", 0.94, "Generando resumen de campos y nulos...")
                    t_prof = time.perf_counter()
                    profiles = build_profiles_from_symbols_and_nulls(
                        header, cols, null_counts, clean_html_cols=active_clean_cols, hidden=hidden, total_rows=out_rows
                    )
                    prof_secs = time.perf_counter() - t_prof
                    print(f"\nResumen de campos y nulos ({format_number(prof_secs, 2)}s):")
                    _print_profiles_table(profiles, inspect_mode=False)
                    report["profiles"] = [asdict(p) for p in profiles]
            finally:
                if cleaner is not None:
                    cleaner.close()
                # Siempre liberar memoryviews/arrays PyArrow antes de cerrar el mmap en Windows.
                clean_caches.clear()
                release_prepared_columns(cols)
                mm.close()

        if not skip_profile and fmt == "parquet":
            _check_cancel()
            _emit("profiling", 0.94, "Analizando tipos de datos con DuckDB...")
            t_prof = time.perf_counter()
            profiles = profile_parquet_types(
                cols,
                tmp_output_path,
                clean_html_cols=active_clean_cols,
                cancel_event=cancel_event,
                hidden=hidden,
                on_column=lambda i, n, name: _emit(
                    "profiling", 0.94 + 0.05 * i / n, f"Perfilando campos ({i + 1}/{n}): {name}"
                ),
            )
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
        # Renombrado atómico: la salida definitiva aparece solo si todas las etapas terminaron.
        os.replace(tmp_output_path, output_path)
        tmp_pending = False

        report["elapsed_seconds"] = round(time.perf_counter() - t_start, 3)
        if save_report:
            rep_path = out_base / f"{final_stem}.report.json"
            rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Reporte JSON guardado en: {rep_path}")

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


def _selection_from_args(args: argparse.Namespace, qvd_path: Path) -> tuple[Optional[list[str]], Optional[Any]]:
    """Campos a exportar y filtro de filas pedidos por línea de comandos, para un archivo."""
    if not (args.columns or args.exclude_columns or args.filter or args.filter_combine):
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
    if not args.filter:
        if args.filter_combine:
            raise ValueError("--filter-combine necesita al menos un --filter.")
        return export, None
    conditions = tuple(filtros.parse_cli_condition(text, names) for text in args.filter)
    mode = "formula" if args.filter_combine else "all"
    return export, filtros.RowFilter(conditions, mode, args.filter_combine or "")


def build_arg_parser() -> argparse.ArgumentParser:
    """Construye el parser de argumentos CLI de ConversorQVD."""
    parser = argparse.ArgumentParser(
        description="ConversorQVD: convierte archivos QlikView (.qvd) a Apache Parquet o CSV en streaming, verifica integridad y perfila tipos."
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
        help="Carpeta destino para los archivos generados (por defecto: junto a cada .qvd).",
    )
    parser.add_argument(
        "--format",
        choices=VALID_FORMATS,
        default="parquet",
        help="Formato de salida: parquet o csv (default: parquet).",
    )
    parser.add_argument(
        "--compression",
        choices=VALID_COMPRESSIONS,
        default="zstd",
        help="Compresión Parquet (default: zstd).",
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
        "--workers",
        type=int,
        default=0,
        help=(
            "Cantidad máxima de núcleos a usar (0: todos los de la PC; 1: un solo núcleo). "
            "Acelera la compresión ZIP y la limpieza HTML."
        ),
    )
    parser.add_argument(
        "--save-report",
        action="store_true",
        help="Guardar un archivo <nombre>.report.json junto a cada salida.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """Punto de entrada CLI/interactivo: resuelve entradas, procesa el lote e informa tiempo total."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    raw_inputs = list(args.inputs)
    output_dir = args.output_dir
    clean_html_raw = args.clean_html
    output_format = args.format
    csv_sep = args.csv_sep
    csv_compression = args.csv_compression
    csv_quoting = args.csv_quoting
    interactive_mode = not raw_inputs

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
            "Formato de salida [Enter = parquet, o escribí 'csv']: "
        ).strip().lower()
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

    if not qvd_files:
        print("No se encontraron archivos .qvd en las rutas indicadas.", file=sys.stderr)
        return 1

    print(f"Archivos QVD detectados ({len(qvd_files)}):")
    for f in qvd_files:
        print(f"  - {f}")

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
    has_errors = False
    partial = bool(args.columns or args.exclude_columns or args.filter) and not args.inspect_only
    output_stems = assign_output_stems(qvd_files, output_dir, [partial] * len(qvd_files))
    for qvd_path, output_stem in zip(qvd_files, output_stems):
        if output_stem not in (qvd_path.stem, qvd_path.stem + PARTIAL_SUFFIX):
            print(f"[AVISO] Nombre repetido en el lote: {qvd_path} se guardará como '{output_stem}'.")
        # Aislamos errores por archivo (ej. un QVD bloqueado o copiándose) para no abortar el resto del lote.
        file_auto = clean_html_auto or (qvd_path.stem.lower() in interactive_per_file_auto)
        file_explicit = get_explicit_clean_cols_for_file(
            qvd_path, clean_global_cols, clean_per_file_cols
        )
        try:
            export_cols, row_filter = _selection_from_args(args, qvd_path)
            res = process_qvd_file(
                qvd_path=qvd_path,
                output_dir=output_dir,
                compression=args.compression,
                target_chunk_mb=args.target_chunk_mb,
                inspect_only=args.inspect_only,
                skip_existing=args.skip_existing,
                skip_verify=args.skip_verify,
                skip_profile=args.skip_profile,
                verify_samples=args.verify_samples,
                save_report=args.save_report,
                clean_html_auto=file_auto,
                clean_html_cols=file_explicit,
                output_format=output_format,
                csv_sep=csv_sep,
                csv_compression=csv_compression,
                csv_quoting=csv_quoting,
                output_stem=output_stem,
                workers=args.workers,
                export_cols=export_cols,
                row_filter=row_filter,
            )
            results.append(res)
            if res["status"] not in ("OK", "SKIPPED", "NO_ROWS"):
                has_errors = True
        except PermissionError as exc:
            has_errors = True
            print(f"\n[ERROR PERMISOS] No se puede leer {qvd_path.name}: {exc}", file=sys.stderr)
            results.append({"qvd_path": str(qvd_path), "status": "PERMISSION_ERROR", "error": str(exc)})
        except Exception as exc:
            has_errors = True
            print(f"\n[ERROR] Falló {qvd_path.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
            results.append({"qvd_path": str(qvd_path), "status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})

    print(f"\n{'=' * 78}")
    print("RESUMEN DEL LOTE:")
    for r in results:
        name = Path(r["qvd_path"]).name
        status = r["status"]
        dur_txt = _format_duration(float(r.get("elapsed_seconds", 0.0)))
        clean_cols = r.get("clean_html_columns") or []
        clean_tag = f" | html_limpio={[f'{c}_LIMPIO' for c in clean_cols]}" if clean_cols else ""
        if status == "OK" and not r.get("inspect_only"):
            ver = r.get("verification")
            ver_txt = f" | verify={ver['status']} ({ver['mismatches']} diff)" if ver else ""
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
        else:
            print(f"  - {name}: {status} {r.get('error', '')}".strip())

    total_secs = time.perf_counter() - t_total_start
    print(f"Tiempo total de ejecución: {_format_duration(total_secs)}")

    return 1 if has_errors else 0


if __name__ == "__main__":
    import multiprocessing

    # `filtros` importa este módulo por su nombre: que encuentre este mismo y no cargue otra copia.
    sys.modules.setdefault("conversor_qvd", sys.modules["__main__"])

    multiprocessing.freeze_support()
    raise SystemExit(main())
