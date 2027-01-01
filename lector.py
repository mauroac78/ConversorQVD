"""Lector de archivos QVD: cabecera, tablas de símbolos y filas por lotes.

No depende del conversor ni de la interfaz. Uso:

    with QvdReader(Path("VENTAS.qvd"), ["CLIENTE", "IMPORTE"]) as lector:
        for lote in lector.batches():      # pa.RecordBatch, con memoria acotada
            ...

La estructura binaria del formato está descripta en conversor_qvd.py.
"""

from __future__ import annotations

import datetime
import gc
import math
import mmap
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.parsers import expat
from typing import Any, BinaryIO, Callable, Iterable, Iterator, Optional

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

# QlikView mide fechas/horas como días transcurridos desde 1899-12-30 (época OLE/Excel).
# Arrow/Parquet usan la época Unix (1970-01-01): la diferencia exacta es 25.569 días.
QLIK_EPOCH_DATE = datetime.date(1899, 12, 30)
QLIK_EPOCH_DT = datetime.datetime(1899, 12, 30)
QLIK_EPOCH_OFFSET_DAYS = (datetime.date(1970, 1, 1) - QLIK_EPOCH_DATE).days  # 25569
US_PER_DAY = 86_400_000_000


class QvdCorruptError(ValueError):
    """El QVD está dañado o incompleto."""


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
    notices: tuple[str, ...] = ()  # lo que tiene de raro y conviene saber, aunque se pueda leer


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
    null_symbols: Optional[np.ndarray] = None  # símbolos que se exportan vacíos (textos sin número)
    bad_dates: Optional[np.ndarray] = None  # símbolos de fecha fuera de los años 1 a 9999, que se leen vacíos


def _xml_text(parent: ET.Element, tag: str, default: str = "") -> str:
    """Devuelve el texto recortado de un subelemento XML o un valor por defecto."""
    node = parent.find(tag)
    if node is None or node.text is None:
        return default
    return node.text.strip()


def _xml_int(parent: ET.Element, tag: str) -> int:
    text = _xml_text(parent, tag, "0")
    try:
        return int(text)
    except ValueError:
        raise QvdCorruptError(f"La cabecera tiene un número inválido en {tag}: «{text[:40]}».") from None


def _check_layout(name: str, row_bytes: int, rows: int, offset: int, fields: list[QvdFieldHeader]) -> None:
    """Las medidas de la cabecera tienen que ser posibles: con una inválida se leerían bytes de otro lugar."""
    if min(row_bytes, rows, offset) < 0:
        raise QvdCorruptError(f"La cabecera de {name} tiene medidas negativas.")
    for f in fields:
        if (
            min(f.bit_offset, f.bit_width, f.no_of_symbols, f.offset, f.length) < 0
            or abs(f.bias) > 2**31
            or (rows and f.bit_width and f.bit_offset + f.bit_width > 8 * row_bytes)
            or f.bit_width > 62
            or f.no_of_symbols * 2 > f.length  # cada valor ocupa dos bytes o más
            or (f.length and not f.no_of_symbols)
        ):
            raise QvdCorruptError(f"La cabecera de {name} tiene medidas imposibles en el campo «{f.name}».")
    # Los valores de cada campo van uno detrás del otro, y después la tabla de filas.
    end = 0
    for f in sorted((f for f in fields if f.length), key=lambda f: f.offset):
        if f.offset < end:
            raise QvdCorruptError(f"La cabecera de {name} pone los valores del campo «{f.name}» encima de los de otro.")
        end = f.offset + f.length
    if rows and row_bytes and offset < end:
        raise QvdCorruptError(f"La cabecera de {name} pone la tabla de filas encima de los valores.")


def read_header_xml(path: Path) -> bytes:
    """XML del comienzo del QVD, que termina en un byte NUL."""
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
                return bytes(hdr_bytes)
            hdr_bytes.extend(chunk)
            if len(hdr_bytes) > 64 * 1024 * 1024:
                raise QvdCorruptError(f"Cabecera XML inesperadamente grande (>64 MiB) en {path}")


def parse_header_xml(path: Path, raw: bytes) -> ET.Element:
    """El XML de la cabecera. Un QVD no declara tipos ni entidades: uno que lo hace puede agotar la memoria al leerlo."""
    text = raw.decode("utf-8", errors="replace")
    try:
        if "<!DOCTYPE" in text:  # puede ser parte de un comentario: lo decide el intérprete, antes de expandir nada
            def refuse(*_args: Any) -> None:
                raise QvdCorruptError(f"La cabecera de {path.name} declara tipos o entidades XML, que un QVD no usa. No se lee por seguridad.")

            parser = expat.ParserCreate()
            parser.StartDoctypeDeclHandler = refuse
            parser.Parse(text.encode("utf-8"), True)
        return ET.fromstring(text)
    except (ET.ParseError, expat.ExpatError) as exc:
        raise QvdCorruptError(f"Cabecera XML inválida en {path}: {exc}") from exc


def _unique_names(names: list[str]) -> list[str]:
    """Los mismos nombres; al que se repite se le agrega _2, _3…, sin chocar con otro campo."""
    taken, out = set(names), []
    for name in names:
        new, n = name, 2
        while new in out:
            new = f"{name}_{n}"
            if new in taken:
                new = name
            n += 1
        out.append(new)
    return out


def parse_qvd_header(path: Path) -> QvdHeader:
    """Lee la cabecera XML terminada en byte NUL (\x00) del archivo QVD.

    Args:
        path: Ruta al archivo .qvd de origen.

    Returns:
        Instancia QvdHeader con los offsets absolutos de símbolos/registros y los campos.
    """
    file_size = path.stat().st_size
    hdr_bytes = read_header_xml(path)

    # Inmediatamente después del \x00 comienzan las tablas de símbolos (offset base 0 en XML).
    symbol_base_offset = len(hdr_bytes) + 1
    root = parse_header_xml(path, hdr_bytes)

    # Si <Compression> trae algún método, abortamos de forma explícita para no leer basura.
    compression = _xml_text(root, "Compression", "")
    if compression:
        raise NotImplementedError(
            f"El QVD {path.name} usa compresión '{compression}', no soportada por este lector."
        )

    record_byte_size = _xml_int(root, "RecordByteSize")
    no_of_records = _xml_int(root, "NoOfRecords")
    rel_record_offset = _xml_int(root, "Offset")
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
                bit_offset=_xml_int(fh, "BitOffset"),
                bit_width=_xml_int(fh, "BitWidth"),
                bias=_xml_int(fh, "Bias"),
                number_format_type=nf_type.upper(),
                n_dec=n_dec,
                no_of_symbols=_xml_int(fh, "NoOfSymbols"),
                offset=_xml_int(fh, "Offset"),
                length=_xml_int(fh, "Length"),
                tags=tags,
            )
        )

    _check_layout(path.name, record_byte_size, no_of_records, rel_record_offset, fields)
    rows_length = _xml_int(root, "Length")
    if rows_length and rows_length != no_of_records * record_byte_size:
        raise QvdCorruptError(
            f"La cabecera de {path.name} declara {no_of_records} filas, y su tabla de filas mide otra cosa."
        )
    # Un archivo a medio copiar conserva la cabecera: comparamos lo que declara con su tamaño real.
    symbols_end = max((symbol_base_offset + f.offset + f.length for f in fields), default=0)
    records_end = symbol_base_offset + rel_record_offset + no_of_records * record_byte_size
    expected_size = max(symbols_end, records_end)
    if file_size < expected_size:
        raise QvdCorruptError(
            f"{path.name} está incompleto: mide {file_size} bytes y la cabecera declara al menos {expected_size}."
        )

    notices = []
    unique = _unique_names([f.name for f in fields])
    repeated = [f"{new} (antes {f.name})" for f, new in zip(fields, unique) if f.name != new]
    if repeated:
        fields = [replace(f, name=new) for f, new in zip(fields, unique)]
        notices.append(f"El QVD tiene campos con el mismo nombre. Se les cambió el nombre a: {', '.join(repeated)}.")
    extra = file_size - expected_size
    if extra:
        rows = f", lo que ocuparían {extra // record_byte_size} filas" if record_byte_size and extra >= record_byte_size else ""
        notices.append(
            f"El archivo sigue {extra} bytes después de la última fila que declara{rows}. Se leen solo las {no_of_records} declaradas: "
            "compará la cantidad con la de QlikView."
        )
    return QvdHeader(
        notices=tuple(notices),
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
    try:
        return QLIK_EPOCH_DATE + datetime.timedelta(days=int(round(val)))
    except OverflowError:  # fuera de los años 1 a 9999
        return None


def _serial_days_to_datetime(val: float) -> Optional[datetime.datetime]:
    """Convierte días seriales Qlik (enteros o con fracción) a datetime redondeado a µs."""
    if not np.isfinite(val):
        return None
    # Redondear a microsegundos evita errores de ±1 µs por representación binaria IEEE-754.
    us = int(round((float(val) - QLIK_EPOCH_OFFSET_DAYS) * US_PER_DAY))
    try:
        return datetime.datetime(1970, 1, 1) + datetime.timedelta(microseconds=us)
    except OverflowError:
        return None


def _drop_bad_dates(col: PreparedColumn) -> PreparedColumn:
    """Deja vacías las fechas fuera de los años 1 a 9999, que Python y otros programas no pueden representar.

    Se hace al leer: así la salida, su verificación, las consultas, los filtros y las estadísticas coinciden.
    """
    is_date = pa.types.is_date32(col.arrow_type)
    if not is_date and not pa.types.is_timestamp(col.arrow_type):
        return col
    if col.numeric_values is not None:
        values = np.asarray(col.numeric_values, dtype=np.float64)
        first, last = (datetime.date.min - QLIK_EPOCH_DATE).days, (datetime.date.max - QLIK_EPOCH_DATE).days
        with np.errstate(invalid="ignore", over="ignore"):
            # Con el mismo redondeo que la lectura: 31/12/9999 23:59:59,9999999 pasa al año 10000.
            days = np.round(values) if is_date else np.round((values - QLIK_EPOCH_OFFSET_DAYS) * US_PER_DAY) / US_PER_DAY + QLIK_EPOCH_OFFSET_DAYS
            bad = np.isfinite(values) & ((days < first) | (days >= last + 1))
        if bad.any():
            col.numeric_values, col.storage_kind = np.where(bad, np.nan, values), "float64"
    elif col.fallback_values is not None:
        bad = np.array([v is None for v in col.fallback_values], dtype=bool)
    else:
        return col
    if bad.any():
        col.bad_dates = bad
        col.warnings.append(f"{int(bad.sum())} valores distintos son fechas fuera de rango: quedan vacíos")
    return col


def _format_num_for_str(val: int | float) -> str:
    """Formatea un número para promoverlo sin pérdida a string en columnas heterogéneas."""
    if isinstance(val, int):
        return str(val)
    if not np.isfinite(val):
        return ""
    if val == int(val) and abs(val) < 1e15:
        return str(int(val))
    return repr(val)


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
    mm: mmap.mmap, sym_start: int, sym_len: int, nsym: int, check: Optional[Callable[[], None]] = None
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
        if check is not None:
            check()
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
                raise QvdCorruptError(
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
                    raise QvdCorruptError(f"String sin terminador NUL en campo '{field_name}'")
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
                    raise QvdCorruptError(f"Dual int sin terminador NUL en campo '{field_name}'")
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
                    raise QvdCorruptError(f"Dual float sin terminador NUL en campo '{field_name}'")
                rel_end = end - sym_start
                s, had_err = _decode_utf8(bytes(buf[pos:rel_end]))
                bad_utf8 = bad_utf8 or had_err
                pos = rel_end + 1
                items.append((6, (vf, s)))
            else:
                raise QvdCorruptError(f"Tag QVD desconocido ({tag}) en campo '{field_name}'")
    finally:
        buf.release()
    return items, tag_counts


def prepare_symbol_column(
    mm: mmap.mmap, header: QvdHeader, fh: QvdFieldHeader, check: Optional[Callable[[], None]] = None
) -> PreparedColumn:
    """Columna lista para leer un campo, con las fechas fuera de rango vacías. Ver `_read_symbols`."""
    try:
        return _drop_bad_dates(_read_symbols(mm, header, fh, check))
    except struct.error as exc:
        raise QvdCorruptError(f"La tabla de valores del campo «{fh.name}» está cortada: {exc}") from exc


def _read_symbols(
    mm: mmap.mmap, header: QvdHeader, fh: QvdFieldHeader, check: Optional[Callable[[], None]] = None
) -> PreparedColumn:
    """Inspecciona los símbolos binarios reales de un campo y elige la estrategia óptima.

    `check` se llama cada tanto al recorrer textos muy grandes: puede cancelar lanzando una excepción.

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
        str_res = _try_str_or_dual(mm, sym_start, sym_len, nsym, check)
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


def dual_number_column(mm: mmap.mmap, header: QvdHeader, col: PreparedColumn) -> PreparedColumn:
    """Columna con el número de un campo que se lee como texto porque guarda número y texto.

    Los valores que son solo texto quedan vacíos (`null_symbols`). Si el campo ya es numérico, devuelve una copia que
    comparte sus valores. Lanza `ValueError` si el campo es una fecha o no tiene ningún número.
    """
    fh = col.header
    if pa.types.is_date32(col.arrow_type) or pa.types.is_timestamp(col.arrow_type):
        raise ValueError(f"«{fh.name}» es una fecha y ya se exporta como fecha.")
    if col.storage_kind == "empty":
        return replace(col, header=replace(fh), arrow_type=pa.float64())
    if not pa.types.is_string(col.arrow_type):
        return replace(col, header=replace(fh), warnings=list(col.warnings))

    nsym = fh.no_of_symbols
    values = np.zeros(nsym, dtype=np.float64)
    missing = np.ones(nsym, dtype=bool)
    if col.storage_kind == "large_binary_str":
        if col.str_tags is not None:
            raw = np.frombuffer(col.str_mv, dtype=np.uint8)
            try:
                for tag, dtype in ((5, "<i4"), (6, "<f8")):
                    found = np.flatnonzero(col.str_tags == tag)
                    width = np.arange(1, 1 + np.dtype(dtype).itemsize)
                    for start in range(0, found.size, 1_000_000):
                        part = found[start : start + 1_000_000]
                        cells = raw[col.str_offsets[part][:, None] + width]
                        values[part] = np.ascontiguousarray(cells).view(dtype).ravel()
                        missing[part] = False
            finally:
                del raw
    else:
        items, _counts = _parse_mixed_symbols(mm, header.symbol_base_offset + fh.offset, fh.length, nsym, fh.name)
        for i, (tag, value) in enumerate(items):
            if tag != 4:
                values[i], missing[i] = float(value[0] if tag in (5, 6) else value), False
    if missing.all():
        raise ValueError(f"«{fh.name}» tiene solo textos: no guarda ningún número.")

    integer = set(col.sym_tag_counts) <= {1, 4, 5}
    values[missing] = values[~missing].min()  # nunca se exporta; así no altera el mínimo y el máximo
    only_text = int(missing.sum())
    return PreparedColumn(
        header=replace(fh),
        arrow_type=pa.int32() if integer else pa.float64(),
        storage_kind="int32" if integer else "float64",
        sym_tag_counts=dict(col.sym_tag_counts),
        warnings=["número de un campo con número y texto"]
        + ([f"{only_text} valores distintos son solo texto: quedan vacíos"] if only_text else []),
        avg_bytes_per_symbol=9.0,
        numeric_values=values.astype(np.int32) if integer else values,
        null_symbols=missing if only_text else None,
    )


def _sample_symbols(fp: BinaryIO, header: QvdHeader, fh: QvdFieldHeader, size: int) -> Iterator[tuple[int, Optional[float]]]:
    """Marca y número (None si es texto) de los símbolos que entran completos en los primeros `size` bytes del campo."""
    fp.seek(header.symbol_base_offset + fh.offset)
    raw, pos = fp.read(min(fh.length, size)), 0
    while pos < len(raw):
        tag = raw[pos]
        fmt = {1: "<i", 5: "<i", 2: "<d", 6: "<d"}.get(tag)
        end = pos + 1 + (struct.calcsize(fmt) if fmt else 0)
        if end > len(raw) or (fmt is None and tag != 4):
            return
        yield tag, float(struct.unpack_from(fmt, raw, pos + 1)[0]) if fmt else None
        if tag in (4, 5, 6):
            end = raw.find(b"\0", end) + 1
            if end == 0:
                return
        pos = end


def find_dual_fields(header: QvdHeader, sample_bytes: int = 65_536) -> set[str]:
    """Campos que guardan número y texto y se exportan como texto. Mira solo el comienzo de cada campo."""
    with header.path.open("rb") as fp:
        return {
            fh.name for fh in header.fields
            if fh.number_format_type not in ("DATE", "TIMESTAMP") and fh.no_of_symbols > 0
            and any(tag in (5, 6) for tag, _ in _sample_symbols(fp, header, fh, sample_bytes))
        }


def guess_types(header: QvdHeader, sample_bytes: int = 4_096) -> dict[str, str]:
    """Tipo probable de cada campo, con los nombres de Arrow: int64 (sin decimales), double, string, date32 o timestamp.

    Mira solo el comienzo de cada campo, con las mismas reglas que `prepare_symbol_column`, que lee todos los símbolos.
    """
    found = {}
    with header.path.open("rb") as fp:
        for fh in header.fields:
            nf = fh.number_format_type
            sample = list(_sample_symbols(fp, header, fh, sample_bytes)) if fh.no_of_symbols else []
            tags = {tag for tag, _ in sample}
            whole = all(v is None or (math.isfinite(v) and v == int(v)) for _, v in sample)
            if nf in ("DATE", "TIMESTAMP") and (tags <= {1, 2} or tags <= {5, 6}):
                found[fh.name] = "date32" if nf == "DATE" and whole else "timestamp"
            elif tags:
                found[fh.name] = ("int64" if whole else "double") if tags <= {1, 2} else "string"
            else:
                found[fh.name] = "double" if nf in ("FIX", "REAL", "MONEY", "TIME", "INTERVAL") else "string"
    return found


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
        c.null_symbols = None
        c.bad_dates = None
    gc.collect()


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

    if col.null_symbols is not None:
        neg_mask = neg_mask | col.null_symbols[safe_idx]
        has_nulls = bool(np.any(neg_mask))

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


def choose_chunk_rows(
    cols: list[PreparedColumn],
    target_chunk_mb: int,
    clean_html_set: set[str] | frozenset[str] = frozenset(),
) -> int:
    """Calcula un tamaño de lote adaptativo (hasta 250.000 filas) según el ancho estimado.

    Sin mínimo fijo: con textos muy largos, unas miles de filas ya ocuparían varias veces el objetivo.
    """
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
    return max(16, min(250_000, chunk_rows))


# Recibe una columna, su lote y los índices de sus símbolos; devuelve las columnas de salida que genera.
Derive = Callable[[PreparedColumn, pa.Array, np.ndarray], Iterable[pa.Array]]


class QvdReader:
    """Abre un QVD y entrega sus filas en lotes de Arrow.

    `fields` elige los campos (None: todos; quedan en el orden del archivo). `on_field` se llama antes de preparar
    cada campo con (posición, total, nombre): sirve para mostrar el avance o cancelar lanzando una excepción. `check`
    solo sirve para cancelar, y se llama también durante la preparación de los textos muy grandes.
    Hay que cerrarlo, o usarlo con `with`: en Windows el archivo queda tomado mientras está abierto.
    """

    def __init__(
        self,
        path: Path,
        fields: Optional[Iterable[str]] = None,
        header: Optional[QvdHeader] = None,
        on_field: Optional[Callable[[int, int, str], None]] = None,
        check: Optional[Callable[[], None]] = None,
    ) -> None:
        self.header = header if header is not None else parse_qvd_header(path)
        chosen = self.header.fields
        if fields is not None:
            wanted = set(fields)
            unknown = wanted - {fh.name for fh in chosen}
            if unknown:
                raise KeyError(f"El archivo no tiene estos campos: {', '.join(sorted(unknown))}.")
            chosen = [fh for fh in chosen if fh.name in wanted]
        self.columns: list[PreparedColumn] = []
        self.position = 0
        with path.open("rb") as fp:
            # Mapeamos el archivo en modo solo lectura para recorrer GBs con memoria acotada.
            self.mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            for i, fh in enumerate(chosen):
                if on_field is not None:
                    on_field(i, len(chosen), fh.name)
                self.columns.append(prepare_symbol_column(self.mm, self.header, fh, check))
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> "QvdReader":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        """Libera la memoria de las columnas y suelta el archivo."""
        release_prepared_columns(self.columns)
        try:
            self.mm.close()
        except BufferError:
            # Una excepción en curso todavía retiene un lote: el archivo se suelta con ella, sin taparla.
            pass

    @property
    def schema(self) -> pa.Schema:
        return pa.schema([pa.field(c.header.name, c.arrow_type, nullable=True) for c in self.columns])

    def drop(self, names: Iterable[str]) -> None:
        """Descarta campos ya leídos y libera su memoria (por ejemplo, los que solo usaba un filtro)."""
        names = set(names)
        release_prepared_columns([c for c in self.columns if c.header.name in names])
        self.columns = [c for c in self.columns if c.header.name not in names]

    def batches(
        self,
        rows: Optional[np.ndarray] = None,
        chunk_rows: Optional[int] = None,
        schema: Optional[pa.Schema] = None,
        derive: Optional[Derive] = None,
    ) -> Iterator[pa.RecordBatch]:
        """Entrega las filas en orden, de a `chunk_rows` como máximo (None: según el ancho de la fila).

        `rows` son los números de fila a leer (None: todas). `derive` permite quitar o agregar columnas, y en ese
        caso `schema` describe el resultado. Sin filas, entrega un único lote vacío.
        """
        header = self.header
        schema = schema if schema is not None else self.schema
        total = header.no_of_records if rows is None else len(rows)
        if total == 0:
            yield pa.RecordBatch.from_arrays([pa.array([], type=f.type) for f in schema], schema=schema)
            return
        size = chunk_rows or choose_chunk_rows(self.columns, 128)
        # Vista sin copia (filas, RecordByteSize) sobre la tabla de registros.
        records = np.frombuffer(
            self.mm, dtype=np.uint8, count=header.no_of_records * header.record_byte_size, offset=header.record_offset
        ).reshape(header.no_of_records, header.record_byte_size)
        view = None
        try:
            for start in range(0, total, size):
                view = records[start : min(start + size, total)] if rows is None else records[rows[start : start + size]]
                yield from self._read(view, schema, derive, start)
        finally:
            del view, records

    def _read(self, view: np.ndarray, schema: pa.Schema, derive: Optional[Derive], start: int = 0) -> Iterator[pa.RecordBatch]:
        self.position = start  # primera fila del lote, entre las pedidas, para quien arma las columnas
        try:
            arrays: list[pa.Array] = []
            for col in self.columns:
                idx = unpack_field_indices(view, col.header)
                arr = materialize_column_chunk(col, idx)
                if derive is None:
                    arrays.append(arr)
                else:
                    arrays.extend(derive(col, arr, idx))
            batch = pa.RecordBatch.from_arrays(arrays, schema=schema)
        except pa.ArrowCapacityError:
            # pa.string() usa posiciones de 32 bits (hasta 2 GiB por lote): si se supera, se parte en dos.
            if len(view) <= 1:
                raise
            batch = None
        if batch is not None:
            yield batch
            return
        half = len(view) // 2
        yield from self._read(view[:half], schema, derive, start)
        yield from self._read(view[half:], schema, derive, start + half)
