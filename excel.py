"""Libros de Excel (.xlsx) a partir de lotes de Arrow: una hoja, con los títulos fijos y su filtro.

Se escribe sin bibliotecas aparte: un `.xlsx` es un ZIP con archivos XML. El XML de cada lote lo arma Arrow y lo comprime
`ParallelZipStream`, que ya se usa para el CSV en ZIP.

Lo que Excel no puede guardar no se cambia en silencio: los enteros de más de 15 cifras y las fechas anteriores a marzo de 1900
van como texto, lo que no es un número queda vacío, y `ExcelWriter.changes` dice cuántos hubo en cada campo. Un texto que no
entra en una celda, o más filas de las que entran en una hoja, es un `ExcelError`.
"""

from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET
import zipfile
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from escritores import ParallelZipStream

MAX_ROWS = 1_048_575  # sin contar la de los títulos
MAX_COLUMNS = 16_384
MAX_TEXT = 32_767  # como cuenta Excel: un emoji vale 2
MAX_INTEGER = 10**15 - 1  # desde 16 cifras, Excel cambia las últimas
HEAVY_ROWS = 500_000  # desde acá, avisar que tarda en abrirse
SHEET_NAME, SHEET_PATH = "Datos", "xl/worksheets/sheet1.xml"
LONG_NUMBERS, OLD_DATES, NOT_NUMBERS = "numeros_largos", "fechas_antiguas", "no_numericos"

_EPOCH = dt.datetime(1899, 12, 30)
_UNIX_DAYS = 25_569  # días entre ese origen y 1970
_FIRST_DAY, _LAST_DAY = 61, 2_958_465  # 01/03/1900 (antes, Excel cuenta un día que no existió) y 31/12/9999
_DAY_US = 86_400_000_000
_CLOSE = dt.timedelta(microseconds=100)  # lo que puede correrse un momento al guardarlo como número de días
_MAX_XML = 2**32 - 2**20  # más que esto necesita ZIP64, y Excel ofrece reparar esos archivos
_GENERAL, _TITLE, _INTEGER, _DATE, _DATETIME, _TIME = range(6)  # posición de cada estilo en _STYLES

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_TYPES = "application/vnd.openxmlformats-officedocument.spreadsheetml"

_PARTS = {
    "[Content_Types].xml": (
        f'{_XML}<Types xmlns="{_PACKAGE}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{_TYPES}.sheet.main+xml"/>'
        f'<Override PartName="/{SHEET_PATH}" ContentType="{_TYPES}.worksheet+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{_TYPES}.styles+xml"/></Types>'
    ),
    "_rels/.rels": (
        f'{_XML}<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_RELS}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    ),
    "xl/_rels/workbook.xml.rels": (
        f'{_XML}<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_RELS}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{_RELS}/styles" Target="styles.xml"/></Relationships>'
    ),
    # El formato 14 es la fecha corta de Windows: se ve como la persona la tenga configurada.
    "xl/styles.xml": (
        f'{_XML}<styleSheet xmlns="{_MAIN}"><numFmts count="1"><numFmt numFmtId="164" formatCode="dd/mm/yyyy\\ hh:mm:ss"/></numFmts>'
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/><family val="2"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="6">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        + "".join(f'<xf numFmtId="{n}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' for n in (1, 14, 164, 21))
        + '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    ),
}


class ExcelError(ValueError):
    """Algo que no entra en un libro de Excel. El mensaje ya está escrito para la persona."""


def _number(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def size_problem(rows: int, columns: int) -> str:
    """Por qué esa tabla no entra en una hoja, o '' si entra."""
    if rows > MAX_ROWS:
        return f"Una hoja de Excel admite {_number(MAX_ROWS)} filas y hay {_number(rows)}. Filtrá las filas o elegí CSV o Parquet."
    if columns > MAX_COLUMNS:
        return f"Una hoja de Excel admite {_number(MAX_COLUMNS)} columnas y hay {_number(columns)}. Elegí menos campos, CSV o Parquet."
    return ""


def describe_changes(changes: dict[str, dict[str, int]]) -> list[str]:
    """En palabras, lo que se guardó distinto porque Excel no lo admite."""
    texts = {
        LONG_NUMBERS: "Números de más de 15 cifras guardados como texto, para que Excel no cambie las últimas",
        OLD_DATES: "Fechas que Excel no admite (anteriores a marzo de 1900), guardadas como texto",
        NOT_NUMBERS: "Valores infinitos o que no son un número: la celda queda vacía",
    }
    return [f"{text}: " + ", ".join(f"{name} ({_number(n)})" for name, n in changes[key].items()) + "."
            for key, text in texts.items() if changes.get(key)]


def column_letters(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    text = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        text = chr(65 + rest) + text
    return text


# ----------------------------------------------------------------------------
# Celdas
# ----------------------------------------------------------------------------

# Lo que XML no admite va como _xHHHH_, que Excel muestra como el carácter original. Un texto que ya tenía esa forma se marca
# para que no se confunda. El retorno de carro va como &#13;: suelto, XML lo convertiría en un salto de línea.
_BAD = "[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]"
_LOOKS_ESCAPED = "_(x[0-9A-Fa-f]{4}_)"
_ESCAPED = re.compile("_x([0-9A-Fa-f]{4})_")


def _escape(text: pa.Array) -> pa.Array:
    if pc.any(pc.match_substring(text, "_x")).as_py():
        text = pc.replace_substring_regex(text, _LOOKS_ESCAPED, r"_x005F_\1")
    for a, b in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("\r", "&#13;")):
        if pc.any(pc.match_substring(text, a)).as_py():
            text = pc.replace_substring(text, a, b)
    if pc.any(pc.match_substring_regex(text, _BAD)).as_py():
        fixed = [None if t is None else re.sub(_BAD, lambda m: f"_x{ord(m[0]):04X}_", t) for t in text.to_pylist()]
        text = pa.array(fixed, pa.string())
    return text


def _unescape(text: str) -> str:
    return _ESCAPED.sub(lambda m: chr(int(m[1], 16)), text)


@dataclass
class _Column:
    """Una columna del lote lista para escribir: su estilo y, por fila, el número o el texto. Lo demás es nulo."""

    style: int = _GENERAL
    number: Optional[pa.Array] = None
    text: Optional[pa.Array] = None
    boolean: Optional[pa.Array] = None
    change: str = ""
    changed: int = 0


def _split(number: pa.Array, text: Callable[[], pa.Array], good: pa.Array, style: int, change: str) -> _Column:
    """Las que cumplen `good` van como número; las demás, como texto."""
    bad = pc.sum(pc.invert(good)).as_py() or 0
    if not bad:
        return _Column(style, number)
    none = pa.scalar(None, pa.string())
    return _Column(style, pc.if_else(good, number, none), pc.if_else(good, none, text()), change=change, changed=bad)


def _column(values: pa.Array) -> _Column:
    kind = values.type
    if pa.types.is_dictionary(kind):
        return _column(values.dictionary_decode())
    if pa.types.is_null(kind):
        return _Column(number=pa.nulls(len(values), pa.string()))
    if pa.types.is_boolean(kind):
        return _Column(boolean=pc.if_else(values, "1", "0"))
    if pa.types.is_integer(kind):
        good = pc.and_(pc.less_equal(values, MAX_INTEGER), pc.greater_equal(values, -MAX_INTEGER)) if kind.bit_width == 64 else None
        written = values.cast(pa.string())
        return _Column(_INTEGER, written) if good is None else _split(written, lambda: written, good, _INTEGER, LONG_NUMBERS)
    if pa.types.is_floating(kind):
        finite = pc.is_finite(values)
        bad = pc.sum(pc.invert(finite)).as_py() or 0
        written = values.cast(pa.string())
        if bad:
            written = pc.if_else(finite, written, pa.scalar(None, pa.string()))
        return _Column(_GENERAL, written, change=NOT_NUMBERS if bad else "", changed=bad)
    if pa.types.is_decimal(kind):
        written = values.cast(pa.string())
        digits = pc.utf8_length(pc.utf8_ltrim(pc.replace_substring_regex(written, "[-.]|E.*$", ""), "0"))
        return _split(written, lambda: written, pc.less_equal(digits, 15), _INTEGER if kind.scale == 0 else _GENERAL, LONG_NUMBERS)
    if pa.types.is_date(kind) or (pa.types.is_timestamp(kind) and kind.tz is None):
        whole = pa.types.is_date(kind)
        if whole:
            days = pc.add(values.cast(pa.date32()).cast(pa.int32()).cast(pa.int64()), _UNIX_DAYS)
            serial = days
        else:
            micros = values.cast(pa.timestamp("us"), safe=False).cast(pa.int64())
            serial = pc.add(pc.divide(micros.cast(pa.float64(), safe=False), float(_DAY_US)), float(_UNIX_DAYS))
            days = pc.floor(serial)
        good = pc.and_(pc.greater_equal(days, _FIRST_DAY), pc.less_equal(days, _LAST_DAY))
        return _split(serial.cast(pa.string()), lambda: pc.replace_substring_regex(values.cast(pa.string()), r"\.0+$", ""), good, _DATE if whole else _DATETIME, OLD_DATES)
    if pa.types.is_time(kind):
        micros = values.cast(pa.time64("us"), safe=False).cast(pa.int64())
        return _Column(_TIME, pc.divide(micros.cast(pa.float64()), float(_DAY_US)).cast(pa.string()))
    if pa.types.is_binary(kind) or pa.types.is_large_binary(kind):
        return _Column(text=pa.array([None if v is None else bytes(v).hex() for v in values.to_pylist()], pa.string()))
    return _Column(text=values.cast(pa.string()))


def _check_length(text: pa.Array, name: str, first_row: int) -> None:
    # Como mucho hay 2 unidades por carácter: casi siempre alcanza con mirar el largo en bytes.
    sizes = pc.binary_length(text)
    if (pc.max(sizes).as_py() or 0) <= MAX_TEXT:
        return
    for i in np.flatnonzero(pc.fill_null(pc.greater(sizes, MAX_TEXT), False).to_numpy(zero_copy_only=False)).tolist():
        length = len(text[i].as_py().encode("utf-16-le")) // 2
        if length > MAX_TEXT:
            raise ExcelError(
                f"Una celda de Excel admite {_number(MAX_TEXT)} caracteres, y en {name} hay un texto de {_number(length)} "
                f"(fila {_number(first_row + i - 1)} de la salida). No exportes ese campo, o elegí CSV o Parquet."
            )


def render(batch: pa.RecordBatch, first_row: int, changes: dict[str, dict[str, int]]) -> memoryview:
    """El XML de las filas del lote. `first_row` es la fila de la hoja (los títulos son la 1). Suma a `changes` lo que cambia.

    Igual lote, igual resultado, byte por byte: la verificación de todas las filas se apoya en eso.
    """
    numbers = pa.array(np.arange(first_row, first_row + batch.num_rows)).cast(pa.string())
    parts: list[Any] = ['<row r="', numbers, '">']
    for i, (name, values) in enumerate(zip(batch.schema.names, batch.columns)):
        col = _column(values)
        if col.changed:
            counts = changes.setdefault(col.change, {})
            counts[name] = counts.get(name, 0) + col.changed
        ref = f'<c r="{column_letters(i)}'
        style = f'" s="{col.style}"' if col.style else '"'
        cells: list[pa.Array] = []
        if col.number is not None:
            cells.append(pc.binary_join_element_wise(ref, numbers, f"{style}><v>", col.number, "</v></c>", ""))
        if col.boolean is not None:
            cells.append(pc.binary_join_element_wise(ref, numbers, '" t="b"><v>', col.boolean, "</v></c>", ""))
        if col.text is not None:
            _check_length(col.text, name, first_row)
            text = _escape(col.text)
            cells.append(pc.binary_join_element_wise(ref, numbers, '" t="inlineStr"><is><t xml:space="preserve">', text, "</t></is></c>", ""))
        parts.append(pc.fill_null(pc.coalesce(*cells), ""))
    parts.append("</row>")
    joined = pc.binary_join_element_wise(*parts, "")
    _validity, offsets, data = joined.buffers()
    if data is None:
        return memoryview(b"")
    ends = np.frombuffer(offsets, np.int32)
    return memoryview(data)[ends[joined.offset] : ends[joined.offset + len(joined)]]


def _pieces(batch: pa.RecordBatch) -> Iterator[pa.RecordBatch]:
    """El lote en partes cuyo XML entra sin problemas en memoria."""
    if not batch.num_rows:
        return
    per_row = batch.nbytes / batch.num_rows + 80 * batch.num_columns
    size = max(1, min(20_000, int(48 * 2**20 / per_row)))
    for start in range(0, batch.num_rows, size):
        yield batch.slice(start, size)


def _xml_text(text: str) -> str:
    return _escape(pa.array([text], pa.string()))[0].as_py()


def _titles(names: list[str]) -> bytes:
    cells = (f'<c r="{column_letters(i)}1" s="{_TITLE}" t="inlineStr"><is><t xml:space="preserve">{_xml_text(n)}</t></is></c>'
             for i, n in enumerate(names))
    return ('<row r="1">' + "".join(cells) + "</row>").encode("utf-8")


def _widths(schema: pa.Schema, batch: Optional[pa.RecordBatch]) -> list[int]:
    """Ancho de cada columna según el título y los primeros valores."""
    widths = []
    for i, field in enumerate(schema):
        longest = 0
        if batch is not None and batch.num_rows:
            col = _column(batch.column(i).slice(0, 500))
            if col.boolean is not None:
                longest = 10  # VERDADERO
            elif col.style in (_DATE, _DATETIME):
                longest = 10 if col.style == _DATE else 19
            else:
                for values in (col.number, col.text):
                    if values is not None:
                        longest = max(longest, pc.max(pc.utf8_length(values)).as_py() or 0)
        widths.append(max(8, min(60, max(len(field.name) + 4, longest + 2))))  # el título deja lugar a la flecha del filtro
    return widths


# ----------------------------------------------------------------------------
# Escribir
# ----------------------------------------------------------------------------


class ExcelWriter:
    """`write_batch(lote)`, `close()` y `abort()`, como los otros escritores."""

    def __init__(self, path: Path, schema: pa.Schema, threads: int = 1) -> None:
        problem = size_problem(0, len(schema))
        if problem:
            raise ExcelError(problem)
        self.changes: dict[str, dict[str, int]] = {}
        self._schema = schema
        self._rows = 0
        self._started = False
        self._pool = ThreadPoolExecutor(max(1, min(4, int(threads))), thread_name_prefix="excel")
        self._pending: deque[Future] = deque()
        self._stream = ParallelZipStream(path, next(iter(_PARTS)), threads=threads, zip64=False)
        try:
            for i, (name, text) in enumerate(_PARTS.items()):
                if i:
                    self._stream.next_file(name)
                self._stream.write(text.encode("utf-8"))
            self._stream.next_file(SHEET_PATH)
        except BaseException:
            self.abort()
            raise

    def _start(self, batch: Optional[pa.RecordBatch]) -> None:
        self._started = True
        cols = "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(_widths(self._schema, batch), 1))
        head = (
            f'{_XML}<worksheet xmlns="{_MAIN}"><sheetViews><sheetView tabSelected="1" workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft"/>'
            f'</sheetView></sheetViews><cols>{cols}</cols><sheetData>'
        )
        self._stream.write(head.encode("utf-8") + _titles(self._schema.names))

    def write_batch(self, batch: pa.RecordBatch) -> None:
        if not self._started:
            self._start(batch)
        problem = size_problem(self._rows + batch.num_rows, 0)
        if problem:
            raise ExcelError(problem.replace(" y hay ", " y hay al menos "))
        for piece in _pieces(batch):
            self._pending.append(self._pool.submit(self._render, piece, self._rows + 2))
            self._rows += piece.num_rows
            self._drain(4)

    @staticmethod
    def _render(piece: pa.RecordBatch, first_row: int) -> tuple[memoryview, dict[str, dict[str, int]]]:
        changes: dict[str, dict[str, int]] = {}
        return render(piece, first_row, changes), changes

    def _drain(self, keep: int) -> None:
        while len(self._pending) > keep:
            data, changes = self._pending.popleft().result()
            self._stream.write(data)
            if self._stream.size > _MAX_XML:
                raise ExcelError("La tabla es demasiado grande para un libro de Excel. Elegí menos campos, filtrá las filas o usá CSV o Parquet.")
            for kind, counts in changes.items():
                total = self.changes.setdefault(kind, {})
                for name, n in counts.items():
                    total[name] = total.get(name, 0) + n

    def close(self) -> None:
        if self._stream is None:
            return
        try:
            if not self._started:
                self._start(None)
            self._drain(0)
            last = f"{column_letters(len(self._schema) - 1)}"
            self._stream.write(f'</sheetData><autoFilter ref="A1:{last}{self._rows + 1}"/></worksheet>'.encode())
            self._stream.next_file("xl/workbook.xml")
            self._stream.write((
                f'{_XML}<workbook xmlns="{_MAIN}" xmlns:r="{_RELS}"><bookViews><workbookView/></bookViews>'
                f'<sheets><sheet name="{SHEET_NAME}" sheetId="1" r:id="rId1"/></sheets><definedNames>'
                f'<definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">{SHEET_NAME}!$A$1:${last}${self._rows + 1}</definedName>'
                "</definedNames></workbook>"
            ).encode("utf-8"))
            self._stream.close()
        finally:
            self.abort()

    def abort(self) -> None:
        """Cierra una salida que no se va a usar. Después de `close()` no hace nada."""
        for pending in self._pending:
            pending.cancel()
        self._pending.clear()
        self._pool.shutdown(wait=True)
        stream, self._stream = getattr(self, "_stream", None), None
        if stream is not None:
            stream.abort()


# ----------------------------------------------------------------------------
# Releer, para verificar
# ----------------------------------------------------------------------------

_ROW_END = b"</row>"  # en un texto, el signo < va escrito de otra forma


class _SheetRows:
    """Recorre las filas de la hoja de un libro escrito por `ExcelWriter`, empezando por la de los títulos."""

    def __init__(self, path: Path, block: int = 1 << 20) -> None:
        self._zip = zipfile.ZipFile(path)
        try:
            self._fp = self._zip.open(SHEET_PATH)
        except BaseException:
            self._zip.close()
            raise
        self._block = block
        self._data = bytearray()
        start = -1
        while start < 0:
            if not self._more():
                raise AssertionError(f"{path.name} no tiene la hoja de datos.")
            start = self._data.find(b"<sheetData>")
        del self._data[: start + len(b"<sheetData>")]

    def __enter__(self) -> "_SheetRows":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._fp.close()
        self._zip.close()

    def _more(self) -> bool:
        block = self._fp.read(self._block)
        self._data += block
        return bool(block)

    def same(self, expected: memoryview) -> bool:
        """Si lo que sigue es exactamente eso. En ese caso avanza."""
        while len(self._data) < len(expected) and self._more():
            pass
        with memoryview(self._data) as view:
            equal = view[: len(expected)] == expected
        if equal:
            del self._data[: len(expected)]
        return equal

    def take(self, n: int) -> list[bytes]:
        """Las próximas `n` filas, o las que queden."""
        out: list[bytes] = []
        start = at = 0
        while len(out) < n:
            end = self._data.find(_ROW_END, at)
            if end < 0:
                at = max(start, len(self._data) - len(_ROW_END))
                if not self._more():
                    break
                continue
            at = end + len(_ROW_END)
            out.append(bytes(self._data[start:at]))
            start = at
        del self._data[:start]
        return out

    def skip_blocks(self, wanted: list[int], check: Optional[Callable[[], None]]) -> tuple[int, dict[int, bytes]]:
        """Cuántas filas hay y el contenido de las pedidas, en orden."""
        row, k, found = 0, 0, {}
        while True:
            if check is not None:
                check()
            last = self._data.rfind(_ROW_END)
            if last >= 0:
                done = bytes(self._data[: last + len(_ROW_END)])
                del self._data[: last + len(_ROW_END)]
                count = done.count(_ROW_END)
                if k < len(wanted) and wanted[k] < row + count:
                    lines = done.split(_ROW_END)
                    while k < len(wanted) and wanted[k] < row + count:
                        found[wanted[k]] = lines[wanted[k] - row] + _ROW_END
                        k += 1
                row += count
            if not self._more():
                return row, found


def read_rows(path: Path, wanted: list[int], check: Optional[Callable[[], None]] = None) -> tuple[int, dict[int, bytes]]:
    """Cuántas filas tiene la hoja, con la de los títulos (la 0), y el XML de las pedidas. Lee la hoja entera."""
    with _SheetRows(path) as sheet:
        return sheet.skip_blocks(wanted, check)


Cell = tuple[str, str, int]  # tipo ("n", "s" o "b"), contenido y estilo


def parse_row(row: bytes, columns: int) -> list[Optional[Cell]]:
    """Las celdas de una fila. None: no tiene nada."""
    cells: list[Optional[Cell]] = [None] * columns
    for c in ET.fromstring(row):
        index = 0
        for letter in re.match("[A-Z]+", c.get("r", ""))[0]:
            index = index * 26 + ord(letter) - 64
        kind = c.get("t", "n")
        text = c.findtext("is/t") if kind == "inlineStr" else c.findtext("v")
        if index > columns:
            raise AssertionError(f"La hoja tiene más de {columns} columnas.")
        cells[index - 1] = ("s", _unescape(text or ""), 0) if kind == "inlineStr" else (kind, text or "", int(c.get("s", "0")))
    return cells


def cell_matches(value: Any, cell: Optional[Cell]) -> bool:
    """Compara un valor decodificado del QVD con lo que quedó en la celda. No usa el código que la escribió."""
    if value is None or (isinstance(value, float) and not np.isfinite(value)):
        return cell is None
    if cell is None:
        return False
    kind, text, style = cell
    try:
        if isinstance(value, bool):
            return kind == "b" and text == ("1" if value else "0")
        if isinstance(value, int):
            return text == str(value) and kind == ("n" if len(str(abs(value))) <= 15 else "s")
        if isinstance(value, float):
            return kind == "n" and float(text) == value
        if isinstance(value, dt.date):  # también fecha y hora
            whole = not isinstance(value, dt.datetime)
            moment = dt.datetime(value.year, value.month, value.day) if whole else value
            if moment < dt.datetime(1900, 3, 1):
                return kind == "s" and abs(dt.datetime.fromisoformat(text) - moment) <= _CLOSE
            shown = _EPOCH + dt.timedelta(days=float(text))
            return kind == "n" and style == (_DATE if whole else _DATETIME) and abs(shown - moment) <= _CLOSE
    except (ValueError, OverflowError):
        return False
    return kind == "s" and text == str(value)


def compare_rows(path: Path, expected: Iterable[pa.RecordBatch], names: list[str], on_rows: Optional[Callable[[int], None]] = None) -> dict[str, Any]:
    """Compara toda la hoja con lo que se tendría que haber escrito. Que eso sea correcto lo comprueba `cell_matches`."""
    done = mismatches = 0
    details: list[str] = []
    with _SheetRows(path) as sheet:
        if not sheet.same(memoryview(_titles(names))):
            raise AssertionError("Los títulos de la hoja no son los esperados.")
        for batch in expected:
            for piece in _pieces(batch):
                xml = render(piece, done + 2, {})
                if not sheet.same(xml):
                    wanted = [r + _ROW_END for r in bytes(xml).split(_ROW_END)[:-1]]
                    actual = sheet.take(len(wanted))
                    if len(actual) < len(wanted):
                        raise AssertionError(f"A la salida le faltan filas: Excel tiene {done + len(actual)}.")
                    for i, (a, b) in enumerate(zip(wanted, actual)):
                        if a == b:
                            continue
                        for name, x, y in zip(names, parse_row(a, len(names)), parse_row(b, len(names))):
                            if x != y:
                                mismatches += 1
                                if len(details) < 10:
                                    details.append(f"Fila {done + i}, col '{name}': QVD={x and x[1]!r} vs Excel={y and y[1]!r}")
                done += piece.num_rows
                if on_rows is not None:
                    on_rows(done)
        if sheet.take(1):
            raise AssertionError("A la salida le sobran filas.")
    return {"status": "OK" if mismatches == 0 else "FAIL", "checked_rows": done, "mismatches": mismatches, "details": details}
