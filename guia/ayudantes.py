"""Ayudantes de capturas.py: preparan QVD de ejemplo y manejan la ventana sin intervención.

Al importarlo crea la QApplication y reemplaza los avisos de QMessageBox por una lista, para que ningún
cuadro de diálogo detenga las capturas.
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Letra al 100 %: con la escala de pantalla ampliada, los textos no entran en el tamaño fijo de las capturas.
os.environ.setdefault("QT_FONT_DPI", "96")

from PyQt5.QtWidgets import QApplication, QMessageBox  # noqa: E402

import ayudas_qt  # noqa: E402
import conversor_qvd as cqvd  # noqa: E402
import conversor_qvd_gui as gui  # noqa: E402
import ejemplo  # noqa: E402

app = QApplication.instance() or QApplication(["guia"])
ayudas_qt.use_spanish(app)
mensajes: list[tuple[str, str]] = []


def _aviso(_parent, title, text, *_a, **_k):
    mensajes.append((title, text))
    return QMessageBox.Ok


for _name in ("information", "warning", "critical"):
    setattr(QMessageBox, _name, staticmethod(_aviso))


def _cambiar_textos(src: Path, dst: Path, campo: str, cambiar) -> bytes:
    """Copia `src` aplicando `cambiar(texto)` a cada texto distinto del campo indicado."""
    raw = bytearray(src.read_bytes())
    hdr = cqvd.parse_qvd_header(src)
    fh = next(f for f in hdr.fields if f.name == campo)
    ini = hdr.symbol_base_offset + fh.offset
    partes = []
    for simbolo in bytes(raw[ini : ini + fh.length]).split(b"\x00")[:-1]:
        tag, texto = simbolo[:1], simbolo[1:]
        partes.append(tag + cambiar(texto))
    nuevo = b"\x00".join(partes) + b"\x00"
    assert len(nuevo) == fh.length, "los textos tienen que conservar su largo"
    raw[ini : ini + fh.length] = nuevo
    return bytes(raw)


def con_html(src: Path, dst: Path) -> None:
    """Copia `src` con etiquetas HTML en DESCRIPCION, sin cambiar el largo de cada texto."""
    def html(texto: bytes) -> bytes:
        return b"<b>" + b"x" * (len(texto) - 7) + b"</b>" if len(texto) > 7 else texto

    dst.write_bytes(_cambiar_textos(src, dst, "DESCRIPCION", html))


def con_separadores(src: Path, dst: Path) -> None:
    """Copia `src` poniendo punto y coma, comillas y saltos de línea dentro de los textos de DESCRIPCION."""
    def separadores(texto: bytes) -> bytes:
        if len(texto) > 4 and texto[:3].isascii() and not 0x80 <= texto[3] <= 0xBF:
            return b';"\n' + texto[3:]
        return texto

    dst.write_bytes(_cambiar_textos(src, dst, "DESCRIPCION", separadores))


def facturas(dst: Path) -> None:
    """QVD inventado con textos para limpiar: importes con signo, espacios de más, fechas y «sin dato»."""
    clientes = ["  Ana   Paz", "LUIS GIL ", "Eva Sosa", "N/A", "Juan  Ríos"]
    campos = {
        "NUMERO": [f"{i:05d}" for i in range(1, 201)],
        "CLIENTE": [clientes[i % 5] for i in range(200)],
        "IMPORTE": ["a convenir" if i == 57 else f"$ {i + 1}.{(i * 37) % 1000:03d},{(i * 13) % 100:02d}" for i in range(200)],
        "ALTA": [f"{i % 28 + 1}/{i % 12 + 1}/{2022 + i % 3}" for i in range(200)],
        "TASA": [("0.125", "0.250", "0.500")[i % 3] for i in range(200)],
        "PAIS": ["AR"] * 200,
        "DETALLE": [f"<p>Entrega {i + 1}</p><b>Pagada</b>" for i in range(200)],
    }
    xml, tablas, filas = "", b"", [b""] * 200
    for n, (nombre, valores) in enumerate(campos.items()):
        unicos = list(dict.fromkeys(valores))
        tabla = b"".join(b"\x04" + v.encode() + b"\0" for v in unicos)
        xml += (f"<QvdFieldHeader><FieldName>{nombre}</FieldName><BitOffset>{8 * n}</BitOffset><BitWidth>8</BitWidth><Bias>0</Bias>"
                f"<NumberFormat><Type>UNKNOWN</Type><nDec>0</nDec></NumberFormat><NoOfSymbols>{len(unicos)}</NoOfSymbols>"
                f"<Offset>{len(tablas)}</Offset><Length>{len(tabla)}</Length></QvdFieldHeader>")
        tablas += tabla
        filas = [f + bytes([unicos.index(v)]) for f, v in zip(filas, valores)]
    ancho = len(campos)
    dst.write_bytes((f'<?xml version="1.0" encoding="UTF-8"?><QvdTableHeader><TableName>FACTURAS</TableName><Fields>{xml}</Fields>'
                     f"<Compression></Compression><RecordByteSize>{ancho}</RecordByteSize><NoOfRecords>200</NoOfRecords>"
                     f"<Offset>{len(tablas)}</Offset><Length>{ancho * 200}</Length></QvdTableHeader>\r\n").encode()
                    + b"\0" + tablas + b"".join(filas))


def ventas(dst: Path) -> Path:
    """4.000 ventas inventadas: 80 números repetidos, 10 importes disparatados y provincias escritas de varias formas."""
    n, formas = 4000, ["Córdoba", "CORDOBA", "cordoba", "Santa Fe", "Santa Fe", " Salta"]
    return ejemplo.write_qvd(dst, "VENTAS", {
        "NRO": ("INTEGER", [i if i % 50 else i - 1 for i in range(1, n + 1)]),
        "FECHA": ("DATE", [45000 + i // 40 for i in range(n)]),
        "PROVINCIA": ("UNKNOWN", [formas[i % 6] for i in range(n)]),
        "IMPORTE": ("REAL", [90000.5 if i % 400 == 7 else 1000.5 + i % 100 for i in range(n)]),
    })


def agrandar(src: Path, dst: Path, veces: int) -> None:
    """Crea un QVD válido repitiendo `veces` la tabla de filas de `src`, para mostrar el progreso."""
    raw = src.read_bytes()
    hdr = cqvd.parse_qvd_header(src)
    size = hdr.no_of_records * hdr.record_byte_size
    rows = raw[hdr.record_offset : hdr.record_offset + size]
    xml_end = raw.index(b"</QvdTableHeader>")
    xml, medio = raw[:xml_end], raw[xml_end : hdr.record_offset]
    xml = re.sub(rb"<NoOfRecords>\d+<", b"<NoOfRecords>%d<" % (hdr.no_of_records * veces), xml)
    pos = xml.rindex(b"<Length>")
    xml = xml[:pos] + re.sub(rb"<Length>\d+<", b"<Length>%d<" % (size * veces), xml[pos:], count=1)
    with dst.open("wb") as fp:
        fp.write(xml + medio)
        for _ in range(veces):
            fp.write(rows)


def esperar(cond, seg: float = 90.0) -> None:
    fin = time.time() + seg
    while not cond():
        assert time.time() < fin, "tiempo de espera agotado"
        app.processEvents()
        time.sleep(0.005)


def ventana(out: Path, *qvds: Path) -> "gui.MainWindow":
    """Abre la ventana principal con los QVD cargados y la carpeta de salida indicada."""
    mensajes.clear()
    w = gui.MainWindow()
    w._ask_delimiter_conflict = lambda texto, info, sug: "continue"
    w.show()
    w._add_input_paths([str(q) for q in qvds])
    w.txt_out_dir.setText(str(out))
    return w


def a_csv(w, sep: str = ";") -> None:
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w._select_csv_sep(sep)


def revisado(w) -> None:
    """Espera a que termine la revisión del separador CSV."""
    esperar(lambda: w._delim_state()[0] != "pendiente" and w._scan_worker is None)


def convertir(w) -> None:
    w.start_batch(inspect_only=False)
    esperar(lambda: w._worker is None)
