"""Escritores de salida: Parquet y CSV (sin comprimir o en ZIP, GZIP o ZSTD), a partir de lotes de Arrow. El de Excel está en `excel.py`."""

from __future__ import annotations

import ctypes
import errno
import itertools
import os
import platform
import re
import struct
import time
import zlib
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, TextIO

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

try:
    # zlib-ng comprime deflate unas 2,5 veces más rápido que zlib, con el mismo formato y casi el mismo tamaño.
    from zlib_ng import zlib_ng as _zlib_fast
except Exception:  # noqa: BLE001 - sin zlib-ng se usa el zlib estándar, más lento pero igual de correcto
    _zlib_fast = None

VALID_CSV_QUOTING = ("needed", "all_valid")
UTF8_BOM = b"\xef\xbb\xbf"


def replace_file(source: Path, target: Path, wait: float = 3.0) -> None:
    """`os.replace`, con reintentos: un antivirus puede tener tomado por un instante un archivo recién escrito."""
    limit = time.monotonic() + wait
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= limit:
                raise
            time.sleep(0.1)


def check_replaceable(target: Path, wait: float = 1.0) -> None:
    """Falla ya, y no después de escribir todo, si el archivo es de solo lectura o lo bloquea otro programa, como Excel.

    Abrirlo no alcanza: se puede abrir un archivo que no se deja reemplazar. Renombrarlo a su mismo nombre no cambia nada
    y pide el mismo permiso. Espera un momento, por si lo está mirando un antivirus.
    """
    limit = time.monotonic() + wait
    while target.exists():
        try:
            target.open("r+b").close()
            os.rename(target, target)
            return
        except PermissionError:
            if time.monotonic() >= limit:
                raise
            time.sleep(0.1)


def blocked_text(target: Path) -> str:
    """Por qué no se puede reemplazar un archivo que ya existe."""
    program = "Excel" if target.suffix.lower() == ".xlsx" else "otro programa"
    return f"No se puede reemplazar {target.name}: está en uso en {program} o es de solo lectura."


class ProtectedFileError(OSError):
    """El destino elegido es un QVD: los originales no se modifican nunca."""


def protect_qvd(path: Path) -> None:
    """Frena antes de escribir sobre un QVD. Windows ignora los puntos y espacios del final del nombre."""
    name = Path(path).name
    names = [name]
    try:
        names.append(Path(path).resolve().name)  # un enlace con otro nombre
    except (OSError, RuntimeError):
        pass
    if any(n.split(":")[0].rstrip(" .").lower().endswith(".qvd") for n in names):
        raise ProtectedFileError(errno.EPERM, f"{name} es un archivo QVD y no se puede reemplazar. Elegí otro nombre.")


_TEMP_NO = itertools.count(1)
_MACHINE = f"{zlib.crc32(platform.node().lower().encode()):08x}"  # en una carpeta de red, los procesos de otra PC no se conocen


def _is_running(pid: int) -> bool:
    """Si el proceso sigue abierto. Ante la duda, sí: nunca se borra lo que puede estar en uso."""
    if os.name != "nt":
        return True
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = ctypes.c_void_p, (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel.WaitForSingleObject.argtypes, kernel.CloseHandle.argtypes = (ctypes.c_void_p, ctypes.c_ulong), (ctypes.c_void_p,)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no existe
    try:
        return kernel.WaitForSingleObject(handle, 0) != 0
    finally:
        kernel.CloseHandle(handle)


def temp_path(path: Path, suffix: str) -> Path:
    """Nombre provisorio para `path`, distinto en cada proceso y en cada uso: no pisa un archivo ajeno ni el de otra ventana.

    De paso borra los que dejó un proceso de esta PC que se cortó sin terminar, para la misma salida.
    """
    own = re.compile(rf"{re.escape(path.name)}\.{_MACHINE}-(\d+)-\d+\.(tmp|parcial)(\.wal)?", re.I)
    try:
        found = [(p, m) for p in path.parent.iterdir() if (m := own.fullmatch(p.name))]
    except OSError:
        found = []
    for p, m in found:
        if int(m[1]) != os.getpid() and not _is_running(int(m[1])):
            try:
                p.unlink()
            except OSError:
                pass
    return path.with_name(f"{path.name}.{_MACHINE}-{os.getpid()}-{next(_TEMP_NO)}{suffix}")


@contextmanager
def saving(path: Path, newline: Optional[str] = None, encoding: str = "utf-8") -> Iterator[TextIO]:
    """Guarda un texto. El archivo anterior se reemplaza recién cuando el nuevo está completo, y nunca si es un QVD."""
    path = Path(path)
    protect_qvd(path)
    partial = temp_path(path, ".parcial")
    try:
        with partial.open("x", newline=newline, encoding=encoding) as fp:
            yield fp
        replace_file(partial, path, wait=0.5)
    finally:
        partial.unlink(missing_ok=True)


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


# Opciones del CSV, apagadas por defecto: cambian cómo se escribe un valor, no qué valor es.
DECIMAL_COMMA, SAFE_FORMULAS = "coma_decimal", "proteger_formulas"
CSV_EXTRAS = (DECIMAL_COMMA, SAFE_FORMULAS)
_FORMULA, _PLAIN_NUMBER = r"^[=+\-@\t\r]", r"^[+-]?[0-9.,]*$"


def protect_text(text: str) -> str:
    """Un apóstrofo delante de lo que una planilla tomaría por fórmula. Un número con signo queda como está."""
    return f"'{text}" if re.match(_FORMULA, text) and not re.fullmatch(_PLAIN_NUMBER[1:-1], text) else text


def csv_schema(schema: pa.Schema, extras: Iterable[str]) -> pa.Schema:
    """Tipos y nombres con los que queda el CSV: con coma decimal, los números con decimales van como texto."""
    fields = []
    for f in schema:
        number = pa.types.is_floating(f.type) or pa.types.is_decimal(f.type)
        fields.append(pa.field(protect_text(f.name) if SAFE_FORMULAS in extras else f.name,
                               pa.string() if number and DECIMAL_COMMA in extras else f.type))
    return pa.schema(fields)


def csv_batch(batch: pa.RecordBatch, extras: Iterable[str]) -> pa.RecordBatch:
    """El lote como se escribe en el CSV."""
    if not extras:
        return batch
    schema, arrays = csv_schema(batch.schema, extras), []
    for arr, new in zip(batch.columns, schema):
        if arr.type != new.type:
            arr = pc.replace_substring(arr.cast(pa.string()), ".", ",")
        elif SAFE_FORMULAS in extras and pa.types.is_string(arr.type):
            risky = pc.and_not(pc.match_substring_regex(arr, _FORMULA), pc.match_substring_regex(arr, _PLAIN_NUMBER))
            if pc.any(risky).as_py():
                arr = pc.if_else(risky, pc.binary_join_element_wise("'", arr, ""), arr)
        arrays.append(arr)
    return pa.RecordBatch.from_arrays(arrays, schema=schema)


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
    """Escribe un ZIP con un archivo, o varios con `next_file`, comprimiendo bloques de 1 MiB en varios hilos.

    Es la técnica de pigz: cada bloque se comprime por separado y se concatenan en orden. El resultado es
    un deflate estándar que abren Windows, Excel, 7-Zip y Python. Con 1 hilo funciona igual, sin paralelismo.
    Se usa como archivo de salida: write(), flush() y close(). Con `zip64=False` cada archivo tiene que ocupar menos de
    4 GB: así lo espera Excel en sus libros.
    """

    def __init__(self, path: Path, inner_name: str, threads: int = 1, level: int = 6, zip64: bool = True) -> None:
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
        self._start = 0
        self._zip64 = zip64
        self._central: list[bytes] = []
        self._closed = False
        lt = time.localtime()
        self._dos_date = ((max(lt.tm_year, 1980) - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday
        self._dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2)
        self._fp = open(path, "wb")
        try:
            self._begin()
        except BaseException:
            self.abort()
            raise

    def _begin(self) -> None:
        # Encabezado local; CRC y tamaños reales se completan al terminar el archivo.
        extra = struct.pack("<HHQQ", 1, 16, 0, 0) if self._zip64 else b""
        size = 0xFFFFFFFF if self._zip64 else 0
        self._start = self._fp.tell()
        self._fp.write(
            struct.pack(
                "<IHHHHHIIIHH", 0x04034B50, 45 if self._zip64 else 20, 0x800, 8, self._dos_time, self._dos_date,
                0, size, size, len(self._name), len(extra),
            )
            + self._name
            + extra
        )

    @property
    def size(self) -> int:
        """Bytes sin comprimir que ya se escribieron del archivo actual."""
        return self._usize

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

    def abort(self) -> None:
        """Cierra sin comprimir lo que falta: el archivo queda incompleto."""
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
            self._finish()
            self._end()
        finally:
            self.abort()

    def _finish(self) -> None:
        """Termina de comprimir el archivo actual."""
        if self._buf:
            self._submit(bytes(self._buf))
            self._buf = bytearray()
        self._drain(0)
        # Bloque final vacío con la marca de último bloque del flujo deflate.
        self._fp.write(b"\x03\x00")
        self._csize += 2

    def next_file(self, name: str) -> None:
        """Termina el archivo actual y empieza otro dentro del mismo ZIP."""
        self._finish()
        self._end_file()
        self._name, self._previous = name.encode("utf-8"), b""
        self._crc = self._usize = self._csize = 0
        self._begin()

    def _end_file(self) -> None:
        data_end = self._fp.tell()
        if not self._zip64:
            if max(self._usize, self._csize, data_end) >= 0xFFFFFFFF:
                raise ValueError("El archivo supera los 4 GB.")
            self._fp.seek(self._start + 14)
            self._fp.write(struct.pack("<III", self._crc, self._csize, self._usize))
            self._fp.seek(data_end)
            self._central.append(
                struct.pack(
                    "<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0x800, 8, self._dos_time, self._dos_date,
                    self._crc, self._csize, self._usize, len(self._name), 0, 0, 0, 0, 0, self._start,
                )
                + self._name
            )
            return
        self._fp.seek(self._start + 14)
        self._fp.write(struct.pack("<I", self._crc))
        self._fp.seek(self._start + 30 + len(self._name) + 4)
        self._fp.write(struct.pack("<QQ", self._usize, self._csize))
        self._fp.seek(data_end)
        extra = struct.pack("<HHQQQ", 1, 24, self._usize, self._csize, self._start)
        self._central.append(
            struct.pack(
                "<IHHHHHHIIIHHHHHII", 0x02014B50, 45, 45, 0x800, 8, self._dos_time, self._dos_date,
                self._crc, 0xFFFFFFFF, 0xFFFFFFFF, len(self._name), len(extra), 0, 0, 0, 0, 0xFFFFFFFF,
            )
            + self._name
            + extra
        )

    def _end(self) -> None:
        self._end_file()
        data_end, central, files = self._fp.tell(), b"".join(self._central), len(self._central)
        self._fp.write(central)
        if not self._zip64:
            self._fp.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, files, files, len(central), data_end, 0))
            return
        central_end = self._fp.tell()
        self._fp.write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, files, files, len(central), data_end))
        self._fp.write(struct.pack("<IIQI", 0x07064B50, 0, central_end, 1))
        self._fp.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, files, files, len(central), 0xFFFFFFFF, 0))


class ParallelGzipStream(ParallelZipStream):
    """Lo mismo en formato gzip: un único miembro, que abre cualquier programa."""

    def __init__(self, path: Path, threads: int = 1) -> None:
        super().__init__(path, "", threads=threads)

    def _begin(self) -> None:
        self._fp.write(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff")  # sin nombre ni fecha: igual entrada, igual salida

    def _end(self) -> None:
        self._fp.write(struct.pack("<II", self._crc, self._usize & 0xFFFFFFFF))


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
        csv_extras: Iterable[str] = (),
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
        self._extras = tuple(csv_extras)
        self._stream: Any = None
        try:
            if comp == "none":
                self._stream = pa.OSFile(str(tmp_path), "wb")
            elif comp == "gzip":
                self._stream = ParallelGzipStream(tmp_path, threads=zip_threads)
            elif comp == "zstd":
                self._stream = pa.CompressedOutputStream(str(tmp_path), comp)
            elif comp == "zip":
                # ZIP64 admite CSV de más de 4 GB; los bloques se comprimen en `zip_threads` hilos.
                self._stream = ParallelZipStream(tmp_path, inner_csv_name, threads=zip_threads)
            else:
                raise ValueError(f"Compresión CSV no soportada: {csv_compression}")
            # Marca UTF-8 (BOM): sin ella, Excel abre el CSV con doble clic y muestra mal tildes y eñes.
            self._stream.write(UTF8_BOM)
            self._writer = pacsv.CSVWriter(self._stream, csv_schema(schema, self._extras), write_options=opts)
        except Exception:
            self.close()
            raise

    def write_batch(self, batch: pa.RecordBatch) -> None:
        self._writer.write_batch(csv_batch(batch, self._extras))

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

    def abort(self) -> None:
        """Cierra una salida que no se va a usar, sin terminar de comprimirla."""
        if isinstance(self._stream, ParallelZipStream):
            self._stream.abort()
        try:
            self.close()
        except (OSError, ValueError, pa.ArrowException):  # quedaba algo sin escribir
            pass


def open_writer(
    path: Path,
    schema: pa.Schema,
    output_format: str,
    compression: str = "zstd",
    inner_csv_name: str = "",
    csv_sep: str = ";",
    csv_compression: str = "none",
    csv_quoting: str = "needed",
    zip_threads: int = 1,
    csv_extras: Iterable[str] = (),
) -> Any:
    """Abre la salida. Lo que devuelve tiene `write_batch(lote)` y `close()`."""
    protect_qvd(path)
    if output_format == "parquet":
        return pq.ParquetWriter(path, schema, compression=None if compression == "none" else compression)
    if output_format == "xlsx":
        import excel

        return excel.ExcelWriter(path, schema, threads=zip_threads)
    if output_format != "csv":
        raise ValueError(f"Formato de salida no soportado: {output_format}")
    return _CsvWriterBundle(
        tmp_path=path,
        inner_csv_name=inner_csv_name,
        schema=schema,
        csv_sep=csv_sep,
        csv_compression=csv_compression,
        csv_quoting=csv_quoting,
        zip_threads=zip_threads,
        csv_extras=csv_extras,
    )
