"""Archivos QVD inventados para el recorrido guiado. Se generan en el momento: la aplicación no trae datos."""

from __future__ import annotations

import random
import struct
from pathlib import Path
from typing import Any, Callable

ROWS = 600


def _symbol(value: Any) -> bytes:
    if isinstance(value, int):
        return b"\x01" + struct.pack("<i", value)
    return b"\x02" + struct.pack("<d", value) if isinstance(value, float) else b"\x04" + value.encode() + b"\0"


def write_qvd(path: Path, table: str, fields: dict[str, tuple[str, list]]) -> Path:
    """QVD mínimo. Por campo, el tipo que declara y un valor por fila: int, float, str o None."""
    rows = len(next(iter(fields.values()))[1])
    tables, xml, bit, records = b"", "", 0, [0] * rows
    for name, (kind, values) in fields.items():
        unique = list(dict.fromkeys(v for v in values if v is not None))
        bias = -2 if None in values else 0  # con vacíos, los dos primeros números quedan reservados
        index = {v: k - bias for k, v in enumerate(unique)}
        data, width = b"".join(map(_symbol, unique)), max(1, (len(unique) - 1 - bias).bit_length())
        for i, v in enumerate(values):
            records[i] |= (0 if v is None else index[v]) << bit
        xml += (
            f"<QvdFieldHeader><FieldName>{name}</FieldName><BitOffset>{bit}</BitOffset><BitWidth>{width}</BitWidth>"
            f"<Bias>{bias}</Bias><NumberFormat><Type>{kind}</Type><nDec>0</nDec></NumberFormat>"
            f"<NoOfSymbols>{len(unique)}</NoOfSymbols><Offset>{len(tables)}</Offset><Length>{len(data)}</Length></QvdFieldHeader>"
        )
        tables, bit = tables + data, bit + width
    size = (bit + 7) // 8
    path.write_bytes(
        (f'<?xml version="1.0" encoding="UTF-8"?><QvdTableHeader><TableName>{table}</TableName><Fields>{xml}</Fields>'
         f"<Compression></Compression><RecordByteSize>{size}</RecordByteSize><NoOfRecords>{rows}</NoOfRecords>"
         f"<Offset>{len(tables)}</Offset><Length>{size * rows}</Length></QvdTableHeader>\r\n").encode()
        + b"\0" + tables + b"".join(r.to_bytes(size, "little") for r in records)
    )
    return path


def create_previous(folder: Path) -> Path:
    """Las mismas ventas un mes antes, para comparar: con 20 filas menos, 3 que después se eliminaron y 12 importes distintos."""
    previous: dict[str, tuple[str, list]] = {}

    def keep(_path: Path, _table: str, fields: dict[str, tuple[str, list]]) -> Path:
        previous.update(previous or fields)  # la primera tabla es la de ventas
        return _path

    _tables(folder, keep)
    fields = {name: (kind, values[: ROWS - 20]) for name, (kind, values) in previous.items()}
    amounts = fields["IMPORTE"][1]
    for i in range(30, 570, 45):
        amounts[i] = round(amounts[i] * 0.9, 2)
    extra = {"NRO_VENTA": [9001, 9002, 9003]}
    for name, (_kind, values) in fields.items():
        values += extra.get(name, values[:3])
    return write_qvd(folder / "VENTAS_EJEMPLO_ANTERIOR.qvd", "VENTAS_EJEMPLO", fields)


def create(folder: Path) -> list[Path]:
    return _tables(folder, write_qvd)


def _tables(folder: Path, write_qvd: Callable[[Path, str, dict[str, tuple[str, list]]], Path]) -> list[Path]:
    """Ventas y sucursales de un negocio que no existe, con algunos problemas a propósito para mostrar cómo se resuelven."""
    rnd = random.Random(15)
    products = ["Yerba suave", "Mate de madera", "Té en hebras", "Café molido", "Azúcar", "Galletitas de avena", "Miel"]
    notes = ["<p>Entrega por la <b>mañana</b></p>", "  Llamar antes  ", "Sin novedades", "<p>Pedido repetido</p>", None]
    amounts = [round(rnd.uniform(900, 48_000), 2) for _ in range(ROWS)]
    for i in (17, 203, 418):
        amounts[i] = -amounts[i]  # lo encuentra la regla de calidad
    more = random.Random(16)
    return [
        write_qvd(folder / "VENTAS_EJEMPLO.qvd", "VENTAS_EJEMPLO", {
            "NRO_VENTA": ("INTEGER", list(range(1, ROWS + 1))),
            "FECHA": ("DATE", [45_292 + rnd.randrange(700) for _ in range(ROWS)]),
            "COD_SUCURSAL": ("INTEGER", [rnd.randrange(1, 7) for _ in range(ROWS)]),
            "PRODUCTO": ("UNKNOWN", [rnd.choice(products) for _ in range(ROWS)]),
            "IMPORTE": ("REAL", amounts),
            "NOTA": ("UNKNOWN", [rnd.choice(notes) for _ in range(ROWS)]),
            # Para mostrar la limpieza: con vacíos, con un número que se lee de dos maneras y siempre igual.
            "DESCUENTO": ("INTEGER", [more.choice([0, 5, 10, 10, 15, None]) for _ in range(ROWS)]),
            "TASA": ("UNKNOWN", [more.choice(["0.105", "0.210", "0.270"]) for _ in range(ROWS)]),
            "MONEDA": ("UNKNOWN", ["ARS"] * ROWS),
        }),
        write_qvd(folder / "SUCURSALES_EJEMPLO.qvd", "SUCURSALES_EJEMPLO", {
            "COD_SUCURSAL": ("INTEGER", list(range(1, 7))),
            "SUCURSAL": ("UNKNOWN", ["Centro", "Norte", "Sur", "Este", "Oeste", "Puerto"]),
        }),
    ]
