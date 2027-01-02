"""Pruebas de regresión de ConversorQVD.

Uso:  python tests/test_regresiones_ui.py [--parte=1/4] [-v]
`--solo=test_a,test_b` corre esas pruebas; `--parte=k/n` corre solo esa parte, para lanzar varias a la vez; `-v` muestra el detalle de cada falla.
No necesita ningún archivo: los QVD tienen datos inventados y se crean en una carpeta temporal.
Corre sin mostrar ventanas. Para verlas: QT_QPA_PLATFORM=windows.
"""

from __future__ import annotations

import contextlib
import csv
import dataclasses
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import traceback
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt5.QtCore import QSettings, Qt  # noqa: E402
from PyQt5.QtGui import QFontDatabase, QTextCursor  # noqa: E402
from PyQt5.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox  # noqa: E402

import analisis  # noqa: E402
import consultas  # noqa: E402
import limpieza  # noqa: E402
import panel_consulta  # noqa: E402
import seccion_archivos  # noqa: E402
import conversor_qvd as cqvd  # noqa: E402
import filtros  # noqa: E402
import conversor_qvd_gui as gui  # noqa: E402

os.environ["PYTHONIOENCODING"] = "utf-8"  # los programas que lanzan las pruebas escriben en UTF-8

app = QApplication.instance() or QApplication(["test"])
gui.ayudas_qt.use_spanish(app)
# Sin pantalla, Qt usa una letra de reemplazo mucho más ancha y las medidas no son las de la ventana real.
for _letra in ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf"):
    QFontDatabase.addApplicationFont(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / _letra))
mensajes: list[tuple[str, str]] = []
# Las ventanas de las pruebas se conservan hasta el final. Si no, Python puede destruir una anterior desde el hilo de una
# conversión, y eso cierra el proceso. En la aplicación no pasa: hay una sola ventana y vive hasta salir.
_ventanas: list = []


def _fake(_parent, title, text, *_a, **_k):
    mensajes.append((title, text))
    return QMessageBox.Ok


for _name in ("information", "warning", "critical"):
    setattr(QMessageBox, _name, staticmethod(_fake))


def agrandar(src: Path, dst: Path, veces: int) -> None:
    """Crea un QVD válido repitiendo `veces` la tabla de filas de `src`."""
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


def crear_qvd(dst: Path, campos: dict[str, tuple[str, list]]) -> Path:
    """QVD mínimo: por campo, tipo declarado y un valor por fila (int, float, str, None o (número, texto)).

    Un campo sin vacíos usa Bias 0; con vacíos, Bias -2, como los que genera QlikView.
    """
    import struct

    def simbolo(v) -> bytes:
        if isinstance(v, tuple) and isinstance(v[0], int):
            return b"\x05" + struct.pack("<i", v[0]) + v[1].encode() + b"\0"
        if isinstance(v, tuple):
            return b"\x06" + struct.pack("<d", v[0]) + v[1].encode() + b"\0"
        if isinstance(v, int):
            return b"\x01" + struct.pack("<i", v)
        return b"\x02" + struct.pack("<d", v) if isinstance(v, float) else b"\x04" + v.encode() + b"\0"

    filas = len(next(iter(campos.values()))[1])
    tablas, xml, bit, registros = b"", "", 0, [0] * filas
    for nombre, (tipo, valores) in campos.items():
        unicos = list(dict.fromkeys(v for v in valores if v is not None))
        bias = -2 if None in valores else 0
        indice = {v: k - bias for k, v in enumerate(unicos)}
        tabla, ancho = b"".join(map(simbolo, unicos)), max(1, (len(unicos) - 1 - bias).bit_length())
        for i, v in enumerate(valores):
            registros[i] |= (0 if v is None else indice[v]) << bit
        xml += (f"<QvdFieldHeader><FieldName>{nombre}</FieldName><BitOffset>{bit}</BitOffset><BitWidth>{ancho}</BitWidth>"
                f"<Bias>{bias}</Bias><NumberFormat><Type>{tipo}</Type><nDec>0</nDec></NumberFormat>"
                f"<NoOfSymbols>{len(unicos)}</NoOfSymbols><Offset>{len(tablas)}</Offset><Length>{len(tabla)}</Length></QvdFieldHeader>")
        tablas, bit = tablas + tabla, bit + ancho
    ancho = (bit + 7) // 8
    dst.write_bytes((f'<?xml version="1.0" encoding="UTF-8"?><QvdTableHeader><TableName>T</TableName><Fields>{xml}</Fields>'
                     f"<Compression></Compression><RecordByteSize>{ancho}</RecordByteSize><NoOfRecords>{filas}</NoOfRecords>"
                     f"<Offset>{len(tablas)}</Offset><Length>{ancho * filas}</Length></QvdTableHeader>\r\n").encode()
                    + b"\0" + tablas + b"".join(r.to_bytes(ancho, "little") for r in registros))
    return dst


FILAS = 1_200
TEXTOS = 640


def crear_catalogo(dst: Path) -> Path:
    """Catálogo de productos inventado: enteros, textos con tildes, fechas, un campo dual y uno con vacíos.

    Hay comas en los textos para que el separador sugerido no sea la coma.
    """
    rnd = random.Random(7)
    cosas = ["Agenda", "Alfajor", "Colección de sellos", "Edición ilustrada", "Lámpara", "Mate", "Ñandú de paño", "Té", "Yerba"]
    detalles = ["clásico", "liviano", "reforzado", "de exhibición", "premium", "económico", "doble, con funda", "mini", "familiar"]
    colores = ["rojo", "azul", "verde", "negro", "blanco", "gris", "natural", "marrón", "celeste"]
    textos = [f"{c} {d} {k}" for c in cosas for d in detalles for k in colores]
    rnd.shuffle(textos)
    # Las primeras filas usan todos los textos: la cantidad de distintos no depende del azar.
    descripciones = textos[:TEXTOS] + [rnd.choice(textos[:TEXTOS]) for _ in range(FILAS - TEXTOS)]
    fechas = [43_466 + rnd.randrange(2_500) + rnd.randrange(86_400) / 86_400 for _ in range(313)]
    return crear_qvd(dst, {
        "COD_PRODUCTO": ("FIX", [10_001 + i for i in range(FILAS)]),
        "DESCRIPCION": ("UNKNOWN", descripciones),
        "FECHA_ALTA": ("TIMESTAMP", [rnd.choice(fechas) for _ in range(FILAS)]),
        "VIGENTE": ("UNKNOWN", [rnd.choice([(1, "1"), (1, "1"), (0, "0")]) for _ in range(FILAS)]),
        "COD_CATEGORIA": ("FIX", [rnd.choice([None, *range(1, 169)]) for _ in range(FILAS)]),
        "ORDEN": ("FIX", [rnd.randrange(60) for _ in range(FILAS)]),
        "COD_DEPOSITO": ("FIX", [rnd.randrange(1, 6) for _ in range(FILAS)]),
    })


def procesar(qvd: Path, out: Path, fmt: str = "parquet", comp: str = "none", **extra) -> dict:
    return cqvd.process_qvd_file(qvd, out, "zstd", 128, False, False, False, False, 1000, False,
                                 output_format=fmt, csv_compression=comp, **extra)


preguntas_sep: list = []
respuesta_sep = ["continue"]


def ventana(out: Path, *qvds: Path) -> "gui.MainWindow":
    mensajes.clear()
    w = gui.MainWindow()
    _ventanas.append(w)
    preguntas_sep.clear()
    w._ask_delimiter_conflict = lambda texto, info, sug: (preguntas_sep.append((texto, info, sug)), respuesta_sep[0])[1]
    w._ask_loss = lambda pregunta, pierde, boton: (mensajes.append((pregunta, "; ".join(pierde))), True)[1]
    w._ask_existing_outputs = lambda _rutas: "replace"  # sin esto, el aviso espera un clic que nadie hace
    w.show()
    w._add_input_paths([str(q) for q in qvds])
    w.txt_out_dir.setText(str(out))
    return w


def esperar(cond, seg: float = 90.0) -> None:
    fin = time.time() + seg
    while not cond():
        assert time.time() < fin, "tiempo de espera agotado"
        app.processEvents()
        time.sleep(0.005)


def soltar(w) -> None:
    """Oculta la ventana con todas sus tareas detenidas: destruirla con un hilo activo cierra el proceso."""
    _ventanas.append(w)
    w._closing = True  # nada nuevo arranca al procesar las señales pendientes
    w._delim_timer.stop()
    w._stop_quick_workers()
    for worker in (w._worker, w._detect_worker, w._scan_worker):
        if worker is not None:
            worker.cancel_event.set()
            worker.wait()
    w.hide()


def convertir(w) -> None:
    w.start_batch(inspect_only=False)
    esperar(lambda: w._worker is None)


def test_ui01_exportar_en_uso(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    convertir(w)
    destino = tmp / "campos.csv"
    destino.mkdir()  # abrirlo para escribir da PermissionError, igual que un archivo en uso
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(destino), ""))
    w._export_results_csv()
    assert mensajes and "No se pudo guardar" in mensajes[-1][1], mensajes


def test_ui02_homonimos(tmp: Path, chico: Path, grande: Path) -> None:
    rutas = []
    for carpeta in ("a", "b"):
        (tmp / carpeta).mkdir()
        q = tmp / carpeta / "MISMO.qvd"
        q.write_bytes(chico.read_bytes())
        rutas.append(q)
    for fmt, comp, ext in (("parquet", "none", ".parquet"), ("csv", "zip", ".zip"), ("csv", "gzip", ".csv.gz")):
        out = tmp / ("out" + ext)
        w = ventana(out, *rutas)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData(fmt))
        w.cmb_csv_compression.setCurrentIndex(w.cmb_csv_compression.findData(comp))
        w.chk_save_report.setChecked(True)
        convertir(w)
        assert [r["status"] for r in w.results] == ["OK", "OK"], w.results
        assert sorted(p.name for p in out.glob("*" + ext)) == [f"MISMO__a{ext}", f"MISMO__b{ext}"]
        assert len(list(out.glob("*.report.json"))) == 2


def test_ui02_homonimos_cli(tmp: Path, chico: Path, grande: Path) -> None:
    for carpeta in ("x/igual", "y/igual"):
        (tmp / carpeta).mkdir(parents=True)
        (tmp / carpeta / "MISMO.qvd").write_bytes(chico.read_bytes())
    out = tmp / "out"
    assert cqvd.main([str(tmp / "x/igual"), str(tmp / "y/igual"), "-o", str(out)]) == 0
    assert len(list(out.glob("*.parquet"))) == 2


def test_ui03_botones(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", grande)
    w.start_batch(inspect_only=False)
    bloqueados = (w.btn_convert, w.btn_inspect, w.btn_clear_files, w.btn_remove_file, w.btn_more,
                  w.txt_out_dir, w.chk_verify, w.chk_skip_existing, w.tbl_files, w.tbl_fields)
    cancelar, activos = w.btn_cancel.isEnabled(), [b for b in bloqueados if b.isEnabled()]
    w._worker.request_cancel()
    esperar(lambda: w._worker is None)
    assert cancelar and not activos, (cancelar, activos)
    assert not w.btn_cancel.isEnabled() and all(b.isEnabled() for b in bloqueados)


def test_ui04_cerrar(tmp: Path, chico: Path, grande: Path) -> None:
    out = tmp / "out"
    w = ventana(out, grande)
    w._confirm_close = lambda: False
    w.start_batch(inspect_only=False)
    esperar(lambda: any(out.glob("*.tmp")) if out.exists() else False)
    w.close()
    assert w.isVisible(), "debía seguir abierta al responder que no"
    w._confirm_close = lambda: True
    w.close()
    esperar(lambda: not w.isVisible())
    assert w._worker is None and not list(out.iterdir()), list(out.iterdir())


def test_ui05_existentes(tmp: Path, chico: Path, grande: Path) -> None:
    salida = tmp / f"{chico.stem}.parquet"
    for respuesta, cambia, estado in (("cancel", False, None), ("skip", False, "SKIPPED"), ("replace", True, "OK")):
        salida.write_bytes(b"PREVIO")
        w = ventana(tmp, chico)
        preguntas: list = []
        w._ask_existing_outputs = lambda rutas, r=respuesta: (preguntas.append(rutas), r)[1]
        convertir(w)
        assert len(preguntas) == 1 and (salida.read_bytes() != b"PREVIO") == cambia, (respuesta, preguntas)
        assert [r["status"] for r in w.results] == ([estado] if estado else [])


def test_ui06_cancelar_no_reemplaza(tmp: Path, chico: Path, grande: Path) -> None:
    salida = tmp / f"{grande.stem}.parquet"
    for etapa in ("verifying", "profiling"):
        salida.write_bytes(b"PREVIO")
        w = ventana(tmp, grande)
        w._ask_existing_outputs = lambda _r: "replace"
        w.start_batch(inspect_only=False)
        worker = w._worker
        worker.file_progress.connect(
            lambda _i, _t, p, e=etapa: worker.request_cancel() if p["stage"] == e else None, Qt.DirectConnection
        )
        esperar(lambda: w._worker is None)
        assert w.results[0]["status"] == "CANCELLED", (etapa, w.results)
        assert w.lbl_stage.text() == "Proceso cancelado." and w.lbl_header_badge.text() == "Cancelado", w.lbl_stage.text()
        assert salida.read_bytes() == b"PREVIO", f"reemplazó la salida al cancelar en {etapa}"
        assert not list(tmp.glob("*.tmp"))
        assert "output_size_bytes" not in w.results[0] and "verification" not in w.results[0]


def test_ui12_deshabilitados(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    for boton in (w.btn_cancel, w.btn_clean_more):
        boton.setEnabled(True)
        app.processEvents()
        activo = boton.grab().toImage()
        boton.setEnabled(False)
        app.processEvents()
        nuevo = boton.grab().toImage()
        assert activo.pixel(8, activo.height() // 2) != nuevo.pixel(8, nuevo.height() // 2), boton.text()


def con_html(src: Path, dst: Path, renombrar: bool = False) -> None:
    """Copia `src` con etiquetas HTML en DESCRIPCION; opcionalmente ORDEN pasa a llamarse DESCRIPCION_LIMPIO."""
    raw = bytearray(src.read_bytes())
    hdr = cqvd.parse_qvd_header(src)
    fh = next(f for f in hdr.fields if f.name == "DESCRIPCION")
    ini = hdr.symbol_base_offset + fh.offset
    partes = []
    for simbolo in bytes(raw[ini : ini + fh.length]).split(b"\x00")[:-1]:
        tag, texto = simbolo[:1], simbolo[1:]
        partes.append(tag + (b"<b>" + b"x" * (len(texto) - 7) + b"</b>" if len(texto) > 7 else texto))
    raw[ini : ini + fh.length] = b"\x00".join(partes) + b"\x00"
    xml_end = raw.index(b"\x00")
    xml = bytes(raw[:xml_end])
    if renombrar:
        xml = xml.replace(b"<FieldName>ORDEN<", b"<FieldName>DESCRIPCION_LIMPIO<")
    dst.write_bytes(xml + bytes(raw[xml_end:]))


def fila_campo(w, nombre: str):
    for r in range(w.tbl_fields.rowCount()):
        if w.tbl_fields.item(r, 2).text() == nombre:
            return w.tbl_fields.item(r, 1), w.tbl_fields.item(r, 5).text()
    raise AssertionError(nombre)


def test_ui07_separador(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w.cmb_csv_sep.setCurrentIndex(w.cmb_csv_sep.findData("__custom__"))
    for malo in ("", " ", '"', "ñ", "0", "a", ".", "-", ":", ";;"):
        w.txt_csv_sep_custom.setText(malo)
        assert w.lbl_sep_error.text(), repr(malo)
        mensajes.clear()
        w.start_batch(inspect_only=False)
        assert w._worker is None and mensajes, repr(malo)
    for i, bueno in enumerate(("#", "~", "/", "\\t", "\\")):
        w.txt_csv_sep_custom.setText(bueno)
        w.txt_out_dir.setText(str(tmp / str(i)))
        assert not w.lbl_sep_error.text(), repr(bueno)
        convertir(w)
        assert w.results[0]["status"] == "OK", (bueno, w.results)


def test_ui08_errores(tmp: Path, chico: Path, grande: Path) -> None:
    truncado, vacio = tmp / "truncado.qvd", tmp / "vacio.qvd"
    truncado.write_bytes(chico.read_bytes()[:-500])
    vacio.write_bytes(b"")
    w = ventana(tmp, truncado, vacio)
    assert not w.items and mensajes[-1][1].count("dañado o incompleto") == 2, mensajes
    # También si se daña después de agregarlo a la lista.
    q = tmp / "luego.qvd"
    q.write_bytes(chico.read_bytes())
    w = ventana(tmp / "out", q)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    q.write_bytes(chico.read_bytes()[:-500])
    convertir(w)
    assert "dañado o incompleto" in w.lbl_result_msg.text() and w.lbl_result_msg.isVisibleTo(w)
    assert "[Error]" in w.cmb_result_file.currentText(), w.cmb_result_file.currentText()
    assert "QvdCorruptError" in w.txt_log.toPlainText()
    assert w.progress_bar.property("estado") == "error" and "1 con error" in w.lbl_stage.text()


def test_ui09_textos_completos(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    w.resize(w.minimumSize())
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w.cmb_csv_sep.setCurrentIndex(w.cmb_csv_sep.findData("__custom__"))
    app.processEvents()
    for c in (w.cmb_format, w.cmb_csv_sep, w.cmb_csv_compression, w.cmb_csv_quoting):
        assert c.width() >= c.sizeHint().width(), (c.objectName(), c.width(), c.sizeHint().width())
    for tabla in (w.tbl_files, w.tbl_fields):
        for c in (c for c in range(tabla.columnCount()) if not tabla.isColumnHidden(c)):
            titulo = tabla.horizontalHeader()
            necesario = max(tabla.sizeHintForColumn(c), 0 if titulo.isHidden() else titulo.sectionSizeHint(c))
            assert tabla.columnWidth(c) >= necesario, (tabla.objectName(), c, tabla.columnWidth(c), necesario)


def test_ui10_atajos(tmp: Path, chico: Path, grande: Path) -> None:
    claves = {s.key().toString() for s in gui.MainWindow().findChildren(gui.QShortcut)}
    assert {"Ctrl+O", "Ctrl+Return", "Shift+Esc", "F1", "Del"} <= claves, claves


def test_ui11_nombres_accesibles(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    tipos = (gui.QLineEdit, gui.QComboBox, gui.QTableWidget, gui.LogView, gui.QProgressBar)
    sin_nombre = [x for t in tipos for x in w.findChildren(t) if not x.accessibleName()]
    assert not sin_nombre, sin_nombre


def test_ui13_limpieza_no_disponible(tmp: Path, chico: Path, grande: Path) -> None:
    q = tmp / "html.qvd"
    con_html(chico, q, renombrar=True)
    w = ventana(tmp / "out", q)
    for campo, motivo in (("DESCRIPCION", "(ya existe)"),):
        casilla, texto = fila_campo(w, campo)
        assert not casilla.flags() & Qt.ItemIsUserCheckable and texto == motivo, (campo, texto)
    assert all(fila_campo(w, campo)[1] == "—" for campo in ("COD_CATEGORIA", "FECHA_ALTA")), "los números y las fechas también se limpian"
    assert fila_campo(w, "VIGENTE")[0].flags() & Qt.ItemIsUserCheckable
    w.items[0].clean_cols = {"DESCRIPCION"}  # si igual llegara al motor, Resultados lo informa
    convertir(w)
    assert w.results[0]["clean_html_skipped"] == ["DESCRIPCION"]
    assert "DESCRIPCION" in w.lbl_result_msg.text() and w.lbl_result_msg.isVisibleTo(w)


def test_ui14_perfilado_equivalente(tmp: Path, chico: Path, grande: Path) -> None:
    salida = tmp / "t.parquet"
    valores = {
        "enteros": ["1", "20", None, "300"], "ceros": ["007", "12", None, "0"], "si_no": ["s", "n", None, "S"],
        "fechas": ["2024-01-02", "03/04/2024", None, "2024-05-06"], "decimales": ["1,5", "2.5", None, "3"],
        "texto": ["hola", "", "ñandú", None], "nulos": [None] * 4,
        "instantes": ["2024-01-02 10:00:00", None, "2024-01-03 11:30:00", "2024-01-02 10:00:00"],
    }
    cqvd.pq.write_table(cqvd.pa.table({k: cqvd.pa.array(v * 50, cqvd.pa.string()) for k, v in valores.items()}), salida)
    con = cqvd.duckdb.connect()
    for col in valores:
        a, b = (cqvd._classify_varchar_column(con, cqvd._sql_str(salida), col, 200, g) for g in (False, True))
        assert a == b, (col, a, b)
    con.close()


def test_ui15_autodetectar(tmp: Path, chico: Path, grande: Path) -> None:
    q = tmp / "html.qvd"
    con_html(chico, q)
    w = ventana(tmp / "out", q)
    w.items[0].clean_cols = {"VIGENTE"}
    w._run_autodetect()
    assert w.btn_cancel.isEnabled()
    w.btn_cancel.click()
    esperar(lambda: w._detect_worker is None)
    assert w.items[0].clean_cols == {"VIGENTE"} and "cancelada" in w.lbl_stage.text(), w.lbl_stage.text()
    w._run_autodetect()
    esperar(lambda: w._detect_worker is None)
    assert w.items[0].clean_cols == {"VIGENTE", "DESCRIPCION"}, w.items[0].clean_cols
    assert not w.btn_cancel.isEnabled()


def test_ui16_mensajes(tmp: Path, chico: Path, grande: Path) -> None:
    otro = tmp / "otro.qvd"
    otro.write_bytes(chico.read_bytes())
    w = ventana(tmp / "out", chico, otro)
    assert w.lbl_stage.text() == "2 archivos listos para convertir.", w.lbl_stage.text()
    (tmp / "out").mkdir()
    (tmp / "out" / "otro.parquet").write_bytes(b"PREVIO")
    w.chk_skip_existing.setChecked(True)
    convertir(w)
    assert "1 convertido, 1 omitido" in w.lbl_stage.text(), w.lbl_stage.text()
    for filtro, aviso in ((w.txt_res_filter, w.lbl_results_empty), (w.txt_field_filter, w.lbl_fields_empty)):
        filtro.setText("zzz")
        assert not aviso.isHidden() and "Ningún campo" in aviso.text()
        filtro.setText("")
        assert aviso.isHidden()


def test_ui17_inspeccionar_no_crea_carpeta(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "no_existe" / "sub", chico)
    w.start_batch(inspect_only=True)
    esperar(lambda: w._worker is None)
    assert w.results[0]["status"] == "OK" and not (tmp / "no_existe").exists()


def test_ui19_formato_argentino(tmp: Path, chico: Path, grande: Path) -> None:
    assert cqvd.format_number(1234567.891, 2) == "1.234.567,89" and cqvd._format_size(38154) == "37,26 KB"
    w = ventana(tmp, chico)
    convertir(w)
    destino = tmp / "campos.csv"
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(destino), ""))
    w._export_results_csv()
    assert destino.read_text(encoding="utf-8-sig").startswith("Columna;Formato en el QVD;")


def test_version(tmp: Path, chico: Path, grande: Path) -> None:
    assert cqvd.__version__ in gui.MainWindow().windowTitle()


def test_encabezados_alineados(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    convertir(w)
    lados = int(Qt.AlignLeft | Qt.AlignRight | Qt.AlignHCenter)
    for tabla in (w.tbl_files, w.tbl_fields, w.tbl_results):
        for c in range(tabla.columnCount()):
            titulo = tabla.horizontalHeaderItem(c).textAlignment() & lados
            dato = tabla.item(0, c).textAlignment() & lados or int(Qt.AlignLeft)
            assert titulo == dato, (tabla.objectName(), c, titulo, dato)


def test_recomendaciones(tmp: Path, chico: Path, grande: Path) -> None:
    casos = (
        ("INTEGER (óptimo; opcional SMALLINT)", "rango=[-1, 3573]", "INTEGER", "Óptimo; opcional SMALLINT · rango -1 a 3573"),
        ("VARCHAR (óptimo)", "len=3..84, ~652 distintos", "VARCHAR", "Óptimo · largo 3 a 84, unos 652 valores distintos"),
        ("BOOLEAN (o TINYINT/INTEGER)", "valores=['0', '1']", "BOOLEAN", "También TINYINT/INTEGER · valores: '0', '1'"),
        ("string (convertible a BOOLEAN)", "", "BOOLEAN", "Todos los valores son de tipo sí o no"),
        ("string (CSV UTF-8)", "", "string", ""),
        ("timestamp[us] (óptimo)", "", "timestamp[us]", "Óptimo"),
        ("100% NULL", "", "100% NULL", ""),
        ("DATE", "fechas en texto, len=8..10", "DATE", "Fechas en texto, largo 8 a 10"),
    )
    for rec, notas, tipo, detalle in casos:
        assert gui._split_recommendation(rec, notas) == (tipo, detalle), gui._split_recommendation(rec, notas)
    w = ventana(tmp, chico)
    convertir(w)
    etiquetas = {
        w.tbl_results.item(r, 0).text(): tuple(w.tbl_results.item(r, c).data(gui.TAG_ROLE) for c in (3, 5))
        for r in range(w.tbl_results.rowCount())
    }
    assert etiquetas["COD_PRODUCTO"] == ("numero", "numero") and etiquetas["VIGENTE"] == ("texto", "logico"), etiquetas
    assert etiquetas["FECHA_ALTA"] == ("fecha_hora", "fecha_hora") and etiquetas["DESCRIPCION"] == ("texto", "texto"), etiquetas
    assert w.kpi_size_sub.text().startswith("Reducción del ") and w.kpi_verify_sub.text() == "0 diferencias en 1.200 filas"


def test_barra_inferior(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", chico)
    app.processEvents()
    assert w.btn_inspect.isVisible() and w.btn_next.isVisible() and not w.btn_convert.isVisible()
    w.btn_next.click()
    ejecutar, cierre = (w.btn_inspect, w.btn_convert), (w.btn_back, w.btn_new_batch)
    assert all(b.isVisible() for b in ejecutar) and not any(b.isVisible() for b in cierre)
    assert not w.progress_bar.isVisible() and w.lbl_note.text().startswith("1.200 filas"), w.lbl_note.text()
    assert cqvd._format_size(chico.stat().st_size) not in w.lbl_note.text(), "el pie habla de la salida, no del QVD"
    w.start_batch(inspect_only=False)
    assert w.progress_bar.isVisible() and w.btn_cancel.isVisible()
    w.tabs.setCurrentWidget(w.tab_results)
    assert w.btn_cancel.isVisible() and not w.btn_new_batch.isVisible()
    esperar(lambda: w._worker is None)
    assert all(b.isVisible() for b in cierre) and not any(b.isVisible() for b in (*ejecutar, w.btn_cancel, w.progress_bar))
    assert w.lbl_header_badge.text() == "Completado" and str(tmp / "out") in w.lbl_note.text()
    w.btn_back.click()
    assert w.lbl_header_badge.text() == "Preparado" and "Se va a escribir 1 archivo" in w.lbl_stage.text() and w.btn_convert.isVisible()
    w.tabs.setCurrentWidget(w.tab_results)
    assert w.lbl_stage.text() == "Finalizado: 1 convertido.", w.lbl_stage.text()
    w.cmb_format.setCurrentIndex(1)
    w.btn_new_batch.click()
    assert not w.items and not w.results and w.tbl_results.rowCount() == 0 and w.kpi_rows.text() == "—"
    assert w.tabs.currentIndex() == gui.FILES and w.cmb_format.currentData() == "csv" and w.txt_out_dir.text()


def test_atajo_no_relanza(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    atajo = next(s for s in w.findChildren(gui.QShortcut) if s.key().toString() == "Ctrl+Return")
    w.tabs.setCurrentWidget(w.tab_results)
    atajo.activated.emit()
    assert w._worker is None
    w.tabs.setCurrentIndex(gui.CONVERT)
    atajo.activated.emit()
    assert w._worker is not None
    esperar(lambda: w._worker is None)


def test_resumen_del_lote(tmp: Path, chico: Path, grande: Path) -> None:
    otro = tmp / "otro.qvd"
    otro.write_bytes(chico.read_bytes())
    w = ventana(tmp / "out", chico, otro)
    otro.write_bytes(chico.read_bytes()[:-500])
    convertir(w)
    barra = w.res_subtabs.tabBar()
    assert barra.isTabVisible(0) and w.res_subtabs.currentIndex() == 0 and w.tbl_batch.rowCount() == 2
    estados = {w.tbl_batch.item(r, 0).text(): w.tbl_batch.item(r, 1).text() for r in range(2)}
    assert estados == {chico.name: "Convertido", "otro.qvd": "Error"}, estados
    for fila in (1, 0):
        w.tbl_batch.selectRow(fila)
        assert w.cmb_result_file.currentIndex() == fila
    w.cmb_result_file.setCurrentIndex(1)
    assert w.tbl_batch.currentRow() == 1
    w = ventana(tmp / "uno", chico)
    convertir(w)
    assert not w.res_subtabs.tabBar().isTabVisible(0) and w.res_subtabs.currentIndex() == 1


def test_recuerda_opciones(tmp: Path, chico: Path, grande: Path) -> None:
    def ajustes() -> QSettings:
        return QSettings(str(tmp / "prefs.ini"), QSettings.IniFormat)

    salida = tmp / "salida, con; signos"
    salida.mkdir()
    w = gui.MainWindow(ajustes())
    w.show()
    w.resize(1100, 720)
    w.txt_out_dir.setText(str(salida))
    w.cmb_format.setCurrentIndex(1)
    w.cmb_csv_sep.setCurrentIndex(w.cmb_csv_sep.findData("__custom__"))
    w.txt_csv_sep_custom.setText("#")
    w.chk_verify.setChecked(False)
    w.close()
    n = gui.MainWindow(ajustes())
    assert n.txt_out_dir.text() == str(salida) and n.cmb_format.currentData() == "csv"
    assert n._resolve_selected_csv_sep() == "#" and n.size() == w.size(), (n.size(), w.size())
    assert n.chk_verify.isChecked(), "la verificación siempre arranca activada"
    salida.rmdir()
    assert gui.MainWindow(ajustes()).txt_out_dir.text() == ""


def test_lista_lateral(tmp: Path, chico: Path, grande: Path) -> None:
    """Cada archivo muestra sus filas, tamaño y marcas; la sección Archivos dice lo mismo y elegir en una elige en la otra."""
    otro = tmp / "otro.qvd"
    otro.write_bytes(chico.read_bytes())
    w = ventana(tmp, chico, otro)
    datos = lambda f: w.tbl_files.item(f, 1).data(gui.FILE_ROLE)  # noqa: E731
    marcas = lambda f: [texto for texto, _colores in datos(f)[2]]  # noqa: E731
    tabla = w.files_page.table
    assert w.lbl_files_meta.text() == "2 archivos · 2 incluidos", w.lbl_files_meta.text()
    assert datos(1)[0] == "otro.qvd" and datos(1)[1].startswith("1.200 filas · ") and not marcas(1)
    alto = w.tbl_files.rowHeight(1)
    tabla.setCurrentCell(1, 0)
    assert w._current_item() is w.items[1]
    w.tbl_files.selectRow(0)
    assert tabla.currentRow() == 0 or tabla.selectedItems()[0].row() == 0
    w.tbl_files.selectRow(1)
    w.tbl_files.item(1, 0).setCheckState(Qt.Unchecked)
    w._set_fields_view(0)
    w.tbl_fields.item(0, 0).setCheckState(Qt.Unchecked)
    w.tbl_fields.item(1, 1).setCheckState(Qt.Checked)
    w.items[1].renames = {"ORDEN": "PUESTO"}
    w._set_fields_view(gui.FILTER_VIEW)
    fila = w.filter_panel.add_condition()
    fila.cmb_field.setCurrentText("COD_PRODUCTO")
    fila.cmb_op.setCurrentIndex(fila.cmb_op.findData("eq"))
    fila.txt_value.setText("10001")
    assert marcas(1) == ["Con filtro", "1 sin exportar", "1 cambiado", "1 con limpieza", "Fuera del lote"], marcas(1)
    assert "sin contar" in datos(1)[1] and w.tbl_files.rowHeight(1) > alto and not marcas(0)
    w._run_count()
    esperar(lambda: w._detect_worker is None)
    assert datos(1)[1].startswith("1 de 1.200 filas"), datos(1)
    assert [tabla.item(1, c).text() for c in (1, 2, 3)] == ["Excluido", "1 de 1.200", "7"], [tabla.item(1, c).text() for c in range(6)]
    assert "Con filtro" in w.tbl_files.item(1, 1).data(Qt.AccessibleDescriptionRole)
    w.files_page.btn_include_all.click()
    assert all(it.included for it in w.items) and not w.files_page.btn_include_all.isEnabled()
    w.files_page.btn_exclude_all.click()
    assert not any(it.included for it in w.items) and w.tbl_files.item(0, 0).checkState() == Qt.Unchecked
    tabla.itemActivated.emit(tabla.item(1, 0))
    assert w.tabs.currentIndex() == gui.PREPARE
    w.txt_field_filter.setText("zzz")
    w._set_fields_view(0)
    assert w.lbl_fields_empty.isVisible()


def test_secciones(tmp: Path, chico: Path, grande: Path) -> None:
    """Cada sección muestra lo suyo y recuerda su vista; con el teclado se recorren todas."""
    from PyQt5.QtTest import QTest

    w = ventana(tmp, chico)
    barra = w.tabs.tabBar()
    visibles = lambda: {b.text() for b in w.view_buttons if b.isVisible()}  # noqa: E731
    w.tabs.setCurrentIndex(gui.EXPLORE)
    assert visibles() == {"Vista previa", "Estadísticas", "Calidad", "Información técnica", "Comparar"} and w.tbl_preview.isVisible()
    w.view_buttons[gui.QUALITY_VIEW].click()
    w.tabs.setCurrentIndex(gui.PREPARE)
    assert visibles() == {"Campos", "Limpieza", "Filtrar", "Vista de salida"} and w.tbl_fields.isVisible()
    assert not w.btn_clean_more.isVisible()
    w.view_buttons[gui.CLEAN_VIEW].click()
    assert w.btn_clean_more.isVisible() and w.clean_panel.isVisible() and not w.btn_more.isVisible()
    w.view_buttons[gui.FILTER_VIEW].click()
    w.tabs.setCurrentIndex(gui.EXPLORE)
    assert w.quality_panel.isVisible(), "vuelve a la última vista de Explorar"
    w.tabs.setCurrentIndex(gui.PREPARE)
    assert w.filter_panel.isVisible(), "vuelve a la última vista de Preparar"
    w.tabs.setCurrentIndex(gui.QUERY)
    assert w.query_panel.tree.isVisible() and not w.tbl_files.isVisible()
    w.tabs.setCurrentIndex(gui.RESULTS)
    assert w.tbl_files.isVisible() and w.btn_back.isVisible()
    w.activateWindow()
    w.txt_res_filter.setEnabled(True)
    w.txt_res_filter.setFocus()
    w.tabs.setCurrentIndex(gui.QUERY)
    assert w.focusWidget() is w.query_panel.editor, "listo para escribir la consulta"
    w.tabs.setCurrentIndex(gui.CONVERT)
    assert w.focusWidget() is w.tbl_files, w.focusWidget()
    # Teclado: flechas, Inicio y Fin en la barra; Ctrl+Tab desde cualquier lugar.
    w.activateWindow()
    barra.setFocus()
    QTest.keyClick(barra, Qt.Key_Home)
    assert w.tabs.currentIndex() == gui.FILES
    for i in range(1, 6):
        QTest.keyClick(barra, Qt.Key_Right)
        assert w.tabs.currentIndex() == i
    QTest.keyClick(barra, Qt.Key_Home)
    QTest.keyClick(barra, Qt.Key_End)
    assert w.tabs.currentIndex() == gui.RESULTS
    w.tbl_files.setFocus()
    QTest.keyClick(w.tbl_files, Qt.Key_Tab, Qt.ControlModifier)
    assert w.tabs.currentIndex() == gui.FILES
    QTest.keyClick(w.tbl_files, Qt.Key_Backtab, Qt.ControlModifier | Qt.ShiftModifier)
    assert w.tabs.currentIndex() == gui.RESULTS
    # Con Tab se llega a todos los controles a la vista, y ninguno retiene el foco.
    for i in range(w.tabs.count()):
        w.tabs.setCurrentIndex(i)
        app.processEvents()
        esperados = {c for c in w.findChildren(gui.QWidget) if isinstance(c, (gui.QPushButton, gui.QCheckBox, gui.QLineEdit, gui.QComboBox,
                     gui.QTableWidget, gui.QTabBar)) and c.isVisible() and c.isEnabled() and c.focusPolicy() & Qt.TabFocus
                     # en un grupo de opciones, Tab llega a la elegida; a las demás se va con las flechas
                     and not (c in w.view_buttons and not c.isChecked())}
        barra.setFocus()
        pasados, orden = set(), []
        for _ in range(120):
            c = w.focusWidget()
            if c in pasados and c is barra:
                break
            pasados.add(c)
            orden.append(c)
            QTest.keyClick(c, Qt.Key_Tab)
        faltan = [c.text() if hasattr(c, "text") else c.objectName() or type(c).__name__ for c in esperados - pasados]
        assert not faltan, (w.tabs.tabText(i), faltan)
        lugar = lambda c: (0 if c in (barra, w.btn_recipes, w.btn_help) else 1 if c is w.btn_side or w.side_panel.isAncestorOf(c)  # noqa: E731
                           else 2 if w.tabs.isAncestorOf(c) else 3)
        assert [lugar(c) for c in orden] == sorted(map(lugar, orden)), (w.tabs.tabText(i), [lugar(c) for c in orden])


def con_separadores(src: Path, dst: Path) -> None:
    """Copia `src` poniendo punto y coma, comillas y saltos de línea dentro de los textos de DESCRIPCION."""
    raw = bytearray(src.read_bytes())
    hdr = cqvd.parse_qvd_header(src)
    fh = next(f for f in hdr.fields if f.name == "DESCRIPCION")
    ini = hdr.symbol_base_offset + fh.offset
    partes = []
    for simbolo in bytes(raw[ini : ini + fh.length]).split(b"\x00")[:-1]:
        tag, texto = simbolo[:1], simbolo[1:]
        if len(texto) > 4 and texto[:3].isascii() and not 0x80 <= texto[3] <= 0xBF:
            texto = b';"\n' + texto[3:]
        partes.append(tag + texto)
    raw[ini : ini + fh.length] = b"\x00".join(partes) + b"\x00"
    dst.write_bytes(bytes(raw))


def test_csv_excel(tmp: Path, chico: Path, grande: Path) -> None:
    import csv
    import gzip
    import io
    import zipfile

    import pyarrow as pa

    raro = tmp / "raro.qvd"
    con_separadores(chico, raro)
    for comp in ("none", "zip", "gzip", "zstd"):
        w = ventana(tmp / comp, raro)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
        w.cmb_csv_sep.setCurrentIndex(w.cmb_csv_sep.findData(";"))
        w.cmb_csv_compression.setCurrentIndex(w.cmb_csv_compression.findData(comp))
        convertir(w)
        res = w.results[0]
        assert res["status"] == "OK" and res["verification"]["mismatches"] == 0, (comp, res.get("status"))
        ruta = Path(res["output_path"])
        if comp == "zip":
            datos = zipfile.ZipFile(ruta).read(zipfile.ZipFile(ruta).namelist()[0])
        elif comp == "gzip":
            datos = gzip.decompress(ruta.read_bytes())
        elif comp == "zstd":
            datos = pa.CompressedInputStream(str(ruta), "zstd").read()
        else:
            datos = ruta.read_bytes()
        assert datos.startswith(cqvd.UTF8_BOM), (comp, datos[:8])
        filas = list(csv.reader(io.StringIO(datos.decode("utf-8-sig"), newline=""), delimiter=";"))
        assert filas[0][0] == "COD_PRODUCTO" and len(filas) == FILAS + 1, (comp, filas[0][:2], len(filas))
        assert {len(f) for f in filas} == {7}, (comp, {len(f) for f in filas})
        assert any(f[1].startswith(';"\n') for f in filas[1:]), comp


def a_csv(w, sep: str = ";") -> None:
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w._select_csv_sep(sep)


def revisado(w) -> None:
    esperar(lambda: w._delim_state()[0] != "pendiente" and w._scan_worker is None)


def test_separador_en_los_datos(tmp: Path, chico: Path, grande: Path) -> None:
    raro = tmp / "raro.qvd"
    con_separadores(chico, raro)
    # Parquet no revisa nada; al pasar a CSV se revisa en segundo plano.
    w = ventana(tmp / "a", raro)
    w.tabs.setCurrentIndex(gui.CONVERT)
    app.processEvents()
    assert w._scan_worker is None and not w.w_csv_check.isVisibleTo(w)
    a_csv(w)
    revisado(w)
    texto = w.lbl_sep_check.text()
    assert "«;» aparece dentro de 429 textos distintos de DESCRIPCION" in texto, texto
    assert "saltos de línea en DESCRIPCION" in texto, texto
    assert w.btn_use_sep.isVisibleTo(w) and w.btn_use_sep.text() == "Usar TAB", w.btn_use_sep.text()
    # Cambiar de separador no vuelve a leer el archivo.
    w._select_csv_sep("~")
    app.processEvents()
    assert w._scan_worker is None and w.lbl_sep_check.text().startswith("✓ «~» no aparece"), w.lbl_sep_check.text()
    w._select_csv_sep(";")
    w.btn_use_sep.click()
    assert w._resolve_selected_csv_sep() == "\t" and w.lbl_sep_check.text().startswith("✓ TAB"), w.lbl_sep_check.text()
    w.close()

    # Al convertir con un separador que aparece, pregunta; "Usar" convierte con el sugerido.
    w = ventana(tmp / "b", raro)
    a_csv(w)
    revisado(w)
    respuesta_sep[0] = "use"
    try:
        convertir(w)
    finally:
        respuesta_sep[0] = "continue"
    assert len(preguntas_sep) == 1 and preguntas_sep[0][2] == "\t", preguntas_sep
    salida = Path(w.results[0]["output_path"])
    assert salida.read_bytes()[3:].split(b"\n")[0].count(b"\t") == 6, salida.read_bytes()[:80]
    # Con un separador libre no pregunta.
    w._select_csv_sep("~")
    w.chk_skip_existing.setChecked(False)
    w._ask_existing_outputs = lambda _r: "replace"
    preguntas_sep.clear()
    convertir(w)
    assert not preguntas_sep and w.results[0]["status"] == "OK", preguntas_sep
    # Cancelar en la pregunta no convierte.
    w._select_csv_sep(";")
    respuesta_sep[0] = "cancel"
    try:
        w.start_batch(inspect_only=False)
    finally:
        respuesta_sep[0] = "continue"
    assert w._worker is None and len(preguntas_sep) == 1
    w.close()

    # Si la revisión no terminó, lo dice antes de convertir.
    w = ventana(tmp / "c", raro)
    a_csv(w)
    respuesta_sep[0] = "cancel"
    try:
        w.start_batch(inspect_only=False)
    finally:
        respuesta_sep[0] = "continue"
    assert w._worker is None and "no terminó" in preguntas_sep[0][0], preguntas_sep
    revisado(w)
    w.close()


def test_separador_revision_detener_y_cerrar(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, grande)
    a_csv(w)
    w.tabs.setCurrentIndex(gui.CONVERT)
    esperar(lambda: w._scan_worker is not None and w._delim_progress is not None)
    assert w.btn_scan_ctl.isVisibleTo(w) and w.btn_scan_ctl.text() == "Detener revisión"
    w.btn_scan_ctl.click()
    esperar(lambda: w._scan_worker is None)
    assert w._delim_state()[0] == "pendiente" and "detenida" in w.lbl_sep_check.text(), w.lbl_sep_check.text()
    assert w.btn_scan_ctl.text() == "Revisar"
    # Cerrar con la revisión en curso: la detiene y cierra cuando el hilo terminó.
    w.btn_scan_ctl.click()
    esperar(lambda: w._scan_worker is not None)
    w.close()
    esperar(lambda: not w.isVisible() and w._scan_worker is None, 30)


def test_guia_desde_la_ayuda(tmp: Path, chico: Path, grande: Path) -> None:
    from PyQt5.QtGui import QDesktopServices

    abiertas = []
    original = QDesktopServices.openUrl
    QDesktopServices.openUrl = staticmethod(lambda url: abiertas.append(url.toLocalFile()) or True)
    try:
        assert gui._guide_path() is not None, "la guía tiene que estar junto al programa"
        ayuda = gui.HelpDialog()
        ayuda.btn_guide.click()
        assert len(abiertas) == 1 and abiertas[0].endswith(gui.GUIDE_NAME), abiertas
        ayuda.close()
        # Sin guía al lado, el botón no aparece.
        guardada, gui._guide_path = gui._guide_path, lambda: None
        try:
            assert not hasattr(gui.HelpDialog(), "btn_guide")
        finally:
            gui._guide_path = guardada
    finally:
        QDesktopServices.openUrl = original


def zip_portable(tmp: Path, version: str, con_guia: bool = True) -> Path:
    import zipfile

    destino = tmp / f"ConversorQVD-{version}-portable-win64.zip"
    with zipfile.ZipFile(destino, "w") as z:
        z.writestr("ConversorQVD/ConversorQVD.exe", "exe " + version)
        z.writestr("ConversorQVD/_internal/base_library.zip", "lib")
        if con_guia:
            z.writestr(f"ConversorQVD/{gui.GUIDE_NAME}", "guia")
    return destino


def info_local(zip_path: Path, version: str, sha: str = "") -> "gui.actualizacion.ReleaseInfo":
    import hashlib

    act = gui.actualizacion
    return act.release_from_json({
        "tag_name": f"v{version}", "html_url": "https://example.invalid/release", "body": "- **Novedad** de prueba",
        "assets": [{
            "name": zip_path.name, "browser_download_url": zip_path.as_uri(), "size": zip_path.stat().st_size,
            "digest": "sha256:" + (sha or hashlib.sha256(zip_path.read_bytes()).hexdigest()),
        }],
    })


def test_actualizacion_motor(tmp: Path, chico: Path, grande: Path) -> None:
    import threading

    act = gui.actualizacion
    assert act.parse_version("v0.10.2") == (0, 10, 2) and act.is_newer("0.10.0", "0.9.9") and not act.is_newer("v0.3.1", "0.3.1")
    for malo, motivo in (({"tag_name": "v1.0.0", "assets": []}, "no tiene el ZIP"),
                         ({"tag_name": "v1.0.0", "assets": [{"name": "ConversorQVD-1.0.0-portable-win64.zip",
                                                             "browser_download_url": "x"}]}, "SHA-256")):
        try:
            act.release_from_json(malo)
            raise AssertionError("tenía que fallar")
        except act.UpdateError as exc:
            assert motivo in str(exc), exc
    zp = zip_portable(tmp, "9.0.0")
    avance = []
    assert act.download_asset(info_local(zp, "9.0.0"), tmp / "bajado.zip", progress=lambda d, t: avance.append((d, t)))
    assert (tmp / "bajado.zip").read_bytes() == zp.read_bytes() and avance[-1][0] == zp.stat().st_size
    carpeta = act.prepare_update(tmp / "bajado.zip", tmp / "trabajo")
    assert (carpeta / "ConversorQVD.exe").read_text() == "exe 9.0.0" and (carpeta / gui.GUIDE_NAME).exists()
    # SHA distinto: no deja nada descargado.
    try:
        act.download_asset(info_local(zp, "9.0.0", sha="0" * 64), tmp / "malo.zip")
        raise AssertionError("tenía que fallar")
    except act.UpdateError as exc:
        assert "SHA-256" in str(exc) and not (tmp / "malo.zip").exists() and not (tmp / "malo.zip.part").exists()
    cancelar = threading.Event()
    cancelar.set()
    assert act.download_asset(info_local(zp, "9.0.0"), tmp / "cancelado.zip", cancel_event=cancelar) is False
    # Un ZIP sin la guía no se instala.
    (tmp / "sg").mkdir()
    sin_guia = zip_portable(tmp / "sg", "9.0.0", con_guia=False)
    try:
        act.prepare_update(sin_guia, tmp / "trabajo2")
        raise AssertionError("tenía que fallar")
    except act.UpdateError as exc:
        assert gui.GUIDE_NAME in str(exc), exc


def test_actualizacion_red_lenta(tmp: Path, chico: Path, grande: Path) -> None:
    """Una red que retiene o corta el archivo no hace fallar la descarga, y cancelar no espera a la red."""
    import hashlib
    import http.server
    import threading

    act = gui.actualizacion
    datos = os.urandom(600_000)
    pedidos: list[str] = []
    liberar = threading.Event()

    class Servidor(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def do_GET(self) -> None:
            pedidos.append(self.path)
            intento = pedidos.count(self.path)
            if self.path == "/404":
                self.send_error(404)
                return
            if self.path == "/muda":
                liberar.wait(20)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            if self.path == "/siempre" or (self.path == "/corta" and intento == 1):
                self.wfile.write(datos[:200_000])  # se corta a la mitad
                return
            self.wfile.write(datos[:200_000])
            self.wfile.flush()
            if self.path == "/retiene":
                time.sleep(1.2)
            self.wfile.write(datos[200_000:])

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Servidor)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def info(ruta: str):
        return act.ReleaseInfo("9.0.0", "", "", "x.zip", f"http://127.0.0.1:{srv.server_port}{ruta}", len(datos),
                               hashlib.sha256(datos).hexdigest())

    guardado = act.WAIT_NOTICE_SECONDS, act.RETRY_SECONDS, act.urllib.request.proxy_bypass
    act.WAIT_NOTICE_SECONDS, act.RETRY_SECONDS = 0.4, 0.05
    act.urllib.request.proxy_bypass = lambda *_a, **_k: True  # el proxy de la red atraparía 127.0.0.1
    try:
        for ruta, texto, veces in (("/retiene", "Esperando a que la red", 1), ("/corta", "Intento 2 de 3", 2)):
            avisos: list[str] = []
            assert act.download_asset(info(ruta), tmp / "x.zip", status=avisos.append)
            assert (tmp / "x.zip").read_bytes() == datos and len(avisos) == 1 and texto in avisos[0], (ruta, avisos)
            assert pedidos.count(ruta) == veces
        for ruta, veces in (("/siempre", 3), ("/404", 1)):
            try:
                act.download_asset(info(ruta), tmp / "y.zip")
                raise AssertionError("tenía que fallar")
            except act.UpdateError as exc:
                assert "Se cortó la descarga" in str(exc) and pedidos.count(ruta) == veces, (ruta, exc, pedidos)
            assert not list(tmp.glob("y.zip*"))
        # Un silencio más largo que el máximo también cuenta como corte.
        try:
            act.download_asset(info("/muda"), tmp / "y.zip", timeout=0.3, attempts=2)
            raise AssertionError("tenía que fallar")
        except act.UpdateError:
            assert pedidos.count("/muda") == 2
        # Cancelar desde la ventana mientras la red no contesta.
        w = ventana(tmp / "s")
        obrero = gui.UpdateDownloadWorker(info("/muda"))
        t0, etiquetas = time.time(), []

        def cancelar(texto: str) -> None:
            dlg = next(d for d in app.topLevelWidgets() if isinstance(d, gui.QProgressDialog) and d.isVisible())
            app.processEvents()
            etiquetas.append(dlg.labelText())
            dlg.findChild(gui.QPushButton).click()

        obrero.status.connect(cancelar)
        assert w._run_with_progress(w, obrero, "Descargando…", obrero.finished_download) is None
        assert time.time() - t0 < 3 and texto and "Algunas redes lo revisan antes" in etiquetas[0], etiquetas
    finally:
        act.WAIT_NOTICE_SECONDS, act.RETRY_SECONDS, act.urllib.request.proxy_bypass = guardado
        liberar.set()
        srv.shutdown()


def test_actualizacion_conserva_anterior(tmp: Path, chico: Path, grande: Path) -> None:
    """Corre el reemplazo real sobre carpetas de prueba: instala la nueva, deja la anterior al lado y no toca lo ajeno."""
    import ctypes
    from ctypes import wintypes

    act = gui.actualizacion
    app_dir, anterior = tmp / "Mi programa", tmp / "Mi programa.anterior"
    app_dir.mkdir()
    (app_dir / "propio.txt").write_text("mío")
    (app_dir / "Mis salidas").mkdir()
    (app_dir / "Mis salidas" / "datos.parquet").write_text("datos")
    anterior.mkdir()
    (anterior / "rescatado.txt").write_text("de otra actualización")
    trabajo = tmp / "trabajo"
    trabajo.mkdir()
    previo = None
    for version in ("8.0.0", "9.0.0"):
        nueva = act.prepare_update(zip_portable(tmp, version), trabajo)
        act.launch_updater(app_dir, nueva, version, 0x7FFFFFFC, trabajo, relaunch=False).wait(60)
        r = json.loads(act.RESULT_FILE.read_text(encoding="utf-8-sig"))
        assert r["status"] == "ok" and Path(r["detail"]) == anterior, r
        assert (app_dir / "ConversorQVD.exe").read_text() == f"exe {version}"
        if previo is None:
            assert [p.name for p in anterior.iterdir()] == ["rescatado.txt"], "no había programa que copiar"
        else:
            assert (anterior / "ConversorQVD.exe").read_text() == f"exe {previo}" and not (anterior / "propio.txt").exists()
        assert (app_dir / "propio.txt").read_text() == "mío" and (app_dir / "Mis salidas" / "datos.parquet").exists()
        assert (anterior / "rescatado.txt").exists(), "lo ajeno que había en la copia tampoco se borra"
        assert not (tmp / "Mi programa.respaldo").exists()
        previo = version
    # Ofrece recuperar lo que una actualización vieja dejó solo en la copia, sin pisar lo que ya está.
    (anterior / "propio.txt").write_text("viejo")
    preguntas, original = [], gui.QMessageBox.question
    try:
        gui.QMessageBox.question = staticmethod(lambda *a, **k: preguntas.append(a[2]) or respuesta)
        mensajes.clear()
        respuesta = QMessageBox.No
        gui._show_update_result(None, r)
        assert str(anterior) in mensajes[-1][1] and (anterior / "rescatado.txt").exists(), mensajes
        assert "rescatado.txt" in preguntas[0] and "propio.txt" not in preguntas[0], preguntas
        respuesta = QMessageBox.Yes
        gui._show_update_result(None, r)
        assert (app_dir / "rescatado.txt").exists() and (app_dir / "propio.txt").read_text() == "mío"
        gui._show_update_result(None, r)
        assert len(preguntas) == 2, "sin nada para recuperar no pregunta"
    finally:
        gui.QMessageBox.question = original
    # Si no se puede instalar, vuelve a la que estaba.
    act.launch_updater(app_dir, tmp / "no existe", "10.0.0", 0x7FFFFFFC, trabajo, relaunch=False).wait(60)
    r = json.loads(act.RESULT_FILE.read_text(encoding="utf-8-sig"))
    assert r["status"] == "error" and (app_dir / "ConversorQVD.exe").read_text() == "exe 9.0.0", r
    assert (anterior / "ConversorQVD.exe").read_text() == "exe 8.0.0", "si no empezó, la copia anterior sigue"
    # Falla a mitad de camino, por un archivo en uso: restaura lo que ya había cambiado.
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateFileW.restype, k32.CloseHandle.argtypes = wintypes.HANDLE, [wintypes.HANDLE]
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    for donde, comparte, dice in (("nueva", 0, "Se restauró"), ("programa", 1, "Se restauró")):
        nueva = act.prepare_update(zip_portable(tmp, "11.0.0"), trabajo)
        ruta = (nueva if donde == "nueva" else app_dir) / gui.GUIDE_NAME
        ruta.write_text(f"otra guía, de {donde}")
        bloqueo = k32.CreateFileW(str(ruta), 0x80000000, comparte, None, 3, 0, None)
        try:
            act.launch_updater(app_dir, nueva, "11.0.0", 0x7FFFFFFC, trabajo, relaunch=False).wait(60)
        finally:
            k32.CloseHandle(bloqueo)
        r = json.loads(act.RESULT_FILE.read_text(encoding="utf-8-sig"))
        assert r["status"] == "error" and dice in r["detail"], (donde, r)
        assert (app_dir / "ConversorQVD.exe").read_text() == "exe 9.0.0" and (app_dir / "propio.txt").exists(), donde


def test_fechas_fuera_de_rango(tmp: Path, chico: Path, grande: Path) -> None:
    """Una fecha que no se puede representar queda vacía y se avisa; antes frenaba el archivo entero."""
    import datetime

    import calidad
    import pyarrow.parquet as pq

    tope = 2958465  # 31/12/9999
    casos = {
        "DATE": [45000, tope, tope + 1, 99_999_999, -693_593, -693_594, tope + 1],
        "TIMESTAMP": [45000.5, tope + 0.5, tope + 1.0, 1e12, -693_593.0, -693_594.0, tope + 1.0],
        "DUAL": [(45000, "a"), (tope, "b"), (tope + 1, "c"), (99_999_999, "d"), (-693_593, "e"), (-693_594, "f"), (tope + 1, "c")],
    }
    for caso, valores in casos.items():
        q = crear_qvd(tmp / f"{caso}.qvd", {"F": ("DATE" if caso == "DUAL" else caso, valores), "N": ("INTEGER", list(range(7)))})
        for fmt in ("parquet", "csv"):
            r = procesar(q, tmp / caso, fmt, verify_full=True, save_receipt=True)
            assert r["status"] == "OK" and r["bad_dates"] == {"F": 4} and r["verification"]["status"] == "OK", (caso, fmt, r)
            assert json.loads(Path(r["receipt_path"]).read_text(encoding="utf-8"))["fechas_fuera_de_rango"] == {"F": 4}
        leido = pq.read_table(tmp / caso / f"{caso}.parquet")["F"].to_pylist()
        assert [v is None for v in leido] == [False, False, True, True, False, True, True], (caso, leido)
        assert leido[1].year == 9999 and leido[4].year == 1
        st = gui.analisis.compute_field_stats(q)[0]
        assert (st.nulls, st.distinct, st.bad_dates, st.notice) == (4, 3, 4, "Fechas fuera de rango") and st.maximum.year == 9999, st
        tabla = consultas.make_tables([q])
        vista = consultas.preview(tabla, f"SELECT count(F), count(*) FROM {consultas.ident(tabla[0].name)}", 5)
        assert vista.rows == [(3, 7)] and any("fuera de rango" in n and "F" in n for n in vista.notices), vista
        vacias = filtros.RowFilter((filtros.Condition("F", "empty"),))
        assert procesar(q, tmp / f"{caso}_f", row_filter=vacias)["no_of_records"] == 4
        assert calidad.check_file(q, [calidad.Rule("F", calidad.NOT_EMPTY)]).results[0].failed == 4
    assert gui._has_warning({"bad_dates": {"F": 4}}) and "F (4)" in gui.cqvd.describe_bad_dates({"F": 4})
    # Todas fuera de rango: el campo queda vacío.
    q = crear_qvd(tmp / "todas.qvd", {"F": ("DATE", [tope + 1, tope + 2]), "N": ("INTEGER", [1, 2])})
    assert procesar(q, tmp / "t")["status"] == "OK" and gui.analisis.compute_field_stats(q)[0].nulls == 2
    # La ventana lo cuenta en Resultados.
    w = ventana(tmp / "v", tmp / "DATE.qvd")
    convertir(w)
    assert "avisos" in w.lbl_header_badge.text().lower(), w.lbl_header_badge.text()


def test_ocultar_valores_de_errores(tmp: Path, chico: Path, grande: Path) -> None:
    """El registro sin valores no deja ver datos ni la consulta en ningún error, y sigue diciendo de qué archivo es."""
    import registro

    for texto in (
        "QueryError: Could not convert string value 'PEREZ' to DOUBLE",
        "[ERROR] VENTAS_2025.qvd: DuckDB no pudo resolver la consulta: Could not convert string 'O''PEREZ' to INT32",
        "Detalle técnico: OutOfRangeException: Type INT64 with value 98765432100 can't be cast",
        "duckdb.duckdb.ConversionException: Conversion Error: PEREZ\n\nLINE 1: SELECT 'PEREZ', 98765432100 FROM T\n               ^".replace(": PEREZ", ": 'PEREZ'"),
        "[ERROR] VENTAS_2025.qvd: el valor «9» no es una fecha",
    ):
        oculto = registro.hide_values(texto)
        assert "PEREZ" not in oculto and "98765432100" not in oculto and "«9»" not in oculto and registro.HIDDEN in oculto, oculto
        assert ("VENTAS_2025.qvd" in texto) == ("VENTAS_2025.qvd" in oculto), oculto
    igual = "VENTAS_2025.qvd: 1.200 filas en 3,5 s"
    assert registro.hide_values(igual) == igual


def test_filtros_textos_y_listas(tmp: Path, chico: Path, grande: Path) -> None:
    F, C = filtros.RowFilter, filtros.Condition
    q = crear_qvd(tmp / "n.qvd", {"N": ("REAL", [1.0, 1.5, 2.5, 5.0]), "F": ("DATE", [45000, 45001, 45002, 45003])})
    for lista, espera in (("1,5; 2,5", [1.5, 2.5]), ("1, 5", [1.0, 5.0]), ("1,5", [1.5]), ("1,2,5", [1.0, 2.0, 5.0]), ("1,5\n2,5", [1.5, 2.5])):
        assert filtros._numbers_in_list(lista) == espera, lista
    for campo, op, valor, dice in (("N", "in", "1,5, 2,5", "punto y coma"), ("N", "gt", "", "Falta el número"),
                                   ("F", "gt", "31/13/2024", "no es una fecha")):
        try:
            procesar(q, tmp / "s", row_filter=F((C(campo, op, valor),)))
        except filtros.FilterError as exc:
            assert dice in str(exc), (valor, exc)
        else:
            raise AssertionError(f"tenía que fallar: {valor}")
    r = procesar(q, tmp / "s", row_filter=F((C("N", "gt", "2"), C("F", "gt", "01/01/2000"))))
    assert r["row_filter"]["description"][:2] == ["1. N es mayor que 2", "2. F es posterior a 01/01/2000"], r["row_filter"]


def test_limpieza_no_pierde_texto(tmp: Path, chico: Path, grande: Path) -> None:
    import limpieza

    limpio = cqvd.clean_html_text
    assert limpio("si a < b y c > d fin") == "si a < b y c > d fin" and limpio("1<2 y 3>2") == "1<2 y 3>2"
    assert limpio("<p class='x'>Hola</p><br/><!-- no --><o:p>fin</o:p>") == "Hola\n\nfin"
    n = lambda t: limpieza.to_number(t, "numero_coma")
    assert n("10000000000000000000000") is None and n("1234567890123456") is None
    assert n("100000000000000") == 1e14 and n("1500,000000000000000000") == 1500 and n("0,000000000000000005") == 5e-18


def test_corrector_no_cambia_el_resultado(tmp: Path, chico: Path, grande: Path) -> None:
    q = crear_qvd(tmp / "T1.qvd", {"N": ("INTEGER", [1, 2, 3]), "T": ("ASCII", ["xxa", "b", "c"])})
    tablas = consultas.make_tables([q])
    revisor = consultas.corrector.Checker(tablas, consultas.ident)
    try:
        def fijo(sql: str) -> str:
            return revisor.check(sql).fixed
        sql = fijo("SELECT charindex(concat('a', ''), T) AS P FROM T1 WHERE N = 1")
        assert "instr(T, concat('a', ''))" in sql and consultas.preview(tablas, sql, 5).rows == [(3,)], sql
        assert fijo("SELECT charindex('a', T, 2) FROM T1") == ""
        p = revisor.check("SELECT to_char(N, 'YYYY') FROM T1")
        assert p.fixed == "" and "strftime" in p.message, p
        assert fijo("SELECT TOP 5  'a   b' AS X FROM T1") == "SELECT 'a   b' AS X FROM T1\nLIMIT 5"
        assert revisor.check("SELECT * FROM T1 WHERE struct_pack(a := NULL) IS NOT NULL") is None
        assert "IS NULL" in fijo("SELECT * FROM T1 WHERE T = NULL")
    finally:
        revisor.close()
    for fin in ("", ";", " ; -- comentario", "; /* fin */ ;", " -- comentario", "\n-- a;b\n"):
        assert consultas.count(tablas, "SELECT * FROM T1 WHERE T <> ';'" + fin) == 3, repr(fin)


def test_verificar_csv_grande(tmp: Path, chico: Path, grande: Path) -> None:
    """Un CSV de más de 200.000 filas se cuenta entero, y la muestra mira también el centro y el final."""
    import csv
    import io

    rnd = random.Random(7)
    for _ in range(300):  # el contador rápido coincide con el lector común, corte donde corte cada bloque
        filas = [[rnd.choice(["", "a", 'x"y', "l\nm", '"', "\r\n", "ñ;", '""\n'])] * 2 for _ in range(rnd.randint(1, 12))]
        texto = io.StringIO()
        csv.writer(texto, delimiter=";", lineterminator="\n").writerows(filas)
        crudo = texto.getvalue().encode()[: -1 if rnd.random() < 0.3 else None]
        quiere = sorted(rnd.sample(range(len(filas)), rnd.randint(1, len(filas))))
        total, hallado = cqvd._scan_csv_rows(io.BytesIO(crudo), quiere, block_size=rnd.randint(1, 9))
        assert total == len(filas) and sorted(hallado) == quiere, (filas, total)
        for k in quiere:
            assert next(csv.reader(io.StringIO(hallado[k].decode(), newline=""), delimiter=";")) == filas[k], (k, filas)

    n = 200_500
    q = crear_qvd(tmp / "g.qvd", {"N": ("INTEGER", list(range(n))), "T": ("ASCII", ["a\nb", 'c"d'] * (n // 2)),
                                  "R": ("REAL", [float("inf"), float("-inf"), 1.5, None] * (n // 4))})
    for comp in ("none", "gzip", "zip", "zstd"):
        r = procesar(q, tmp / comp, "csv", comp)
        v = r["verification"]
        assert r["status"] == "OK" and v["output_rows"] == n and v["checked_rows"] == 1000, (comp, r["status"], v)
    with cqvd.QvdReader(q) as lector_qvd:
        def verificar(contenido: bytes) -> dict:
            (tmp / "malo.csv").write_bytes(contenido)
            return cqvd.verify_csv_vs_qvd(lector_qvd.header, lector_qvd.mm, lector_qvd.columns, tmp / "malo.csv", ";", "none", "")
        bueno = (tmp / "none" / "g.csv").read_bytes()
        assert verificar(bueno)["status"] == "OK"
        fin = f"\n{n - 1};".encode()
        assert fin in bueno and verificar(bueno.replace(fin, b"\n7;"))["mismatches"] == 1, "mira el final"
        try:
            verificar(bueno[: len(bueno) // 2])
        except AssertionError as exc:
            assert "Cantidad de filas" in str(exc), exc
        else:
            raise AssertionError("un CSV cortado no puede verificar bien")


def test_base_tolera_temporal_en_uso(tmp: Path, chico: Path, grande: Path) -> None:
    """No poder borrar un archivo temporal no descarta la base. Si la base no se guarda, ninguna tabla dice estar en ella."""
    import base_duckdb

    q = crear_qvd(tmp / "x.qvd", {"N": ("INTEGER", [1, 2, 3])})
    original = Path.unlink

    def en_uso(self, missing_ok=False):
        if self.suffix == ".parquet":
            raise PermissionError(13, "en uso")
        return original(self, missing_ok=missing_ok)

    def armar(nombre: str, falla: bool) -> list[dict]:
        convertir_uno = lambda i, work: {"status": "ERROR", "error": "x"} if i and falla else procesar(q, work, save_receipt=False)
        return base_duckdb.build(tmp / nombre, ["A", "B"], convertir_uno, lambda *_a: None, lambda: False)

    Path.unlink = en_uso
    try:
        assert [r["status"] for r in armar("si.duckdb", False)] == ["OK", "OK"]
    finally:
        Path.unlink = original
    assert (tmp / "si.duckdb").exists() and sorted(p.name for p in tmp.iterdir()) == ["si.duckdb", "x.qvd"], list(tmp.iterdir())
    r = armar("no.duckdb", True)
    assert r[0]["status"] == base_duckdb.NOT_SAVED and "database_table" not in r[0] and not (tmp / "no.duckdb").exists(), r


def test_informes_sin_formulas(tmp: Path, chico: Path, grande: Path) -> None:
    """En el CSV de estadísticas, un texto que Excel tomaría como fórmula lleva un apóstrofo. Los números no cambian."""
    q = crear_qvd(tmp / "f.qvd", {"=T": ("ASCII", ["=1+1", "=1+1", "b"]), "N": ("INTEGER", [-1, -1, 3])})
    st = analisis.compute_field_stats(q)
    analisis.export_stats_csv(st, tmp / "s.csv")
    texto = (tmp / "s.csv").read_text(encoding="utf-8-sig")
    assert "\n'=T;" in texto and ";'=1+1;" in texto and ";-1;" in texto and st[0].top_value == "=1+1", texto


def test_convertir_sin_contradicciones(tmp: Path, chico: Path, grande: Path) -> None:
    """Lo que dicen la lista, las tarjetas, el pie y el botón de Convertir coincide con lo que se va a escribir."""
    F, C = filtros.RowFilter, filtros.Condition
    w = ventana(tmp / "sal", *tienda(tmp)[:3])
    page = w.convert_page
    listo = lambda: esperar(lambda: w._worker is None and w._detect_worker is None and w._estimate_worker is None
                            and w._tally_worker is None and not w._estimate_timer.isActive())
    marcas = lambda i: [t for t, _c in w.tbl_files.item(i, 1).data(gui.FILE_ROLE)[2]]
    w.items[0].row_filter = F((C("NRO", "lt", "-5"),))
    w.items[1].included = False
    w.tabs.setCurrentIndex(gui.CONVERT)
    w._refresh_files_table()
    listo()
    assert w.lbl_stage.text() == "Se va a escribir 1 archivo Parquet." and w.btn_convert.isEnabled(), w.lbl_stage.text()
    # Un filtro que no deja filas y nada más: no hay qué convertir.
    w.tbl_files.item(2, 0).setCheckState(Qt.Unchecked)
    listo()
    assert not w.items[2].included
    assert "no hay nada para convertir" in w.lbl_stage.text() and not w.btn_convert.isEnabled(), w.lbl_stage.text()
    # Originales: también usa los marcados, y sin ninguno no hay qué convertir.
    assert marcas(1) == ["Fuera del lote"]
    page.cards["originals"].check.click()
    page.cards["files"].check.click()
    listo()
    assert page.selected() == ("originals",) and marcas(1) == ["Fuera del lote"], marcas(1)
    assert not w.side_panel.isHidden(), "la lista queda a la vista para elegir"
    w.tbl_files.item(0, 0).setCheckState(Qt.Unchecked)
    listo()
    assert "Ninguno marcado" in page.cards["originals"].lbl_count.text() and not w.btn_convert.isEnabled()
    for f in (0, 2):
        w.tbl_files.item(f, 0).setCheckState(Qt.Checked)
    listo()
    assert page.cards["originals"].lbl_count.text() == "2 archivos · 5.200 filas · Sin cambios", page.cards["originals"].lbl_count.text()
    assert "Archivos procesados no está tildado" in w.lbl_note.text(), w.lbl_note.text()
    # «Ir a Convertir» no cambia lo tildado.
    w.tabs.setCurrentIndex(gui.FILES)
    w.btn_next.click()
    assert w.tabs.currentIndex() == gui.CONVERT and page.selected() == ("originals",)
    # Con un separador que no sirve, el botón no se puede usar.
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w.cmb_csv_sep.setCurrentIndex(w.cmb_csv_sep.findData("__custom__"))
    w.txt_csv_sep_custom.setText("ab")
    assert not w.btn_convert.isEnabled() and "separador" in w.lbl_stage.text(), w.lbl_stage.text()
    w.txt_csv_sep_custom.setText("#")
    assert w.btn_convert.isEnabled() and "Se van a escribir 2 archivos CSV" in w.lbl_stage.text(), w.lbl_stage.text()


def test_buscador_y_limpieza(tmp: Path, chico: Path, grande: Path) -> None:
    """Un campo que el buscador oculta deja de estar elegido en Limpieza. Y el filtro se describe según el tipo."""
    w = ventana(tmp / "sal", *tienda(tmp)[:1])
    w.tabs.setCurrentIndex(gui.PREPARE)
    w.tbl_files.selectRow(0)
    w.fields_stack.setCurrentIndex(gui.CLEAN_VIEW)
    w._load_clean_panel()
    esperar(lambda: w._sample_worker is None and w.clean_panel._rows)
    p = w.clean_panel
    p.table.selectRow(0)
    nombre = p.lbl_name.text()
    assert p.page.isEnabled() and nombre == p._rows[0].name
    w.txt_field_filter.setText("zzz")
    assert not p.page.isEnabled() and p.lbl_name.text() == "Limpieza"
    w.txt_field_filter.setText("")
    assert p.page.isEnabled() and p.lbl_name.text() == nombre
    w.items[0].row_filter = filtros.RowFilter((filtros.Condition("NRO", "gt", "5"),))
    w.fields_stack.setCurrentIndex(gui.OUTPUT_VIEW)
    w._show_output_summary()
    assert "NRO es mayor que 5" in w.lbl_out_filter.text(), w.lbl_out_filter.text()


def test_porcentaje_sobre_filas_con_dato(tmp: Path, chico: Path, grande: Path) -> None:
    """La tabla, los gráficos y los informes calculan el porcentaje del más frecuente sobre las mismas filas."""
    import ventanas_datos

    q = crear_qvd(tmp / "v.qvd", {"V": ("INTEGER", [3] * 8 + [2] * 2 + [None] * 90), "N": ("INTEGER", [7] * 50 + list(range(50)))})
    st = analisis.compute_field_stats(q)
    v, n = st
    assert (v.top_pct, v.used, v.used_note) == (80.0, 10, "Sobre 10 filas con dato; 90 vacías (90,0\u00a0%)") and n.used_note == ""
    texto, ayuda = gui._stats_cells(v)[-1]
    assert texto == "80,0 % · 3" and v.used_note in ayuda, (texto, ayuda)
    analisis.export_stats_csv(st, tmp / "s.csv")
    assert ";3;8;80\n" in (tmp / "s.csv").read_text(encoding="utf-8-sig").replace("\r", "")
    analisis.export_stats_html(st, tmp / "s.html", "v")
    assert "80,0 %" in (h := (tmp / "s.html").read_text(encoding="utf-8")) and v.used_note in h
    ventana_graficos = ventanas_datos.FieldExplorer(None, "v", st, "V")
    assert v.used_note in ventana_graficos.lbl_top.text()
    ventana_graficos._show_field(1)
    assert ventana_graficos.lbl_top.text() == "Valores más frecuentes"
    vacio = analisis.compute_field_stats(crear_qvd(tmp / "z.qvd", {"V": ("INTEGER", [None, None]), "N": ("INTEGER", [1, 2])}))[0]
    assert vacio.top_pct == 0 and vacio.used_note == ""


def test_calidad_filas_y_motivos(tmp: Path, chico: Path, grande: Path) -> None:
    """Cada regla guarda qué filas no la cumplen; «hoy» vale solo en fechas y una regla mal escrita nunca «cumple»."""
    import calidad

    fechas = [45000, 47000, None, 45001]
    q = crear_qvd(tmp / "c.qvd", {
        "N": ("INTEGER", [1, None, -3, 5]), "T": ("UNKNOWN", ["hoy", "ñandú", None, ""]), "F": ("DATE", fechas),
        "V": ("INTEGER", [None] * 4),
    })
    R = calidad.Rule
    casos = [
        (R("N", "between", "0", "3"), [2, 3], ["Menor que 0", "Mayor que 3"]), (R("T", "eq", "hoy"), [1], ["Distinto de hoy"]),
        (R("T", "not_empty"), [2, 3], ["Está vacío"] * 2), (R("T", "max_length", "3"), [1], ["Tiene 5 caracteres"]),
        (R("F", "between", "01/01/2000", "hoy"), [1], ["Posterior a hoy"]), (R("V", "not_empty"), [0, 1, 2, 3], ["Está vacío"] * 4),
        (R("V", "ge", "1"), None, []),
    ]
    rep = calidad.check_file(q, [regla for regla, _f, _m in casos])
    for (regla, filas, motivos), res in zip(casos, rep.results):
        assert not res.problem and (None if res.rows is None else res.rows.tolist()) == filas and res.failed == len(filas or ()), (regla, res)
        if filas:
            vista = analisis.preview_rows(q, row_numbers=res.rows, quick=[regla.field])
            valores = vista.columns[vista.names.index(regla.field)]
            assert [calidad.reason(regla, v) for v in valores] == motivos, (regla, valores)
    malas = calidad.check_file(q, [R("V", "ge", "x"), R("V", "max_length", "x"), R("N", "ge", "hoy")]).results
    assert all(r.state == calidad.NOT_CHECKED and r.problem for r in malas), malas
    # Con muchas filas se guardan las primeras, y siguen siendo las correctas al pasar de un bloque a otro.
    antes, analisis._CHUNK_ROWS = analisis._CHUNK_ROWS, 700
    try:
        muchos = crear_qvd(tmp / "m.qvd", {"N": ("INTEGER", [i % 2 for i in range(5000)])})
        res = calidad.check_file(muchos, [R("N", "eq", "1")]).results[0]
    finally:
        analisis._CHUNK_ROWS = antes
    assert res.failed == 2500 and res.rows.tolist() == list(range(0, 2 * calidad.ROWS, 2))


def test_calendario_en_los_campos_de_fecha(tmp: Path, chico: Path, grande: Path) -> None:
    """Escribir y usar el calendario a la vez, en Filtrar y en Calidad; en los demás campos no aparece."""
    from PyQt5.QtCore import QDate
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QTableView

    import calidad
    import ejemplo
    import fechas

    for texto, espero in (
        ("05122024", "05/12/2024"), ("5/3/2024", "05/03/2024"), ("5-3-2024", "05/03/2024"), ("05", "05/"), ("0512", "05/12/"),
        ("05/12/20249", "05/12/2024"), ("2024-12-05", "05/12/2024"), ("2024-12-05 00:00:00", "05/12/2024"), ("", ""), ("//", ""),
    ):
        assert fechas.with_slashes(texto) == espero, (texto, fechas.with_slashes(texto))
    assert fechas.with_slashes("05/12", deleting=True) == "05/12"

    w = ventana(tmp / "s", *ejemplo.create(tmp))
    w.resize(1260, 840)
    w.show()
    w.activateWindow()
    w.tabs.setCurrentIndex(gui.PREPARE)
    w._set_fields_view(gui.FILTER_VIEW)
    p = w.filter_panel
    p.add_condition(filtros.Condition("FECHA", "between", "2025-03-15", ""))
    gui.QApplication.processEvents()
    desde, hasta = p.editor.txt_value, p.editor.txt_value2
    assert desde.text() == "15/03/2025", "siempre se ve como dd/mm/aaaa"
    assert desde.act_calendar.isVisible() and hasta.act_calendar.isVisible() and not desde.calendar_open()
    QTest.mouseClick(desde, Qt.LeftButton)
    c = desde._popup
    assert desde.calendar_open() and c.calendar.selectedDate() == QDate(2025, 3, 15), "un clic lo abre en la fecha escrita"
    assert c.width() == desde.width(), "del ancho del campo"
    assert c.cmb_year.y() < c.cmb_month.y(), "primero el año y después el mes"
    assert c.cmb_month.itemData(0, Qt.TextAlignmentRole) == c.cmb_year.itemData(0, Qt.TextAlignmentRole) == Qt.AlignCenter
    dias = c.calendar.findChild(QTableView)
    assert sum(dias.columnWidth(k) for k in range(dias.model().columnCount())) <= dias.viewport().width() + 1, "entran los siete días"
    assert all(x.focusPolicy() == Qt.NoFocus for x in c.findChildren(gui.QWidget)), "nada del calendario saca el cursor del campo"
    assert not c.btn_moving.isVisibleTo(c), "«hoy» es solo para las reglas"
    pagina = lambda: (c.calendar.yearShown(), c.calendar.monthShown())  # noqa: E731
    for boton, espero in ((c.btn_next, (2025, 4)), (c.btn_prev_year, (2024, 4)), (c.btn_prev, (2024, 3)), (c.btn_next_year, (2025, 3))):
        boton.click()
        assert pagina() == espero == (c.cmb_year.currentData(), c.cmb_month.currentIndex() + 1), (boton.toolTip(), pagina())
    c.cmb_year.setCurrentIndex(c.cmb_year.findData(1999))
    c.cmb_year.activated.emit(0)
    c.cmb_month.setCurrentIndex(11)
    c.cmb_month.activated.emit(11)
    assert pagina() == (1999, 12) and desde.text() == "15/03/2025", "moverse por los meses no cambia la fecha"

    # Se escribe con el calendario abierto: las barras se ponen solas y el mes acompaña.
    desde.selectAll()
    QTest.keyClicks(desde, "05")
    assert desde.text() == "05/" and desde.calendar_open() and c.calendar.selectedDate() == QDate(1999, 12, 5)
    QTest.keyClicks(desde, "02")
    assert desde.text() == "05/02/" and pagina() == (1999, 2)
    QTest.keyClicks(desde, "202")
    assert pagina() == (1999, 2), "con el año a medias no se mueve"
    QTest.keyClicks(desde, "4")
    assert desde.text() == "05/02/2024" and c.calendar.selectedDate() == QDate(2024, 2, 5) and desde.calendar_open()
    assert p._conditions[0].value == "05/02/2024"
    for espero in ("05/02/202", "05/02/20", "05/02/2", "05/02/", "05/02", "05/0"):
        QTest.keyClick(desde, Qt.Key_Backspace)
        assert desde.text() == espero, (desde.text(), espero)
    QTest.keyClicks(desde, "32023")
    assert desde.text() == "05/03/2023" and pagina() == (2023, 3)
    desde.setCursorPosition(1)  # corregir en el medio no desarma el resto
    QTest.keyClick(desde, Qt.Key_Backspace)
    QTest.keyClicks(desde, "1")
    assert desde.text() == "15/03/2023" and c.calendar.selectedDate() == QDate(2023, 3, 15)
    QTest.keyClick(desde, Qt.Key_Down)
    assert desde.text() == "16/03/2023"
    QTest.keyClick(desde, Qt.Key_PageDown)
    assert desde.text() == "16/04/2023" and pagina() == (2023, 4)
    QTest.keyClick(desde, Qt.Key_Escape)
    assert not desde.calendar_open() and desde.text() == "16/04/2023" and w.isVisible()
    QTest.mouseClick(desde, Qt.LeftButton)
    c.calendar.clicked.emit(QDate(1999, 12, 5))
    assert desde.text() == "05/12/1999" and not desde.calendar_open() and p._conditions[0].value == "05/12/1999"

    QTest.keyClick(hasta, Qt.Key_Down, Qt.AltModifier)
    assert hasta.calendar_open() and hasta._popup.calendar.selectedDate() == QDate(1999, 12, 5), "«Hasta» vacío se abre en «Desde»"
    hasta._popup.btn_today.click()
    assert hasta.text() == QDate.currentDate().toString("dd/MM/yyyy") and not hasta.calendar_open()
    QTest.mouseClick(hasta, Qt.LeftButton)
    QTest.mouseClick(p.lbl_status, Qt.LeftButton)
    assert not hasta.calendar_open(), "un clic afuera lo cierra"
    QTest.mouseClick(hasta, Qt.LeftButton)
    w._set_fields_view(gui.FIELDS_VIEW)
    assert not hasta.calendar_open(), "al cambiar de vista se cierra"
    w._set_fields_view(gui.FILTER_VIEW)
    desde.selectAll()
    QTest.keyClicks(desde, "31022024")  # no existe: no rompe y se avisa
    assert desde.text() == "31/02/2024" and "no es una fecha" in p.editor.lbl_problem.text()

    p.add_condition(filtros.Condition("IMPORTE", "gt", "0"))
    importe = p.editor.txt_value
    assert not importe.act_calendar.isVisible() and not importe.calendar_open()
    importe.selectAll()
    QTest.keyClicks(importe, "05122024")
    assert importe.text() == "05122024" and not importe.calendar_open(), "en un número no hay barras ni calendario"

    w.items[0].rules = [calidad.Rule("FECHA", "le", "")]
    w.tabs.setCurrentIndex(gui.EXPLORE)
    w._set_fields_view(gui.QUALITY_VIEW)
    w.quality_panel.select(0)
    valor = w.quality_panel.editor.txt_value
    QTest.keyClicks(valor, "hoy")
    assert valor.text() == "hoy" and w.items[0].rules[0].value == "hoy"
    valor.clear()
    valor.open_calendar()
    valor._popup.btn_moving.click()
    assert valor.text() == "hoy" and w.items[0].rules[0].value == "hoy"
    w.close()


def test_desplegables_de_campos_con_tipo(tmp: Path, chico: Path, grande: Path) -> None:
    """Cada campo muestra su tipo a la izquierda en Filtrar, Calidad y los ejemplos de Consultar."""
    import calidad
    import ejemplo
    import panel_consulta as pc

    w = ventana(tmp / "s", *ejemplo.create(tmp))
    dibujo = lambda icono: icono.pixmap(pc.TYPE_ICON_SIZE).toImage()  # noqa: E731

    def revisar(combo, espero: dict[str, str]) -> None:
        assert combo.count() == len(espero) and combo.iconSize() == pc.TYPE_ICON_SIZE
        for i in range(combo.count()):
            tipo = espero[combo.itemText(i)]
            assert dibujo(combo.itemIcon(i)) == dibujo(pc.type_icon(tipo, combo.devicePixelRatioF())), combo.itemText(i)
            assert pc.TYPE_NAMES[tipo] in combo.itemData(i, Qt.ToolTipRole)

    tipos = w.items[0].load_kinds()
    assert tipos["FECHA"] == "fecha" and tipos["IMPORTE"] == "numero" and tipos["NOTA"] == "texto"
    w.tabs.setCurrentIndex(gui.PREPARE)
    w._set_fields_view(gui.FILTER_VIEW)
    w.filter_panel.add_condition(filtros.Condition("FECHA", "gt", "31/12/2024"))
    editor = w.filter_panel.editor
    revisar(editor.cmb_field, tipos)
    assert editor.cmb_field.currentText() == "FECHA"
    w.items[0].rules = [calidad.Rule("NOTA", "not_empty")]
    w.tabs.setCurrentIndex(gui.EXPLORE)
    w._set_fields_view(gui.QUALITY_VIEW)
    revisar(w.quality_panel.editor.cmb_field, tipos)
    w.tabs.setCurrentWidget(w.query_panel)
    d = pc.PickDialog(w, "Contar", w.query_panel.tables, True, w.query_panel.tables[0].name, "NOTA")
    revisar(d.cmb_field, tipos)
    assert d.field() == "NOTA"
    d.cmb_table.setCurrentIndex(1)
    revisar(d.cmb_field, {c.name: pc.type_kind(c.type) for c in w.query_panel.tables[1].columns})
    d.deleteLater()
    w.close()


def test_consultar_tablas_cerradas(tmp: Path, chico: Path, grande: Path) -> None:
    """Las tablas empiezan cerradas. La búsqueda abre las que hacen falta y, al borrarla, las vuelve a cerrar."""
    import ejemplo

    w = ventana(tmp / "s", *ejemplo.create(tmp))
    p = w.query_panel
    w.tabs.setCurrentWidget(p)
    abiertas = lambda: [p.tree.topLevelItem(i).isExpanded() for i in range(p.tree.topLevelItemCount())]  # noqa: E731
    assert abiertas() == [False, False]
    p.txt_tables.setText("importe")
    assert abiertas()[0]
    p.txt_tables.setText("")
    assert abiertas() == [False, False]
    p.tree.topLevelItem(1).setExpanded(True)
    p.set_tables(list(p.tables))
    assert abiertas() == [False, True], "la que abrió la persona sigue abierta"
    w.close()


def test_calidad_tarjetas_y_buscador(tmp: Path, chico: Path, grande: Path) -> None:
    """Las tarjetas, el buscador y «Solo incidencias» eligen qué reglas se ven, sin perder la que se está editando."""
    import calidad

    w = ventana(tmp / "s", chico)
    w.resize(1260, 840)
    R = calidad.Rule
    w.items[0].rules = [R("ORDEN", "not_empty"), R("ORDEN", "le", "1"), R("COD_PRODUCTO", "le", "0", severity="aviso")]
    w._set_fields_view(gui.QUALITY_VIEW)
    w.btn_check.click()
    esperar(lambda: w._detect_worker is None)
    p = w.quality_panel
    se_ven = lambda: [r for r in range(3) if not p.table.isRowHidden(r)]  # noqa: E731
    assert [p.cards[k].lbl_value.text() for k in ("", "error", "aviso", "ok", "pendiente")] == ["3", "1", "1", "1", "0"]
    p.cards["error"].click()
    assert se_ven() == [1] and p.current() == 1 and p.cards["error"].isChecked() and not p.cards[""].isChecked()
    p.editor.txt_value.setText("2")
    assert se_ven() == [1] and p.current() == 1, "la que se edita no desaparece al quedar pendiente"
    p.cards[""].click()
    p.chk_issues.setChecked(True)
    assert se_ven() == [2] and p.current() == 2
    p.txt_search.setText("nada")
    assert se_ven() == [] and p.current() == -1 and p.lbl_empty.isVisible() and p.editor.isHidden()
    w.btn_add_rule.click()
    assert p.current() == 3 and not p.table.isRowHidden(3) and p.txt_search.text() == "" and not p.chk_issues.isChecked()
    p.table.scrollToTop()
    for _ in range(20):
        w.btn_add_rule.click()
    app.processEvents()
    zona = p.table.viewport().rect()
    assert zona.contains(p.table.visualItemRect(p.table.item(p.current(), 1)).center()), "la regla nueva queda a la vista"


def test_calidad_ver_todas_las_filas(tmp: Path, chico: Path, grande: Path) -> None:
    """La vista de abajo muestra las primeras 100; el botón abre una ventana con todas, hasta 1.000."""
    import calidad

    q = crear_qvd(tmp / "m.qvd", {"N": ("INTEGER", [i % 2 for i in range(600)]), "T": ("UNKNOWN", [f"t{i}" for i in range(600)])})
    w = ventana(tmp / "s", q)
    w.items[0].rules = [calidad.Rule("N", "eq", "1")]
    w._set_fields_view(gui.QUALITY_VIEW)
    w.btn_check.click()
    vista = w.quality_panel.rows_view
    esperar(lambda: w._detect_worker is None and vista.table.rowCount() == 100)
    assert vista.lbl_count.text() == "100 de 300 filas" and "300" in vista.button.text()
    abiertas = []
    original, gui.RowsDialog.exec_ = gui.RowsDialog.exec_, lambda d: abiertas.append(d) or 0
    try:
        vista.button.click()
        esperar(lambda: bool(abiertas))
    finally:
        gui.RowsDialog.exec_ = original
    tabla = abiertas[0].table
    assert tabla.rowCount() == 300 and [tabla.item(299, c).text() for c in range(4)] == ["599", "0", "Distinto de 1", "t598"]
    assert vista.table.rowCount() == 100 and vista.button.isEnabled()


def _recorrido(w, seccion: str = ""):
    gui.recorrido.Overlay.DURATION = 0
    w.start_tour(seccion)
    return w._tour


def _listo(o) -> None:
    esperar(lambda: o.bubble.btn_next.isEnabled())
    app.processEvents()


def test_recorrido_completo(tmp: Path, chico: Path, grande: Path) -> None:
    """De punta a punta: convierte de verdad el ejemplo, no toca la ventana de la persona y borra todo al terminar."""
    from PyQt5.QtTest import QTest

    w = ventana(tmp / "s", chico)
    w.items[0].row_filter = gui.filtros.RowFilter((gui.filtros.Condition("ORDEN", "gt", "5"),))
    antes = (list(w.items), w.items[0].row_filter, w.txt_out_dir.text(), w.tabs.currentIndex(), w.cmb_format.currentText())
    o = _recorrido(w)
    v, burbuja, carpeta = o.window, o.bubble, o.folder
    v.resize(911, 460)  # la ventana más chica: el cartel entra siempre entero
    assert v is not w and v.windowModality() == Qt.ApplicationModal and v._settings is None
    vistos, generados = [], []
    for i, paso in enumerate(o.steps):
        _listo(o)
        app.processEvents()
        assert o.index == i and burbuja.lbl_count.text() == f"{i + 1} de {len(o.steps)}" and burbuja.btn_next.hasFocus(), (i, o.index, paso.title, burbuja.lbl_count.text(), app.focusWidget(), app.activePopupWidget())
        assert o.overlay.rect().contains(burbuja.geometry()), (paso.title, burbuja.geometry())
        assert burbuja.height() >= burbuja.layout().totalHeightForWidth(burbuja.width()), paso.title
        assert bool(paso.target(v)) != o.overlay.spot.isEmpty(), ("no se ve lo que se explica", paso.title)
        palabra = {"consejo": "Consejo", "atencion": "Atención", "cuidado": "Cuidado"}[paso.kind]
        assert paso.title != "Limpieza" or v.clean_panel.table.item(v.clean_panel.table.currentRow(), 0).text() == "NOTA"
        lugares = [n for _r, n, _f in o.overlay.places()]
        assert lugares[0] == paso.section and burbuja.lbl_place.text() == "Estás en: " + " › ".join(lugares), (paso.title, lugares)
        assert (len(lugares) == 2) == (paso.section in ("Explorar", "Preparar salida")), (paso.title, lugares)
        assert not any(r.intersects(gui.QRectF(burbuja.geometry())) for r, _n, _f in o.overlay.places()), paso.title
        if paso.title == "Cambiar el nombre de un campo":
            celda = gui.recorrido.Cells(v.tbl_fields, gui.NAME_COL, gui.NAME_COL, v.tbl_fields.currentRow())
            lugar = celda.rect().translated(v.tbl_fields.mapTo(v, celda.rect().topLeft()) - celda.rect().topLeft())
            assert v.tbl_fields.item(celda.row, gui.NAME_COL).text() == "FECHA_VENTA" and v.btn_rename.isEnabled()
            assert not lugar.isEmpty() and not lugar.intersects(burbuja.geometry()), "el cartel tapa el nombre nuevo"
        if paso.title.startswith("Con un filtro"):
            arbol = v.query_panel.tree.topLevelItem(0).text(0)
            assert "(con filtro" in arbol and f"{len(v.items[0].matched)} de sus 600 filas" in burbuja.lbl_text.text()
        if paso.title == "El detalle de una consulta":
            assert v.results[v.cmb_result_file.currentIndex()]["kind"] == "query" and v.txt_result_sql.isVisible()
        if paso.title == "Una consulta no se verifica":
            assert v.kpi_verify.text() == "No aplica"
        assert burbuja.lbl_kind.text() == palabra and burbuja.property("tipo") == paso.kind
        vistos.append(paso.kind)
        if paso.title == "Los archivos generados":
            generados = sorted(p.name for p in o.output.iterdir())
            assert all(n in burbuja.lbl_text.text() for n in generados)
            QTest.keyClick(burbuja.btn_next, Qt.Key_Left)  # se puede volver, y no convierte de nuevo
            _listo(o)
            assert o.index == i - 1
            burbuja.btn_next.click()
            _listo(o)
            assert o.index == i and sorted(p.name for p in o.output.iterdir()) == generados
        if i + 1 < len(o.steps):
            burbuja.btn_next.click()
    assert generados == ["SUCURSALES_EJEMPLO.parquet", "VENTAS_EJEMPLO_filtrado.parquet", "ventas_por_sucursal.parquet"], generados
    assert all(r["status"] == "OK" for r in v.results) and set(vistos) == {"consejo", "atencion", "cuidado"}
    assert burbuja.btn_next.text() == "Terminar" and carpeta.exists()
    burbuja.btn_next.click()
    esperar(lambda: w._tour is None)
    assert not carpeta.exists() and not v.isVisible() and "se borraron los archivos de ejemplo" in w.lbl_stage.text()
    assert antes == (list(w.items), w.items[0].row_filter, w.txt_out_dir.text(), w.tabs.currentIndex(), w.cmb_format.currentText())
    assert not w.results and w.isEnabled()


def test_recorrido_por_seccion_y_salir(tmp: Path, chico: Path, grande: Path) -> None:
    """Cada sección se puede ver sola, y se sale en cualquier momento, también mientras convierte."""
    from PyQt5.QtTest import QTest

    import logging

    errores: list[str] = []
    aviso = logging.Handler()
    aviso.emit = lambda r: errores.append(r.getMessage())
    logging.getLogger("recorrido").addHandler(aviso)
    w = ventana(tmp / "s")
    for seccion in gui.recorrido.SECTIONS:
        o = _recorrido(w, seccion)
        assert o.steps and all(p.section == seccion for p in o.steps)
        _listo(o)
        assert w.menu_tour.actions()[gui.recorrido.SECTIONS.index(seccion)].text() == seccion
        carpeta = o.folder
        if seccion == "Archivos":
            QTest.keyClick(o.bubble.btn_next, Qt.Key_Escape)
        elif seccion == "Explorar":
            o.window.close()  # con la cruz
        else:
            o.bubble.btn_exit.click()
        esperar(lambda: w._tour is None)
        assert not carpeta.exists(), seccion
    o = _recorrido(w, "Resultados")
    esperar(lambda: o.window._is_busy())
    carpeta = o.folder
    o.bubble.btn_exit.click()
    esperar(lambda: w._tour is None)
    assert not carpeta.exists() and not o.window._is_busy()
    assert not errores, errores
    # Con un proceso en curso no se abre.
    w2 = ventana(tmp / "s2", chico)
    w2._run_stats()
    w2.start_tour()
    assert w2._tour is None and "proceso en curso" in mensajes[-1][1]
    esperar(lambda: not w2._is_busy())


def test_recorrido_se_ofrece_una_vez(tmp: Path, chico: Path, grande: Path) -> None:
    from PyQt5.QtCore import QSettings

    ajustes = QSettings(str(tmp / "a.ini"), QSettings.IniFormat)
    w = gui.MainWindow(ajustes)
    _ventanas.append(w)
    veces, abiertos = [], []
    w._ask_tour, w.start_tour = lambda: veces.append(1) or True, lambda: abiertos.append(1)
    w.offer_tour()
    w.offer_tour()
    assert veces == [1] and abiertos == [1]
    otra = gui.MainWindow(QSettings(str(tmp / "a.ini"), QSettings.IniFormat))
    _ventanas.append(otra)
    otra._ask_tour = lambda: veces.append(2)
    otra.offer_tour()
    assert veces == [1], "no vuelve a preguntar al abrir otra vez"
    # Lo que quedó de un recorrido viejo que no cerró bien se borra; lo de hoy, no.
    import tempfile as tf
    original, tf.tempdir = tf.tempdir, str(tmp)
    try:
        vieja, nueva = (tmp / f"{gui.recorrido.PREFIX}{n}" for n in ("a", "b"))
        for c in (vieja, nueva):
            c.mkdir()
        os.utime(vieja, (time.time() - 200_000,) * 2)
        gui.recorrido.remove_old()
        assert not vieja.exists() and nueva.exists()
    finally:
        tf.tempdir = original


def test_preguntar_antes_de_perder(tmp: Path, chico: Path, grande: Path) -> None:
    """Las acciones que descartan lo preparado preguntan y dicen qué se pierde; sin nada cargado, no molestan."""
    import calidad

    w = ventana(tmp / "s", chico)
    preguntas, respuesta = [], [False]
    w._ask_loss = lambda q, pierde, boton: (preguntas.append((q, pierde)), respuesta[0])[1]
    C = gui.filtros.Condition
    it = w.items[0]
    it.row_filter = gui.filtros.RowFilter((C("ORDEN", "gt", "5"), C("ORDEN", "lt", "50")))
    it.rules, it.clean_cols, it.excluded = [calidad.Rule("ORDEN", "unique")], {"DESCRIPCION", "VIGENTE"}, {"PRECIO"}
    w._refresh_fields_table(it)
    w._update_action_buttons()
    for boton in (w.btn_clear_files, w.btn_remove_file, w.btn_new_batch):
        boton.click()
        assert w.items == [it], "al cancelar no se pierde nada"
        assert preguntas[-1][1] == ["2 condiciones de filtro", "2 campos con limpieza", "1 regla de calidad",
                                    "1 campo sin exportar o cambiado"], preguntas[-1]
    w._set_fields_view(gui.FILTER_VIEW)
    w.btn_clear_filter.click()
    w._set_fields_view(gui.CLEAN_VIEW)
    w.act_clear_clean.trigger()
    assert len(preguntas) == 5 and len(it.row_filter.conditions) == 2 and len(it.clean_cols) == 2
    respuesta[0] = True
    w.btn_clear_files.click()
    assert w.items == []
    w._add_input_paths([str(chico)])
    preguntas.clear()
    w.btn_clear_files.click()
    assert w.items == [] and preguntas == []


def test_original_nunca_se_pisa(tmp: Path, chico: Path, grande: Path) -> None:
    """Ninguna ventana de guardar ni la línea de comandos escriben sobre un QVD, tampoco con otra escritura del nombre."""
    import calidad
    import escritores
    from PyQt5.QtWidgets import QFileDialog

    qvd, otro = tmp / "a.qvd", tmp / "b.QVD"
    for p in (qvd, otro):
        p.write_bytes(chico.read_bytes())
    antes = chico.read_bytes()
    w = ventana(tmp / "s", qvd)
    w._run_stats()
    esperar(lambda: not w._is_busy())
    w.items[0].rules = [calidad.Rule("ORDEN", "unique")]
    w._refresh_extra_views()
    w._run_quality()
    esperar(lambda: not w._is_busy())
    w.start_batch(inspect_only=False)
    esperar(lambda: not w._is_busy())
    original = QFileDialog.getSaveFileName
    try:
        for destino in (qvd, otro, Path(f"{qvd}. ")):
            QFileDialog.getSaveFileName = staticmethod(lambda *a, d=destino, **k: (str(d), "x"))
            for guardar in (w._export_stats, w._export_quality, w._save_log, w.query_panel._save_sql, w.btn_export_csv.click):
                mensajes.clear()
                guardar()
                assert "es un archivo QVD" in mensajes[-1][1], (destino, guardar, mensajes)
    finally:
        QFileDialog.getSaveFileName = original
    try:
        cqvd.main([str(qvd), "-o", str(tmp / "s"), "--log", str(otro)])
    except SystemExit:
        pass
    assert qvd.read_bytes() == otro.read_bytes() == antes
    # Un guardado que falla a mitad de camino conserva el archivo anterior y no deja restos.
    viejo = tmp / "informe.csv"
    viejo.write_text("anterior", encoding="utf-8")
    try:
        with escritores.saving(viejo) as fp:
            fp.write("a medias")
            raise RuntimeError
    except RuntimeError:
        pass
    assert viejo.read_text(encoding="utf-8") == "anterior" and not list(tmp.glob("*.parcial"))


def test_mismo_valor_guardado_de_dos_maneras(tmp: Path, chico: Path, grande: Path) -> None:
    """Un 1 como número y otro como texto son el mismo valor en la salida: también en Estadísticas y Calidad."""
    import calidad
    import pyarrow.parquet as pq

    p = crear_qvd(tmp / "m.qvd", {
        "MEZCLA": ("UNKNOWN", [1, "1", (1, "1"), 2, "dos"]),
        "DUAL": ("UNKNOWN", [(1, "uno"), (2, "uno"), (3, "tres"), None, None]),
        "NUMERO": ("REAL", [1, 1.0, 2.5, 3, 4]),
        "UNICO": ("INTEGER", [1, 2, 3, 4, 5]),
    })
    procesar(p, tmp / "s")
    salida = pq.read_table(tmp / "s" / "m.parquet").to_pydict()
    st = {s.name: s for s in analisis.compute_field_stats(p)}
    for campo, valores in salida.items():
        con_dato = [v for v in valores if v is not None]
        veces = max(map(con_dato.count, con_dato))
        assert st[campo].distinct == len(set(con_dato)), (campo, st[campo].distinct)
        assert st[campo].top_count == (veces if veces > 1 else 0), campo
        res = calidad.check_file(p, [calidad.Rule(campo, "unique")]).results[0]
        assert res.failed == sum(con_dato.count(v) > 1 for v in con_dato), (campo, res.failed)
        assert len(res.examples) == len({v for v in con_dato if con_dato.count(v) > 1})
    w = ventana(tmp / "s", p)
    w._run_stats()
    esperar(lambda: not w._is_busy())
    assert [w.tbl_fields.item(i, 4).text() for i in range(4)] == ["3", "2", "4", "5"]


def test_cabeceras_imposibles(tmp: Path, chico: Path, grande: Path) -> None:
    """Una cabecera alterada se informa como archivo dañado, y no con un error interno ni con datos equivocados."""
    raw = chico.read_bytes()
    for n, (tag, valor) in enumerate((
        ("BitOffset", b"99999"), ("BitWidth", b"-1"), ("BitWidth", b"70"), ("NoOfSymbols", b"9999999999"), ("NoOfSymbols", b""),
        ("Length", b"0"), ("NoOfRecords", b"-5"), ("RecordByteSize", b"abc"), ("Bias", b"99999999999999999999"),
    )):
        malo = tmp / f"{n}.qvd"
        malo.write_bytes(re.sub(rb"<%s>-?\d+<" % tag.encode(), b"<%s>%s<" % (tag.encode(), valor), raw, count=1))
        for leer in (lambda: cqvd.parse_qvd_header(malo), lambda: analisis.preview_rows(malo), lambda: procesar(malo, tmp / "s")):
            try:
                leer()
            except cqvd.QvdCorruptError as exc:
                assert "dañado" in cqvd.describe_error(exc)
            else:
                raise AssertionError(f"se aceptó {tag}={valor!r}")


def test_quitar_un_archivo_muestra_el_siguiente(tmp: Path, chico: Path, grande: Path) -> None:
    """Al quitar un archivo, los campos y el filtro a la vista son los del que queda elegido en su lugar."""
    rutas = [crear_qvd(tmp / f"q{i}.qvd", {f"C{i}": ("INTEGER", [i, 2, 3])}) for i in range(4)]
    w = ventana(tmp / "s", *rutas)
    w.tabs.setCurrentIndex(gui.PREPARE)
    w._set_fields_view(gui.FILTER_VIEW)
    w.tbl_files.selectRow(1)
    w.filter_panel.add_condition(gui.filtros.Condition("C1", "gt", "1"))
    for esperado in ("q2", "q3", "q0"):
        w._remove_selected_file()
        it = w._current_item()
        assert it.path.stem == esperado == Path(w.lbl_fields_title.text()).stem, (it.path.name, w.lbl_fields_title.text())
        assert w.tbl_fields.item(0, 2).text() == "C" + esperado[1]
        assert list(w.filter_panel._kinds) == ["C" + esperado[1]] and not w.filter_panel.row_filter().conditions


def test_vacios_iguales_en_todas_las_solapas(tmp: Path, chico: Path, grande: Path) -> None:
    """Un texto con solo espacios es vacío en Filtrar, en Calidad y también en Estadísticas."""
    import calidad

    p = crear_qvd(tmp / "v.qvd", {
        "T": ("ASCII", ["a", "", "  ", None, "b c", "\t", "a", ""]),
        "MEZCLA": ("UNKNOWN", [1, "", " ", None, "x", (2, "dos"), 1, 1]),
        "N": ("INTEGER", [1, None, 2, 3, None, 4, 5, 6]),
    })
    for st in analisis.compute_field_stats(p):
        vacias = st.nulls + (st.empties or 0)
        filtro = gui.filtros.RowFilter((gui.filtros.Condition(st.name, "empty"),))
        assert vacias == len(gui.filtros.count_rows(p, filtro)) == {"T": 5, "MEZCLA": 3, "N": 2}[st.name], (st.name, vacias)
        assert calidad.check_file(p, [calidad.Rule(st.name, "not_empty")]).results[0].failed == vacias


def test_qvd_regenerado_con_la_aplicacion_abierta(tmp: Path, chico: Path, grande: Path) -> None:
    """Si QlikView vuelve a escribir un archivo de la lista, todo usa el nuevo y se conserva lo preparado."""
    p = crear_qvd(tmp / "ventas.qvd", {"ID": ("INTEGER", list(range(1, 201))), "VIEJO": ("INTEGER", [1] * 200)})
    w = ventana(tmp / "s", p)
    w.items[0].row_filter = gui.filtros.RowFilter((gui.filtros.Condition("ID", "gt", "10"),))
    w._refresh_extra_views()
    w._run_count()
    esperar(lambda: not w._is_busy())
    assert "190 de 200" in w.lbl_stage.text(), w.lbl_stage.text()
    crear_qvd(p, {"ID": ("INTEGER", list(range(1, 51))), "NUEVO": ("INTEGER", [1] * 50)})
    w._reload_changed()
    assert w.tbl_files.item(0, 2).text() == "50" and w.tbl_fields.item(1, 2).text() == "NUEVO"
    assert w.items[0].matched is None and w.items[0].row_filter.conditions
    assert "cambió en el disco" in w.lbl_stage.text()
    crear_qvd(p, {"ID": ("INTEGER", list(range(1, 31))), "NUEVO": ("INTEGER", [1] * 30)})
    w._run_count()  # también al empezar un proceso, sin haber salido de la ventana
    esperar(lambda: not w._is_busy())
    assert "20 de 30" in w.lbl_stage.text(), w.lbl_stage.text()
    entero = p.read_bytes()
    p.write_bytes(entero[:-20])  # a medio copiar: no se pierde de la lista, y convertir lo explica
    w.start_batch(inspect_only=False)
    esperar(lambda: not w._is_busy())
    assert w.items and w.results[0]["status"] == "ERROR"
    p.write_bytes(entero)
    w.start_batch(inspect_only=False)
    esperar(lambda: not w._is_busy())
    assert w.results[0]["status"] == "OK" and w.results[0]["no_of_records"] == 20, w.results[0]


def test_filtro_despues_de_contar(tmp: Path, chico: Path, grande: Path) -> None:
    """Agregar una condición después de contar, y pasar a un archivo que combina las suyas de otra manera."""
    otro = tmp / "otro.qvd"
    otro.write_bytes(chico.read_bytes())
    w = ventana(tmp / "s", chico, otro)
    fallas, anterior = [], sys.excepthook
    sys.excepthook = lambda *e: fallas.append(e[1])
    try:
        C = gui.filtros.Condition
        w.items[1].row_filter = gui.filtros.RowFilter((C("ORDEN", "gt", "5"), C("ORDEN", "lt", "50"), C("ORDEN", "ne", "9")), "any")
        w.tbl_files.selectRow(0)
        w.tabs.setCurrentIndex(gui.PREPARE)
        w._set_fields_view(gui.FILTER_VIEW)
        panel = w.filter_panel
        panel.add_condition(C("ORDEN", "gt", "10"))
        w._run_count()
        esperar(lambda: not w._is_busy())
        w.btn_add_condition.click()
        assert panel.table.rowCount() == 2 and panel.table.item(1, 0).text() == "2" and panel.table.item(0, 4).text() == "—"
        w.tbl_files.selectRow(1)
        assert panel.table.rowCount() == 3 and panel.cmb_mode.currentData() == "any" and panel.row_filter() == w.items[1].row_filter
        panel._remove()  # el panel sigue avisando los cambios
        assert len(w.items[1].row_filter.conditions) == 2
        w.tbl_files.selectRow(0)
        assert panel.cmb_mode.currentData() == "all" and len(w.items[0].row_filter.conditions) == 2
        # Convertir, con la consulta tildada, sin resultado y sin ningún archivo incluido.
        for it in w.items:
            it.included = False
        w.convert_page.set_selected("files", "query")
        w.tabs.setCurrentIndex(gui.CONVERT)
        w._refresh_plan()
    finally:
        sys.excepthook = anterior
    assert not fallas, fallas


def test_portable_liviano(tmp: Path, chico: Path, grande: Path) -> None:
    import compilar_portable as cp

    (tmp / "lib" / "sobra").mkdir(parents=True)
    for n in ("sobra/a.h", "b.lib", "queda.dll"):
        (tmp / "lib" / n).write_bytes(b"x" * 1_000_000)
    cp.aligerar(tmp, ("lib/sobra", "lib/*.lib"))
    assert [p.name for p in (tmp / "lib").iterdir()] == ["queda.dll"]
    assert cp.controlar_peso(tmp, 2, 3) == 1.0
    for fn in (lambda: cp.aligerar(tmp, ("lib/*.lib",)), lambda: cp.controlar_peso(tmp, 0.1, 0.5)):
        try:
            fn()
        except SystemExit:
            continue
        raise AssertionError("tenía que detenerse")


def test_actualizacion_ventana(tmp: Path, chico: Path, grande: Path) -> None:
    act = gui.actualizacion
    original_fetch, original_launch, original_quit = act.fetch_latest, act.launch_updater, gui.QApplication.quit
    zp = zip_portable(tmp, "9.0.0")
    w = ventana(tmp)
    preguntas, lanzados = [], []
    w._ask_update = lambda owner, info, puede: (preguntas.append((info.version, puede)), respuesta[0])[1]
    try:
        # Misma versión: lo dice y no pregunta.
        igual = zip_portable(tmp, gui.cqvd.__version__)
        act.fetch_latest = lambda timeout=15.0: info_local(igual, gui.cqvd.__version__)
        assert w.act_update.text() == "Buscar actualizaciones…" and not hasattr(gui.HelpDialog(w), "btn_update")
        w.act_update.trigger()
        assert not preguntas and mensajes and "última versión" in mensajes[-1][1], mensajes
        # Sin conexión: muestra el motivo.
        def sin_red(timeout=15.0):
            raise act.UpdateError("No se pudo consultar GitHub. Revisá la conexión a internet.")
        act.fetch_latest = sin_red
        w.check_for_updates()
        assert "conexión" in mensajes[-1][1], mensajes
        # Versión nueva desde el código fuente: no se puede instalar sola.
        act.fetch_latest = lambda timeout=15.0: info_local(zp, "9.0.0")
        respuesta = ["later"]
        w.check_for_updates()
        assert preguntas == [("9.0.0", False)], preguntas
        # Desde el .exe y aceptando: descarga, comprueba y deja lanzado el reemplazo.
        app_dir = tmp / "Portable"
        app_dir.mkdir()
        w._can_self_update = lambda: True
        w._app_dir = lambda: app_dir
        act.launch_updater = lambda *a, **k: lanzados.append(a)
        gui.QApplication.quit = staticmethod(lambda: None)
        respuesta = ["install"]
        w.check_for_updates()
        assert preguntas[-1] == ("9.0.0", True) and len(lanzados) == 1, (preguntas, lanzados)
        destino, carpeta, version, pid = lanzados[0]
        assert destino == app_dir and version == "9.0.0" and pid == gui.os.getpid()
        assert (carpeta / "ConversorQVD.exe").read_text() == "exe 9.0.0" and not w.isVisible()
    finally:
        act.fetch_latest, act.launch_updater = original_fetch, original_launch
        gui.QApplication.quit = original_quit
        gui.shutil.rmtree(act.WORK_DIR, ignore_errors=True)


def test_aviso_de_version_nueva(tmp: Path, chico: Path, grande: Path) -> None:
    """Al abrir avisa en la cabecera, sin ventanas; sin red o desactivado no muestra nada."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    act = gui.actualizacion
    destino, pedidos = [""], []

    class Respuesta(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            pedidos.append(self.path)
            self.send_response(302 if destino[0] else 200)
            if destino[0]:
                self.send_header("Location", destino[0])
            self.end_headers()

        def log_message(self, *_args) -> None:
            pass

    servidor = HTTPServer(("127.0.0.1", 0), Respuesta)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    pagina, original, url = act.RELEASES_PAGE, act.latest_version, f"http://127.0.0.1:{servidor.server_port}"
    saltear = act.urllib.request.proxy_bypass
    act.urllib.request.proxy_bypass = lambda _host: True  # el servidor es local: no pasa por el proxy de la red
    try:
        act.RELEASES_PAGE = f"{url}/latest"
        for ruta, esperado in (("/releases/tag/v9.1.0", "9.1.0"), ("/releases/tag/otra", ""), ("/login", ""), ("", "")):
            destino[0] = f"{url}{ruta}" if ruta else ""
            assert act.latest_version() == esperado, ruta
        assert set(pedidos) == {"/latest"}, "no sigue la redirección"
        servidor.shutdown()
        servidor.server_close()
        assert act.latest_version(timeout=1) == ""
    finally:
        act.RELEASES_PAGE = pagina
        act.urllib.request.proxy_bypass = saltear

    ajustes = QSettings(str(tmp / "prueba.ini"), QSettings.IniFormat)
    w = ventana(tmp / "out")
    w._settings = ajustes
    antes, llamadas = len(mensajes), []

    def revisar(version: str) -> None:
        act.latest_version = lambda: (llamadas.append(1), version)[1]
        w.start_update_check()
        limite = time.time() + 0.6
        while time.time() < limite:
            app.processEvents()
            time.sleep(0.01)

    try:
        for version in ("", gui.cqvd.__version__, "0.1.0"):
            revisar(version)
            assert w.update_notice.isHidden(), version
        gui.HelpDialog(w).chk_auto_update.setChecked(False)
        revisar("9.1.0")
        assert w.update_notice.isHidden() and len(llamadas) == 3
        assert not gui.HelpDialog(w).chk_auto_update.isChecked()
        gui.HelpDialog(w).chk_auto_update.setChecked(True)
        revisar("9.1.0")
        aviso = w.update_notice
        assert aviso.isVisible() and "v9.1.0" in aviso.text() and len(mensajes) == antes
        assert aviso.width() >= aviso.sizeHint().width()
        pedidos_ventana = []
        w.check_for_updates = lambda owner=None: pedidos_ventana.append(owner)
        aviso.click()
        assert pedidos_ventana == [w]
        w.resize(w.minimumSizeHint())
        app.processEvents()
        assert w.rect().contains(aviso.rect().translated(aviso.mapTo(w, aviso.rect().topLeft())))
    finally:
        act.latest_version = original


def test_tarjetas_resumen(tmp: Path, chico: Path, grande: Path) -> None:
    """Las cinco tarjetas del resumen tienen su ícono verde y los textos centrados."""
    w = ventana(tmp, chico)
    iconos = {i.kind for i in w.findChildren(gui.KpiIcon)}
    assert iconos == set(gui.KpiIcon.KINDS), iconos
    for lbl in (w.kpi_rows, w.kpi_size, w.kpi_verify, w.kpi_time, w.kpi_clean, w.kpi_rows_sub, w.kpi_clean_sub):
        assert lbl.alignment() & Qt.AlignHCenter, lbl.text()
    icono = w.findChild(gui.KpiIcon, "kpi_icon_verificacion")
    img = icono.grab().toImage()
    verde = sum(
        1
        for x in range(img.width())
        for y in range(img.height())
        if img.pixelColor(x, y).green() > img.pixelColor(x, y).red() + 40
    )
    assert verde > 20, verde  # el dibujo es verde, no solo el fondo claro


def _csv_de_zip(ruta: Path) -> tuple[list[str], bytes]:
    import zipfile

    with zipfile.ZipFile(ruta) as z:
        assert z.testzip() is None
        return z.namelist(), z.read(z.namelist()[0])


def test_zip_paralelo(tmp: Path, chico: Path, grande: Path) -> None:
    """El ZIP por bloques tiene que dar el mismo CSV con 1 o varios hilos, con zlib-ng o con zlib."""
    import random
    import zipfile

    rnd = random.Random(5)
    datos = "".join(f"{i};{rnd.random()};texto ñandú {rnd.randint(0, 10**9)}\n" for i in range(140_000)).encode()
    assert len(datos) > 3 * cqvd.escritores._ZIP_BLOCK_BYTES
    rapido_original = cqvd.escritores._zlib_fast
    try:
        for con_ng in ((True, False) if rapido_original is not None else (False,)):
            cqvd.escritores._zlib_fast = rapido_original if con_ng else None
            for hilos in (1, 4):
                destino = tmp / f"p_{con_ng}_{hilos}.zip"
                z = cqvd.ParallelZipStream(destino, "datos.csv", threads=hilos)
                for i in range(0, len(datos), 77_777):  # escrituras de tamaño irregular
                    z.write(datos[i : i + 77_777])
                z.close()
                nombres, leido = _csv_de_zip(destino)
                assert nombres == ["datos.csv"] and leido == datos, (con_ng, hilos)
                info = zipfile.ZipFile(destino).infolist()[0]
                assert info.file_size == len(datos) and info.CRC == zlib.crc32(datos)
        vacio = tmp / "vacio.zip"
        z = cqvd.ParallelZipStream(vacio, "nada.csv", threads=2)
        z.close()
        assert _csv_de_zip(vacio) == (["nada.csv"], b"")
    finally:
        cqvd.escritores._zlib_fast = rapido_original


def test_limpieza_en_procesos(tmp: Path, chico: Path, grande: Path) -> None:
    """La limpieza repartida en procesos da lo mismo que en uno; si los procesos fallan, sigue en uno."""
    textos = [f"<p>Nota {i} &amp; <b>más</b></p><br>línea  {i % 7}" for i in range(5000)] + [None, ""]
    esperado = [cqvd.clean_html_text(v) for v in textos]
    pool = cqvd.HtmlCleanPool(2)
    try:
        assert pool.clean(textos) == esperado and pool.used and pool.fallback_reason is None
    finally:
        pool.close()
    roto = cqvd.HtmlCleanPool(2)
    roto._pool = cqvd.ProcessPoolExecutor(1)
    roto._pool.shutdown()  # un pool cerrado falla como uno que no pudo crear procesos
    assert roto.clean(textos) == esperado and roto.fallback_reason and not roto.used
    assert cqvd.HtmlCleanPool(0).clean(textos[:10]) == esperado[:10]


def test_plan_de_nucleos(tmp: Path, chico: Path, grande: Path) -> None:
    original = cqvd.os.cpu_count
    try:
        for cpus, procesos in ((1, 0), (2, 0), (3, 0), (4, 2), (8, 4), (32, 8)):
            cqvd.os.cpu_count = lambda c=cpus: c
            plan = cqvd.plan_parallelism()
            assert (plan.cpus, plan.workers, plan.zip_threads, plan.clean_processes) == (cpus, cpus, cpus, procesos)
        cqvd.os.cpu_count = lambda: None
        assert cqvd.plan_parallelism().workers == 1
        cqvd.os.cpu_count = lambda: 8
        assert cqvd.plan_parallelism(1).clean_processes == 0 and cqvd.plan_parallelism(1).zip_threads == 1
        assert cqvd.plan_parallelism(99).workers == 8 and cqvd.plan_parallelism(0).workers == 8
    finally:
        cqvd.os.cpu_count = original


def test_un_nucleo_igual_que_todos(tmp: Path, chico: Path, grande: Path) -> None:
    """Con --workers 1 y con todos los núcleos, el CSV ZIP con HTML limpio es idéntico."""
    q = tmp / "html.qvd"
    con_html(grande, q)
    minimo = cqvd.PARALLEL_CLEAN_MIN_TEXTS
    cqvd.PARALLEL_CLEAN_MIN_TEXTS = 1  # fuerza los procesos aunque el archivo de prueba es chico
    try:
        salidas = {}
        for workers in (1, 0):
            out = tmp / f"w{workers}"
            rep = cqvd.process_qvd_file(
                q, out, "snappy", 1, False, False, False, True, 1000, False,
                clean_html_cols=["DESCRIPCION"], output_format="csv", csv_compression="zip", workers=workers,
            )
            assert rep["status"] == "OK" and rep["verification"]["mismatches"] == 0, rep.get("error")
            salidas[workers] = _csv_de_zip(out / "html.zip")[1]
            par = rep["parallel"]
            if workers == 1:
                assert par["zip_threads"] == 1 and par["clean_processes"] == 0
            elif (cqvd.os.cpu_count() or 1) >= 4:
                assert par["clean_processes"] >= 2 and "clean_fallback" not in par, par
        assert salidas[1] == salidas[0] and b"DESCRIPCION_LIMPIO" in salidas[0][:500]
    finally:
        cqvd.PARALLEL_CLEAN_MIN_TEXTS = minimo


def test_cli_workers(tmp: Path, chico: Path, grande: Path) -> None:
    out = tmp / "out"
    assert cqvd.main([str(chico), "-o", str(out), "--format", "csv", "--csv-compression", "zip", "--workers", "1"]) == 0
    assert _csv_de_zip(out / f"{chico.stem}.zip")[0] == [f"{chico.stem}.csv"]


def _duck(parquet: Path, sql: str, params: "list | None" = None):
    import duckdb

    return duckdb.connect().execute(sql.replace("@", f"read_parquet('{parquet.as_posix()}')"), params or []).fetchone()


def _parquet(qvd: Path, out: Path, **kw) -> Path:
    rep = cqvd.process_qvd_file(qvd, out, "zstd", 1, False, False, True, True, 0, False, **kw)
    assert rep["status"] == "OK", rep.get("error")
    return Path(rep["output_path"])


def _qvd_sintetico(dst: Path) -> None:
    """QVD de 6 filas con casos límite: nulos, vacío, constante, texto con tildes, duales y fechas."""
    import struct

    def i4(*v): return [b"\x01" + struct.pack("<i", x) for x in v]
    def tx(*v): return [b"\x04" + x.encode() + b"\0" for x in v]
    campos = [  # nombre, formato, símbolos, índice por fila (None = nulo)
        ("NUM", "UNKNOWN", i4(-5, 0, 10, 20), [0, 1, 1, 2, 3, None]),
        ("DEC", "UNKNOWN", [b"\x02" + struct.pack("<d", x) for x in (1.5, 2.5)], [0, 1, 1, 1, 0, 0]),
        ("TXT", "UNKNOWN", tx("ñandú", "", "a\nb"), [0, 0, 1, 2, None, None]),
        ("CTE", "UNKNOWN", i4(7), [0] * 6),
        ("NADA", "UNKNOWN", [], [None] * 6),
        ("FECHA", "DATE", i4(45000, 45010), [0, 1, 0, 1, 0, None]),
        ("DUAL", "UNKNOWN", [b"\x05" + struct.pack("<i", 3) + b"tres\0", b"\x05" + struct.pack("<i", 0) + b"cero\0"], [0, 1, 0, 0, 0, 0]),
        ("ID", "UNKNOWN", i4(*range(6)), list(range(6))),
    ]
    xml, simbolos = "", b""
    for n, (nombre, fmt, sims, _ix) in enumerate(campos):
        blob = b"".join(sims)
        xml += (f"<QvdFieldHeader><FieldName>{nombre}</FieldName><BitOffset>{8 * n}</BitOffset><BitWidth>8</BitWidth>"
                f"<Bias>-2</Bias><NumberFormat><Type>{fmt}</Type><nDec>0</nDec></NumberFormat>"
                f"<NoOfSymbols>{len(sims)}</NoOfSymbols><Offset>{len(simbolos)}</Offset><Length>{len(blob)}</Length></QvdFieldHeader>")
        simbolos += blob
    filas = b"".join(bytes(0 if ix[r] is None else ix[r] + 2 for *_x, ix in campos) for r in range(6))
    cab = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\r\n<QvdTableHeader><TableName>T</TableName>"
           f"<Fields>{xml}</Fields><Compression></Compression><RecordByteSize>{len(campos)}</RecordByteSize>"
           f"<NoOfRecords>6</NoOfRecords><Offset>{len(simbolos)}</Offset><Length>{len(filas)}</Length></QvdTableHeader>\r\n")
    dst.write_bytes(cab.encode() + b"\0" + simbolos + filas)


def test_estadisticas_casos_limite(tmp: Path, chico: Path, grande: Path) -> None:
    q = tmp / "limite.qvd"
    _qvd_sintetico(q)
    s = {x.name: x for x in analisis.compute_field_stats(q)}
    n = s["NUM"]
    assert (n.nulls, n.distinct, n.minimum, n.maximum, n.median, n.mean, n.zeros, n.negatives) == (1, 4, -5, 20, 0, 5, 2, 1)
    assert (n.top_value, n.top_count) == (0, 2)
    assert (s["DEC"].median, s["DEC"].minimum) == (2.0, 1.5), "con cantidad par se promedian los dos centrales"
    t = s["TXT"]
    assert (t.kind, t.nulls, t.distinct, t.len_min, t.len_max, t.empties, t.len_mean) == ("texto", 2, 3, 0, 5, 1, 13 / 4)
    assert (s["CTE"].notice, s["NADA"].notice, s["ID"].notice, n.notice) == ("Constante", "Vacío", "Posible clave", "")
    assert s["NADA"].nulls == 6 and s["ID"].top_value is None
    assert (str(s["FECHA"].minimum), str(s["FECHA"].maximum), s["FECHA"].kind) == ("2023-03-15", "2023-03-25", "fecha")
    assert (s["DUAL"].kind, s["DUAL"].len_min, s["DUAL"].top_value) == ("texto", 4, "tres")
    p = analisis.preview_rows(q)
    assert p.rows == 6 and p.columns[0] == [-5, 0, 0, 10, 20, None] and p.columns[2] == ["ñandú", "ñandú", "", "a\nb", None, None]
    assert p.columns[4] == [None] * 6 and p.columns[6][1] == "cero"
    assert analisis.estimate_output_size(q, "csv") > 0


def test_estadisticas_contra_duckdb(tmp: Path, chico: Path, grande: Path) -> None:
    for q in (chico, grande):
        pq_out = _parquet(q, tmp / "out")
        for s in analisis.compute_field_stats(q):
            c = f'"{s.name}"'
            ref = _duck(pq_out, f"SELECT count(*), count(*) - count({c}), count(DISTINCT {c}), min({c}), max({c}) FROM @")
            assert (s.rows, s.nulls, s.distinct) == ref[:3], (s, ref)
            if s.kind != "texto":
                assert (s.minimum, s.maximum) == ref[3:], (s, ref)
            if s.kind == "numero":
                med, avg = _duck(pq_out, f"SELECT median({c}), avg({c}) FROM @")
                assert s.median == med and abs(s.mean - avg) <= 1e-9 * max(1, abs(avg)), (s, med, avg)
            if s.kind == "texto":
                assert (s.len_min, s.len_max) == _duck(pq_out, f"SELECT min(length({c})), max(length({c})) FROM @")
            if s.top_count:
                assert s.top_count == _duck(pq_out, f"SELECT max(n) FROM (SELECT count(*) n FROM @ WHERE {c} IS NOT NULL GROUP BY {c})")[0]


def test_estadisticas_cancelar(tmp: Path, chico: Path, grande: Path) -> None:
    ev = cqvd.threading.Event()
    ev.set()
    assert analisis.compute_field_stats(grande, ev) is None and analisis.preview_rows(grande, cancel_event=ev) is None


def test_vista_previa_tabla_grande(tmp: Path, chico: Path, grande: Path) -> None:
    """Con tablas de símbolos grandes se leen solo los primeros: debe dar lo mismo que leerlas completas."""
    completa = analisis.preview_rows(chico)
    limite, analisis._BIG_TABLE_BYTES = analisis._BIG_TABLE_BYTES, 0
    try:
        assert analisis.preview_rows(chico) == completa and completa.rows == 100
        assert analisis.estimate_output_size(chico, "csv") > 0
    finally:
        analisis._BIG_TABLE_BYTES = limite


def test_estimacion(tmp: Path, chico: Path, grande: Path) -> None:
    real = _parquet(chico, tmp / "pq").stat().st_size
    assert 0.6 < analisis.estimate_output_size(chico, "parquet", "zstd") / real < 1.6
    for comp in ("none", "zip", "gzip", "zstd"):
        real = _parquet(chico, tmp / comp, output_format="csv", csv_compression=comp).stat().st_size
        est = analisis.estimate_output_size(chico, "csv", csv_compression=comp)
        assert 0.6 < est / real < 1.6, (comp, est, real)


def _estimado(w) -> None:
    esperar(lambda: w._estimated is not None and w._estimate_worker is None)


def test_vistas_del_panel(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", chico, grande)
    w.tbl_files.selectRow(0)
    w.view_buttons[1].click()
    assert w.lbl_stats_msg.isVisible() and w.btn_calc_stats.isVisible() and not w.btn_export_stats.isEnabled()
    assert not w.btn_clean_more.isVisible()
    w.btn_calc_stats.click()
    assert w._is_busy() and w.btn_cancel.isEnabled() and not w.btn_convert.isEnabled()
    esperar(lambda: w._detect_worker is None)
    campos = len(w.items[0].header.fields)
    assert w.tbl_stats.rowCount() == campos and not w.lbl_stats_msg.isVisible() and w.btn_export_stats.isEnabled()
    tipos = {w.tbl_stats.verticalHeaderItem(r).text(): w.tbl_stats.item(r, 0) for r in range(campos)}
    assert tipos["DESCRIPCION"].toolTip() == "Texto" and tipos["FECHA_ALTA"].toolTip() == "Fecha y hora"
    assert all(c.text() == "" and not c.icon().isNull() for c in tipos.values())
    w.txt_field_filter.setText(w.tbl_stats.verticalHeaderItem(0).text())
    assert not w.tbl_stats.isRowHidden(0) and w.tbl_stats.isRowHidden(1)
    w.txt_field_filter.clear()
    w.tbl_files.selectRow(1)
    assert w.tbl_stats.rowCount() == 0 and w.lbl_stats_msg.isVisible() and not w.btn_export_stats.isEnabled()
    w.view_buttons[2].click()
    esperar(lambda: w.tbl_preview.rowCount() == 100)
    assert w.tbl_preview.columnCount() == campos
    # Tipos, numeración y orden; un refresco de la ventana no lo pierde y otro archivo empieza de cero.
    cab, pre = w.tbl_preview.type_header, w.tbl_preview
    assert pre.horizontalHeaderItem(0).toolTip().startswith("COD_PRODUCTO\nNúmero\n") and pre.verticalHeader().isVisibleTo(pre)
    antes = [pre.item(r, 0).text() for r in range(100)]
    cab.sectionClicked.emit(0)
    assert [pre.item(r, 0).text() for r in range(100)] == sorted(antes, key=int, reverse=True)
    w._refresh_extra_views()
    assert cab.sorted_by == (0, True)
    w.tbl_files.selectRow(0)
    esperar(lambda: w._preview_worker is None)
    assert cab.sorted_by is None
    w.tbl_files.selectRow(1)
    w.items[1].clean_cols.add("DESCRIPCION")
    w._refresh_fields_table(w.items[1])
    assert w.tbl_preview.columnCount() == campos, "la vista previa de Explorar no cambia con lo que se exporta"
    w.view_buttons[gui.OUTPUT_VIEW].click()
    esperar(lambda: w.tbl_output.rowCount() == 100)
    assert w.tbl_output.columnCount() == campos + 1
    w.view_buttons[0].click()
    assert w.btn_more.isVisible() and w.fields_stack.currentWidget() is w.tbl_fields
    w.close()


def test_estadisticas_cancelar_desde_ventana(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", grande)
    w.view_buttons[1].click()
    w.btn_calc_stats.click()
    w.btn_cancel.click()
    esperar(lambda: w._detect_worker is None)
    assert "cancelado" in w.lbl_stage.text() and w.tbl_stats.rowCount() == 0 and w.btn_convert.isEnabled()


def test_exportar_estadisticas(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", chico)
    w.view_buttons[1].click()
    w.btn_calc_stats.click()
    esperar(lambda: w._detect_worker is None)
    for nombre, filtro in (("e.csv", "CSV para Excel (*.csv)"), ("e.html", "Página HTML (*.html)")):
        QFileDialog.getSaveFileName = staticmethod(lambda *a, n=nombre, f=filtro, **k: (str(tmp / n), f))
        w._export_stats()
        assert mensajes[-1][0] == "Exportado", mensajes
    lineas = (tmp / "e.csv").read_text(encoding="utf-8-sig").splitlines()
    assert lineas[0].startswith("Campo;Tipo;Aviso;Filas;Distintos") and len(lineas) >= 1 + len(w.items[0].header.fields)
    pagina = (tmp / "e.html").read_text(encoding="utf-8")
    assert pagina.count("<tr>") == 1 + len(w.items[0].header.fields) and "http" not in pagina
    (tmp / "ocupado.csv").mkdir()
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(tmp / "ocupado.csv"), "CSV para Excel (*.csv)"))
    w._export_stats()
    assert mensajes[-1][0] == "No se pudo exportar", mensajes


def test_espacio_en_disco(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", chico)
    _estimado(w)
    assert "Salida estimada" in w.lbl_estimate.text() and "Libres en" in w.lbl_estimate.text()
    assert not w.lbl_estimate.property("estado")
    original, respuesta, preguntas = analisis.free_space, [QMessageBox.No], []
    QMessageBox.question = staticmethod(lambda _p, titulo, texto, *a, **k: (preguntas.append(titulo), respuesta[0])[1])
    analisis.free_space = lambda _c: ("X:", 10)
    try:
        w._schedule_estimate()
        _estimado(w)
        assert w.lbl_estimate.property("estado") == "aviso" and "no alcanzar" in w.lbl_estimate.text()
        w.start_batch(inspect_only=False)
        assert w._worker is None and preguntas == ["Puede faltar espacio"]
        respuesta[0] = QMessageBox.Yes
        convertir(w)
        assert w.results[0]["status"] == "OK"
    finally:
        analisis.free_space = original


def test_tareas_cortas_repetidas(tmp: Path, chico: Path, grande: Path) -> None:
    """Antes la aplicación se cerraba sola cada tanto al terminar una vista previa o una estimación."""
    w = ventana(tmp / "out", chico)
    w.view_buttons[2].click()
    w._estimate_timer.setInterval(0)
    for _ in range(60):
        w._previews.clear()
        w._refresh_preview_view()
        w._schedule_estimate()
        esperar(lambda: w._preview_worker is None and w._estimated is not None and w._estimate_worker is None)
        assert w.tbl_preview.rowCount() == 100
    w._previews.clear()
    w._refresh_preview_view()
    w._schedule_estimate()
    w.close()  # cerrar con las tareas en curso
    assert not w.isVisible()


def test_registro_conversion(tmp: Path, chico: Path, grande: Path) -> None:
    html_qvd = tmp / "html.qvd"
    _qvd_sintetico(html_qvd)
    w = ventana(tmp / "out", html_qvd)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w.cmb_csv_compression.setCurrentIndex(w.cmb_csv_compression.findData("zip"))
    esperar(lambda: w._delim_state()[0] == "listo" and w._scan_worker is None)
    w.items[0].clean_cols.add("TXT")
    convertir(w)
    tareas = {t.title: t for t in w.log.tasks}
    assert set(tareas) == {"Revisión del separador CSV", "Conversión"}, list(tareas)
    t = tareas["Conversión"]
    assert [s.key for s in t.steps] == ["read", "clean", "write", "verify", "profile"]
    assert all(s.state == "ok" and s.secs is not None for s in t.steps), t.steps
    assert t.state == "aviso" and [e for e, n in t.notes if "número de: DUAL" in n] == ["aviso"], t.notes
    assert sum(s.secs for s in t.steps) <= t.secs + 0.5
    texto = w.txt_log.toPlainText()
    for parte in ("✓ Limpieza", "✓ Escritura del CSV y compresión ZIP", "sin diferencias", "Tiempo total:", "TXT_LIMPIO"):
        assert parte in texto, (parte, texto)
    assert "RecordByteSize" not in texto and "RecordByteSize" in w.log.technical_text()
    antes = len(w.log.tasks)
    convertir(w)
    assert len(w.log.tasks) > antes, "el registro conserva lo anterior"


def test_tipo_sugerido_en_textos(tmp: Path, chico: Path, grande: Path) -> None:
    """La muestra solo descarta: el tipo sugerido es el mismo que analizando todas las filas."""
    import duckdb

    n = 50_000  # más que la muestra
    enteros = [str(i % 900 + 100) for i in range(n)]
    columnas = {
        "entero": (enteros, "INTEGER (int32)"),
        "entero_salvo_el_ultimo": (enteros[:-1] + ["x"], "VARCHAR (óptimo)"),
        "ceros": (["0" + v for v in enteros], "VARCHAR (mantener: tiene ceros a la izquierda)"),
        "con_espacios": ([v + " " * 40 for v in enteros], "INTEGER (int32)"),
        "largo_al_final": (enteros[:-1] + ["9" * 40], "VARCHAR (óptimo)"),
        "decimal": ([v + ",5" for v in enteros], "DOUBLE / DECIMAL"),
        "fecha": ([f"{i % 28 + 1:02d}/03/2024" for i in range(n)], "DATE"),
        "fecha_hora": ([f"2024-03-{i % 28 + 1:02d} 10:20:30" for i in range(n)], "TIMESTAMP"),
        "bandera": (["S", "N"] * (n // 2), "BOOLEAN (mapeando flags)"),
        "nulos_y_entero": ([None] * (n - 5) + ["1234"] * 5, "INTEGER (int32)"),
        "todo_nulo": ([None] * n, "100% NULL"),
        "texto": ([f"nota número {i} con un texto largo cualquiera" for i in range(n)], "VARCHAR (óptimo)"),
    }
    ruta = tmp / "textos.parquet"
    cqvd.pq.write_table(cqvd.pa.table({k: cqvd.pa.array(v, cqvd.pa.string()) for k, (v, _r) in columnas.items()}), ruta)
    con, muestra = duckdb.connect(), cqvd._VARCHAR_SAMPLE_ROWS
    try:
        for nombre, (valores, esperado) in columnas.items():
            for agrupar in (False, True):
                cqvd._VARCHAR_SAMPLE_ROWS = muestra
                rapido = cqvd._classify_varchar_column(con, cqvd._sql_str(ruta), nombre, n, group_values=agrupar)
                cqvd._VARCHAR_SAMPLE_ROWS = (n,)
                completo = cqvd._classify_varchar_column(con, cqvd._sql_str(ruta), nombre, n, group_values=agrupar)
                assert rapido[1] == esperado and rapido[0] == valores.count(None), (nombre, rapido)
                assert rapido == completo, (nombre, rapido, completo)
    finally:
        cqvd._VARCHAR_SAMPLE_ROWS = muestra
        con.close()


def test_registro_separa_corridas(tmp: Path, chico: Path, grande: Path) -> None:
    import registro

    log = registro.Log()
    for titulo, lote in (("Detección de HTML", None), ("Conversión", 1), ("Conversión", 1), ("Estadísticas", None), ("Conversión", 2)):
        t = log.begin(titulo)
        t.batch = lote
        t.finish()
    partes = log.to_text().split(registro.RULE)
    # De la más nueva a la más vieja: cada corrida con su preparación, y los archivos de un lote juntos.
    assert [[l.split("  ")[0] for l in p.splitlines() if l] for p in partes] == [
        ["Conversión", "Estadísticas"], ["Conversión", "Conversión", "Detección de HTML"]]
    assert log.to_html().count("─" * 20) >= 1
    w = ventana(tmp / "out", chico)
    convertir(w)
    convertir(w)
    assert w.txt_log.toPlainText().count(registro.RULE) == 1


def test_registro_errores_y_botones(tmp: Path, chico: Path, grande: Path) -> None:
    roto = tmp / "roto.qvd"
    roto.write_bytes(chico.read_bytes())
    w = ventana(tmp / "out", roto)
    roto.write_bytes(chico.read_bytes()[:-500])
    convertir(w)
    t = next(t for t in w.log.tasks if t.title == "Conversión")
    assert t.state == "error" and [s.state for s in t.steps][:2] == ["error", "pendiente"], t.steps
    assert "#ff7b72" in w.txt_log.toHtml().lower() and "× Lectura del archivo" in w.txt_log.toPlainText()
    w.btn_log_copy.click()
    assert "Copiado" in w.btn_log_copy.text()
    esperar(lambda: w.btn_log_copy.text() == "Copiar")
    assert "×" in app.clipboard().text() and "Traceback" not in app.clipboard().text()
    w.btn_log_tech.click()
    assert "Traceback" in app.clipboard().text()
    destino = tmp / "registro.txt"
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(destino), ""))
    w._save_log()
    assert "Traceback" in destino.read_text(encoding="utf-8-sig")
    w._clear_log()
    assert not w.log.tasks and "Todavía no" in w.txt_log.toPlainText()


def test_registro_analisis(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", chico)
    w._run_autodetect()
    esperar(lambda: w._detect_worker is None)
    w._run_stats()
    esperar(lambda: w._detect_worker is None)
    assert [(t.title, t.state) for t in w.log.tasks] == [("Detección de HTML", "ok"), ("Estadísticas", "ok")]
    w.tbl_files.selectRow(0)
    w._run_stats()
    w._detect_worker.cancel_event.set()
    esperar(lambda: w._detect_worker is None)
    assert w.log.tasks[-1].state in ("cancelado", "ok") and not w.log.running
    import registro
    assert [registro.format_secs(x) for x in (0.01, 0.34, 42, 77, 7500)] == [
        "menos de 0,1 s", "0,3 s", "42 s", "1 min 17 s", "2 h 05 min"]


def test_texto_html_en_tooltip(tmp: Path, chico: Path, grande: Path) -> None:
    assert "&lt;b&gt;" in gui._plain_tooltip("<b>x</b>", 100)


def test_filtro_formula(tmp: Path, chico: Path, grande: Path) -> None:
    import filtros as f

    assert f.parse_formula("1 y no (2 O 3)", 3) == ("and", ("cond", 0), ("not", ("or", ("cond", 1), ("cond", 2))))
    assert f.parse_formula("1 OR 2 AND NOT 3", 3) == ("or", ("cond", 0), ("and", ("cond", 1), ("not", ("cond", 2))))
    for texto, parte in (("", "Escribí"), ("1 Y", "incompleta"), ("1 2", "falta Y u O"), ("(1 Y 2", "cerrar"),
                         ("1 Y 2)", "Sobra"), ("1 Y 3", "no existe"), ("1", "no usa la condición 2"), ("1 X 2", "«X»"),
                         ("Y 1", "antes de «Y»"), ("1 & 2", "«&»"), ("()", "falta una condición")):
        try:
            f.parse_formula(texto, 2)
        except f.FilterError as exc:
            assert parte in str(exc), (texto, str(exc))
        else:
            raise AssertionError(texto)
    assert [f.parse_number(x) for x in ("1.234,5", "1234.5", "-3", "1.234.567", "0.125", ",5")] == [
        1234.5, 1234.5, -3, 1234567, 0.125, 0.5]
    for malo in ("1.234", "abc", "", "1,2,3"):
        try:
            f.parse_number(malo)
        except f.FilterError:
            continue
        raise AssertionError(malo)
    C, F = f.Condition, f.RowFilter
    tipos = {"F": f.FECHA, "N": f.NUMERO, "T": f.TEXTO}
    for cond in (C("F", "gt", "31/02/2024"), C("N", "gt", "x"), C("T", "contains", " "), C("Z", "eq", "1"),
                 C("F", "between", "02/01/2024", "01/01/2024"), C("N", "contains", "1"), C("T", "in", " ; ")):
        try:
            f.validate(F((cond,)), tipos)
        except f.FilterError as exc:
            assert str(exc).startswith("Condición 1: "), exc
        else:
            raise AssertionError(cond)


def test_filtro_textos_y_vacios(tmp: Path, chico: Path, grande: Path) -> None:
    import filtros as f

    textos = ["Finalizado", "FINALIZADO ayer", "<p>finaliz&oacute;</p>", "Finalizó", None, "", "año 50% (a) x.y", "ano",
              "A&amp;B", "pendiente", " Finalizado ", "a.b"]
    q = crear_qvd(tmp / "t.qvd", {"T": ("UNKNOWN", textos), "N": ("UNKNOWN", [1, 2.5, None, 4, 5, 6, 7, 8, 9, 10, 11, 12])})

    def filas(*conds, **k) -> list[int]:
        return f.count_rows(q, f.RowFilter(tuple(conds), **k)).tolist()

    C = f.Condition
    casos = [
        (C("T", "contains", "finalizado"), [0, 1, 10]), (C("T", "contains", "finalizado", exact=True), []),
        (C("T", "contains", "Finalizado", exact=True), [0, 10]), (C("T", "contains", "finalizo"), [2, 3]),
        (C("T", "contains", "finalizó", exact=True), [2]), (C("T", "contains", "año"), [6]), (C("T", "contains", "ano"), [7]),
        (C("T", "contains", "50%"), [6]), (C("T", "contains", "(a)"), [6]), (C("T", "contains", "x.y"), [6]),
        (C("T", "contains", "a&b"), [8]), (C("T", "eq", "finalizado"), [0, 10]), (C("T", "starts", "fin"), [0, 1, 3, 10]),
        (C("T", "ends", "AYER"), [1]), (C("T", "in", "Ano; PENDIENTE;finalizó"), [3, 7, 9]),
        (C("T", "in", "ano\r\na&b\r\n"), [7, 8]), (C("T", "empty"), [4, 5]), (C("T", "not_empty"), [0, 1, 2, 3, 6, 7, 8, 9, 10, 11]),
        (C("T", "ne", "finalizado"), [1, 2, 3, 4, 5, 6, 7, 8, 9, 11]),
        (C("N", "gt", "2,5"), [3, 4, 5, 6, 7, 8, 9, 10, 11]), (C("N", "eq", "2.5"), [1]), (C("N", "empty"), [2]),
        (C("N", "ne", "4"), [0, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11]), (C("N", "in", "4; 2,5; 99"), [1, 3]),
        (C("N", "in", "4, 5, 6"), [3, 4, 5]), (C("N", "between", "5", "7"), [4, 5, 6]),
    ]
    for cond, esperado in casos:
        assert filas(cond) == esperado, (cond, filas(cond), esperado)
    t, j = C("T", "contains", "finalizado"), C("N", "gt", "1")
    assert filas(t, j) == [1, 10] and filas(t, j, mode="any") == [0, 1] + list(range(3, 12))
    # Un vacío no cumple la condición, así que entra en su negación.
    assert filas(t, j, mode="formula", formula="NO (1 Y 2)") == [0, 2, 3, 4, 5, 6, 7, 8, 9, 11]
    try:
        filas(C("T", "gt", "3"))
    except f.FilterError as exc:
        assert exc.field == "T" and exc.kind == f.TEXTO and "de texto" in str(exc), exc
    else:
        raise AssertionError("un operador de número sobre textos tiene que avisar")
    assert f.field_kinds(cqvd.parse_qvd_header(q)) == {"T": f.TEXTO, "N": f.NUMERO}


def test_filtro_contra_duckdb(tmp: Path, chico: Path, grande: Path) -> None:
    import duckdb
    import filtros as f

    C = f.Condition
    procesar(chico, tmp)
    todo = f"read_parquet('{(tmp / 'chico.parquet').as_posix()}')"
    con = duckdb.connect()
    fecha = str(con.execute(f"SELECT CAST(quantile_disc(FECHA_ALTA, 0.5) AS DATE) FROM {todo}").fetchone()[0])
    casos = [
        ([C("FECHA_ALTA", "gt", fecha)], "all", "", f"CAST(FECHA_ALTA AS DATE) > '{fecha}'"),
        ([C("FECHA_ALTA", "le", fecha)], "all", "", f"CAST(FECHA_ALTA AS DATE) <= '{fecha}'"),
        ([C("FECHA_ALTA", "eq", fecha)], "all", "", f"CAST(FECHA_ALTA AS DATE) = '{fecha}'"),
        ([C("DESCRIPCION", "contains", "cion"), C("COD_CATEGORIA", "gt", "100")], "all", "",
         "strip_accents(lower(DESCRIPCION)) LIKE '%cion%' AND COD_CATEGORIA > 100"),
        ([C("DESCRIPCION", "starts", "a"), C("FECHA_ALTA", "ge", fecha), C("VIGENTE", "eq", "1")], "formula",
         "NOT (1 AND 2) OR 3", f"NOT (coalesce(strip_accents(lower(DESCRIPCION)) LIKE 'a%', false) AND "
         f"coalesce(CAST(FECHA_ALTA AS DATE) >= '{fecha}', false)) OR coalesce(VIGENTE = '1', false)"),
    ]
    for n, (conds, modo, formula, sql) in enumerate(casos):
        rf = f.RowFilter(tuple(conds), modo, formula)
        for fmt, comp, ext in (("parquet", "none", "parquet"), ("csv", "none", "csv"), ("csv", "zip", "zip")):
            r = procesar(chico, tmp / str(n), fmt, comp, row_filter=rf)
            esperado = con.execute(f"SELECT count(*) FROM {todo} WHERE {sql}").fetchone()[0]
            assert 0 < esperado < r["source_rows"] and r["no_of_records"] == esperado, (sql, r["no_of_records"], esperado)
            assert r["status"] == "OK" and r["verification"]["checked_rows"] > 0 and r["output_path"].endswith("chico_filtrado." + ext)
            assert all(p["total_rows"] == esperado for p in r["profiles"]), r["profiles"]
        # Mismas filas, mismos valores y mismo orden que la consulta.
        a = con.execute(f"SELECT * FROM {todo} WHERE {sql}").fetchall()
        assert a == con.execute(f"SELECT * FROM read_parquet('{(tmp / str(n) / 'chico_filtrado.parquet').as_posix()}')").fetchall()


def test_elegir_campos(tmp: Path, chico: Path, grande: Path) -> None:
    import filtros as f

    completa = procesar(chico, tmp)["output_path"]
    antes = Path(completa).read_bytes()
    rf = f.RowFilter((f.Condition("COD_CATEGORIA", "gt", "0"),))
    for fmt, ext in (("parquet", "parquet"), ("csv", "csv")):
        r = procesar(chico, tmp, fmt, export_cols=["VIGENTE", "ORDEN"], clean_html_cols=["DESCRIPCION"], row_filter=rf)
        nombres = ["DESCRIPCION_LIMPIO", "VIGENTE", "ORDEN"]
        assert [p["name"] for p in r["profiles"]] == nombres and r["verification"]["mismatches"] == 0
        salida = tmp / f"chico_filtrado.{ext}"
        if fmt == "parquet":
            assert cqvd.pq.read_schema(salida).names == nombres
        else:
            assert salida.read_text(encoding="utf-8-sig").splitlines()[0].replace('"', "") == ";".join(nombres)
        assert "DESCRIPCION" in r["excluded_columns"] and "COD_CATEGORIA" in r["excluded_columns"]
    assert Path(completa).read_bytes() == antes, "la salida completa no se toca"
    # Sin resultados no se crea nada, ni se modifica una salida filtrada anterior.
    previa = (tmp / "chico_filtrado.parquet").read_bytes()
    r = procesar(chico, tmp, row_filter=f.RowFilter((f.Condition("COD_CATEGORIA", "gt", "99999999"),)))
    assert r["status"] == "NO_ROWS" and (tmp / "chico_filtrado.parquet").read_bytes() == previa and not list(tmp.glob("*.tmp"))
    for malo in ({"export_cols": []}, {"export_cols": ["NO_EXISTE"]}):
        try:
            procesar(chico, tmp / "x", **malo)
        except ValueError as exc:
            assert "campo" in str(exc)
        else:
            raise AssertionError(malo)


def test_filtro_cli(tmp: Path, chico: Path, grande: Path) -> None:
    import subprocess

    base = [sys.executable, str(Path(cqvd.__file__)), str(chico), "-o", str(tmp)]
    r = subprocess.run([*base, "--exclude-columns", "descripcion", "--filter", "DESCRIPCION contiene cion", "--filter",
                        "COD_CATEGORIA > 100", "--filter-combine", "1 AND NOT 2"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "Combinación: 1 AND NOT 2" in r.stdout, r.stdout + r.stderr
    assert "DESCRIPCION" not in cqvd.pq.read_schema(tmp / "chico_filtrado.parquet").names
    r = subprocess.run([*base, "--filter", "COD_CATEGORIA > 99999999"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "SIN FILAS" in r.stdout, r.stdout + r.stderr
    r = subprocess.run([*base, "--filter", "COD_CATEGORIA parecido a 3"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 1 and "No se entiende la condición" in r.stderr, r.stderr
    assert not (tmp / "chico.parquet").exists()


def condicion(w, campo: str, op: str, valor: str = "", valor2: str = "") -> None:
    fila = w.filter_panel.add_condition()
    fila.cmb_field.setCurrentText(campo)
    fila.cmb_op.setCurrentIndex(fila.cmb_op.findData(op))
    fila.set_list(valor) if op == "in" else fila.txt_value.setText(valor)
    fila.txt_value2.setText(valor2)


def test_vista_filtrar(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", chico)
    w._set_fields_view(gui.FILTER_VIEW)
    it, panel = w.items[0], w.filter_panel
    assert panel.lbl_empty.isVisible() and not panel.w_combine.isVisible() and not w.btn_count.isEnabled()
    condicion(w, "COD_CATEGORIA", "gt", "100")
    assert panel.table.rowCount() == 1 and it.is_partial and "parcial" in w.tbl_files.item(0, 1).text()
    assert w.btn_count.isEnabled() and "Contar filas" in panel.lbl_status.text()
    condicion(w, "FECHA_ALTA", "ge", "31/02/2020")
    assert "Condición 2" in panel.lbl_status.text() and not w.btn_count.isEnabled()
    assert panel.side.lbl_title.text() == "Editar condición 2" and "31/02/2020" in panel.editor.lbl_problem.text()
    assert panel.table.item(1, 5).text() == "! Incompleta" and panel.lbl_explain.isHidden()
    assert "Filtro incompleto" in w.tbl_files.item(0, 1).data(Qt.AccessibleDescriptionRole)
    # Con un error no convierte: lleva a la vista del filtro y explica qué corregir.
    w._set_fields_view(0)
    w.start_batch(inspect_only=False)
    assert w._worker is None and "Condición 2" in mensajes[-1][1] and w.fields_stack.currentIndex() == gui.FILTER_VIEW
    panel.edit(1).txt_value.setText("01/01/2020")
    assert "Con filtro" in w.tbl_files.item(0, 1).data(Qt.AccessibleDescriptionRole)
    panel.cmb_mode.setCurrentIndex(panel.cmb_mode.findData("formula"))
    assert panel.txt_formula.text() == "1 Y 2" and panel.txt_formula.isVisible()
    panel.txt_formula.setText("NO (1 Y")
    assert "Revisar" in panel.lbl_formula.text() and not w.btn_count.isEnabled()
    panel.txt_formula.setText("NO (1 Y 2)")
    assert "Válida" in panel.lbl_formula.text() and panel.lbl_explain.text() == (
        "Se incluyen las filas en las que no se cumple que (COD_CATEGORIA es mayor que 100 y además FECHA_ALTA desde 01/01/2020).")
    w.btn_count.click()
    assert not panel.isEnabled() and not w.btn_count.isEnabled() and w.btn_cancel.isEnabled()
    esperar(lambda: w._detect_worker is None)
    n = len(it.matched)
    assert 0 < n < FILAS and (panel.card_in.lbl_value.text(), panel.card_out.lbl_value.text()) == (
        cqvd.format_number(n), cqvd.format_number(FILAS - n))
    # Cada condición dice cuántas filas la cumplen por sí sola, y abajo se ven las primeras del filtro completo.
    solas = [len(gui.filtros.count_rows(chico, gui.filtros.RowFilter((c,)))) for c in it.row_filter.conditions]
    assert [panel.table.item(r, 4).text() for r in (0, 1)] == [cqvd.format_number(x) for x in solas] and it.matched_each == solas
    filas = panel.rows_view.table
    esperar(lambda: filas.rowCount() == min(100, n))
    assert [filas.item(r, 0).text() for r in range(5)] == [str(x + 1) for x in it.matched[:5]]
    assert [filas.horizontalHeaderItem(c).text() for c in range(3)] == ["Fila", "COD_CATEGORIA", "FECHA_ALTA"]
    assert w.log.tasks[-1].title == "Filtro de filas" and w.log.tasks[-1].state == "ok"
    w._set_fields_view(gui.OUTPUT_VIEW)
    esperar(lambda: w.tbl_output.rowCount() == min(100, n))
    # La vista previa es el comienzo de la salida.
    convertir(w)
    res = w.results[0]
    assert res["status"] == "OK" and res["no_of_records"] == n and res["output_path"].endswith("chico_filtrado.parquet"), res
    salida = cqvd.pq.read_table(res["output_path"])
    previa = w._previews[w._preview_key(it, True)]
    assert previa.columns == [c.to_pylist() for c in salida.slice(0, 100).columns]
    assert w.kpi_rows.text() == cqvd.format_number(n) and w.kpi_rows_sub.text().startswith("de 1.200")
    texto = w.txt_log.toPlainText()
    assert "Filtro de filas" in texto and "Combinación: NO (1 Y 2)" in texto, texto
    # Al cambiar una condición, lo contado deja de valer.
    w._set_fields_view(gui.FILTER_VIEW)
    panel.edit(0).txt_value.setText("200")
    assert panel.card_in.lbl_value.text() == "—" and filas.rowCount() == 0
    assert it.matched is None and "Contar filas" in panel.lbl_status.text()
    w._set_fields_view(gui.OUTPUT_VIEW)
    assert w.tbl_output.rowCount() == 0 and "tiene un filtro" in w.lbl_output_msg.text() and w.btn_count_output.isVisible()
    w.btn_count_output.click()  # se puede contar desde ahí mismo
    esperar(lambda: w._detect_worker is None and w.tbl_output.rowCount() > 0)
    assert not w.btn_count_output.isVisible() and "que cumplen el filtro" in w.lbl_fields_meta.text()
    w._set_fields_view(2)
    esperar(lambda: w.tbl_preview.rowCount() == 100)
    assert "Datos originales" in w.lbl_fields_meta.text() and not w.btn_count_output.isVisible()
    w._set_fields_view(gui.FILTER_VIEW)
    panel.edit(1)
    panel.editor.txt_value.setText("01/01/2021")
    assert panel.current() == 1 and it.row_filter.conditions[1].value == "01/01/2021", "sigue elegida mientras se escribe"
    # Sin resultados.
    panel.clear_conditions()
    assert not it.is_partial and "parcial" not in w.tbl_files.item(0, 1).text()
    condicion(w, "COD_CATEGORIA", "in", "99999998\n99999999")
    assert "2 valores" in panel.editor.btn_list.text() and panel.table.item(0, 3).text() == "2 valores"
    antes = Path(res["output_path"]).read_bytes()
    w._ask_existing_outputs = lambda _r: "replace"
    convertir(w)
    assert w.results[0]["status"] == "NO_ROWS" and "Ninguna fila" in w.lbl_result_msg.text()
    assert w.lbl_header_badge.text() == "Con avisos" and Path(res["output_path"]).read_bytes() == antes
    assert "1 sin filas que cumplan el filtro" in w.lbl_stage.text(), w.lbl_stage.text()


def test_vista_exportar_campos(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "out", chico, grande)
    w.tbl_files.selectRow(0)
    filas = {w.tbl_fields.item(r, 2).text(): r for r in range(w.tbl_fields.rowCount())}
    w.act_export_all.trigger()
    assert w.items[0].export_cols == [] and w.items[1].export_cols is None and w.act_export_all.text() == "Exportar todos"
    w.start_batch(inspect_only=False)
    assert w._worker is None and "Exportar" in mensajes[-1][1]
    w.tbl_fields.item(filas["ORDEN"], 0).setCheckState(Qt.Checked)
    w.tbl_fields.item(filas["DESCRIPCION"], 1).setCheckState(Qt.Checked)
    assert w.items[0].export_cols == ["ORDEN"] and w.items[0].ordered_clean_cols == ["DESCRIPCION"]
    esperar(lambda: w._estimated is not None and w._estimate_worker is None)
    w.items[1].included = False
    w._set_fields_view(gui.OUTPUT_VIEW)
    esperar(lambda: w.tbl_output.columnCount() > 0)
    assert [w.tbl_output.horizontalHeaderItem(c).text() for c in range(w.tbl_output.columnCount())] == ["DESCRIPCION_LIMPIO", "ORDEN"]
    convertir(w)
    r = w.results[0]
    assert cqvd.pq.read_schema(r["output_path"]).names == ["DESCRIPCION_LIMPIO", "ORDEN"] and "_filtrado" in r["output_path"]
    # Inspeccionar no depende de lo elegido.
    w.start_batch(inspect_only=True)
    esperar(lambda: w._worker is None)
    assert len(w.results[0]["profiles"]) == 7
    w._set_fields_view(0)
    w.act_export_all.trigger()
    assert w.items[0].export_cols is None and w.act_export_all.text() == "Exportar ninguno"


def test_filtro_cancelar_y_estimar(tmp: Path, chico: Path, grande: Path) -> None:
    import analisis as a
    import filtros as f

    w = ventana(tmp / "out", grande)
    w._set_fields_view(gui.FILTER_VIEW)
    condicion(w, "DESCRIPCION", "contains", "cion")
    w.btn_count.click()
    w._detect_worker.cancel_event.set()
    esperar(lambda: w._detect_worker is None)
    assert w.lbl_header_badge.text() == "Cancelado" and w.items[0].matched is None and w.btn_count.isEnabled()
    esperar(lambda: w._estimated is not None)
    assert "sin descontar el filtro" in w.lbl_estimate.text()
    rf = f.RowFilter((f.Condition("DESCRIPCION", "contains", "cion"),))
    filas = f.count_rows(grande, rf)
    for fmt in ("parquet", "csv"):
        r = procesar(grande, tmp, fmt, export_cols=["DESCRIPCION", "ORDEN"], row_filter=rf)
        est = a.estimate_output_size(grande, fmt, export_cols=["DESCRIPCION", "ORDEN"], row_numbers=filas)
        real = r["output_size_bytes"]
        assert r["verification"]["mismatches"] == 0 and r["no_of_records"] == len(filas)
        assert fmt == "parquet" or 0.7 < est / real < 1.3, (fmt, est, real)


def test_diferencias_no_reemplazan(tmp: Path, chico: Path, grande: Path) -> None:
    """Una salida con diferencias se guarda aparte: la anterior, que puede ser buena, no se toca."""
    originales = cqvd.verify_parquet_vs_qvd, cqvd.verify_csv_vs_qvd

    def con_falla(original):
        return lambda *a, **k: {**original(*a, **k), "status": "FAIL", "mismatches": 2,
                                "details": ["Fila 3, col 'DESCRIPCION': QVD='SECRETO' vs Parquet='OTRO'"]}

    cqvd.verify_parquet_vs_qvd, cqvd.verify_csv_vs_qvd = map(con_falla, originales)
    try:
        for fmt, comp, ext in (("parquet", "none", ".parquet"), ("csv", "gzip", ".csv.gz"), ("csv", "zip", ".zip")):
            previa, aparte = tmp / f"chico{ext}", tmp / f"chico.con_diferencias{ext}"
            previa.write_bytes(b"PREVIO")
            r = procesar(chico, tmp, fmt, comp)
            assert r["status"] == "VERIFY_FAIL" and previa.read_bytes() == b"PREVIO", (ext, r["status"])
            assert Path(r["output_path"]) == aparte and aparte.stat().st_size > 100, r["output_path"]
        assert not list(tmp.glob("*.tmp"))
        w = ventana(tmp / "out", chico)
        w.chk_save_report.setChecked(True)
        convertir(w)
        assert sorted(p.name for p in (tmp / "out").iterdir()) == [
            "chico.con_diferencias.parquet", "chico.con_diferencias.report.json"]
        aviso = w.lbl_result_msg.text()
        assert "chico.con_diferencias.parquet" in aviso and "2 diferencias" in aviso, aviso
        assert "anterior" not in aviso, "no había una salida anterior"
        (tmp / "out" / "chico.parquet").write_bytes(b"PREVIO")
        convertir(w)
        assert "anterior no se modificó" in w.lbl_result_msg.text(), w.lbl_result_msg.text()
    finally:
        cqvd.verify_parquet_vs_qvd, cqvd.verify_csv_vs_qvd = originales
    assert procesar(chico, tmp)["status"] == "OK" and (tmp / "chico.parquet").read_bytes() != b"PREVIO"


def test_aviso_dual(tmp: Path, chico: Path, grande: Path) -> None:
    """Si un campo guarda número y texto, y el texto no alcanza para recuperar el número, se avisa."""
    q = crear_qvd(tmp / "d.qvd", {
        "IMPORTE": ("MONEY", [(1234.5, "$ 1.234,50"), (10.0, "$ 10,00"), None]),
        "COMA": ("REAL", [(1.5, "1,5"), (2.5, "2,5"), (3.5, "3,5")]),
        "IGUAL": ("UNKNOWN", [(1, "1"), (0, "0"), (7, "007")]),
        "MIXTO": ("UNKNOWN", [5, (6, "seis"), 8]),
        "TEXTO": ("UNKNOWN", ["a", "b", "c"]),
        "LIBRE": ("UNKNOWN", ["una nota", (1000.0, "1.000"), "otra nota"]),  # texto con algo que parece número
        "FECHA": ("DATE", [(45000.0, "15/03/2023"), (45001.0, "16/03/2023"), (45002.0, "17/03/2023")]),
    })
    for i, (fmt, inspeccion) in enumerate((("parquet", False), ("csv", False), ("parquet", True))):
        w = ventana(tmp / str(i), q)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData(fmt))
        w.start_batch(inspect_only=inspeccion)
        esperar(lambda: w._worker is None)
        res = w.results[0]
        assert res["status"] == "OK" and res["dual_text_columns"] == ["IMPORTE", "COMA", "MIXTO"], res.get("dual_text_columns")
        aviso = w.lbl_result_msg.text()
        assert "IMPORTE, COMA, MIXTO" in aviso and "número" in aviso and "1.234" not in aviso, aviso
        assert w.lbl_header_badge.text() == "Completado" or "aviso" in w.lbl_header_badge.text(), w.lbl_header_badge.text()
        assert "IMPORTE, COMA, MIXTO" in w.txt_log.toPlainText()
    perfil = {p["name"]: p for p in procesar(q, tmp)["profiles"]}
    assert "óptimo" not in perfil["IMPORTE"]["recommendation"], perfil["IMPORTE"]
    # Lo que no se exporta no se avisa, y un archivo sin el problema tampoco.
    assert procesar(q, tmp, export_cols=["IGUAL", "TEXTO", "LIBRE", "FECHA"])["dual_text_columns"] == []
    assert procesar(chico, tmp)["dual_text_columns"] == []


def test_ocultar_valores(tmp: Path, chico: Path, grande: Path) -> None:
    """Al copiar o guardar el registro, los valores de los datos salen ocultos salvo que se destilde."""
    q = crear_qvd(tmp / "s.qvd", {
        "CLAVE": ("UNKNOWN", ["zorro]rojo", "gato, 'gris'", "zorro]rojo"]), "MONTO": ("FIX", [777001, 777002, 777003])})
    original = cqvd.verify_parquet_vs_qvd
    cqvd.verify_parquet_vs_qvd = lambda *a, **k: {
        **original(*a, **k), "status": "FAIL", "mismatches": 1, "details": ["Fila 0, col 'CLAVE': QVD='zorro' vs Parquet='puma'"]}
    try:
        w = ventana(tmp / "out", q)
        w._load_filter_panel()
        w.items[0].row_filter = gui.filtros.RowFilter((gui.filtros.Condition("CLAVE", "contains", "o"),
                                                       gui.filtros.Condition("MONTO", "ge", "777001")))
        convertir(w)
    finally:
        cqvd.verify_parquet_vs_qvd = original
    secretos = ("zorro", "gato", "puma", "777001", "777003")
    assert w.chk_log_hide.isChecked(), "por defecto se ocultan"
    destino = tmp / "registro.txt"
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(destino), ""))
    for oculto in (True, False):
        w.chk_log_hide.setChecked(oculto)
        w.btn_log_tech.click()
        copiado = app.clipboard().text()
        w.btn_log_save.click()
        assert destino.read_text(encoding="utf-8-sig") == copiado
        vistos = [s for s in secretos if s in copiado]
        assert vistos == ([] if oculto else list(secretos)), (oculto, vistos, copiado)
        for util in ("CLAVE", "MONTO", "s.qvd", "Fila 0", "RecordByteSize"):
            assert util in copiado, (oculto, util)


def test_actualizacion_version_del_zip(tmp: Path, chico: Path, grande: Path) -> None:
    act = gui.actualizacion
    assert info_local(zip_portable(tmp, "9.0.0"), "9.0.0").version == "9.0.0"
    try:
        info_local(zip_portable(tmp, "8.0.0"), "9.0.0")
        raise AssertionError("tenía que fallar")
    except act.UpdateError as exc:
        assert "8.0.0" in str(exc) and "9.0.0" in str(exc), exc


def test_paquete_para_publicar(tmp: Path, chico: Path, grande: Path) -> None:
    """El ZIP y la ficha que deja `compilar_portable.py --zip` son los que acepta el botón Actualizar, y llevan las licencias."""
    import compilar_portable as cp

    programa = tmp / "ConversorQVD"
    (programa / "_internal").mkdir(parents=True)
    for nombre in ("ConversorQVD.exe", "ConversorQVD-consola.exe", gui.actualizacion.GUIDE_NAME, "_internal/base.dll"):
        (programa / nombre).write_bytes(b"MZ" + nombre.encode())
    destino, ficha = cp.empaquetar(programa, cqvd.__version__)
    assert destino.name == gui.actualizacion.asset_name(cqvd.__version__), destino.name
    assert ficha.name == gui.actualizacion.sheet_name(cqvd.__version__), ficha.name
    datos = json.loads(ficha.read_text(encoding="utf-8"))
    assert datos["bytes"] == destino.stat().st_size and datos["novedades"], datos
    assert "## " not in cp.novedades("1.8.1", "# C\n\n## 1.9.0 (x)\n\nnuevo\n\n## 1.8.1 (x)\n\nviejo\n\n## 1.8.0\n\nmás\n")
    assert cp.novedades("1.8.1", "## 1.9.0\n\nnuevo\n\n## 1.8.1 (x)\n\nviejo\n") == "viejo"
    try:
        cp.novedades("9.9.9", "## 1.9.0\n\nnuevo\n")
        raise AssertionError("sin novedades no se empaqueta")
    except SystemExit:
        pass
    assert "Licencias" in gui.actualizacion.OWN_ITEMS


def test_version_en_documentos(tmp: Path, chico: Path, grande: Path) -> None:
    raiz = Path(__file__).resolve().parents[1]
    assert f"**Versión {cqvd.__version__}**" in (raiz / "README.md").read_text(encoding="utf-8")
    cambios = re.findall(r"^## (\S+)", (raiz / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    assert cambios[0] == cqvd.__version__, cambios[0]
    guia = (raiz / "Guia_de_uso_ConversorQVD.html").read_text(encoding="utf-8")
    for marca in (f"Versión {cqvd.__version__}<", f"ConversorQVD {cqvd.__version__} ·", f'class="ver">{cqvd.__version__}<'):
        assert marca in guia, f"la guía no es de esta versión: falta {marca}"


def raro(tmp: Path) -> Path:
    """QVD con los valores que más fácil se rompen: nulos, vacíos, saltos de línea, comillas, NaN y duales."""
    return crear_qvd(tmp / "raro.qvd", {
        "N": ("UNKNOWN", [1, None, 3, 4]),
        "T": ("UNKNOWN", ['a\n"b";c', "", "<b>ñ</b>&amp;", None]),
        "F": ("REAL", [1.5, float("nan"), None, 1e300]),
        "M": ("UNKNOWN", [5, "x", (6, "seis"), (1.5, "1,5")]),
        "D": ("DATE", [45000, 45001, None, 45003]),
        "H": ("TIMESTAMP", [45000.123456, 45001.5, None, 2.0]),
        "V": ("UNKNOWN", [None] * 4),
    })


def test_lector_por_lotes(tmp: Path, chico: Path, grande: Path) -> None:
    """El lector sirve solo, sin el conversor: elige campos y filas, y entrega lo mismo con cualquier lote."""
    import subprocess

    import duckdb
    import numpy as np
    from lector import QvdReader

    codigo = "import sys, lector; print(sorted({'conversor_qvd', 'duckdb', 'PyQt5'} & set(sys.modules)))"
    r = subprocess.run([sys.executable, "-B", "-c", codigo], cwd=Path(cqvd.__file__).parent, capture_output=True, text=True)
    assert r.stdout.strip() == "[]", r.stdout + r.stderr

    tabla = cqvd.pq.read_table(procesar(chico, tmp)["output_path"])
    with QvdReader(chico) as q:
        for lote in (1, 7, 500, 5000, None):
            partes = list(q.batches(chunk_rows=lote))
            assert lote is None or max(b.num_rows for b in partes) <= lote
            assert cqvd.pa.Table.from_batches(partes).equals(tabla), lote
        filas = np.array([5, 6, 1199])
        assert cqvd.pa.Table.from_batches(list(q.batches(filas, 2))).equals(tabla.take(filas))
        assert [b.num_rows for b in q.batches(filas[:0])] == [0]
    with QvdReader(chico, ["VIGENTE", "COD_PRODUCTO"]) as q:
        assert q.schema.names == ["COD_PRODUCTO", "VIGENTE"], "respeta el orden del archivo"
        flujo = cqvd.pa.RecordBatchReader.from_batches(q.schema, q.batches(chunk_rows=100))
        assert duckdb.sql("select count(*), min(COD_PRODUCTO) from flujo").fetchall()[0] == (
            1200, cqvd.pc.min(tabla["COD_PRODUCTO"]).as_py())
        q.drop(["VIGENTE"])
        assert next(q.batches()).schema.names == ["COD_PRODUCTO"]

    # Al terminar mal también suelta el archivo: en Windows, si quedara tomado, no se podría borrar.
    def cortar(i, n, nombre):
        if i == 2:
            raise RuntimeError("cortado")

    copia = tmp / "copia.qvd"
    copia.write_bytes(chico.read_bytes())
    for abrir, error in ((lambda: QvdReader(copia, on_field=cortar), RuntimeError), (lambda: QvdReader(copia, ["NO"]), KeyError)):
        try:
            abrir()
        except error:
            pass
        else:
            raise AssertionError("tenía que fallar")
    with QvdReader(copia) as q:
        a_medias = q.batches(chunk_rows=10)
        next(a_medias)
        a_medias.close()
    copia.unlink()


def test_verificacion_completa(tmp: Path, chico: Path, grande: Path) -> None:
    """Compara toda la salida: ve lo que la muestra no alcanza, y no da falsas alarmas."""
    formatos = (("parquet", "none"), ("csv", "none"), ("csv", "zip"), ("csv", "gzip"), ("csv", "zstd"))
    vacio = crear_qvd(tmp / "vacio.qvd", {"A": ("UNKNOWN", []), "B": ("FIX", [])})
    for fmt, comp in formatos:
        for q, kw in ((raro(tmp), {"clean_html_cols": ["T"]}), (raro(tmp), {"export_cols": ["T"]}),
                      (raro(tmp), {"export_cols": ["V"]}), (vacio, {}), (chico, {"clean_html_cols": ["DESCRIPCION"]})):
            v = procesar(q, tmp, fmt, comp, verify_full=True, **kw)["verification"]
            assert v["status"] == "OK" and v["level"] == "todas las filas", (fmt, comp, q.name, kw, v)

    n = 20_000
    q = crear_qvd(tmp / "largo.qvd", {"ID": ("FIX", list(range(n))), "TXT": ("UNKNOWN", [f"t{i % 50}" for i in range(n)])})
    fila = next(i for i in range(9000, n) if i not in set(cqvd._sample_indices(n, 1000)))
    original = cqvd.open_writer

    def con_error(*a, **k):
        escritor = original(*a, **k)

        class Roto:
            visto = 0

            def write_batch(self, b):
                i = fila - self.visto
                if 0 <= i < b.num_rows:
                    ids = b.column(0).to_pylist()
                    ids[i] = -1
                    b = cqvd.pa.RecordBatch.from_arrays([cqvd.pa.array(ids, b.schema[0].type), b.column(1)], schema=b.schema)
                self.visto += b.num_rows
                escritor.write_batch(b)

            def close(self):
                escritor.close()

        return Roto()

    cqvd.open_writer = con_error
    try:
        for fmt, comp in formatos[:3]:
            r = procesar(q, tmp / "muestra", fmt, comp)
            assert r["status"] == "OK" and r["verification"]["level"] == "muestra", (fmt, r["verification"])
            r = procesar(q, tmp / "todo", fmt, comp, verify_full=True)
            v = r["verification"]
            assert r["status"] == "VERIFY_FAIL" and v["mismatches"] == 1 and v["checked_rows"] == n, (fmt, v)
            assert v["details"][0].startswith(f"Fila {fila}, col 'ID': QVD={fila} vs "), v["details"]
    finally:
        cqvd.open_writer = original

    # Filas de más, de menos y cortes de lote distintos.
    t = cqvd.pa.table({"a": list(range(10))})
    uno, otro = t.to_batches(max_chunksize=3), t.to_batches(max_chunksize=4)
    assert cqvd.compare_all_rows(uno, otro, "X")["checked_rows"] == 10
    for a, b in ((uno, otro[:-1]), (uno[:-1], otro)):
        try:
            cqvd.compare_all_rows(a, b, "X")
        except AssertionError as exc:
            assert "filas" in str(exc), exc
        else:
            raise RuntimeError("tenía que fallar")


def test_nivel_de_verificacion_visible(tmp: Path, chico: Path, grande: Path) -> None:
    q = crear_qvd(tmp / "l.qvd", {"ID": ("FIX", list(range(8000)))})
    w = ventana(tmp / "out", q, chico)
    assert not w.chk_verify_full.isChecked() and w.chk_verify_full.isEnabled()
    for completa, nivel in ((False, "muestra"), (True, "todas las filas")):
        w.chk_verify_full.setChecked(completa)
        convertir(w)
        w.cmb_result_file.setCurrentIndex(0)
        assert nivel in w.lbl_verify_title.text(), w.lbl_verify_title.text()
        assert w.tbl_batch.item(0, 5).text() == f"0 ({nivel})", w.tbl_batch.item(0, 5).text()
        assert w.tbl_batch.item(1, 5).text() == "0 (todas las filas)", "un archivo chico se compara entero"
        assert f"filas comparadas ({nivel})" in w.txt_log.toPlainText()
    w.chk_verify.setChecked(False)
    assert not w.chk_verify_full.isEnabled()
    convertir(w)
    assert w.lbl_verify_title.text() == "Verificación" and w.kpi_verify.text() == "Sin verificar"


def con_duales(dst: Path) -> Path:
    """Ventas inventadas con campos que guardan número y texto, de las tres formas en que los entrega el lector."""
    n = 300
    return crear_qvd(dst, {
        "ID": ("FIX", list(range(n))),
        "IMPORTE": ("MONEY", [(i % 40 + 0.5, f"$ {i % 40},50") for i in range(n)]),
        "MES": ("UNKNOWN", [None if i % 7 == 0 else (i % 12 + 1, f"mes {i % 12 + 1}") for i in range(n)]),
        "MIXTO": ("UNKNOWN", ["sin dato" if i % 5 == 0 else (i % 9 + 300, f"n° {i % 9}") for i in range(n)]),
        "REVUELTO": ("UNKNOWN", ["s/d" if i % 4 == 0 else 7 if i % 4 == 1 else (2.5, "dos y medio") for i in range(n)]),
        "FECHA": ("DATE", [(45_000 + i % 30, f"día {i % 30}") for i in range(n)]),
        "NOTA": ("UNKNOWN", [f"<p>nota {i % 20}</p>" for i in range(n)]),
    })


def test_numero_o_texto(tmp: Path, chico: Path, grande: Path) -> None:
    q, n = con_duales(tmp / "VENTAS.qvd"), 300
    hdr = cqvd.parse_qvd_header(q)
    assert cqvd.find_dual_fields(hdr) == {"IMPORTE", "MES", "MIXTO", "REVUELTO"}
    esperado = {
        "IMPORTE": [i % 40 + 0.5 for i in range(n)],
        "MES": [None if i % 7 == 0 else i % 12 + 1 for i in range(n)],
        "MIXTO": [None if i % 5 == 0 else i % 9 + 300 for i in range(n)],
        "REVUELTO": [None if i % 4 == 0 else 7.0 if i % 4 == 1 else 2.5 for i in range(n)],
    }
    textos = _parquet(q, tmp / "base")
    import pyarrow.parquet as pq

    base = pq.read_table(textos)
    for fmt in ("parquet", "csv"):
        res = procesar(q, tmp / "num", fmt, dual_modes={c: "numero" for c in esperado}, verify_full=True)
        assert res["status"] == "OK" and res["verification"]["checked_rows"] == n, res
        assert res["dual_text_columns"] == [] and res["dual_only_text"] == {"MIXTO": 1, "REVUELTO": 1}, res
        nulos = {p["name"]: p["null_count"] for p in res["profiles"]}
        assert nulos["MIXTO"] == 60 and nulos["REVUELTO"] == 75
    t = pq.read_table(tmp / "num" / "VENTAS.parquet")
    assert t.schema.names == base.schema.names
    assert [str(t.schema.field(c).type) for c in esperado] == ["double", "int32", "int32", "double"]
    assert {c: t[c].to_pylist() for c in esperado} == esperado
    # Los dos: el texto queda igual y el número va al lado.
    res = procesar(q, tmp / "ambos", dual_modes={"IMPORTE": "ambos", "MIXTO": "ambos"}, verify_full=True)
    t = pq.read_table(tmp / "ambos" / "VENTAS.parquet")
    assert t.schema.names == ["ID", "IMPORTE", "IMPORTE_NUMERO", "MES", "MIXTO", "MIXTO_NUMERO", "REVUELTO", "FECHA", "NOTA"]
    assert t["IMPORTE"].equals(base["IMPORTE"]) and t["IMPORTE_NUMERO"].to_pylist() == esperado["IMPORTE"]
    assert "IMPORTE" not in res["dual_text_columns"] and "MES" in res["dual_text_columns"]
    # Un campo ya numérico admite el pedido; una fecha o un texto sin números, no.
    assert procesar(q, tmp / "ya", dual_modes={"ID": "numero"})["status"] == "OK"
    for campo, parte in (("FECHA", "es una fecha"), ("NOTA", "ningún número")):
        try:
            procesar(q, tmp / "mal", dual_modes={campo: "numero"})
            raise SystemError("tenía que fallar")
        except cqvd.SelectionError as exc:
            assert parte in str(exc), exc
    assert not list((tmp / "mal").glob("*"))


def test_renombrar_campos(tmp: Path, chico: Path, grande: Path) -> None:
    import pyarrow.parquet as pq

    from filtros import Condition, RowFilter

    q = con_duales(tmp / "VENTAS.qvd")
    base = pq.read_table(_parquet(q, tmp / "base"))
    # Todo junto: intercambiar nombres, filtrar por un campo que no se exporta y limpiar uno oculto.
    opciones = dict(
        renames={"ID": "MES", "MES": "ID", "NOTA": "Observación"}, dual_modes={"MES": "ambos"},
        export_cols=["ID", "MES", "NOTA"], clean_html_cols=["NOTA"], verify_full=True,
        row_filter=RowFilter((Condition("IMPORTE", "contains", "$ 1"),)),
    )
    for fmt in ("parquet", "csv"):
        res = procesar(q, tmp / "s", fmt, **opciones)
        assert res["status"] == "OK" and res["verification"]["mismatches"] == 0, res
        assert [p["name"] for p in res["profiles"]] == ["MES", "ID", "ID_NUMERO", "Observación", "Observación_LIMPIO"]
    t = pq.read_table(tmp / "s" / "VENTAS_filtrado.parquet")
    filas = [i for i in range(300) if str(i % 40).startswith("1")]
    assert t["MES"].to_pylist() == filas and t["ID"].to_pylist() == [base["MES"][i].as_py() for i in filas]
    assert t["Observación_LIMPIO"][0].as_py() == f"nota {filas[0] % 20}"
    assert res["renamed_columns"]["NOTA"] == "Observación" and res["clean_html_columns"] == ["Observación"]
    opciones["export_cols"] = ["ID"]
    procesar(q, tmp / "oculto", **opciones)
    assert pq.read_schema(tmp / "oculto" / "VENTAS_filtrado.parquet").names == ["MES", "Observación_LIMPIO"]
    # Nombres repetidos o vacíos: se rechazan antes de escribir. Los de campos que no se exportan no molestan.
    for renames, extra in (({"ID": "mes"}, {}), ({"ID": " "}, {}), ({"ID": "MES_NUMERO"}, {"dual_modes": {"MES": "ambos"}}),
                           ({"ID": "NOTA_LIMPIO"}, {"clean_html_cols": ["NOTA"]}), ({"NO_ESTA": "X"}, {})):
        try:
            procesar(q, tmp / "mal", renames=renames, **extra)
            raise SystemError(f"tenía que fallar: {renames}")
        except cqvd.SelectionError:
            pass
    assert procesar(q, tmp / "bien", renames={"ID": "MES"}, export_cols=["ID"])["status"] == "OK"


def test_salida_tomada_por_un_instante(tmp: Path, chico: Path, grande: Path) -> None:
    """Otro programa que retiene un momento la salida no arruina la conversión; si no la suelta, se avisa."""
    import threading

    import escritores

    nuevo, destino = tmp / "nuevo", tmp / "destino"
    nuevo.write_text("nuevo")
    destino.write_text("anterior")
    f = destino.open()
    threading.Timer(0.4, f.close).start()
    escritores.replace_file(nuevo, destino)
    assert destino.read_text() == "nuevo" and not nuevo.exists()
    nuevo.write_text("otro")
    if os.name == "nt":  # en otros sistemas un archivo abierto se puede reemplazar
        with destino.open():
            try:
                escritores.replace_file(nuevo, destino, wait=0.3)
                raise AssertionError("no avisó")
            except PermissionError:
                pass
        assert destino.read_text() == "nuevo"


def test_constancia_y_solo_cambios(tmp: Path, chico: Path, grande: Path) -> None:
    import hashlib

    import constancia

    q, out = con_duales(tmp / "VENTAS.qvd"), tmp / "s"
    res = procesar(q, out, only_changed=True)
    ficha = constancia.read(out / "VENTAS.parquet.constancia.json")
    salida = out / "VENTAS.parquet"
    assert res["receipt_path"] and ficha["origen"]["sha256"] == hashlib.sha256(q.read_bytes()).hexdigest()
    assert ficha["salida"]["sha256"] == hashlib.sha256(salida.read_bytes()).hexdigest()
    assert ficha["salida"]["filas"] == 300 and ficha["verificacion"]["nivel"] == "todas las filas"
    assert str(tmp) not in json.dumps(ficha), "la constancia no lleva rutas"
    fecha = salida.stat().st_mtime_ns

    def otra(**extra) -> str:
        r = procesar(q, out, only_changed=True, **extra)
        return r.get("skip_reason") or r["status"]

    assert otra() == "unchanged" and salida.stat().st_mtime_ns == fecha
    assert otra(renames={"ID": "NUMERO"}) == "OK" and otra(renames={"ID": "NUMERO"}) == "unchanged"
    # Cambia el QVD, falta la salida, se tocó la salida o se rompió la constancia: se vuelve a convertir.
    os.utime(q, ns=(1, q.stat().st_mtime_ns + 10**9))
    assert otra() == "OK" and otra() == "unchanged"
    salida.unlink()
    assert otra() == "OK"
    salida.write_bytes(b"x")
    assert otra() == "OK"
    (out / "VENTAS.parquet.constancia.json").write_text("{", encoding="utf-8")
    assert otra() == "OK"
    # Sin pedirla, una constancia que ya existe se actualiza: no puede describir una salida anterior.
    procesar(q, out, export_cols=["ID"], output_stem="VENTAS")
    ficha = constancia.read(out / "VENTAS.parquet.constancia.json")
    assert ficha["salida"]["columnas"] == ["ID"] and ficha["salida"]["sha256"] == constancia.sha256(salida)
    procesar(q, tmp / "sin")
    assert [p.name for p in (tmp / "sin").iterdir()] == ["VENTAS.parquet"]
    # Pedir más verificación que la registrada obliga a repetir; un archivo chico ya se compara entero.
    q2 = tmp / "MUCHAS.qvd"
    agrandar(q, q2, 30)
    assert procesar(q2, out, only_changed=True)["verification"]["level"] == "muestra"
    assert procesar(q2, out, only_changed=True).get("skip_reason") == "unchanged"
    assert procesar(q2, out, only_changed=True, verify_full=True)["status"] == "OK"
    assert procesar(q2, out, only_changed=True).get("skip_reason") == "unchanged"
    # Si el QVD cambia durante la conversión, no se publica una salida que mezcle dos versiones.
    original = constancia.sha256

    def y_cambia(ruta, *a):
        os.utime(q, ns=(1, q.stat().st_mtime_ns + 10**9))
        return original(ruta, *a)

    constancia.sha256 = y_cambia
    antes = salida.read_bytes()
    try:
        procesar(q, out, save_receipt=True)
        raise SystemError("tenía que fallar")
    except cqvd.SelectionError as exc:
        assert "cambió mientras" in str(exc)
    finally:
        constancia.sha256 = original
    assert salida.read_bytes() == antes and not list(out.glob("*.tmp"))


def test_solo_cambios_compara_el_contenido(tmp: Path, chico: Path, grande: Path) -> None:
    """Dos QVD distintos con el mismo nombre, tamaño y fecha no se confunden."""
    import constancia

    out = tmp / "s"
    q1, q2 = tmp / "uno" / "MISMO.qvd", tmp / "dos" / "MISMO.qvd"
    for q, ids in ((q1, [1, 2]), (q2, [8, 9])):
        q.parent.mkdir()
        crear_qvd(q, {"ID": ("FIX", ids)})
        os.utime(q, ns=(10**18, 10**18))
    assert q1.stat().st_size == q2.stat().st_size
    ids = lambda: pq_ids(out / "MISMO.parquet")  # noqa: E731
    assert procesar(q1, out, only_changed=True)["status"] == "OK" and ids() == [1, 2]
    assert procesar(q1, out, only_changed=True).get("skip_reason") == "unchanged"
    assert procesar(q2, out, only_changed=True)["status"] == "OK" and ids() == [8, 9]
    # La salida, cambiada por otra del mismo tamaño.
    salida = out / "MISMO.parquet"
    datos = bytearray(salida.read_bytes())
    datos[len(datos) // 2] ^= 1
    salida.write_bytes(datos)
    assert procesar(q2, out, only_changed=True)["status"] == "OK" and ids() == [8, 9]
    # Una constancia por formato: convertir a CSV no obliga a rehacer el Parquet.
    assert procesar(q2, out, "csv", only_changed=True)["status"] == "OK"
    for fmt in ("parquet", "csv"):
        assert procesar(q2, out, fmt, only_changed=True).get("skip_reason") == "unchanged", fmt
    # La de una versión anterior sirve si es de esta salida, y al convertir de nuevo se reemplaza.
    vieja = out / "MISMO.constancia.json"
    (out / "MISMO.parquet.constancia.json").rename(vieja)
    assert constancia.find(out / "MISMO.parquet", "MISMO") == vieja and constancia.find(out / "MISMO.zip", "MISMO") is None
    assert procesar(q2, out, only_changed=True).get("skip_reason") == "unchanged"
    assert procesar(q1, out, only_changed=True)["status"] == "OK" and not vieja.exists()
    assert (out / "MISMO.parquet.constancia.json").exists() and (out / "MISMO.csv.constancia.json").exists()


def pq_ids(path: Path) -> list:
    import pyarrow.parquet as pq

    return pq.read_table(path)["ID"].to_pylist()


def test_consola_base_y_consulta_con_filtro(tmp: Path, chico: Path, grande: Path) -> None:
    import duckdb

    import recetas

    a = crear_qvd(tmp / "VENTAS.qvd", {"ID": ("FIX", [1, 2, 3, 4]), "IMPORTE": ("FIX", [10, 20, 30, 40])})
    b = crear_qvd(tmp / "CLIENTES.qvd", {"ID": ("FIX", [1, 2])})
    base = tmp / "nueva" / "todo.duckdb"

    def tablas() -> dict:
        with duckdb.connect(str(base), read_only=True) as con:
            return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for (t,) in con.execute("SHOW TABLES").fetchall()}

    code, text = cli(a, b, "--format", "duckdb", "-o", base)
    assert code == 0 and "Base guardada" in text and tablas() == {"VENTAS": 4, "CLIENTES": 2}, text
    # Si un archivo falla, la base anterior queda como estaba.
    antes = base.read_bytes()
    code, text = cli(a, b, "--format", "duckdb", "-o", base, "--filter", "IMPORTE > 15")
    assert code == 1 and "quedó como estaba" in text and base.read_bytes() == antes, text
    assert [p.name for p in base.parent.iterdir()] == ["todo.duckdb"]
    for extra in (["-o", tmp / "s"], [], ["-o", base, "--only-changed"], ["-o", base, "--csv-sep", ","]):
        assert cli(a, "--format", "duckdb", *extra)[0] == 2, extra
    # Una receta puede armar la base, y sus filtros valen también en una consulta.
    filtro = filtros.RowFilter((filtros.Condition("IMPORTE", "gt", "15"),))
    partes = [recetas.FileRecipe("VENTAS.qvd", str(a), ["ID", "IMPORTE"], row_filter=filtro), recetas.FileRecipe("CLIENTES.qvd", str(b), ["ID"])]
    receta = tmp / "r.receta.json"
    recetas.save(recetas.Recipe("r", partes, str(base.parent), "duckdb", database="todo.duckdb"), receta)
    assert recetas.load(receta).database == "todo.duckdb"
    code, text = cli("--recipe", receta)
    assert code == 0 and tablas() == {"VENTAS": 3, "CLIENTES": 2}, text
    code, text = cli("--recipe", receta, "--query", "SELECT count(*) AS n FROM VENTAS JOIN CLIENTES USING (ID)", "-o", tmp / "n.csv")
    assert code == 0 and "Filtro de VENTAS" in text and (tmp / "n.csv").read_text("utf-8-sig").replace('"', "").split() == ["n", "1"], text
    b.unlink()  # a una base sin una tabla no se le nota lo que falta
    antes = base.read_bytes()
    code, text = cli("--recipe", receta)
    assert code == 1 and "No se armó la base" in text and base.read_bytes() == antes, text
    assert cli("--recipe", receta, "--query", "SELECT 1 FROM VENTAS")[0] == 2
    sql = "SELECT count(*) AS n FROM VENTAS"
    code, text = cli(a, "--query", sql, "--filter", "IMPORTE > 15", "--filter", "ID = 1", "--filter-combine", "1 OR 2")
    assert code == 0 and "\n4\n" in text.replace("\r", ""), text
    code, text = cli(a, "--query", sql, "--drop-duplicates", "ID")
    assert code == 2 and "con --query no se usa --drop-duplicates" in text, text
    assert cli(a, "--query", sql, "--filter", "NO_ESTA > 15")[0] == 2
    for extra in (["--skip-verify", "--verify-full"], ["--filter-combine", "1"], ["--quality-examples"]):
        assert cli(a, *extra)[0] == 2, extra
    datos = json.loads(receta.read_text("utf-8"))
    for base_mala in ("", "x.txt", "../x.duckdb"):
        datos["salida"]["base"] = base_mala
        try:
            recetas.from_dict(datos)
            raise SystemError(base_mala)
        except recetas.RecipeError:
            pass
    assert "base" not in recetas.to_dict(recetas.Recipe("p", partes))["salida"], "la abre también una versión anterior"


def test_informe_de_calidad_por_consola_sin_datos(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad
    import recetas

    q = crear_qvd(tmp / "T.qvd", {"ETIQUETA": ("ASCII", ["EJEMPLO_RESERVADO", "EJEMPLO_RESERVADO", "otro"])})
    receta, informe = tmp / "r.receta.json", tmp / "qa.html"
    recetas.save(recetas.Recipe("r", [recetas.FileRecipe("T.qvd", str(q), rules=[calidad.Rule("ETIQUETA", "unique")])]), receta)
    assert cli("--recipe", receta, "--quality", informe)[0] == 1 and "EJEMPLO_RESERVADO" not in informe.read_text("utf-8")
    cli("--recipe", receta, "--quality", informe, "--quality-examples")
    assert "EJEMPLO_RESERVADO" in informe.read_text("utf-8")


def test_limpieza_numeros_dudosos_y_vacios(tmp: Path, chico: Path, grande: Path) -> None:
    import limpieza

    for textos in (["0.125", "0.250"], ["1,234", "2,345"], ["$ 1.234", "$ 5"]):
        s = limpieza.suggest(textos)
        assert not s.ops and s.doubt == textos[0], (textos, s)
    assert limpieza.suggest(["0.125", "0.250"]).readings == (125.0, 0.125)
    assert limpieza.suggest(["1.234,50", "0.250"]).ops == ("numero_coma",) and limpieza.suggest(["$ 5", "$ 7"]).ops == ("numero_coma",)
    assert not limpieza.suggest(["01.002.003", "01.002.004"]).ops
    num = lambda t: limpieza.to_number(t, "numero_coma")  # noqa: E731
    assert num("0," + "0" * 350 + "1") is None and num("0,000") == 0 and num("0," + "0" * 20 + "1") == 1e-21
    assert num("100%%") is None and num("USD ARS 100") is None and num("$ 100 USD") == 100 and num("15 %") == 15
    assert limpieza.limpiar("Pe\u0301rez", ("titulo",)) == "P\u00e9rez"
    ops = limpieza.normalize(("html", "vacios", "numero_coma"))
    casos = ["<b>N/A</b>", "N/A", "USD 5", "<p>S/D</p>", "<p>3,25</p>", "1,2"]
    perdidos = lambda c: sum(limpieza.not_converted(t, limpieza.limpiar(t, ops), ops) for t in c)  # noqa: E731
    assert perdidos(casos) == 0 and perdidos([*casos, "a convenir"]) == 1
    q = crear_qvd(tmp / "V.qvd", {"VALOR": ("ASCII", [*casos, "a convenir"])})
    assert procesar(q, tmp / "s", clean_html_cols={"VALOR": ops})["clean_not_converted"] == {"VALOR": 1}


def abrir_limpieza(w: "gui.MainWindow"):
    """Muestra Limpieza del primer archivo y espera la muestra."""
    w.tbl_files.selectRow(0)
    w.tabs.setCurrentIndex(gui.PREPARE)
    w._set_fields_view(gui.CLEAN_VIEW)
    esperar(lambda: w._sample_worker is None and w.clean_panel.table.rowCount())
    return w.clean_panel


def test_limpieza_sugerencias_a_la_vista(tmp: Path, chico: Path, grande: Path) -> None:
    """Las sugerencias se ven, pero ninguna se aplica sola, y el número dudoso lo decide la persona."""
    import seccion_limpieza as sl

    q = crear_qvd(tmp / "F.qvd", {
        "CLIENTE": ("ASCII", ["  Ana", "Luis "]), "ALTA": ("ASCII", ["1/1/2022", "2/1/2022"]), "TASA": ("ASCII", ["0.125", "0.250"]),
        "PAIS": ("ASCII", ["AR", "AR"]), "OBS": ("ASCII", [None, None]), "ID": ("FIX", [1, 2]),
    })
    w = ventana(tmp / "s", q)
    p, it = abrir_limpieza(w), w.items[0]
    texto = lambda campo, col: p.table.item(p.row_of(campo), col).text()  # noqa: E731
    assert not it.clean_cols and not it.excluded, "nada se aplica solo"
    assert w.btn_review_clean.text() == "Revisar sugerencias (5)…"
    assert texto("TASA", sl.STATE) == "Elegir" and texto("ID", sl.STATE) == "Original" and texto("OBS", sl.DOES) == "Se sugiere: no exportar"
    # Lo sugerido no se confunde con lo aplicado: el valor queda como está.
    assert texto("CLIENTE", sl.DOES) == "Se sugiere: espacios" and texto("CLIENTE", sl.LOOKS) == texto("CLIENTE", sl.LOOKS - 1), texto("CLIENTE", sl.DOES)
    p.select(p.row_of("TASA"))
    assert "0,125 con punto decimal" in p.banner.text() and p.format.isVisibleTo(p) and not p.btn_apply.isVisibleTo(p)
    p.format.buttons["numero_punto"].click()
    assert it.clean_specs == {"TASA": ("numero_punto",)} and texto("TASA", sl.LOOKS) == "0,125", texto("TASA", sl.LOOKS)
    # La columna vacía o con un solo valor se puede sacar de la salida.
    p.select(p.row_of("OBS"))
    p.btn_apply.click()
    assert it.excluded == {"OBS"} and texto("OBS", sl.STATE) == "No sale" and "OBS" not in it.clean_cols
    p.select(p.row_of("CLIENTE"))
    p.btn_apply.click()
    assert it.clean_specs["CLIENTE"] == ("extremos",) and w.btn_review_clean.text() == "Revisar sugerencias (2)…"


def test_limpieza_revision(tmp: Path, chico: Path, grande: Path) -> None:
    """La ventana de revisión: una decisión por campo, que se guarda al aceptarla."""
    import revision_limpieza as rl

    q = crear_qvd(tmp / "F.qvd", {
        "CLIENTE": ("ASCII", ["  Ana", "Luis ", "Eva"]), "TASA": ("ASCII", ["0.125", "0.250", "0.500"]), "PAIS": ("ASCII", ["AR"] * 3),
        "NOTA": ("ASCII", ["<p>uno</p>", "<p>dos</p>", "tres"]), "NRO": ("FIX", [1, None, 5]), "RUBRO": ("ASCII", ["a", "b", "c"]),
    })
    w = ventana(tmp / "s", q)
    p, it = abrir_limpieza(w), w.items[0]
    d = rl.ReviewDialog(p, "F.qvd")
    assert [names for _t, names in d._groups] == [["TASA"], ["CLIENTE", "PAIS", "NOTA"], ["NRO", "RUBRO"]], d._groups
    # Un número que se lee de dos maneras no viene elegido; las respuestas muestran el resultado de cada una.
    assert d._name == "TASA" and d._option() is None and not d.btn_accept.isEnabled()
    assert [c.accessibleName() for c in d.cards] == [
        "Coma decimal: 0.125 → 125", "Punto decimal: 0.125 → 0,125", "Dejar como texto: Sin conversión"]
    d.cards[1].click()
    assert d.table.item(0, 1).text() == "0,125" and d.btn_accept.isEnabled() and not it.clean_specs, "todavía no se aceptó"
    d.original.buttons[False].click()
    d.btn_accept.click()
    assert it.clean_specs == {"TASA": ("numero_punto",)} and it.excluded == {"TASA"} and d.decided == {"TASA": rl.DONE}
    # Otra acción se suma a lo sugerido; posponer no cambia nada.
    assert d._name == "CLIENTE" and d._option().ops == ("extremos",)
    d._add("mayusculas")
    assert d._option().ops == ("extremos", "mayusculas") and d.table.item(0, 1).text() in ("ANA", "LUIS")
    d.btn_later.click()
    assert "CLIENTE" not in it.clean_specs and d._name == "PAIS"
    # Dejarla como está se recuerda: no vuelve a sugerirse.
    d.cards[1].click()
    d.btn_accept.click()
    assert "PAIS" not in it.excluded and "PAIS" not in [r.name for r in p.to_review()]
    assert d.btn_rest.text() == "Aceptar el que no tiene avisos"
    d.btn_rest.click()
    assert it.clean_specs["NOTA"] == ("html",) and "2 de 4" not in d.lbl_progress.text() and "3 de 4" in d.lbl_progress.text()
    # A un campo sin sugerencias se le puede agregar una, con lo calculado sobre todas las filas.
    d._go("NRO")
    d._add("completar_media")
    assert not d.btn_accept.isEnabled(), "falta el promedio"
    esperar(lambda: w._values_worker is None and not w._values_wanted)
    app.processEvents()
    assert d.table.item(0, 1).text() == "3" and d.btn_accept.isEnabled(), d.table.item(0, 1).text()
    d.btn_accept.click()
    assert it.clean_specs["NRO"] == ("completar_media",)
    d.txt_find.setText("html")
    assert [d.list.item(i).data(rl.ROW_ROLE) for i in range(d.list.count()) if not d.list.item(i).isHidden()] == [None, "NOTA"]
    d.close()


def test_limpieza_numeros_y_fechas(tmp: Path, chico: Path, grande: Path) -> None:
    """Completar, redondear, atípicos y fechas: lo mismo en Parquet, en CSV, en las estadísticas y por consola."""
    import datetime
    import subprocess

    import limpieza as lz
    import pyarrow.csv as pacsv
    import pyarrow.parquet as pq

    q = crear_qvd(tmp / "N.qvd", {
        "E": ("INTEGER", [1, 2, 2, None, 5, None, 3, 100]), "R": ("REAL", [1.255, None, 3.5, 3.5, 2.0, 1000.0, 2.5, None]),
        "T": ("ASCII", ["a", "a", None, " ", "b", "a", "c", None]), "F": ("DATE", [45000, None, 45000, 45001, 45002, 45000, 45003, 45000]),
        "H": ("TIMESTAMP", [45000.5, None, 45001.25, 45001.25, 45002.0, 45003.0, 45004.0, 45005.5]),
        "C": ("ASCII", ["20-1-3", "27-2", "x", None, "1", "2", "3", "4"]), "M": ("INTEGER", [7, None, 7, 7, None, 1, 1, 9]),
        "Q": ("INTEGER", [10, 11, 12, 13, 14, 15, 900, None]), "V": ("ASCII", [None] * 8),
    })
    dia = lambda d: datetime.date(2023, 3, d)  # noqa: E731
    casos = {
        "E": (("completar_media",), [1, 2, 2, 113 / 6, 5, 113 / 6, 3, 100]),
        "R": (("atipicos_vacios", "redondear_2", "completar_mediana"), [1.26, 2.5, 3.5, 3.5, 2.0, 2.5, 2.5, 2.5]),
        "T": (("completar_moda",), ["a", "a", "a", "a", "b", "a", "c", "a"]),
        "F": (("completar=1/2/2024",), [dia(15), datetime.date(2024, 2, 1), dia(15), dia(16), dia(17), dia(15), dia(18), dia(15)]),
        "H": (("sin_hora", "completar_moda"), [dia(15), dia(16), dia(16), dia(16), dia(17), dia(18), dia(19), dia(20)]),
        "C": (("digitos",), ["2013", "272", None, None, "1", "2", "3", "4"]),
        "M": (("completar_moda",), [7, 7, 7, 7, 7, 1, 1, 9]),
        "Q": (("atipicos_limite", "completar=0"), [10, 11, 12, 13, 14, 15, 19, 0]),
        "V": (("completar=Sin dato",), ["Sin dato"] * 8),
    }
    pedido = {campo: ops for campo, (ops, _r) in casos.items()}
    for formato in ("parquet", "csv"):
        res = cqvd.process_qvd_file(q, tmp / formato, "zstd", 128, False, False, False, False, 1000, False, output_format=formato,
                                    csv_compression="none", clean_html_cols=pedido, verify_full=True)
        assert res["status"] == "OK", res
        assert res["clean_operations"]["E"] == ["completar_media"] and "18,8333" in res["clean_values"]["E"], res["clean_values"]
        salida = res["output_path"]
        tabla = pq.read_table(salida) if formato == "parquet" else pacsv.read_csv(
            salida, parse_options=pacsv.ParseOptions(delimiter=";"),
            convert_options=pacsv.ConvertOptions(column_types={"C_LIMPIO": "string"}, strings_can_be_null=True))
        for campo, (_ops, esperado) in casos.items():
            assert tabla[f"{campo}_LIMPIO"].to_pylist() == esperado, (formato, campo, tabla[f"{campo}_LIMPIO"].to_pylist())
    tipos = {f.name: str(f.type) for f in pq.read_schema(tmp / "parquet" / "N.parquet")}
    assert (tipos["E_LIMPIO"], tipos["M_LIMPIO"], tipos["H_LIMPIO"]) == ("double", "int64", "date32[day]"), tipos
    # Las estadísticas de la columna limpia no tienen vacíos y salen de los mismos valores.
    stats = {s.name: s for s in analisis.compute_field_stats(q, clean=pedido) if s.source}
    assert stats["E_LIMPIO"].nulls == 0 and abs(stats["E_LIMPIO"].mean - 113 / 6) < 1e-9 and stats["V_LIMPIO"].distinct == 1
    # Lo que no sirve para el tipo se avisa y no se aplica.
    res = cqvd.process_qvd_file(q, tmp / "mal", "zstd", 128, False, False, False, False, 1000, False,
                                clean_html_cols={"E": ("tildes",), "T": ("redondear_0",)})
    assert sorted(res["clean_html_skipped"]) == ["E", "T"] and res["status"] == "OK", res["clean_html_skipped"]
    for ops, tipo in ((("completar=x",), "int64"), (("completar_media",), "string"), (("redondear_0",), "date32[day]")):
        assert lz.problem(ops, tipo), (ops, tipo)
    assert not lz.problem(("numero_coma", "completar_media", "redondear_2"), "string")
    try:
        lz.normalize(["completar"])
        raise AssertionError("falta el valor")
    except ValueError as exc:
        assert "completar=0" in str(exc)
    # Si la mitad de las filas vale lo mismo no hay con qué decidir qué es atípico.
    assert lz.resolve(("atipicos_vacios",), "int64", [5, 900], [9, 1]) == ()
    # Por consola.
    muestras = analisis.sample_values(q)
    assert muestras["V"].alone == "vacía" and muestras["E"].alone == "" and muestras["E"].values[0] is None
    con = subprocess.run([sys.executable, "-B", str(Path(cqvd.__file__)), str(q), "--output-dir", str(tmp / "cli"),
                          "--clean", "E=completar_mediana", "--clean", "T=completar=Sin dato"], capture_output=True, text=True, encoding="utf-8")
    assert con.returncode == 0, con.stderr or con.stdout
    tabla = pq.read_table(next((tmp / "cli").glob("*.parquet")))
    assert tabla["E_LIMPIO"].to_pylist()[3] == 2.5 and tabla["T_LIMPIO"].to_pylist()[2] == "Sin dato"


def test_fecha_pegada_entera(tmp: Path, chico: Path, grande: Path) -> None:
    from PyQt5.QtTest import QTest

    import fechas

    campo = fechas.DateLineEdit()
    campo.use_calendar(True)
    _ventanas.append(campo)
    campo.show()
    for pegado, queda in (
        ("31/12/2024", "31/12/2024"), ("2024-08-05", "05/08/2024"), ("2024-08-05 00:00:00", "05/08/2024"), (" 05/08/2024\t", "05/08/2024"),
        ("05082024", "05/08/2024"), ("29/02/2024", "29/02/2024"),
        ("31/12/20245", None), ("12/12/20 10:15", None), ("01/02/2025 y 10/02/2025", None), ("2025-01-02T14:15:00", None),
        ("29/02/2023", None), ("12/12/20", None),
    ):
        for antes in ("", "31/12/2024"):  # también encima de una fecha: solo cambia un carácter
            campo.setText(antes)
            campo.selectAll()
            app.clipboard().setText(pegado)
            QTest.keyClick(campo, Qt.Key_V, Qt.ControlModifier)
            assert campo.text().strip() == (queda or pegado), (pegado, antes, campo.text())
            assert (fechas.read_date(campo.text()) is None) == (queda is None), pegado
            if queda is None:
                QTest.keyClick(campo, Qt.Key_Backspace)
                assert campo.text() == pegado[:-1], "corregirlo a mano no lo rearma"
    campo.setText("")
    QTest.keyClicks(campo, "05122024")
    assert campo.text() == "05/12/2024"
    campo.close_calendar()


def test_campos_nuevos_al_recargar(tmp: Path, chico: Path, grande: Path) -> None:
    q = tmp / "R.qvd"
    crear_qvd(q, {"ID": ("FIX", [1, 2]), "NOMBRE": ("ASCII", ["a", "b"])})
    w = ventana(tmp / "s")
    w._add_input_paths([str(q)])
    it = w.items[0]

    def regenerar(**campos) -> None:
        crear_qvd(q, campos)
        os.utime(q, ns=(1, q.stat().st_mtime_ns + 10**9))
        w._reload_changed()

    marcas = lambda: [t for t, _c in seccion_archivos.file_marks(it)]  # noqa: E731
    it.set_exported({"NOMBRE"}, False)
    regenerar(ID=("FIX", [1, 2]), NOMBRE=("ASCII", ["a", "b"]), NUEVO=("FIX", [5, 6]))
    assert it.export_cols == ["ID"] and it.new_fields == ["NUEVO"] and "1 campo nuevo" in marcas()
    assert "no se exporta: NUEVO" in w.lbl_stage.text() and "sin exportar: NUEVO" in it.new_fields_note()
    it.set_exported({"NUEVO"}, True)
    assert it.export_cols == ["ID", "NUEVO"] and "1 campo nuevo" not in marcas()
    # Con todos los campos, los nuevos entran y se avisa.
    it.set_exported({"NOMBRE"}, True)
    regenerar(ID=("FIX", [1, 2]), OTRO=("FIX", [5, 6]))
    assert it.export_cols is None and it.new_fields == ["OTRO"] and "que se exportan: OTRO" in it.new_fields_note()
    assert "ya no están NOMBRE, NUEVO" in w.lbl_stage.text(), w.lbl_stage.text()


def test_regla_de_un_campo_que_ya_no_esta(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad

    q = crear_qvd(tmp / "V.qvd", {"ID": ("FIX", [1, 2]), "OTRO": ("ASCII", ["a", "b"])})
    w = ventana(tmp / "s")
    w._add_input_paths([str(q)])
    w.tbl_files.selectRow(0)
    it = w.items[0]
    it.rules = [calidad.Rule("NOMBRE", calidad.NOT_EMPTY), calidad.Rule("ID", "unique")]
    w._set_fields_view(gui.QUALITY_VIEW)
    panel = w.quality_panel
    assert panel.table.rowCount() == 2 and "Sin campo" in panel.table.item(0, 0).text()
    assert panel.cards[""].lbl_value.text() == "2" and w.btn_check.isEnabled(), "no impide comprobar las demás"
    editor = panel.edit(0)
    assert editor.cmb_field.currentIndex() == -1 and editor.rule().field == "NOMBRE"
    editor.cmb_field.setCurrentIndex(editor.cmb_field.findText("OTRO"))
    assert [r.field for r in it.rules] == ["OTRO", "ID"] and "Sin campo" not in panel.table.item(0, 0).text()
    it.rules = [calidad.Rule("NOMBRE", calidad.NOT_EMPTY)]
    w._load_quality_panel()
    panel.edit(0).btn_remove.click()
    assert it.rules == []


def test_receta_con_base_desde_la_ventana(tmp: Path, chico: Path, grande: Path) -> None:
    import recetas

    w = ventana(tmp / "s")
    w._add_input_paths([str(chico)])
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("duckdb"))
    w.convert_page.txt_name.setText("mensual")
    w.txt_out_dir.setText(str(tmp))
    w._save_recipe(tmp / "m.receta.json")
    receta = recetas.load(tmp / "m.receta.json")
    assert (receta.output_format, receta.database, receta.only_changed) == ("duckdb", "mensual.duckdb", False)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w.convert_page.txt_name.setText("otro")
    w._open_recipe(tmp / "m.receta.json")
    assert w.convert_page.is_base() and w._single_target()[0] == tmp / "mensual.duckdb"


def cli(*args) -> "tuple[int, str]":
    import subprocess

    r = subprocess.run([sys.executable, "-B", str(Path(cqvd.__file__)), *map(str, args)], capture_output=True, timeout=120)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


SUCIOS = {
    "ID": ("FIX", list(range(8))),
    "NOMBRE": ("UNKNOWN", ["  Ana   Paz ", "JOSÉ", "Ñandú\u200b", "N/A", "Luis\nGil", "ana paz", None, "Eva"]),
    "IMPORTE": ("UNKNOWN", ["$ 1.234,56", "USD 10", "(5,5)", "s/d", "1.000", "-3", "0,5", "sin precio"]),
    "PUNTO": ("UNKNOWN", ["1,234.56", "10.5", "-3", "7", "8", "9", "1,000,000", None]),
    "ALTA": ("UNKNOWN", ["31/12/2024", "2024-02-29", "1-2-2023", "30/02/2024", "S/D", "05.06.2020", None, "1/1/2000"]),
    "HTML": ("UNKNOWN", ["<p>uno</p>", "<b>dos</b>", "tres", "<p> $ 5 </p>", None, "", "a &amp; b", "<br>"]),
    "CODIGO": ("UNKNOWN", ["007", "012", "123", "1", "2", "3", "4", "5"]),
}
LIMPIEZAS = {
    "NOMBRE": ("titulo", "tildes", "extremos", "repetidos", "vacios", "invisibles", "saltos"),
    "IMPORTE": ("numero_coma",), "PUNTO": ("numero_punto",), "ALTA": ("fecha",), "HTML": ("html",),
}


def test_limpieza_valores(tmp: Path, chico: Path, grande: Path) -> None:
    """Números y fechas: solo se convierte lo que está bien escrito; lo demás queda vacío, nunca un valor inventado."""
    import datetime

    import limpieza

    for texto, coma, punto in (
        ("$ 1.234,56", 1234.56, None), ("1.234", 1234, 1.234), ("1,234", 1.234, 1234), ("USD 10", 10, 10), ("1.5", None, 1.5),
        ("(1.200,00)", -1200, None), ("$-5", -5, -5), ("5-", -5, -5), ("U$S 1.000.000", 1e6, None), ("15 %", 15, 15),
        ("12.34.5", None, None), ("$", None, None), ("20-12345678-9", None, None), ("1234567890123456789012", None, None),
        ("1 234,5", 1234.5, None), ("(5", None, None), ("--5", None, None), ("5 pesos", None, None), ("", None, None),
        ("1.234.56", None, None), ("€1'234.50", None, 1234.5),
    ):
        assert (limpieza.to_number(texto, "numero_coma"), limpieza.to_number(texto, "numero_punto")) == (coma, punto), texto
    assert limpieza.to_date("29/02/2024") == datetime.date(2024, 2, 29) and limpieza.to_date("12/31/2024") is None
    assert limpieza.limpiar("  JOSÉ  ñandú\u00a0", ("tildes", "titulo", "repetidos", "extremos", "invisibles")) == "Jose Ñandu"
    sugeridas = lambda *v: limpieza.suggest(v).ops  # noqa: E731
    assert sugeridas("$ 1.234,56", "USD 10", "N/A") == ("vacios", "numero_coma")
    assert sugeridas("1.5", "2.75") == ("numero_punto",) and sugeridas("31/12/2024", "1/2/2023") == ("fecha",)
    assert sugeridas("007", "012") == () and sugeridas("1,5", "1.5") == ("numero_mixto",), "un código no es un número"
    for mal in (("numero_coma", "fecha"), ("mayusculas", "titulo"), ("inventada",)):
        try:
            limpieza.normalize(mal)
        except ValueError:
            continue
        raise AssertionError(mal)


def test_limpieza_conversion(tmp: Path, chico: Path, grande: Path) -> None:
    """La columna limpia sale con su tipo, se verifica contra todas las filas y avisa lo que no se pudo convertir."""
    import datetime

    import pyarrow as pa
    import pyarrow.parquet as pq

    q = crear_qvd(tmp / "SUCIO.qvd", SUCIOS)
    res = procesar(q, tmp / "p", clean_html_cols=LIMPIEZAS, verify_full=True)
    assert res["clean_not_converted"] == {"IMPORTE": 1, "ALTA": 1}, res["clean_not_converted"]
    t = pq.read_table(tmp / "p" / "SUCIO.parquet")
    d = t.to_pydict()
    assert d["NOMBRE_LIMPIO"] == ["Ana Paz", "Jose", "Ñandu", None, "Luis Gil", "Ana Paz", None, "Eva"], d["NOMBRE_LIMPIO"]
    assert d["IMPORTE_LIMPIO"] == [1234.56, 10, -5.5, None, 1000, -3, 0.5, None]
    assert d["PUNTO_LIMPIO"] == [1234.56, 10.5, -3, 7, 8, 9, 1e6, None]
    assert d["ALTA_LIMPIO"] == [
        datetime.date(2024, 12, 31), datetime.date(2024, 2, 29), datetime.date(2023, 2, 1), None, None,
        datetime.date(2020, 6, 5), None, datetime.date(2000, 1, 1),
    ]
    assert t.schema.field("IMPORTE_LIMPIO").type == pa.float64() and t.schema.field("ALTA_LIMPIO").type == pa.date32()
    assert d["IMPORTE"] == SUCIOS["IMPORTE"][1], "el original no cambia"
    # La verificación detecta un número cambiado en la columna limpia.
    import mmap

    mala = t.set_column(t.schema.get_field_index("IMPORTE_LIMPIO"), "IMPORTE_LIMPIO", pa.array([1.0, *d["IMPORTE_LIMPIO"][1:]]))
    pq.write_table(mala, tmp / "mala.parquet")
    hdr = cqvd.parse_qvd_header(q)
    with q.open("rb") as fp:
        mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
        cols = [cqvd.prepare_symbol_column(mm, hdr, fh) for fh in hdr.fields]
        buena = cqvd.verify_parquet_vs_qvd(hdr, mm, cols, tmp / "p" / "SUCIO.parquet", clean_html_cols=LIMPIEZAS)
        mala = cqvd.verify_parquet_vs_qvd(hdr, mm, cols, tmp / "mala.parquet", clean_html_cols=LIMPIEZAS)
        assert (buena["status"], buena["checked_rows"]) == ("OK", 8), buena
        assert (mala["status"], mala["mismatches"]) == ("FAIL", 1) and "IMPORTE_LIMPIO" in mala["details"][0], mala
        cqvd.release_prepared_columns(cols)
        del cols
    # CSV con filtro, sin el campo original y con otro nombre.
    from filtros import Condition, RowFilter

    procesar(
        q, tmp / "c", "csv", clean_html_cols={"IMPORTE": ("numero_coma",), "ALTA": ("fecha",)}, export_cols=["ID"],
        renames={"IMPORTE": "TOTAL"}, row_filter=RowFilter((Condition("ID", "between", "0", "2"),)), verify_full=True,
    )
    salida = next((tmp / "c").glob("*.csv")).read_text(encoding="utf-8-sig").splitlines()
    assert salida[0].replace('"', "") == "ID;TOTAL_LIMPIO;ALTA_LIMPIO" and salida[1] == "0;1234.56;2024-12-31", salida


def test_limpieza_receta_y_consola(tmp: Path, chico: Path, grande: Path) -> None:
    import pyarrow.parquet as pq

    import recetas

    q = crear_qvd(tmp / "SUCIO.qvd", SUCIOS)
    campos = list(SUCIOS)
    archivo = recetas.FileRecipe(
        "SUCIO.qvd", str(q), campos, None, ["IMPORTE", "HTML"], clean_ops={"IMPORTE": ("vacios", "numero_coma")}
    )
    receta = recetas.Recipe("Limpia", [archivo], str(tmp / "r"), only_changed=True)
    ruta = tmp / "limpia.receta.json"
    recetas.save(receta, ruta)
    guardada = json.loads(ruta.read_text(encoding="utf-8"))["archivos"][0]
    assert guardada["limpiar_html"] == ["HTML"] and guardada["limpieza"] == {"IMPORTE": ["vacios", "numero_coma"]}
    leida = recetas.load(ruta)
    assert leida.files[0].engine_options()["clean_html_cols"] == {"HTML": ("html",), "IMPORTE": ("vacios", "numero_coma")}
    assert cli("--recipe", ruta)[0] == 0
    codigo, texto = cli("--recipe", ruta)
    assert codigo == 0 and "SIN CAMBIOS" in texto, texto
    # Otra limpieza del mismo campo es otra salida.
    archivo.clean_ops["IMPORTE"] = ("numero_coma",)
    recetas.save(receta, ruta)
    codigo, texto = cli("--recipe", ruta)
    assert codigo == 0 and "SIN CAMBIOS" not in texto, texto
    # Una receta mal escrita se rechaza entera.
    crudo = json.loads(ruta.read_text(encoding="utf-8"))
    for mal in ({"IMPORTE": ["adivinar"]}, {"IMPORTE": "fecha"}, {"HTML": ["fecha"]}, {"IMPORTE": ["fecha", "numero_coma"]}):
        crudo["archivos"][0]["limpieza"] = mal
        ruta.write_text(json.dumps(crudo), encoding="utf-8")
        try:
            recetas.load(ruta)
        except recetas.RecipeError:
            continue
        raise AssertionError(mal)
    codigo, texto = cli(q, "-o", tmp / "k", "--clean", "alta=fecha", "--clean", "nombre=extremos+repetidos")
    assert codigo == 0 and "no se pudieron convertir" in texto, texto
    assert {"ALTA_LIMPIO", "NOMBRE_LIMPIO"} < set(pq.read_schema(tmp / "k" / "SUCIO.parquet").names)
    codigo, texto = cli(q, "-o", tmp / "k2", "--clean", "ALTA=adivinar")
    assert codigo != 0 and "No se reconoce la limpieza" in texto, texto


def test_limpieza_pantalla(tmp: Path, chico: Path, grande: Path) -> None:
    from PyQt5.QtCore import QItemSelectionModel

    import seccion_limpieza as sl

    q = crear_qvd(tmp / "SUCIO.qvd", SUCIOS)
    w = ventana(tmp / "s", q)
    p, it = abrir_limpieza(w), w.items[0]
    texto = lambda campo, col: p.table.item(p.row_of(campo), col).text()  # noqa: E731
    assert [r.name for r in p.rows()] == list(SUCIOS), "están todos los campos, no solo los de texto"
    assert not it.clean_cols, "las sugerencias no se aplican solas"
    assert texto("CODIGO", sl.DOES) == "Sin cambios" and texto("CODIGO", sl.STATE) == "Original"
    # Una acción en dos campos a la vez.
    p.select(p.row_of("NOMBRE"))
    p.table.selectionModel().select(
        p.table.model().index(p.row_of("CODIGO"), 0), QItemSelectionModel.Select | QItemSelectionModel.Rows
    )
    p.add_action("extremos")
    assert it.clean_specs == {"NOMBRE": ("extremos",), "CODIGO": ("extremos",)} and len(p.chosen_rows()) == 2, it.clean_specs
    p.step_cards["extremos"].remove.click()
    assert not it.clean_specs and not it.clean_ops
    # Tipo de salida, sin el original, y ejemplos con lo que no se puede convertir primero.
    p.select(p.row_of("IMPORTE"))
    p.add_action("numero_coma")
    assert it.clean_specs == {"IMPORTE": ("numero_coma",)} and texto("IMPORTE", sl.STATE) == "1 aviso"
    assert "«sin precio» no se puede convertir: quedará vacío en IMPORTE_LIMPIO. El original se conserva." == p.banner.text(), p.banner.text()
    assert [p.examples.item(0, c).text() for c in range(3)] == ["sin precio", "Vacío", "Revisar"]
    assert p.btn_only.text() == "Ver solo el aviso"
    p.btn_only.click()
    assert p.examples.rowCount() == 1 and p.btn_only.text() == "Ver todos"
    p.original.buttons[False].click()
    assert it.excluded == {"IMPORTE"} and p.columns(p.chosen_rows()[0]) == [("IMPORTE_LIMPIO", "numero")]
    p.add_action("completar=0")
    assert "se va a completar" in p.banner.text() and p.examples.item(0, 1).text().startswith("0"), p.banner.text()
    # Sin la conversión, lo que dependía de ella tiene que servir para un texto o irse.
    p.add_action("redondear_2")
    p.remove_action("numero_coma")
    assert it.clean_specs == {"IMPORTE": ("completar=0",)} or not it.clean_specs, it.clean_specs
    p.edited.emit({"IMPORTE": ("vacios", "numero_coma"), "ALTA": ("vacios",)})
    # La receta lleva y trae las limpiezas.
    receta, antes = it.to_recipe(), it.clean_specs
    w.act_clear_clean.trigger() if len(antes) < 2 else w._clear_current_file_clean_cols()
    assert not it.clean_specs
    it.apply_recipe(receta)
    assert it.clean_specs == antes
    # Vista de salida: dice lo aplicado y muestra los valores limpios.
    p.btn_output.click()
    assert w.fields_stack.currentIndex() == gui.OUTPUT_VIEW
    assert "IMPORTE_LIMPIO: " in w.lbl_out_clean.text() and "número, coma decimal" in w.lbl_out_clean.text() and "ninguno" in w.lbl_out_filter.text()
    esperar(lambda: w.tbl_output.rowCount() == 8)
    # Estadísticas de la columna limpia: se descartan si cambia la limpieza.
    w._set_fields_view(gui.STATS_VIEW)
    w.btn_calc_stats.click()
    esperar(lambda: w._detect_worker is None and w._stats_for(it))
    limpia = next(s for s in w._stats_for(it) if s.name == "IMPORTE_LIMPIO")
    assert (limpia.kind, limpia.minimum, limpia.maximum, limpia.nulls) == ("numero", -5.5, 1234.56, 2), limpia
    it.set_clean("IMPORTE", ("numero_punto",))
    assert "IMPORTE_LIMPIO" not in [s.name for s in w._stats_for(it)]


def test_recetas(tmp: Path, chico: Path, grande: Path) -> None:
    import pyarrow.parquet as pq

    import recetas
    from filtros import Condition, RowFilter

    datos, out = tmp / "datos", tmp / "s"
    datos.mkdir()
    q = con_duales(datos / "VENTAS.qvd")
    campos = [fh.name for fh in cqvd.parse_qvd_header(q).fields]
    archivo = recetas.FileRecipe(
        "VENTAS.qvd", str(q), campos, ["ID", "IMPORTE", "NOTA"], ["NOTA"],
        RowFilter((Condition("ID", "between", "10", "19"), Condition("NOTA", "contains", "Ñ", exact=True)), "formula", "1 Y NO 2"),
        {"ID": "NÚMERO"}, {"IMPORTE": "ambos"},
    )
    receta = recetas.Recipe("Ventas del mes", [archivo], str(out), only_changed=True, verify_full=True)
    ruta = tmp / "ventas.receta.json"
    recetas.save(receta, ruta)
    assert recetas.load(ruta) == receta, "se lee igual que se guardó"
    # Sin rutas, usa las de la receta; la segunda vez no hay cambios.
    log = tmp / "registros" / "tarea.log"
    codigo, texto = cli("--recipe", ruta, "--log", log)
    assert codigo == 0, texto
    t = pq.read_table(out / "VENTAS_filtrado.parquet")
    assert t.schema.names == ["NÚMERO", "IMPORTE", "IMPORTE_NUMERO", "NOTA", "NOTA_LIMPIO"] and t.num_rows == 10
    assert json.loads((out / "VENTAS_filtrado.parquet.constancia.json").read_text(encoding="utf-8"))["receta"] == "Ventas del mes"
    codigo, texto = cli("--recipe", ruta, "--log", log)
    assert codigo == 0 and "SIN CAMBIOS" in texto, texto
    assert log.read_text(encoding="utf-8").count("Código de salida: 0") == 2 and "SIN CAMBIOS" in log.read_text(encoding="utf-8")
    # Otra carpeta: falta un campo → avisa cuál, no convierte y termina con código 1. Lo que no está en la receta se omite.
    otra = tmp / "otra"
    otra.mkdir()
    crear_qvd(otra / "ventas.QVD", {"ID": ("FIX", [1, 2]), "NOTA": ("UNKNOWN", ["a", "b"])})
    con_duales(otra / "DEMAS.qvd")
    codigo, texto = cli(otra, "--recipe", ruta, "-o", tmp / "s2", "--log", log)
    assert codigo == 1 and "falta el campo IMPORTE" in texto and "DEMAS.qvd" in texto, texto
    assert not (tmp / "s2").exists() and "falta el campo IMPORTE" in log.read_text(encoding="utf-8")
    # Falta el archivo entero.
    q.unlink()
    for args in ((), (datos,)):
        codigo, texto = cli("--recipe", ruta, *args)
        assert codigo == 1 and "No se encontró" in texto and "VENTAS.qvd" in texto, texto
    # Comodines, exportando todo: un campo nuevo se avisa y uno que falta es un error.
    con_duales(datos / "MES_01.qvd"), con_duales(datos / "MES_02.qvd")
    recetas.save(recetas.Recipe("Meses", [recetas.FileRecipe("MES_*.qvd", str(datos), campos[:-1])], str(tmp / "s3")), ruta)
    codigo, texto = cli("--recipe", ruta)
    assert codigo == 0 and "no estaban al guardar la receta; se exportan: NOTA" in texto, texto
    assert len(list((tmp / "s3").glob("MES_*.parquet"))) == 2
    assert recetas.FileRecipe("x", fields=[*campos, "OTRO"]).missing_fields(campos) == ["OTRO"]
    # La receta no se mezcla con opciones sueltas, y una receta mal escrita no se adivina.
    codigo, texto = cli("--recipe", ruta, "--format", "csv")
    assert codigo == 2 and "--format" in texto
    buena = recetas.to_dict(receta)
    for cambio in (lambda d: d.update(version=9), lambda d: d["salida"].update(formato="xls"), lambda d: d.update(archivos=[]),
                   lambda d: d["archivos"][0].update(exprtar=["ID"]), lambda d: d["archivos"][0]["filtro"].update(condiciones=[]),
                   lambda d: d["archivos"][0]["filtro"]["condiciones"][0].update(operador="??"),
                   lambda d: d["salida"].update(verificar="sí"), lambda d: d["archivos"][0].update(numero_o_texto={"ID": "x"})):
        mala = json.loads(json.dumps(buena))
        cambio(mala)
        ruta.write_text(json.dumps(mala), encoding="utf-8")
        try:
            recetas.load(ruta)
            raise SystemError(f"tenía que fallar: {mala}")
        except recetas.RecipeError as exc:
            assert ruta.name in str(exc)
    ruta.write_text("hola", encoding="utf-8")
    codigo, texto = cli("--recipe", ruta)
    assert codigo == 2 and "mal escrita" in texto, texto


def test_cli_renombrar_y_dual(tmp: Path, chico: Path, grande: Path) -> None:
    import pyarrow.parquet as pq

    q = con_duales(tmp / "VENTAS.qvd")
    codigo, texto = cli(q, "-o", tmp / "s", "--rename", "id=CLAVE", "--dual", "IMPORTE=numero", "--columns", "ID,IMPORTE", "--receipt")
    assert codigo == 0, texto
    assert pq.read_schema(tmp / "s" / "VENTAS_filtrado.parquet").names == ["CLAVE", "IMPORTE"]
    assert (tmp / "s" / "VENTAS_filtrado.parquet.constancia.json").exists()
    for args in (("--rename", "ID"), ("--rename", "NADA=X"), ("--dual", "ID=otro")):
        codigo, texto = cli(q, "-o", tmp / "s", *args)
        assert codigo == 1 and "ERROR" in texto, texto


def editar_campo(w, fila: int, nombre: str, dual: str = "") -> str:
    """Abre la ventana del campo, la completa y acepta; devuelve el error que mostraba, si no se podía aceptar."""
    visto = []

    def completar(d) -> int:
        d.txt_name.setText(nombre)
        if dual:
            d.cmb_dual.setCurrentIndex(d.cmb_dual.findData(dual))
        visto.append((d.lbl_error.text(), d.cmb_dual is not None))
        return d.Accepted if d.btn_ok.isEnabled() else d.Rejected

    original = gui.FieldDialog.exec_
    gui.FieldDialog.exec_ = completar
    try:
        w._edit_field(fila)
    finally:
        gui.FieldDialog.exec_ = original
    assert not dual or visto[0][1]
    return visto[0][0]


def test_vista_cambiar_campo(tmp: Path, chico: Path, grande: Path) -> None:
    import pyarrow.parquet as pq

    q, out = con_duales(tmp / "VENTAS.qvd"), tmp / "s"
    w = ventana(out, q)
    it = w.items[0]
    assert editar_campo(w, 0, "CLAVE") == "" and w.tbl_fields.item(0, 5).text() == "CLAVE"
    assert "más de una columna" in editar_campo(w, 2, "clave") and it.renames == {"ID": "CLAVE"}
    assert editar_campo(w, 1, "IMPORTE", "ambos") == "" and w.tbl_fields.item(1, 5).text() == "IMPORTE, IMPORTE_NUMERO"
    assert editar_campo(w, 3, "MIXTO", "numero") == "" and w.tbl_fields.item(3, 5).text() == "MIXTO (número)"
    w.tbl_fields.item(6, 1).setCheckState(Qt.Checked)
    assert editar_campo(w, 6, "OBS") == "" and w.tbl_fields.item(6, 5).text() == "OBS, OBS_LIMPIO"
    w.tbl_fields.item(6, 0).setCheckState(Qt.Unchecked)
    assert w.tbl_fields.item(6, 5).text() == "OBS_LIMPIO"
    # Un nombre que se repite recién al limpiar o exportar se avisa antes de convertir.
    it.renames["ID"] = "OBS_LIMPIO"
    w.start_batch(inspect_only=False)
    assert w._worker is None and "más de una columna" in mensajes[-1][1]
    it.renames["ID"] = "CLAVE"
    w.chk_receipt.setChecked(True)
    convertir(w)
    res = w.results[0]
    assert res["status"] == "OK", res
    assert pq.read_schema(out / "VENTAS_filtrado.parquet").names == [
        "CLAVE", "IMPORTE", "IMPORTE_NUMERO", "MES", "MIXTO", "REVUELTO", "FECHA", "OBS_LIMPIO"]
    assert (out / "VENTAS_filtrado.parquet.constancia.json").exists()
    assert "solo texto" in w.lbl_result_msg.text() and "MIXTO" in w.lbl_result_msg.text()
    texto = w._log_full_text()
    assert "Constancia" in texto and "ID → CLAVE" in texto, texto
    # Volver al original deja el campo como estaba.
    assert editar_campo(w, 0, "") == "" and "ID" not in it.renames and w.tbl_fields.item(0, 5).text() == "—"


def test_nombre_en_la_tabla(tmp: Path, chico: Path, grande: Path) -> None:
    """El nombre de salida se cambia en su celda, con F2 o doble clic; uno que no sirve no se guarda."""
    from PyQt5.QtTest import QTest

    w = ventana(tmp / "s", con_duales(tmp / "VENTAS.qvd"))
    it, t = w.items[0], w.tbl_fields
    w.tabs.setCurrentIndex(gui.PREPARE)
    w.activateWindow()

    def abrir(fila: int):
        t.setCurrentCell(fila, 3)  # F2 sirve desde cualquier columna
        t.setFocus()
        app.processEvents()
        QTest.keyClick(t, Qt.Key_F2)
        assert isinstance(w.focusWidget(), gui.QLineEdit), "se abrió la edición"
        return w.focusWidget()

    e = abrir(0)
    assert e.text() == "ID"
    assert e.height() >= e.fontMetrics().height(), "el texto entra en la celda"
    e.setText(" CLAVE ")
    QTest.keyClick(e, Qt.Key_Return)
    app.processEvents()
    assert it.renames == {"ID": "CLAVE"} and t.item(0, gui.NAME_COL).text() == t.item(0, 5).text() == "CLAVE"
    assert "1 cambiado" in [m[0] for m in seccion_archivos.file_marks(it)]
    # Repetido, sin distinguir mayúsculas: Entrar no cierra la edición y se dice por qué.
    e = abrir(2)
    e.setText("clave")
    QTest.keyClick(e, Qt.Key_Return)
    app.processEvents()
    assert w.focusWidget() is e and e.property("invalido") and "más de una columna" in e.accessibleDescription()
    w.txt_field_filter.setFocus()  # al salir de la celda queda el nombre anterior
    app.processEvents()
    assert it.renames == {"ID": "CLAVE"} and t.item(2, gui.NAME_COL).text() == "MES"
    e = abrir(2)
    e.setText("OTRO")
    QTest.keyClick(e, Qt.Key_Escape)
    app.processEvents()
    assert it.renames == {"ID": "CLAVE"}
    e = abrir(0)
    e.clear()
    QTest.keyClick(e, Qt.Key_Return)
    app.processEvents()
    assert it.renames == {} and t.item(0, gui.NAME_COL).text() == "ID"
    # Ninguna otra celda se puede editar.
    assert all(bool(t.item(r, c).flags() & Qt.ItemIsEditable) == (c == gui.NAME_COL) for r in range(7) for c in range(7))


def test_vista_de_salida_igual_a_la_conversion(tmp: Path, chico: Path, grande: Path) -> None:
    """Con filtro, nombres, números y limpieza, la vista muestra las mismas columnas, tipos y valores que el archivo."""
    import pyarrow.parquet as pq

    w = ventana(tmp / "s", con_duales(tmp / "VENTAS.qvd"))
    it = w.items[0]
    vista = lambda: analisis.output_columns(  # noqa: E731
        w._previews[w._preview_key(it, True)], it.excluded, it.clean_cols, it.renames, it.duals)
    it.renames = {"ID": "CLAVE", "NOTA": "OBS", "MIXTO": "COD"}
    it.duals = {"IMPORTE": "ambos", "MIXTO": "numero", "REVUELTO": "ambos", "MES": "numero"}
    it.excluded, it.clean_cols = {"MES", "FECHA"}, {"NOTA", "REVUELTO"}
    w._ask_existing_outputs = lambda _r: "replace"
    for con_filtro in (False, True):
        if con_filtro:
            w._set_fields_view(gui.FILTER_VIEW)
            condicion(w, "ID", "gt", "120")
            w.btn_count.click()
            esperar(lambda: w._detect_worker is None)
        w._set_fields_view(gui.OUTPUT_VIEW)
        esperar(lambda: w._preview_worker is None and w.tbl_output.rowCount() == 100)
        convertir(w)
        salida = pq.read_table(w.results[0]["output_path"]).slice(0, 100)
        assert [n for n, _v, _k in vista()] == salida.schema.names, salida.schema.names
        assert [v for _n, v, _k in vista()] == [c.to_pylist() for c in salida.columns]
        assert [k for _n, _v, k in vista()] == [str(x) for x in salida.schema.types]
        assert [w.tbl_output.horizontalHeaderItem(c).text() for c in range(w.tbl_output.columnCount())] == salida.schema.names
    # Lo que impide convertir se explica en lugar de mostrar una salida que no va a existir.
    it.renames["ID"] = "OBS"
    w._set_fields_view(gui.OUTPUT_VIEW)
    assert "más de una columna" in w.lbl_output_msg.text() and w.tbl_output.columnCount() == 0
    it.renames["ID"], it.duals["NOTA"] = "ID", "numero"
    it.clean_cols.discard("NOTA")
    w._set_fields_view(gui.OUTPUT_VIEW)
    esperar(lambda: w._preview_worker is None)
    assert "solo textos" in w.lbl_output_msg.text(), w.lbl_output_msg.text()


def test_plan_igual_a_lo_que_se_escribe(tmp: Path, chico: Path, grande: Path) -> None:
    """La tabla de Convertir anticipa nombre, filas y columnas de cada salida, con todos los formatos y compresiones."""
    import pyarrow.csv as pacsv
    import pyarrow.parquet as pq

    q, homonimo = con_duales(tmp / "VENTAS.qvd"), tmp / "otra" / "VENTAS.qvd"
    homonimo.parent.mkdir()
    homonimo.write_bytes(chico.read_bytes())
    w = ventana(tmp / "s", q, homonimo)
    w.items[0].excluded, w.items[0].clean_cols, w.items[0].duals = {"MES"}, {"NOTA"}, {"IMPORTE": "ambos"}
    w._ask_existing_outputs = lambda _r: "replace"
    t = w.tbl_plan
    casos = [("parquet", w.cmb_compression, i) for i in range(w.cmb_compression.count())]
    casos += [("csv", w.cmb_csv_compression, i) for i in range(w.cmb_csv_compression.count())]
    for fmt, combo, i in casos:
        w.tabs.setCurrentIndex(gui.CONVERT)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData(fmt))
        combo.setCurrentIndex(i)
        plan = [[t.item(r, c).text() for c in range(3)] for r in range(t.rowCount())]
        assert len(plan) == 2 and plan[0][0] != plan[1][0] and "_filtrado" in plan[0][0], plan
        convertir(w)
        assert [r["status"] for r in w.results] == ["OK", "OK"], (fmt, combo.currentText())
        for (nombre, filas, columnas), res in zip(plan, w.results):
            assert nombre == Path(res["output_path"]).name and filas == cqvd.format_number(res["no_of_records"])
            if fmt == "parquet":
                assert int(columnas) == len(pq.read_schema(res["output_path"]).names)
            elif res["output_path"].endswith(".csv"):
                tabla = pacsv.read_csv(res["output_path"], parse_options=pacsv.ParseOptions(delimiter=";", newlines_in_values=True))
                assert int(columnas) == tabla.num_columns
    assert t.isVisibleTo(w.convert_page) and w.convert_page.lbl_plan_empty.isHidden()


def test_plan_que_va_a_pasar(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "s", con_duales(tmp / "VENTAS.qvd"), chico)
    w.tabs.setCurrentIndex(gui.CONVERT)
    listo = lambda: esperar(lambda: w._existing is not None and w._estimate_worker is None)  # noqa: E731
    nota = lambda r: w.tbl_plan.item(r, 4).text()  # noqa: E731
    assert nota(0) == "Revisando la carpeta…"
    listo()
    assert nota(0) == nota(1) == "Archivo nuevo" and w.tbl_plan.item(0, 3).text() != "—"
    assert "2 archivos Parquet" in w.lbl_stage.text() and w.lbl_note.text().startswith("1.500 filas · ")
    w.chk_receipt.setChecked(True)
    convertir(w)
    w.tabs.setCurrentIndex(gui.CONVERT)
    listo()
    assert "se pregunta" in nota(0)
    w.chk_only_changed.setChecked(True)
    assert "solo si cambió" in nota(0)
    w.chk_skip_existing.setChecked(True)
    assert "se omite" in nota(0)
    w.chk_skip_existing.setChecked(False)
    # Un filtro sin contar no se muestra como cero; uno que no cumple ninguna fila avisa que no crea el archivo.
    w._set_fields_view(gui.FILTER_VIEW)
    condicion(w, "ID", "gt", "9999")
    w.tabs.setCurrentIndex(gui.CONVERT)
    assert w.tbl_plan.item(0, 1).text() == "Sin contar" and "sin contar" in w.lbl_note.text()
    w._set_fields_view(gui.FILTER_VIEW)
    w.btn_count.click()
    esperar(lambda: w._detect_worker is None)
    w.tabs.setCurrentIndex(gui.CONVERT)
    assert w.tbl_plan.item(0, 1).text() == "0" and "no se crea" in nota(0)
    w.filter_panel.clear_conditions()
    w.items[0].renames = {"ID": "NOTA"}
    w._schedule_estimate()
    assert "Falta corregir" in nota(0) and w.tbl_plan.item(0, 2).text() == "—"
    for it in w.items:
        it.included = False
    w._schedule_estimate()
    assert w.tbl_plan.isHidden() and not w.convert_page.lbl_plan_empty.isHidden()


def test_resultado_del_archivo_elegido(tmp: Path, chico: Path, grande: Path) -> None:
    """En Resultados, la lista de archivos muestra el resultado de cada uno."""
    q = con_duales(tmp / "VENTAS.qvd")
    otro = tmp / "otro.qvd"
    otro.write_bytes(chico.read_bytes())
    w = ventana(tmp / "s", q, chico, otro)
    w.items[2].included = False
    w.tbl_files.selectRow(1)
    convertir(w)
    assert w.tabs.currentIndex() == gui.RESULTS and w.cmb_result_file.currentText().startswith(chico.name)
    nota = w.lbl_note.text()
    assert w.btn_open_folder.isEnabled()
    w.tbl_files.selectRow(0)
    assert w.cmb_result_file.currentText().startswith("VENTAS.qvd") and w.kpi_rows.text() == "300" and w.tbl_batch.currentRow() == 0
    w.tbl_files.selectRow(2)
    # Un archivo que no participó no deja a la vista ni al alcance de un botón el resultado de otro.
    assert "otro.qvd no participó en el último proceso." in w.lbl_result_msg.text() and w.lbl_result_msg.isVisible()
    assert w.kpi_rows.text() == "—" and w.tbl_results.rowCount() == 0 and w.cmb_result_file.currentIndex() == -1
    assert not w.btn_open_folder.isEnabled() and not w.btn_export_csv.isEnabled() and not w.tbl_batch.selectedItems()
    w.cmb_result_file.setCurrentIndex(0)
    w.cmb_result_file.activated.emit(0)
    assert w.kpi_rows.text() == "300" and w.tbl_files.currentRow() == 0
    w.tbl_files.selectRow(2)
    w.tbl_files.selectRow(1)
    assert w.lbl_note.text() == nota and w.kpi_rows.text() == "1.200"
    # Y al revés: elegir un resultado marca su archivo en la lista.
    w.tbl_batch.selectRow(0)
    assert w.tbl_files.currentRow() == 0 and w.lbl_fields_title.text() == "VENTAS.qvd" and w.kpi_rows.text() == "300"
    w.cmb_result_file.setCurrentIndex(1)
    w.cmb_result_file.activated.emit(1)
    assert w.tbl_files.currentRow() == 1 and w.tbl_batch.currentRow() == 1 and w.kpi_rows.text() == "1.200"
    w.items.pop(0)  # un archivo que ya no está en la lista no impide ver su resultado
    w._refresh_files_table()
    w.tbl_batch.selectRow(0)
    assert w.kpi_rows.text() == "300"


def test_resultados_sin_nada_y_al_terminar(tmp: Path, chico: Path, grande: Path) -> None:
    """Vacía, la sección lo dice y no ofrece acciones; al terminar un lote se ve el resultado, y la lista lo acompaña."""
    otro = tmp / "otro.qvd"
    otro.write_bytes(chico.read_bytes())
    w = ventana(tmp / "s0")
    w.tabs.setCurrentIndex(gui.RESULTS)
    assert "Todavía no hay resultados" in w.lbl_results_empty.text() and w.lbl_results_empty.isVisible()
    assert not any(b.isEnabled() for b in (w.btn_new_batch, w.cmb_result_file, w.btn_open_folder, w.btn_remove_file, w.btn_clear_files))
    assert w.btn_back.text() == "Volver a Convertir" and "Todavía no se convirtió nada" in w.lbl_stage.text()
    w = ventana(tmp / "s", chico, otro)
    assert w.btn_remove_file.isEnabled() and w.btn_clear_files.isEnabled()
    w.items[1].included = False
    w.tbl_files.selectRow(1)
    convertir(w)
    assert w.kpi_rows.text() == "1.200" and w.tbl_files.currentRow() == 0 and w.btn_open_folder.isEnabled() and w.btn_new_batch.isEnabled()
    w.tabs.setCurrentIndex(gui.CONVERT)
    w.tbl_files.selectRow(1)
    w.tabs.setCurrentIndex(gui.RESULTS)
    assert w.kpi_rows.text() == "—" and "otro.qvd no participó" in w.lbl_result_msg.text()


def test_convertir_pie_y_notas(tmp: Path, chico: Path, grande: Path) -> None:
    """El pie muestra lo que va a ocupar la salida, no los QVD; con solo la consulta no valen las casillas ocultas."""
    w = ventana(tmp / "s", chico)
    w.tabs.setCurrentIndex(gui.CONVERT)
    w.convert_page.set_selected("files", "originals")
    esperar(lambda: w._estimated is not None and not w._estimate_pending())
    total = cqvd._format_size(sum(size for size, _libre in w._estimated))
    assert w.lbl_note.text() == f"1.200 filas · Salida estimada: unos {total}", w.lbl_note.text()
    w.query_panel.set_sql("SELECT * FROM chico")
    w.tabs.setCurrentIndex(gui.QUERY)
    w.query_panel.btn_run.click()
    esperar(lambda: w._query_run is not None and not w._is_busy())
    w.tabs.setCurrentIndex(gui.CONVERT)
    w.chk_skip_existing.setChecked(True)
    w.convert_page.set_selected("query")
    destino = Path(w._planned_outputs()[0].path)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"x")
    w._schedule_estimate()
    esperar(lambda: w._existing is not None)
    assert w.tbl_plan.item(0, 4).text() == "Ya existe: se pregunta antes de reemplazar", w.tbl_plan.item(0, 4).text()
    assert "Salida estimada" not in w.lbl_note.text() and w.chk_skip_existing.isHidden() or not w.convert_page.w_existing.isVisible()
    assert "sin repetirla" in w.convert_page.lbl_query_info.text()
    # El tamaño de una base se sabe recién al guardarla: el pie no lo inventa.
    w.convert_page.set_selected("files")
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("duckdb"))
    esperar(lambda: w._estimated is not None and not w._estimate_pending())
    assert "Salida estimada" not in w.lbl_note.text(), w.lbl_note.text()
    # El error del separador ocupa el ancho de la tarjeta, no una columna angosta.
    w.convert_page.set_selected("files")
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    w.cmb_csv_sep.setCurrentIndex(w.cmb_csv_sep.findData("__custom__"))
    app.processEvents()
    assert w.lbl_sep_error.isVisible() and w.lbl_sep_error.width() > 200
    w.txt_csv_sep_custom.setText("#")
    assert w.lbl_sep_error.isHidden()


def test_base_en_resultados(tmp: Path, chico: Path, grande: Path) -> None:
    """Una base cuenta como una, con sus tablas, y cada tabla dice cuánto ocupa la base entera."""
    otro = tmp / "otro.qvd"
    otro.write_bytes(chico.read_bytes())
    w = ventana(tmp / "s", chico, otro)
    w.tabs.setCurrentIndex(gui.CONVERT)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("duckdb"))
    esperar(lambda: w._existing is not None)
    assert w.tbl_plan.item(0, 4).text() == "Tabla nueva"
    convertir(w)
    assert "1 base guardada · 2 tablas" in w.lbl_stage.text(), w.lbl_stage.text()
    assert w.kpi_size.text() == "—" and w.kpi_size_sub.text().startswith("Toda la base: ")
    w.tabs.setCurrentIndex(gui.CONVERT)
    w._schedule_estimate()
    esperar(lambda: w._existing is not None)
    assert w.tbl_plan.item(0, 4).text() == "Reemplaza la base anterior"


def test_buscar_tabla_o_campo(tmp: Path, chico: Path, grande: Path) -> None:
    """El buscador de Consultar deja las tablas o los campos que coinciden, y sigue valiendo si cambia la lista."""
    q = con_duales(tmp / "VENTAS.qvd")
    w = ventana(tmp / "s", q, chico)
    w.tabs.setCurrentIndex(gui.QUERY)
    p, ventas = w.query_panel, w.query_panel.tree.topLevelItem(0)
    ve = lambda top: [top.child(k).text(0) for k in range(top.childCount()) if not top.child(k).isHidden()]  # noqa: E731
    p.txt_tables.setText("import")
    assert ve(ventas) and all("IMPORT" in x.upper() for x in ve(ventas)) and p.tree.topLevelItem(1).isHidden()
    p.txt_tables.setText("chico")
    assert ventas.isHidden() and len(ve(p.tree.topLevelItem(1))) == p.tree.topLevelItem(1).childCount()
    p.set_tables(p.tables)
    assert p.tree.topLevelItem(0).isHidden()
    p.txt_tables.clear()
    assert not p.tree.topLevelItem(0).isHidden() and len(ve(p.tree.topLevelItem(0))) == p.tree.topLevelItem(0).childCount()


def test_vista_solo_cambios(tmp: Path, chico: Path, grande: Path) -> None:
    q, out = con_duales(tmp / "VENTAS.qvd"), tmp / "s"
    w = ventana(out, q)
    preguntas = []
    w._ask_existing_outputs = lambda rutas: (preguntas.append(rutas), "replace")[1]
    w.chk_skip_existing.setChecked(True)
    w.chk_only_changed.setChecked(True)
    assert not w.chk_skip_existing.isChecked(), "son opciones incompatibles"
    convertir(w)
    convertir(w)
    assert w.results[0].get("skip_reason") == "unchanged" and "no cambiaron" in w.lbl_result_msg.text()
    assert "Sin cambios desde la última conversión" in w._log_full_text()
    editar_campo(w, 0, "CLAVE")
    convertir(w)
    assert w.results[0]["status"] == "OK" and "skip_reason" not in w.results[0] and preguntas == []
    # Una salida sin constancia pudo hacerla otro programa: se pregunta.
    (out / "VENTAS.parquet.constancia.json").unlink()
    convertir(w)
    assert len(preguntas) == 1


def test_vista_recetas(tmp: Path, chico: Path, grande: Path) -> None:
    import recetas
    from filtros import Condition, RowFilter

    datos, out = tmp / "datos", tmp / "s"
    datos.mkdir()
    q1, q2 = con_duales(datos / "VENTAS.qvd"), con_duales(datos / "COMPRAS.qvd")
    w = ventana(out, q1, q2, chico)
    w.items[2].included = False
    it = w.items[0]
    it.excluded, it.clean_cols, it.renames, it.duals = {"MES"}, {"NOTA"}, {"ID": "CLAVE"}, {"IMPORTE": "numero"}
    it.row_filter = RowFilter((Condition("ID", "lt", "50"),))
    a_csv(w, "|")
    w.chk_verify_full.setChecked(True)
    w._save_recipe(tmp / "mia.json")
    ruta = tmp / "mia.receta.json"
    assert ruta.exists() and [f.name for f in recetas.load(ruta).files] == ["VENTAS.qvd", "COMPRAS.qvd"]
    comando = w._recipe_command()
    assert "--recipe" in comando and str(ruta) in comando and str(tmp / "mia.log") in comando
    # En una ventana nueva, abrirla deja todo igual, incluidas las opciones de salida.
    soltar(w)
    w2 = ventana(tmp / "otra")
    mensajes.clear()  # el de abrir sin archivos
    w2._open_recipe(ruta)
    assert mensajes == [] and [i.path.name for i in w2.items] == ["VENTAS.qvd", "COMPRAS.qvd"]
    nuevo = w2.items[0]
    for campo in ("excluded", "clean_cols", "renames", "duals", "row_filter"):
        assert getattr(nuevo, campo) == getattr(it, campo), campo
    assert w2._build_recipe("mia") == w._build_recipe("mia")
    revisado(w2)
    convertir(w2)
    assert [r["status"] for r in w2.results] == ["OK", "OK"] and (out / "VENTAS_filtrado.csv").exists()
    # Lo que ejecuta la línea de comandos es lo mismo.
    antes = (out / "VENTAS_filtrado.csv").read_bytes()
    codigo, texto = cli("--recipe", ruta)
    assert codigo == 0 and (out / "VENTAS_filtrado.csv").read_bytes() == antes, texto
    # Falta un campo que la receta usa y falta un archivo: se avisa, y ese archivo no se convierte a medias.
    soltar(w2)
    q2.unlink()
    crear_qvd(q1, {"ID": ("FIX", [1, 2]), "NOTA": ("UNKNOWN", ["a", "b"])})
    w3 = ventana(out)
    mensajes.clear()  # el de abrir sin archivos
    w3._open_recipe(ruta)
    assert "IMPORTE" in mensajes[-1][1] and "COMPRAS.qvd" in mensajes[-1][1]
    assert not w3.items[0].included and w3.items[0].active_filter is None and not w3.btn_convert.isEnabled()
    ruta.write_text("{", encoding="utf-8")
    w3._open_recipe(ruta)
    assert "mal escrita" in mensajes[-1][1]


def test_copiar_seleccion(tmp: Path, chico: Path, grande: Path) -> None:
    from filtros import Condition, RowFilter

    q1, q2 = con_duales(tmp / "A.qvd"), con_duales(tmp / "B.qvd")
    w = ventana(tmp / "s", q1, q2, chico)
    it = w.items[0]
    it.excluded, it.renames = {"MES", "FECHA"}, {"ID": "CLAVE"}
    it.row_filter = RowFilter((Condition("ID", "lt", "5"),))
    w.tbl_files.selectRow(0)
    w._ask = lambda *_a: False
    w._copy_selection()
    assert not w.items[1].is_partial, "sin confirmar no cambia nada"
    w._ask = lambda *_a: True
    w._copy_selection()
    assert (w.items[1].excluded, w.items[1].renames, w.items[1].row_filter) == (it.excluded, it.renames, it.row_filter)
    assert w.items[1].renames is not it.renames, "cada archivo tiene su copia"
    assert not w.items[2].is_partial and "chico.qvd: ID" in mensajes[-1][1]
    assert "parcial" in w.tbl_files.item(1, 1).text()


def tienda(tmp: Path) -> list[Path]:
    """Cuatro QVD inventados que se relacionan: ventas de dos años, clientes y un archivo con el código como texto."""
    n = 5000
    def ventas(base: int) -> dict:
        return {
            "NRO": ("FIX", list(range(base, base + n))),
            "CLIENTE": ("FIX", [None if i % 97 == 0 else i * 7 % 220 for i in range(n)]),
            "IMPORTE": ("MONEY", [(i % 40 + 0.5, f"$ {i % 40},50") for i in range(n)]),
            "FECHA": ("DATE", [(45_000 + i % 300, f"día {i % 300}") for i in range(n)]),
            "NOTA": ("UNKNOWN", [f"nota «{i % 50}»; ok" for i in range(n)]),
        }
    otra = dict(reversed(list(ventas(9000).items())))
    return [
        crear_qvd(tmp / "VENTAS 2024.qvd", ventas(0)),
        crear_qvd(tmp / "VENTAS_2025.qvd", otra),
        crear_qvd(tmp / "CLIENTES.qvd", {
            "CLIENTE": ("FIX", list(range(200))),
            "NOMBRE": ("UNKNOWN", [f"Persona {i}" for i in range(200)]),
            "nombre": ("UNKNOWN", [f"alias {i % 9}" for i in range(200)]),
            "ORDER": ("FIX", [i % 3 + 1 for i in range(200)]),
        }),
        crear_qvd(tmp / "3-zonas.qvd", {
            "CLIENTE": ("UNKNOWN", [f"{i}" if i % 2 else f"X{i}" for i in range(100)]),
            "ZONA": ("UNKNOWN", ["norte" if i % 3 else "sur" for i in range(100)]),
        }),
    ]


CONSULTAS = (
    "SELECT count(*) FROM VENTAS_2024",
    "SELECT CLIENTE, sum(IMPORTE_NUMERO) t, count(*) FROM VENTAS_2024 GROUP BY ALL",
    "SELECT * FROM VENTAS_2024 WHERE NRO < 50",
    "SELECT c.NOMBRE, count(*) FROM VENTAS_2024 v JOIN CLIENTES c USING (CLIENTE) GROUP BY 1",
    "SELECT v.*, c.\"ORDER\" FROM VENTAS_2024 v LEFT JOIN CLIENTES c ON v.CLIENTE = c.CLIENTE WHERE v.NRO % 9 = 0",
    "SELECT count(*) FROM VENTAS_2024 a JOIN VENTAS_2024 b USING (CLIENTE)",
    "WITH x AS (SELECT * FROM VENTAS_2024) SELECT (SELECT count(*) FROM x), (SELECT max(NRO) FROM x)",
    "WITH x AS (SELECT CLIENTE FROM VENTAS_2024) SELECT * FROM x WHERE CLIENTE = 7",
    "SELECT * FROM VENTAS_2024 UNION ALL BY NAME SELECT * FROM VENTAS_2025",
    "SELECT CLIENTE FROM CLIENTES EXCEPT SELECT CLIENTE FROM VENTAS_2025",
    "SELECT * FROM CLIENTES NATURAL JOIN (SELECT DISTINCT CLIENTE FROM VENTAS_2025)",
    "SELECT v FROM CLIENTES v WHERE v.CLIENTE < 3",
    "SELECT * EXCLUDE (NOTA) FROM VENTAS_2025 WHERE NOTA LIKE '%«7»%'",
    "SELECT COLUMNS('N.*') FROM VENTAS_2025 WHERE CLIENTE IS NULL",
    "SELECT t.b FROM CLIENTES AS t(a, b) WHERE t.a < 5",
    "FROM CLIENTES WHERE CLIENTE IN (SELECT CLIENTE FROM VENTAS_2024 WHERE IMPORTE = '$ 3,50')",
    "SELECT c.CLIENTE, (SELECT max(FECHA) FROM VENTAS_2025 v WHERE v.CLIENTE = c.CLIENTE) FROM CLIENTES c",
    "SELECT CLIENTE, NRO, row_number() OVER (PARTITION BY CLIENTE ORDER BY NRO DESC) r FROM VENTAS_2024 QUALIFY r = 1",
    "SELECT nombre_2, lower(nombre) FROM clientes WHERE nombre_2 = 'alias 3'",
    "SELECT ZONA, count(*) FROM T_3_zonas z JOIN CLIENTES c ON z.CLIENTE = CAST(c.CLIENTE AS VARCHAR) GROUP BY ALL",
    "SELECT * FROM (PIVOT (SELECT c.CLIENTE % 3 m, ZONA FROM CLIENTES c JOIN T_3_zonas ON true) ON ZONA IN ('norte','sur') USING count(*))",
    "DESCRIBE CLIENTES",
    "SELECT #2 FROM CLIENTES",
    "VALUES (1), (2)",
)


def test_consultas_contra_duckdb(tmp: Path, chico: Path, grande: Path) -> None:
    """Leer solo los campos necesarios, y por lotes, da lo mismo que consultar una copia completa de los datos."""
    import duckdb
    import pyarrow as pa

    tablas = consultas.make_tables(tienda(tmp))
    assert [t.name for t in tablas] == ["VENTAS_2024", "VENTAS_2025", "CLIENTES", "T_3_zonas"]
    assert [c.name for c in tablas[2].columns] == ["CLIENTE", "NOMBRE", "nombre_2", "ORDER"]
    assert [c.name for c in tablas[0].columns][2:4] == ["IMPORTE", "IMPORTE_NUMERO"]
    con = duckdb.connect()
    for t in tablas:
        origen = consultas._Source(t, {c.name for c in t.columns}, lambda: None, lambda _t: None)
        completa = pa.Table.from_batches(list(origen.batches()), schema=origen.schema)
        assert completa.num_rows == t.rows
        con.execute(f'CREATE TABLE "{t.name}" AS SELECT * FROM completa')
        del completa
        origen.close()
    orden = lambda filas: sorted(map(repr, filas))
    for sql in CONSULTAS:
        esperado = [tuple(map(consultas._plain, f)) for f in con.execute(sql).fetchall()]
        v = consultas.preview(tablas, sql + " ; -- fin", limit=10**6)
        assert orden(v.rows) == orden(esperado) and not v.more, (sql, v.rows[:3], esperado[:3])
    con.close()
    # Qué se lee de cada archivo.
    with consultas._sandbox() as c:
        def usa(sql: str) -> dict:
            return consultas.plan(c, tablas, sql)
        assert usa("SELECT count(*) FROM VENTAS_2024") == {"VENTAS_2024": set()}
        assert usa("SELECT v.NRO FROM ventas_2024 v JOIN CLIENTES USING (CLIENTE)") == {
            "VENTAS_2024": {"NRO", "CLIENTE"}, "CLIENTES": {"CLIENTE"}}
        assert usa("WITH x AS (SELECT NRO FROM VENTAS_2024) SELECT * FROM x") == {"VENTAS_2024": {"NRO"}}
    # Los archivos quedan libres.
    for t in tablas:
        t.path.rename(t.path.with_suffix(".movido"))


def test_consultas_con_filtros(tmp: Path, chico: Path, grande: Path) -> None:
    """Con filtros, cada tabla tiene solo sus filas: lo mismo que consultar una copia ya filtrada."""
    import duckdb
    import pyarrow as pa

    rutas = tienda(tmp)
    F, C = filtros.RowFilter, filtros.Condition
    reglas = {
        rutas[0]: F((C("NRO", "ge", "1200"), C("CLIENTE", "lt", "150"))),
        rutas[2]: F((C("CLIENTE", "lt", "60"),)),
        rutas[3]: F((C("ZONA", "eq", "no existe"),)),  # ninguna fila
    }
    tablas = consultas.make_tables(rutas, reglas)
    completas = consultas.make_tables(rutas)
    con = duckdb.connect()
    for t, sin in zip(tablas, completas):
        origen = consultas._Source(sin, {c.name for c in t.columns}, lambda: None, lambda _t: None)
        todo = pa.Table.from_batches(list(origen.batches()), schema=origen.schema)
        if t.path in reglas:
            todo = todo.take(pa.array(filtros.count_rows(t.path, reglas[t.path])))
        con.execute(f'CREATE TABLE "{t.name}" AS SELECT * FROM todo')
        del todo
        origen.close()
    cuenta = {t.name: con.execute(f'SELECT count(*) FROM "{t.name}"').fetchall()[0][0] for t in tablas}
    assert 0 < cuenta["VENTAS_2024"] < 3800 and cuenta["VENTAS_2025"] == 5000, cuenta
    assert cuenta["CLIENTES"] == 60 and cuenta["T_3_zonas"] == 0, cuenta
    orden = lambda filas: sorted(map(repr, filas))
    extra = ("SELECT count(*), count(ZONA) FROM CLIENTES, T_3_zonas",
             "SELECT count(*), count(c.CLIENTE), count(z.ZONA) FROM CLIENTES c FULL JOIN T_3_zonas z ON true",
             "SELECT count(*), count(v.NRO) FROM CLIENTES c FULL JOIN VENTAS_2024 v USING (CLIENTE)")
    for sql in (*CONSULTAS, *extra):
        esperado = [tuple(map(consultas._plain, f)) for f in con.execute(sql).fetchall()]
        v = consultas.preview(tablas, sql, limit=10**6)
        assert orden(v.rows) == orden(esperado), (sql, v.rows[:3], esperado[:3])
    con.close()
    # Al exportar, igual. «Todos los archivos a una base» sigue guardando los originales.
    res = consultas.export(tablas, "SELECT NRO FROM VENTAS_2024", tmp / "f.parquet")
    assert res.rows == cuenta["VENTAS_2024"] and res.filtered == ["VENTAS_2024"], res
    assert consultas.export_database(tablas, tmp / "todo.duckdb").rows == sum(t.rows for t in tablas)
    # Solo se nombran, y se calculan, los filtros de las tablas usadas.
    v = consultas.preview(tablas, "SELECT count(*) FROM VENTAS_2025")
    assert v.rows == [(5000,)] and v.filtered == []
    # Un filtro que no se puede aplicar corta la consulta: nunca se ignora.
    malas = consultas.make_tables(rutas, {rutas[0]: F((C("NRO", "ge", "abc"),))})
    try:
        consultas.preview(malas, "SELECT count(*) FROM VENTAS_2024")
        raise AssertionError("tenía que fallar")
    except consultas.QueryError as exc:
        assert "VENTAS_2024" in str(exc) and "filtro" in str(exc), exc
    assert consultas.preview(malas, "SELECT count(*) FROM CLIENTES").rows == [(200,)]
    # Cancelar mientras se aplica el filtro.
    parar = gui.threading.Event()
    parar.set()
    try:
        consultas.preview(tablas, "SELECT count(*) FROM VENTAS_2024", cancel=parar)
        raise AssertionError("tenía que cancelarse")
    except cqvd.ConversionCancelledError:
        pass
    for t in tablas:  # los archivos quedan libres
        t.path.rename(t.path.with_suffix(".movido"))


def test_consultar_con_filtros_en_pantalla(tmp: Path, chico: Path, grande: Path) -> None:
    """El selector elige entre las filas filtradas y las originales, y el resultado dice cuáles usó."""
    w = ventana(tmp, chico)
    p = w.query_panel
    sql = f"SELECT count(*) FROM {consultas.ident(chico.stem)}"
    w.tabs.setCurrentWidget(p)
    assert p.tables and p.use_filters() and "filtro" not in p.tree.topLevelItem(0).text(0)
    p.tree.topLevelItem(0).setExpanded(False)

    def contar() -> int:
        p.set_sql(sql)
        w._run_query(sql)
        esperar(lambda: w._detect_worker is None)
        assert p.results.rowCount() == 1, p.lbl_status.text()
        return int(p.results.item(0, 0).text().replace(".", ""))

    assert contar() == FILAS and "filtro" not in p.lbl_status.text()
    w.tabs.setCurrentWidget(w.tab_fields)
    w.items[0].row_filter = filtros.RowFilter((filtros.Condition("ORDEN", "lt", "10"),))
    w.tabs.setCurrentWidget(p)
    assert "con filtro" in p.tree.topLevelItem(0).text(0) and "ORDEN" in p.tree.topLevelItem(0).toolTip(0)
    assert not p.tree.topLevelItem(0).isExpanded(), "cambiar un filtro no rearma el árbol"

    def marcados() -> list[str]:
        rama = p.tree.topLevelItem(0)
        return [rama.child(k).text(0) for k in range(rama.childCount()) if not rama.child(k).icon(2).isNull()]

    dibujo = lambda: p.tree.topLevelItem(0).icon(0).pixmap(18, 16).toImage()
    naranja = dibujo()
    assert marcados() == ["ORDEN"] and "\nFiltro: ORDEN" in next(
        p.tree.topLevelItem(0).child(k) for k in range(20) if p.tree.topLevelItem(0).child(k).text(0) == "ORDEN").toolTip(0)
    con_filtro = contar()
    assert 0 < con_filtro < FILAS and "Con el filtro de" in p.lbl_status.text(), p.lbl_status.text()
    assert p.lbl_status.property("estado") == "ok", "usar un filtro no es un problema"
    p.cmb_rows.setCurrentIndex(p.cmb_rows.findData(False))
    assert "con filtro" not in p.tree.topLevelItem(0).text(0) and "todas sus filas" in p.lbl_tables.text()
    assert marcados() == [] and dibujo() != naranja, "con los originales, nada figura como filtrado"
    assert contar() == FILAS and "Sin aplicar filtros" in p.lbl_status.text(), p.lbl_status.text()


def test_convertir_resultado_de_consulta(tmp: Path, chico: Path, grande: Path) -> None:
    """Convertir guarda el resultado completo de la consulta vigente. Si algo cambió, no guarda nada."""
    import pyarrow.parquet as pq

    rutas = tienda(tmp)
    w = ventana(tmp / "sal", *rutas)
    (tmp / "sal").mkdir(exist_ok=True)
    p, page = w.query_panel, w.convert_page
    F, C = filtros.RowFilter, filtros.Condition
    listo = lambda: esperar(lambda: w._worker is None and w._detect_worker is None and w._estimate_worker is None
                            and w._tally_worker is None and not w._estimate_timer.isActive())

    def ejecutar(sql: str) -> None:
        w.tabs.setCurrentWidget(p)
        p.set_sql(sql)
        w._run_query(sql)
        listo()

    avisos: list[str] = []
    original = gui.QMessageBox.warning, gui.QMessageBox.question
    gui.QMessageBox.warning = staticmethod(lambda *a, **k: avisos.append(a[2]))
    respuesta = [QMessageBox.No]
    gui.QMessageBox.question = staticmethod(lambda *a, **k: respuesta[0])
    try:
        # Al entrar por la barra se convierten los archivos, como siempre.
        w.tabs.setCurrentIndex(gui.CONVERT)
        assert page.selected() == ("files",) and w.btn_convert.text() == "Convertir a Parquet" and page.w_name.isHidden()
        assert p.btn_convert.isHidden(), "sin ejecutar no hay qué convertir"
        w._set_source("query")
        assert not w.btn_convert.isEnabled() and "ejecutá una consulta" in page.lbl_plan_empty.text()
        assert not page.btn_to_query.isHidden() and page.chk_verify.isHidden() and w.side_panel.isHidden()

        sql = "SELECT NRO, CLIENTE FROM VENTAS_2024"
        ejecutar(sql)
        assert not p.btn_convert.isHidden()
        w._set_source("files")
        p.btn_convert.click()
        listo()
        assert w.tabs.currentIndex() == gui.CONVERT and page.selected() == ("query",) and w.btn_convert.text() == "Convertir a Parquet"
        fila = [w.tbl_plan.item(0, c).text() for c in range(5)]
        assert fila[:3] == ["consulta.parquet", "5.000", "2"] and fila[4] == "Archivo nuevo", fila
        assert "5.000 filas · 2 columnas" in page.cards["query"].lbl_count.text(), "la cantidad se cuenta sola"
        w.btn_convert.click()
        listo()
        salida = tmp / "sal" / "consulta.parquet"
        assert pq.read_metadata(salida).num_rows == 5000 and w.lbl_header_badge.text() == "Completado"
        assert w.tabs.currentIndex() == gui.RESULTS and w.kpi_rows.text() == "5.000" and w.kpi_size.text() != "—"
        assert "Resultado de la consulta" in w.cmb_result_file.itemText(0) and w.btn_open_folder.isEnabled()
        assert [w.tbl_results.item(f, 0).text() for f in range(w.tbl_results.rowCount())] == ["NRO", "CLIENTE"]
        assert "Resultado de la consulta" in w._log_text() and sql in w.log.to_text(False) and sql not in w.log.to_text(True)
        w.tabs.setCurrentIndex(gui.CONVERT)
        listo()
        assert "Ya existe" in w.tbl_plan.item(0, 4).text()
        # Ya existe: sin confirmar no se toca.
        antes = salida.stat().st_mtime_ns
        w.btn_convert.click()
        listo()
        assert salida.stat().st_mtime_ns == antes
        # CSV, con otro nombre, y nombres que no valen.
        w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
        for malo in ("", "a/b", "que?", "x."):
            page.txt_name.setText(malo)
            assert not w.btn_convert.isEnabled() and w.tbl_plan.isHidden() and "nombre" in page.lbl_plan_empty.text(), malo
        page.txt_name.setText("mías.csv")
        assert page.w_csv_opts.isVisibleTo(page)
        w.btn_convert.click()
        listo()
        assert len((tmp / "sal" / "mías.csv").read_text(encoding="utf-8-sig").splitlines()) == 5001
        w.cmb_format.setCurrentIndex(0)
        page.txt_name.setText("otra")

        # Cada cambio deja el resultado sin efecto: no se guarda ni se convierten los archivos en su lugar.
        def vencido(texto: str) -> None:
            w.tabs.setCurrentIndex(gui.CONVERT)
            listo()
            assert not w.btn_convert.isEnabled() and w.tbl_plan.isHidden(), texto
            assert texto in page.lbl_plan_empty.text(), (texto, page.lbl_plan_empty.text())
            avisos.clear()
            w._convert()
            listo()
            assert avisos and texto in avisos[0] and not (tmp / "sal" / "otra.parquet").exists() and w._worker is None, texto
            w.tabs.setCurrentWidget(p)

        w.tabs.setCurrentWidget(p)
        antes = len(list((tmp / "sal").iterdir()))
        p.set_sql(sql + " WHERE NRO < 5")
        assert "Volvé a ejecutarla" in p.lbl_status.text() and p.btn_convert.isHidden()
        vencido("La consulta cambió")
        p.set_sql(sql)
        assert not p.btn_convert.isHidden() and "Volvé" not in p.lbl_status.text(), "volvió a ser la misma"
        p.cmb_rows.setCurrentIndex(1)
        vencido("filas filtradas y originales")
        p.cmb_rows.setCurrentIndex(0)
        w.items[0].row_filter = F((C("NRO", "lt", "7"),))
        vencido("Cambiaron los filtros")
        ejecutar(sql)
        assert p.results.rowCount() == 7
        w.tabs.setCurrentIndex(gui.CONVERT)
        listo()
        assert w.tbl_plan.item(0, 1).text() == "7"
        os.utime(rutas[0], (1, 1))
        w.tabs.setCurrentWidget(p)
        assert w._query_problem() == ""
        w.tabs.setCurrentIndex(gui.CONVERT)
        listo()
        avisos.clear()
        w._convert()
        assert "cambió en el disco" in avisos[0] and not w._is_busy()
        ejecutar(sql)
        w.tabs.setCurrentIndex(gui.CONVERT)
        listo()
        w.btn_convert.click()
        listo()
        assert pq.read_metadata(tmp / "sal" / "otra.parquet").num_rows == 7 and "Con el filtro de VENTAS_2024: NRO es menor que" in w.lbl_result_msg.text(), w.lbl_result_msg.text()
        assert len(list((tmp / "sal").iterdir())) == antes + 1, "un resultado vencido no convierte nada en su lugar"
        # Una consulta que falla no deja vigente la anterior.
        ejecutar("SELECT NADA FROM VENTAS_2024")
        assert p.btn_convert.isHidden() and "Todavía no hay un resultado" in w._query_problem()
        # «Ir a Convertir» hace lo mismo que la solapa: no cambia lo tildado, y dice qué falta.
        antes = page.selected()
        w.tabs.setCurrentIndex(gui.PREPARE)
        w._go_next()
        assert w.tabs.currentIndex() == gui.CONVERT and page.selected() == antes == ("query",) and not w.btn_convert.isEnabled()
        assert "Todavía no hay un resultado" in w.lbl_stage.text(), w.lbl_stage.text()
    finally:
        gui.QMessageBox.warning, gui.QMessageBox.question = original


def test_base_duckdb(tmp: Path, chico: Path, grande: Path) -> None:
    """El lote va a una sola base. Cada tabla tiene lo mismo que el Parquet, y si algo falla la anterior no se toca."""
    import base_duckdb
    import duckdb

    F, C = filtros.RowFilter, filtros.Condition
    rutas = [*tienda(tmp), raro(tmp)]
    tablas = consultas.table_names(rutas)
    assert tablas == [t.name for t in consultas.make_tables(rutas)]
    opciones = [
        {"export_cols": ["NRO", "IMPORTE"], "row_filter": F((C("NRO", "ge", "4000"),)), "renames": {"NRO": "NUMERO"},
         "dual_modes": {"IMPORTE": "ambos"}},
        {"clean_html_cols": {"NOTA": ("extremos", "mayusculas")}},
        {}, {"row_filter": F((C("ZONA", "eq", "nada"),))}, {},
    ]
    base = tmp / "salida" / "todo.duckdb"
    falla: set[int] = set()
    vistos: list[tuple[int, str]] = []

    def convertir(i: int, carpeta: Path, formato: str = "parquet") -> dict:
        if i in falla:
            return {"qvd_path": str(rutas[i]), "status": "ERROR", "error": "prueba"}
        return cqvd.process_qvd_file(
            rutas[i], carpeta, "snappy", 128, False, False, False, True, 1000, False, output_stem=f"t{i}",
            verify_full=True, **opciones[i])

    def armar(cancelar=lambda: False) -> list[dict]:
        vistos.clear()
        return base_duckdb.build(base, tablas, convertir, lambda i, r: vistos.append((i, r["status"])), cancelar)

    def restos() -> list[str]:
        return sorted(p.name for p in base.parent.iterdir())

    res = armar()
    assert [r["status"] for r in res] == ["OK", "OK", "OK", "NO_ROWS", "OK"], res
    assert restos() == ["todo.duckdb"], restos()
    assert {r.get("output_path") for r in res} == {str(base), None} and "output_size_bytes" not in res[0]
    assert res[2]["database_renamed"] == {"nombre": "nombre_2"}
    con = duckdb.connect(str(base), read_only=True)
    assert {f[0] for f in con.execute("SHOW TABLES").fetchall()} == set(tablas) - {"T_3_zonas"}
    for i, nombre in enumerate(tablas):
        if i == 3:
            continue
        convertir(i, tmp / "suelto")
        pq_ruta = (tmp / "suelto" / f"t{i}.parquet").as_posix()
        a = con.execute(f'SELECT * FROM "{nombre}"').fetchall()
        b = duckdb.sql(f"SELECT * FROM read_parquet('{pq_ruta}')").fetchall()
        assert repr(a) == repr(b) and a, nombre
    assert [c[0] for c in con.execute("DESCRIBE VENTAS_2024").fetchall()] == ["NUMERO", "IMPORTE", "IMPORTE_NUMERO"]
    con.close()

    # Un archivo que falla, uno con diferencias o una cancelación: queda la base anterior, sin restos.
    antes = base.read_bytes()
    falla.add(4)
    res = armar()
    assert [r["status"] for r in res] == [base_duckdb.NOT_SAVED] * 3 + ["NO_ROWS", "ERROR"] and vistos[0] == (0, "OK")
    assert not any(r.get("output_path") for r in res) and base.read_bytes() == antes and restos() == ["todo.duckdb"]
    falla.clear()
    res = armar(lambda: len(vistos) >= 2)
    assert len(res) == 2 and {r["status"] for r in res} == {base_duckdb.NOT_SAVED}
    assert base.read_bytes() == antes and restos() == ["todo.duckdb"]
    escribir = consultas._DuckWriter.write
    try:
        consultas._DuckWriter.write = lambda self, n, s, lotes: escribir(self, n, s, list(lotes)[:-1])
        assert armar()[0]["status"] == "ERROR" and base.read_bytes() == antes
    finally:
        consultas._DuckWriter.write = escribir
    # Todos sin filas: no se crea una base vacía.
    original, opciones[:] = list(opciones), [{"row_filter": F((C(f, "eq", "987654321"),))} for f in ("NRO", "NRO", "CLIENTE", "ZONA", "N")]
    opciones[4] = {"row_filter": F((C("N", "eq", "99"),))}
    assert {r["status"] for r in armar()} == {"NO_ROWS"} and base.read_bytes() == antes
    opciones[:] = original
    # Base abierta en otro programa, o con cambios pendientes: se avisa antes de convertir.
    con = duckdb.connect(str(base))
    try:
        res = armar()
    finally:
        con.close()
    assert not vistos and len(res) == 5 and {r["status"] for r in res} == {"ERROR"} and "todo.duckdb" in res[0]["user_message"], res
    wal = base.with_name("todo.duckdb.wal")
    wal.write_bytes(b"x")
    assert "sin terminar" in armar()[0]["user_message"] and not vistos and wal.exists()
    wal.unlink()
    # La comprobación nota un solo valor cambiado, aunque la cantidad de filas sea la misma.
    import pyarrow as pa
    salida = consultas._DuckWriter(tmp / "x.duckdb")
    ejecutar = salida.con.execute

    class Falseada:
        def __getattr__(self, nombre):
            return getattr(real, nombre)

        def execute(self, sql, *a):
            r = ejecutar(sql, *a)
            if sql.startswith("INSERT"):
                ejecutar("UPDATE T SET B = 'otro' WHERE A = 2")
            return r

    real, salida.con = salida.con, Falseada()
    lote = pa.record_batch({"A": [1, 2, 3], "B": ["x", None, "z"]})
    try:
        salida.write("T", lote.schema, [lote])
        raise AssertionError("tenía que notarlo")
    except consultas.QueryError as exc:
        assert "no coincide" in str(exc)
    real.close()


def test_convertir_a_duckdb(tmp: Path, chico: Path, grande: Path) -> None:
    """Desde Convertir: los incluidos, con su preparación o tal como están, a una sola base."""
    import duckdb

    rutas = tienda(tmp)
    w = ventana(tmp / "sal", *rutas)
    page, F, C = w.convert_page, filtros.RowFilter, filtros.Condition
    listo = lambda: esperar(lambda: w._worker is None and w._detect_worker is None and w._estimate_worker is None
                            and w._tally_worker is None and not w._estimate_timer.isActive())
    preguntas: list[str] = []
    respuesta = [QMessageBox.Yes]
    original = gui.QMessageBox.question, gui.QMessageBox.warning
    gui.QMessageBox.question = staticmethod(lambda *a, **k: preguntas.append(a[2]) or respuesta[0])
    gui.QMessageBox.warning = staticmethod(lambda *a, **k: preguntas.append(a[2]))
    base = tmp / "sal" / "datos.duckdb"

    def filas() -> dict[str, int]:
        con = duckdb.connect(str(base), read_only=True)
        try:
            return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchall()[0][0] for t, in con.execute("SHOW TABLES").fetchall()}
        finally:
            con.close()

    try:
        w.items[0].row_filter = F((C("NRO", "lt", "10"),))
        w.items[0].excluded = {"NOTA"}
        w.items[1].included = False
        w.tabs.setCurrentIndex(gui.CONVERT)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData("duckdb"))
        w._refresh_files_table()
        listo()
        assert page.txt_name.text() == "datos" and w.btn_convert.text() == "Convertir a DuckDB"
        assert page.w_existing.isHidden() and page.chk_receipt.isHidden() and not page.chk_verify.isHidden()
        assert w.tbl_plan.horizontalHeaderItem(0).text() == "Tabla en datos.duckdb"
        assert [w.tbl_plan.item(r, 0).text() for r in range(w.tbl_plan.rowCount())] == ["VENTAS_2024", "CLIENTES", "T_3_zonas"]
        page.txt_name.setText("a:b")
        assert not w.btn_convert.isEnabled() and "nombre" in page.lbl_plan_empty.text()
        page.txt_name.setText("datos")
        w.btn_convert.click()
        listo()
        assert not preguntas and filas() == {"VENTAS_2024": 10, "CLIENTES": 200, "T_3_zonas": 100}, (preguntas, filas())
        assert w.tabs.currentIndex() == gui.RESULTS and [r["status"] for r in w.results] == ["OK"] * 3
        assert str(base) in w.lbl_note.text() and w.lbl_header_badge.text() == "Con avisos", w.lbl_note.text()
        assert "VENTAS_2024" in w.lbl_result_msg.text() and w.btn_open_folder.isEnabled()
        assert w.kpi_verify.text() == "Correcta" and "DUCKDB" in w.cmb_result_file.itemText(0)
        assert sorted(p.name for p in base.parent.iterdir()) == ["datos.duckdb"]

        # Falla un archivo: la base queda como estaba y los resultados no dicen que se convirtió.
        antes = base.read_bytes()
        proceso = cqvd.process_qvd_file

        def fallar(*a, **k):
            if k["qvd_path"] == rutas[2]:
                raise OSError("prueba")
            return proceso(*a, **k)

        cqvd.process_qvd_file = fallar
        try:
            w.tabs.setCurrentIndex(gui.CONVERT)
            listo()
            assert "ya existe" in w.tbl_plan.horizontalHeaderItem(0).text()
            respuesta[0] = QMessageBox.No
            w.btn_convert.click()
            assert "datos.duckdb" in preguntas.pop() and not w._is_busy()
            respuesta[0] = QMessageBox.Yes
            w.btn_convert.click()
            listo()
        finally:
            cqvd.process_qvd_file = proceso
        assert base.read_bytes() == antes and [r["status"] for r in w.results] == ["NOT_SAVED", "ERROR", "NOT_SAVED"]
        assert "Sin guardar" in w.cmb_result_file.itemText(0) and w.lbl_header_badge.text() == "Con errores"
        assert "no se guardó" in w.lbl_note.text() and not w.btn_open_folder.isEnabled()

        # Los originales de los marcados, sin filtros ni campos elegidos.
        w.tabs.setCurrentIndex(gui.CONVERT)
        w._set_source("originals")
        listo()
        assert w.tbl_plan.rowCount() == 3 and not page.chk_verify.isHidden() and w.tbl_plan.item(0, 1).text() == "5.000"
        assert not w.side_panel.isHidden() and w.btn_inspect.isHidden()
        w.btn_convert.click()
        listo()
        assert filas() == {"VENTAS_2024": 5000, "CLIENTES": 200, "T_3_zonas": 100}
        assert [r["status"] for r in w.results] == ["OK"] * 3 and w.tabs.currentIndex() == gui.RESULTS
        con = duckdb.connect(str(base), read_only=True)
        assert "IMPORTE_NUMERO" in [c[0] for c in con.execute("DESCRIBE VENTAS_2024").fetchall()], "un original no pierde el número"
        con.close()
        assert "5.300 filas" in page.cards["originals"].lbl_count.text(), page.cards["originals"].lbl_count.text()

        # El resultado de una consulta también puede ir a una base.
        w.tabs.setCurrentWidget(w.query_panel)
        w.query_panel.set_sql("SELECT 7 AS N")
        w._run_query("SELECT 7 AS N")
        listo()
        w._go_convert_query()
        listo()
        assert page.txt_name.text() == "consulta" and w.cmb_format.currentData() == "duckdb"
        w.btn_convert.click()
        listo()
        base = tmp / "sal" / "consulta.duckdb"
        assert filas() == {consultas.RESULT_TABLE: 1}

        # Una receta también guarda la base, con su nombre.
        w._set_source("files")
        w._save_recipe(tmp / "x.receta.json")
        assert gui.recetas.load(tmp / "x.receta.json").database == w._single_target()[0].name
        # Al volver a Parquet, todo como siempre.
        w.tabs.setCurrentIndex(gui.CONVERT)
        w.cmb_format.setCurrentIndex(0)
        listo()
        assert w.tbl_plan.horizontalHeaderItem(0).text() == "Archivo de salida" and not page.w_existing.isHidden()
        w.btn_convert.click()
        listo()
        assert (tmp / "sal" / "CLIENTES.parquet").exists() and [r["status"] for r in w.results] == ["OK"] * 3
    finally:
        gui.QMessageBox.question, gui.QMessageBox.warning = original


def test_convertir_varias_cosas(tmp: Path, chico: Path, grande: Path) -> None:
    """Con las tres casillas tildadas sale todo junto, sin pisarse, y todo se ve en Resultados."""
    import duckdb
    import pyarrow.parquet as pq

    rutas = tienda(tmp)[:3]
    w = ventana(tmp / "sal", *rutas)
    page, F, C = w.convert_page, filtros.RowFilter, filtros.Condition
    listo = lambda: esperar(lambda: w._worker is None and w._detect_worker is None and w._estimate_worker is None
                            and w._tally_worker is None and not w._estimate_timer.isActive())
    preguntas: list[str] = []
    original = gui.QMessageBox.question, gui.QMessageBox.warning
    gui.QMessageBox.question = staticmethod(lambda *a, **k: preguntas.append(a[2]) or QMessageBox.Yes)
    gui.QMessageBox.warning = staticmethod(lambda *a, **k: preguntas.append(a[2]))
    w._ask_existing_outputs = lambda rutas: preguntas.append(str(len(rutas))) or "replace"
    try:
        w.items[0].row_filter = F((C("NRO", "lt", "10"),))
        w.items[1].included = False
        w.tabs.setCurrentWidget(w.query_panel)
        w.query_panel.set_sql("SELECT CLIENTE, count(*) AS N FROM VENTAS_2025 GROUP BY 1 ORDER BY 1 LIMIT 3")
        w._run_query(w.query_panel.editor.toPlainText())
        listo()
        w.tabs.setCurrentIndex(gui.CONVERT)
        w._refresh_files_table()
        listo()
        textos = {k: t.lbl_count.text() for k, t in page.cards.items()}
        assert textos["files"] == "2 archivos · 210 filas · Con cambios", textos
        assert textos["query"].startswith("3 filas · 2 columnas") and textos["originals"] == "2 archivos · 5.200 filas · Sin cambios", textos
        assert w.items[0].matched is not None, "las filas del filtro se cuentan solas"
        assert w.tbl_plan.isColumnHidden(5)

        # Nada tildado: no se puede convertir y se explica.
        page.cards["files"].check.click()
        assert page.selected() == () and not w.btn_convert.isEnabled() and "tildá" in page.lbl_plan_empty.text()
        for tarjeta in page.cards.values():
            tarjeta.check.click()
        listo()
        assert page.selected() == ("files", "query", "originals") and w.btn_convert.isEnabled()
        plan = {w.tbl_plan.item(f, 0).text(): (w.tbl_plan.item(f, 5).text(), w.tbl_plan.item(f, 1).text()) for f in range(w.tbl_plan.rowCount())}
        esperado = {
            "VENTAS 2024_filtrado.parquet": ("Procesado", "10"), "CLIENTES.parquet": ("Original", "200"),
            "VENTAS 2024_original.parquet": ("Original", "5.000"), "consulta.parquet": ("Consulta", "3"),
        }
        assert plan == esperado and not w.tbl_plan.isColumnHidden(5), plan
        # CLIENTES no tiene cambios: procesado y original serían lo mismo, y va una sola vez.
        assert [w.tbl_plan.item(f, 4).text() for f in range(4)] == [
            "Archivo nuevo", "Archivo nuevo · Sin cambios: va una sola vez", "Archivo nuevo", "Archivo nuevo"]
        # La consulta no puede llamarse como otra salida.
        page.txt_name.setText("clientes")
        assert not w.btn_convert.isEnabled() and "también se llama" in page.lbl_plan_empty.text()
        page.txt_name.setText("consulta")
        listo()
        w.btn_convert.click()
        listo()
        assert not preguntas and w.tabs.currentIndex() == gui.RESULTS, preguntas
        escritos = {p.name: pq.read_metadata(p).num_rows for p in (tmp / "sal").glob("*.parquet")}
        assert escritos == {n: int(f.replace(".", "")) for n, (_q, f) in esperado.items()}, escritos
        assert [r["status"] for r in w.results] == ["OK"] * 4 and w.tbl_batch.rowCount() == 4
        assert w.tbl_batch.item(1, 0).text() == "CLIENTES.qvd"
        assert w.tbl_batch.item(2, 0).text() == "VENTAS 2024.qvd (original)" and w.tbl_batch.item(3, 0).text() == "Resultado de la consulta"
        # El filtro de cada archivo, y la consulta con el suyo aunque otras tablas de la lista estén filtradas.
        assert not w.tbl_batch.isColumnHidden(7)
        assert [w.tbl_batch.item(f, 7).text() for f in range(4)] == ["NRO es menor que 10"] + ["Sin filtro"] * 3
        w.cmb_result_file.setCurrentIndex(3)
        assert "Sin filtros" in w.lbl_result_msg.text() and w.btn_show_sql.isVisibleTo(w) and w.txt_result_sql.isHidden()
        w.btn_show_sql.click()
        assert w.txt_result_sql.isVisibleTo(w) and "FROM VENTAS_2025" in w.txt_result_sql.toPlainText() and w.txt_result_sql.isReadOnly()
        # Elegir el original no salta al procesado del mismo archivo.
        w.tbl_batch.selectRow(2)
        assert w.cmb_result_file.currentIndex() == 2 and w.kpi_rows.text() == "5.000"
        assert w.btn_show_sql.isHidden() and w.txt_result_sql.isHidden(), "un archivo no tiene consulta"

        # Lo mismo a una sola base; si la consulta falla, no se guarda.
        w.tabs.setCurrentIndex(gui.CONVERT)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData("duckdb"))
        listo()
        assert page.txt_name.text() == "datos", page.txt_name.text()
        w.btn_convert.click()
        listo()
        base = tmp / "sal" / "datos.duckdb"
        con = duckdb.connect(str(base), read_only=True)
        tablas = {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchall()[0][0] for t, in con.execute("SHOW TABLES").fetchall()}
        con.close()
        assert tablas == {"VENTAS_2024": 10, "CLIENTES": 200, "VENTAS_2024_original": 5000,
                          consultas.RESULT_TABLE: 3}, tablas
        antes, exportar = base.read_bytes(), consultas.export

        def fallar(*a, **k):
            raise consultas.QueryError("prueba")

        consultas.export = fallar
        try:
            w.tabs.setCurrentIndex(gui.CONVERT)
            listo()
            w.btn_convert.click()
            listo()
        finally:
            consultas.export = exportar
        assert base.read_bytes() == antes and [r["status"] for r in w.results] == ["NOT_SAVED"] * 3 + ["ERROR"]
        w.cmb_result_file.setCurrentIndex(3)
        assert "prueba" in w.lbl_result_msg.text() and w.lbl_header_badge.text() == "Con errores"

        # CSV: el separador se revisa en todo lo que sale; reemplazar se pregunta una vez.
        w.cmb_format.setCurrentIndex(w.cmb_format.findData("parquet"))
        w.tabs.setCurrentIndex(gui.CONVERT)
        page.cards["originals"].check.click()
        listo()
        preguntas.clear()
        w.btn_convert.click()
        listo()
        assert preguntas == ["3"] and [r["status"] for r in w.results] == ["OK"] * 3
        w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
        assert len(w._delim_targets()) == 2
        page.cards["originals"].check.click()
        assert len(w._delim_targets()) == 2
        page.set_selected("query")
        assert w._delim_targets() == [] and page.w_existing.isHidden()
    finally:
        gui.QMessageBox.question, gui.QMessageBox.warning = original


def test_identidad_en_la_barra_de_tareas(tmp: Path, chico: Path, grande: Path) -> None:
    """Windows recibe un nombre propio del programa: así la barra usa el ícono de la ventana."""
    import ctypes

    gui._declare_identity()
    leido = ctypes.c_wchar_p()
    assert ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(leido)) == 0
    assert leido.value == gui.APP_ID
    assert not ventana(tmp / "s", chico).windowIcon().isNull()


def test_sin_cambios_va_una_sola_vez(tmp: Path, chico: Path, grande: Path) -> None:
    """Procesado y original de un archivo sin cambios son lo mismo: sale uno, completo, aunque tenga número y texto."""
    import pyarrow.parquet as pq

    doble = crear_qvd(tmp / "DOBLE.qvd", {"ID": ("INTEGER", [1, 2, 3, 4]),
                                          "IMPORTE": ("MONEY", [(i + 0.5, f"$ {i},50") for i in range(4)])})
    w = ventana(tmp / "s", doble, chico)
    w.convert_page.set_selected("files", "originals")
    it = w.items[0]
    nombres = lambda: [(o.kind, o.path.name, o.single) for o in w._planned_outputs()]
    assert nombres() == [("originals", "DOBLE.parquet", True), ("originals", "chico.parquet", True)], nombres()
    # Con cualquier cambio vuelven a ser dos.
    for cambiar, volver in (
        (lambda: it.renames.update(ID="NRO"), it.renames.clear), (lambda: it.duals.update(IMPORTE="numero"), it.duals.clear),
        (lambda: it.excluded.add("ID"), it.excluded.clear), (lambda: it.clean_cols.add("ID"), it.clean_cols.clear),
    ):
        cambiar()
        assert [n for n in nombres() if "DOBLE" in n[1]][1][1] == "DOBLE_original.parquet" and len(nombres()) == 3, nombres()
        volver()
    assert len(nombres()) == 2
    w.convert_page.set_selected("files")
    assert [n[0] for n in nombres()] == ["files", "files"]
    w.convert_page.set_selected("files", "originals")
    w.tabs.setCurrentIndex(gui.CONVERT)
    esperar(lambda: w._estimated is not None and not w._estimate_pending())
    w.btn_convert.click()
    esperar(lambda: w._worker is None and len(w.results) == 2)
    salida = pq.read_table(tmp / "s" / "DOBLE.parquet")
    assert salida.num_columns == 3, salida.column_names
    assert sorted(p.name for p in (tmp / "s").glob("*.parquet")) == ["DOBLE.parquet", "chico.parquet"]


def test_consulta_que_cambia_se_guarda_como_se_vio(tmp: Path, chico: Path, grande: Path) -> None:
    """Con azar, hora o LIMIT se guarda el resultado que se vio, en todos los formatos; lo reservado se borra después."""
    import gc
    import threading

    import pyarrow.parquet as pq

    for sql, cambia in (
        ("SELECT random() FROM T", True), ("SELECT now()", True), ("SELECT current_date", True), ("SELECT 'today'::DATE", True),
        ("SELECT * FROM T LIMIT 5", True), ("SELECT * FROM T USING SAMPLE 10", True), ("SELECT uuid ()", True),
        ("SELECT A, count(*) FROM T GROUP BY 1", False), ('SELECT "LIMIT", \'random()\' FROM T -- now()', False),
        ("SELECT RANDOM FROM T", False),
    ):
        assert consultas.may_change(sql) is cambia, sql
    reservados = lambda: set(Path(tempfile.gettempdir()).glob(f"{consultas.TEMP_PREFIX}*/resultado.arrow"))
    temporal, tempfile.tempdir = tempfile.tempdir, str(tmp)  # otra prueba en paralelo también reserva resultados
    try:
        antes = reservados()
        venta = tienda(tmp)[0]
        tablas = consultas.make_tables([venta])
        nombre = tablas[0].name
        largo = f"SELECT *, random() AS AZAR, [NRO] AS LISTA, sum(NRO) OVER () AS TOTAL FROM {nombre}"
        vista = consultas.preview(tablas, largo, keep=True)
        assert vista.more and vista.kept.rows == 5000 and len(reservados() - antes) == 1
        for vez in range(2):  # se puede guardar más de una vez
            consultas.export(tablas, largo, tmp / f"r{vez}.parquet", kept=vista.kept)
        uno, dos = (pq.read_table(tmp / f"r{v}.parquet") for v in range(2))
        assert uno.equals(dos) and uno.num_rows == 5000
        assert uno["AZAR"].to_pylist()[:1000] == [f[vista.names.index("AZAR")] for f in vista.rows]
        assert str(uno.schema.field("TOTAL").type) == "int64"
        vista.kept.close()
        assert reservados() == antes
        # Se borra también si nadie lo cierra, y si se cancela a mitad de camino.
        vista = consultas.preview(tablas, largo, keep=True)
        del vista
        gc.collect()
        assert reservados() == antes
        corte = threading.Event()
        try:
            consultas.preview(tablas, largo, cancel=corte, progress=lambda t: corte.set() if "Reservando" in t else None, keep=True)
        except cqvd.ConversionCancelledError:
            pass
        assert reservados() == antes
        # Un resultado largo que no cambia no se reserva; uno corto queda en memoria.
        assert consultas.preview(tablas, f"SELECT * FROM {nombre}", keep=True).kept is None
        assert consultas.preview(tablas, f"SELECT count(*) FROM {nombre}", keep=True).kept.rows == 1 and reservados() == antes
        minimo, consultas.MIN_FREE = consultas.MIN_FREE, 2**62
        try:
            consultas.preview(tablas, largo, keep=True)
            raise AssertionError("tenía que avisar que no hay lugar")
        except consultas.QueryError as exc:
            assert "No hay lugar" in str(exc) and reservados() == antes
        finally:
            consultas.MIN_FREE = minimo

        # En la ventana: lo que se ve, lo que sale de Convertir y de una base es lo mismo.
        w = ventana(tmp / "s", venta)
        listo = lambda: esperar(lambda: w._worker is None and w._detect_worker is None and not w._estimate_pending())
        w.tabs.setCurrentIndex(gui.QUERY)
        w.query_panel.set_sql(f"SELECT NRO, random() AS AZAR FROM {nombre}")
        w._run_query(w.query_panel.editor.toPlainText())
        listo()
        visto = w._query_run["kept"]
        assert w._query_run["total"] == 5000 and "quedó reservado" in w.query_panel.lbl_status.text()
        w._go_convert_query()
        listo()
        w.btn_convert.click()
        esperar(lambda: w._worker is None and len(w.results) == 1)
        listo()
        exportado = pq.read_table(tmp / "s" / "consulta.parquet")
        assert exportado.num_rows == 5000
        w.cmb_format.setCurrentIndex(w.cmb_format.findData("duckdb"))
        w.tabs.setCurrentIndex(gui.CONVERT)
        listo()
        w.btn_convert.click()
        esperar(lambda: w._worker is None and len(w.results) == 1 and w.results[0]["output_format"] == "duckdb")
        listo()
        import duckdb

        con = duckdb.connect(str(next((tmp / "s").glob("*.duckdb"))), read_only=True)
        en_base = con.execute(f"SELECT AZAR FROM {consultas.RESULT_TABLE}").fetchall()
        con.close()
        assert [v for v, in en_base] == exportado["AZAR"].to_pylist()
        # Ejecutarla de nuevo descarta lo anterior; cerrar la ventana borra lo último.
        w._run_query(w.query_panel.editor.toPlainText())
        listo()
        assert w._query_run["kept"] is not visto and len(reservados() - antes) == 1
        w.close()
        esperar(lambda: reservados() == antes)
    finally:
        tempfile.tempdir = temporal


def test_consultas_sin_acceso_y_errores(tmp: Path, chico: Path, grande: Path) -> None:
    """Una consulta no lee ni escribe nada fuera de los QVD, y cada error se explica."""
    tablas = consultas.make_tables(tienda(tmp))
    ajeno = tmp / "ajeno.csv"
    ajeno.write_text("a\n1", encoding="utf-8")
    nuevo = tmp / "nuevo.csv"
    casos = {
        f"SELECT * FROM '{ajeno.as_posix()}'": "solo puede usar los archivos de la lista",
        f"SELECT * FROM read_csv('{ajeno.as_posix()}')": "solo puede usar los archivos de la lista",
        f"SELECT * FROM read_text('{ajeno.as_posix()}')": "solo puede usar los archivos de la lista",
        f"SELECT * FROM glob('{tmp.as_posix()}/*')": "solo puede usar los archivos de la lista",
        f"SELECT * FROM read_csv('https://example.com/a.csv')": "",
        f"COPY (SELECT 1) TO '{nuevo.as_posix()}'": "Solo se admiten consultas de lectura",
        f"ATTACH '{nuevo.as_posix()}'": "Solo se admiten",
        "SET enable_external_access=true": "Solo se admiten",
        "INSTALL httpfs": "Solo se admiten",
        "DROP TABLE CLIENTES": "Solo se admiten",
        "SELECT 1; SELECT 2": "una sola consulta",
        "  -- nada": "Escribí una consulta",
        "SELEC 1": "«SELEC» parece mal escrito: ¿quisiste decir SELECT?",
        "SELECT * FROM tablas": "No hay ninguna tabla «tablas». Las tablas son: VENTAS_2024",
        "SELECT NOMBR FROM CLIENTES": "No existe el campo «NOMBR»",
        "SELECT CLIENTE FROM VENTAS_2024 a JOIN CLIENTES b ON a.CLIENTE = b.CLIENTE": "está en más de una tabla",
        "SELECT CLIENTE, count(*) FROM CLIENTES": "GROUP BY ALL",
        "SELECT CAST(NOMBRE AS INTEGER) FROM CLIENTES": "TRY_CAST",
    }
    for sql, mensaje in casos.items():
        try:
            consultas.preview(tablas, sql)
        except consultas.QueryError as exc:
            assert mensaje in str(exc), (sql, str(exc))
        else:
            raise AssertionError(f"Se permitió: {sql}")
    assert not nuevo.exists()
    aviso = consultas.preview(tablas, "SELECT count(*) FROM T_3_zonas z JOIN CLIENTES c ON z.CLIENTE = c.CLIENTE::VARCHAR")
    assert len(aviso.notices) == 1 and "«CLIENTE» no tiene el mismo tipo" in aviso.notices[0], aviso.notices
    corta = consultas.preview(tablas, "SELECT NRO FROM VENTAS_2024 ORDER BY NRO DESC", limit=10)
    assert corta.more and [f[0] for f in corta.rows] == list(range(4999, 4989, -1))
    # Cancelar durante la lectura y durante el cálculo; después los archivos quedan libres.
    import threading

    ev = threading.Event()
    for sql, avisar in (("SELECT max(NRO) FROM VENTAS_2024", lambda _t: ev.set()),
                        ("SELECT count(*) FROM range(10000000000) a", lambda t: "Resolviendo" in t and threading.Timer(0.4, ev.set).start())):
        ev.clear()
        t0 = time.time()
        try:
            consultas.preview(tablas, sql, cancel=ev, progress=avisar)
        except cqvd.ConversionCancelledError:
            assert time.time() - t0 < 10
        else:
            raise AssertionError("no se canceló")
    for t in tablas:
        t.path.rename(t.path.with_suffix(".movido"))


def test_consultas_exportar(tmp: Path, chico: Path, grande: Path) -> None:
    """El resultado completo sale igual en Parquet, CSV y DuckDB, y una falla no toca el archivo anterior."""
    import duckdb
    import pyarrow.parquet as pq

    tablas = consultas.make_tables(tienda(tmp))
    sql = "SELECT v.NRO, v.NRO, c.NOMBRE, v.NOTA, sum(v.NRO) OVER () AS TOTAL FROM VENTAS_2024 v JOIN CLIENTES c USING (CLIENTE)"
    filas = consultas.preview(tablas, sql, limit=10**6).rows
    out = tmp / "salida"
    res = consultas.export(tablas, sql, out / "cruce.parquet")
    t = pq.read_table(res.path)
    assert res.rows == len(filas) == t.num_rows > 4000 and t.column_names == ["NRO", "NRO_VENTAS_2024", "NOMBRE", "NOTA", "TOTAL"]
    assert str(t.schema.field("TOTAL").type) == "int64"
    igual = lambda otras: sorted(map(tuple, otras)) == sorted(filas)
    assert igual(zip(*(c.to_pylist() for c in t.columns)))
    con = duckdb.connect()
    for nombre in ("a.csv", "b.csv.gz", "c.csv.zst", "d.zip"):
        res = consultas.export(tablas, sql, out / nombre, csv_sep="|")
        ruta = res.path
        if nombre == "d.zip":
            import zipfile

            zipfile.ZipFile(ruta).extractall(out / "zip")
            ruta = out / "zip" / "d.csv"
        assert igual(con.execute(f"SELECT * FROM read_csv('{ruta.as_posix()}', delim='|', header=true)").fetchall()), nombre
    res = consultas.export(tablas, sql, out / "e.duckdb")
    base = consultas.export_database(tablas, out / "todo.duckdb")
    assert base.rows == sum(t.rows for t in tablas)
    con.execute(f"ATTACH '{(out / 'e.duckdb').as_posix()}' AS e (READ_ONLY); ATTACH '{(out / 'todo.duckdb').as_posix()}' AS t (READ_ONLY)")
    assert igual(con.execute("SELECT * FROM e.RESULTADO").fetchall())
    assert con.execute("SELECT sum(IMPORTE_NUMERO), count(DISTINCT NRO) FROM t.VENTAS_2025").fetchone() == (
        sum(i % 40 + 0.5 for i in range(5000)), 5000)
    con.close()
    antes = (out / "cruce.parquet").read_bytes()
    for mala, destino in (("SELECT CAST(NOTA AS INTEGER) FROM VENTAS_2024", "cruce.parquet"), ("SELECT [1, 2] a", "a.csv"),
                          ("SELECT 1", "x.txt"), ("SELECT 1", "../CLIENTES.qvd")):
        try:
            consultas.export(tablas, mala, out / destino)
        except consultas.QueryError:
            pass
        else:
            raise AssertionError(mala)
    assert (out / "cruce.parquet").read_bytes() == antes
    assert not [p for p in out.iterdir() if ".parcial" in p.name or p.name.startswith("cqvd_sql_")]
    vacio = consultas.export(tablas, "SELECT NRO, NOTA FROM VENTAS_2024 WHERE NRO < 0", out / "vacio.parquet")
    assert vacio.rows == 0 and pq.read_schema(vacio.path).names == ["NRO", "NOTA"]


def test_consultas_ejemplos_y_cruces(tmp: Path, chico: Path, grande: Path) -> None:
    tablas = consultas.make_tables(tienda(tmp))
    por = {t.name: t for t in tablas}
    cruces = consultas.suggest_joins(tablas)
    primero = cruces[0]
    assert primero.field == "NRO" or primero.unique_b, primero
    vc = next(j for j in cruces if (j.a, j.b) == ("VENTAS_2024", "CLIENTES"))
    assert vc.field == "CLIENTE" and not vc.unique_a and vc.unique_b and "no repetirse en CLIENTES" in vc.describe()
    assert not any("_NUMERO" in j.field for j in cruces)
    assert [[t.name for t in g] for g in consultas.same_structure(tablas)] == [["VENTAS_2024", "VENTAS_2025"]]
    union = consultas.preview(tablas, consultas.sql_union(consultas.same_structure(tablas)[0]), limit=10**6)
    assert len(union.rows) == 10_000 and union.names[0] == "ORIGEN" and {f[0] for f in union.rows} == {"VENTAS_2024", "VENTAS_2025"}
    nro = union.names.index("NRO")
    assert sorted(f[nro] for f in union.rows) == [*range(5000), *range(9000, 14000)]
    assert len(consultas.preview(tablas, consultas.sql_first_rows(por["CLIENTES"])).rows) == 100
    assert consultas.preview(tablas, consultas.sql_count_by(por["CLIENTES"], "ORDER")).rows[0][1] == 67
    assert not consultas.preview(tablas, consultas.sql_duplicates(por["VENTAS_2024"], "NRO")).rows
    assert len(consultas.preview(tablas, consultas.sql_duplicates(por["VENTAS_2024"], "CLIENTE")).rows) == 220
    j = consultas.preview(tablas, consultas.sql_join(vc), limit=10**6)
    assert j.names.count("CLIENTE") == 1 and len(j.rows) == sum(
        1 for i in range(5000) if i % 97 and i * 7 % 220 < 200)


def test_consultas_tipos_y_claves(tmp: Path, chico: Path, grande: Path) -> None:
    """El tipo que se deduce del comienzo del campo es el de la lectura completa; las claves son las esperables."""
    texto_largo = [f"{i} " + "x" * 90 for i in range(60)]
    raros = crear_qvd(tmp / "RAROS.qvd", {
        "ID": ("FIX", list(range(60))),
        "LARGO": ("UNKNOWN", texto_largo),
        "ALTA": ("TIMESTAMP", [45_000 + i / 7 for i in range(60)]),
        "DIA": ("DATE", [45_000.0 + i for i in range(60)]),
        "DIA_CON_HORA": ("DATE", [45_000.5 + i for i in range(60)]),
        "DECIMAL": ("REAL", [i % 7 + 0.25 for i in range(60)]),
        "PRECIO": ("MONEY", [i * 1.5 for i in range(60)]),
        "VACIO": ("FIX", [None] * 60),
        "VACIO_TEXTO": ("UNKNOWN", [None] * 60),
        "CASI": ("UNKNOWN", [None, *(f"c{i}" for i in range(59))]),
    })
    tablas = consultas.make_tables([*tienda(tmp), raros, chico])
    clase = panel_consulta.type_kind
    for t in tablas:
        real = consultas.preview(tablas, f"SELECT * FROM {consultas.ident(t.name)}", limit=1)
        assert [(c.name, clase(c.type)) for c in t.columns] == list(zip(real.names, map(clase, real.types))), t.name
    claves = consultas.guess_keys(tablas)
    por_tabla = lambda n: {c: k.kind for (t, c), k in claves.items() if t == n}  # noqa: E731
    assert por_tabla("RAROS") == {"ID": "PK"}, "ni textos largos, ni fechas, ni decimales, ni campos con vacíos"
    assert por_tabla("CLIENTES") == {"CLIENTE": "PK", "NOMBRE": "PK"}
    assert por_tabla("VENTAS_2024") == {"NRO": "PK", "CLIENTE": "FK"}
    assert "de CLIENTES." in claves["VENTAS_2024", "CLIENTE"].detail and "no van a coincidir" in claves["VENTAS_2024", "CLIENTE"].detail
    assert por_tabla("T_3_zonas") == {"CLIENTE": "PK"}


def esperar_consulta(w) -> None:
    esperar(lambda: w._detect_worker is None)


def test_corrector_sql(tmp: Path, chico: Path, grande: Path) -> None:
    """Cada error se explica en su lugar, la corrección propuesta funciona y lo que está bien no se marca."""
    import corrector

    tablas = consultas.make_tables(tienda(tmp))
    revisor = corrector.Checker(tablas, consultas.ident)
    # consulta: (parte del mensaje, lo que se subraya, consulta corregida o "")
    casos = {
        "SELECT NRO, row_number() FROM VENTAS_2024": ("ROW_NUMBER es una función de ventana: necesita OVER", "row_number", ""),
        "SELECT lag(NRO) (ORDER BY NRO) FROM VENTAS_2024":
            ("necesita OVER", "lag", "SELECT lag(NRO) OVER (ORDER BY NRO) FROM VENTAS_2024"),
        "SELECT rank() OVR (ORDER BY NRO) FROM VENTAS_2024":
            ("necesita OVER", "rank", "SELECT rank() OVER (ORDER BY NRO) FROM VENTAS_2024"),
        "SELECT sum(NRO) OVER PARTITION BY CLIENTE FROM VENTAS_2024":
            ("entre paréntesis", "OVER PARTITION BY CLIENTE", "SELECT sum(NRO) OVER (PARTITION BY CLIENTE) FROM VENTAS_2024"),
        "SELECT * FORM CLIENTES": ("¿quisiste decir FROM?", "FORM", "SELECT * FROM CLIENTES"),
        "SELECT * FROM CLIENTES WEHRE CLIENTE = 1": ("¿quisiste decir WHERE?", "WEHRE", "SELECT * FROM CLIENTES WHERE CLIENTE = 1"),
        "SELECT CLIENTE FROM CLIENTES ORDER CLIENTE": ("Falta BY", "ORDER", "SELECT CLIENTE FROM CLIENTES ORDER BY CLIENTE"),
        "SELECT TOP 5 NOMBRE FROM CLIENTES": ("LIMIT 5", "TOP 5", "SELECT NOMBRE FROM CLIENTES\nLIMIT 5"),
        "SELECT CAST(CLIENTE, DOUBLE) FROM CLIENTES": ("después de AS", ",", "SELECT CAST(CLIENTE AS DOUBLE) FROM CLIENTES"),
        "SELECT CAST(CLIENTE AS NUMERO) FROM CLIENTES": ("No existe el tipo", "NUMERO", "SELECT CAST(CLIENTE AS DOUBLE) FROM CLIENTES"),
        "SELECT cuont(*) FROM CLIENTES": ("No existe la función «cuont»", "cuont", "SELECT count(*) FROM CLIENTES"),
        "SELECT NOMBR FROM CLIENTES": ("¿Quisiste escribir NOMBRE", "NOMBR", "SELECT NOMBRE FROM CLIENTES"),
        "SELECT * FROM CLIENTE": ("¿Quisiste escribir CLIENTES?", "CLIENTE", "SELECT * FROM CLIENTES"),
        "SELECT * FROM CLIENTES WHERE NOMBRE = ANA": ("comillas simples", "ANA", "SELECT * FROM CLIENTES WHERE NOMBRE = 'ANA'"),
        "SELECT * FROM CLIENTES WHERE NOMBRE = 'ANA": ("Falta cerrar un texto", "'ANA", ""),
        "SELECT * FROM CLIENTES WHERE NOMBRE <> NULL": ("nunca se cumple", "<> NULL", "SELECT * FROM CLIENTES WHERE NOMBRE IS NOT NULL"),
        "SELECT (CLIENTE + 1 FROM CLIENTES": ("Falta cerrar un paréntesis", "(", "SELECT (CLIENTE + 1 ) FROM CLIENTES"),
        "SELECT CLIENTE, count(*) FROM CLIENTES ORDER BY 2":
            ("GROUP BY ALL", "CLIENTE", "SELECT CLIENTE, count(*) FROM CLIENTES\nGROUP BY ALL\nORDER BY 2"),
        "SELECT NOMBRE FROM CLIENTES WHERE count(*) > 1": ("HAVING", "WHERE", ""),
        "SELECT NOMBRE FROM CLIENTES WHERE row_number() OVER () = 1": ("QUALIFY", "WHERE", ""),
        "SELECT * FROM CLIENTES LIMIT 3 ORDER BY NOMBRE": ("ORDER BY va antes de LIMIT", "ORDER", ""),
        "SELECT * FROM CLIENTES a JOIN VENTAS_2024 b": ("agregá ON", "JOIN", ""),
        "SELECT x.NOMBRE FROM CLIENTES": ("no está en el FROM", "x", ""),
        "SELECT NOMBRE FROM CLIENTES WHERE": ("falta algo después de «WHERE»", "WHERE", ""),
        "SELECT NOMBRE FROM CLIENTES ORDER BY": ("falta algo después de «BY»", "BY", ""),
        "SELECT NOMBRE FROM": ("falta algo después de «FROM»", "FROM", ""),
        "SELECT NOMBRE FROM CLIENTES WHERE -- sigue": ("falta algo después de «WHERE»", "WHERE", ""),
        'SELECT "NOMBRE FROM CLIENTES': ("Falta cerrar un nombre", '"NOMBRE FROM CLIENTES', ""),
        "SELECT ntile(4) FROM CLIENTES": ("necesita OVER", "ntile", ""),
        "SELECT 'FORM', NOMBRE -- FORM\nFORM CLIENTES": ("¿quisiste decir FROM?", "FORM", "SELECT 'FORM', NOMBRE -- FORM\nFROM CLIENTES"),
    }
    for sql, (mensaje, lugar, corregida) in casos.items():
        p = revisor.check(sql)
        assert p is not None and mensaje in p.message, (sql, p)
        assert (sql[p.start : p.end].strip(), p.fixed) == (lugar, corregida), (sql, sql[p.start : p.end], p.fixed)
        if corregida:
            assert revisor.check(corregida) is None, corregida
            consultas.preview(tablas, corregida, limit=3)
    bien = ["", "-- nada", "FROM CLIENTES", "SELECT CLIENTE, FROM CLIENTES", "SELECT 1; SELECT 2", "DROP TABLE CLIENTES",
            "SELECT 'row_number()' AS X FROM CLIENTES", "SELECT CLIENTE AS lag FROM CLIENTES",
            "SELECT first_value(NRO IGNORE NULLS) OVER w FROM VENTAS_2024 WINDOW w AS (ORDER BY NRO)",
            "SELECT first_value(NRO IGNORE NULLS) OVER (ORDER BY NRO), sum(NRO) FILTER (WHERE NRO > 1) OVER () FROM VENTAS_2024",
            "WITH t AS (SELECT CLIENTE FROM CLIENTES) SELECT * FROM t"]
    assert [q for q in bien if revisor.check(q)] == []
    no_admite = revisor.check("SELECT lag(NRO) FILTER (WHERE NRO > 1) OVER (ORDER BY NRO) FROM VENTAS_2024")
    assert "DuckDB no admite" in no_admite.message and not no_admite.fixed, no_admite
    # No lee ni escribe archivos.
    ajeno = tmp / "nuevo.csv"
    for q in (f"COPY (SELECT 1) TO '{ajeno.as_posix()}'", f"SELECT * FROM read_csv('{(tmp / 'x.csv').as_posix()}')"):
        revisor.check(q)
    assert not ajeno.exists()
    revisor.close()
    # Los errores que dependen del tipo se explican al ejecutar.
    try:
        consultas.preview(tablas, "SELECT sum(NOMBRE) FROM CLIENTES")
    except consultas.QueryError as exc:
        assert "TRY_CAST" in str(exc) and exc.problem.start == 7, (str(exc), exc.problem)
    else:
        raise AssertionError("sum de un texto no dio error")
    # Cada ejemplo se puede ejecutar con cualquier campo de cualquier tabla.
    for armar in (consultas.sql_types, consultas.sql_text_to_number, consultas.sql_text_to_date, consultas.sql_number_rows,
                  consultas.sql_last_of_group, consultas.sql_share, consultas.sql_running_total):
        for t in tablas:
            for c in t.columns:
                consultas.preview(tablas, armar(t, c.name), limit=5)
    q = crear_qvd(tmp / "MONTOS.qvd", {"MONTO": ("UNKNOWN", ["$ 1.234,56", "USD 10", "-3,5", "s/d"]),
                                       "DIA": ("UNKNOWN", ["31/12/2024", "2024", "01/02/2023", None])})
    montos = consultas.make_tables([q])
    numeros = consultas.preview(montos, consultas.sql_text_to_number(montos[0], "MONTO")).rows
    assert [r[1] for r in numeros] == [1234.56, 10, -3.5, None], numeros
    dias = consultas.preview(montos, consultas.sql_text_to_date(montos[0], "DIA")).rows
    assert [str(r[1]) for r in dias] == ["2024-12-31", "None", "2023-02-01"], dias


def test_corrector_en_pantalla(tmp: Path, chico: Path, grande: Path) -> None:
    """El error se subraya al dejar de escribir y «Corregir» arregla la consulta, que se puede deshacer."""
    w = ventana(tmp / "out", *tienda(tmp))
    p = w.query_panel
    w.tabs.setCurrentWidget(p)
    app.processEvents()
    mal, bien = "SELECT NOMBRE FORM CLIENTES", "SELECT NOMBRE FROM CLIENTES"
    p.set_sql(mal)
    assert not p.lbl_hint.isVisible()
    esperar(lambda: p.lbl_hint.isVisible(), 5)
    marcas = p.editor.extraSelections()
    assert [m.cursor.selectedText() for m in marcas] == ["FORM"] and "FROM" in p.lbl_hint.text() and p.btn_fix.isVisible()
    p.btn_fix.click()
    assert p.editor.toPlainText() == bien and not p.editor.extraSelections()
    assert not p.lbl_hint.isVisible() and not p.btn_fix.isVisible()
    p.editor.undo()
    assert p.editor.toPlainText() == mal
    # Al ejecutar, el mensaje no se repite y el botón queda al lado.
    p.set_sql("SELECT NOMBR FROM CLIENTES")
    p.btn_run.click()
    esperar_consulta(w)
    assert "¿Quisiste escribir NOMBRE" in p.lbl_status.text() and not p.lbl_hint.isVisible() and p.btn_fix.isVisible()
    assert len(p.editor.extraSelections()) == 1
    p.btn_fix.click()
    p.btn_run.click()
    esperar_consulta(w)
    assert p.results.rowCount() > 0 and not p.btn_fix.isVisible() and p.lbl_status.property("estado") == "ok"
    # Si se siguió escribiendo, no se aplica una corrección vieja.
    p.set_sql(mal)
    p.check_now()
    p.editor.appendPlainText("LIMIT 1")
    p.btn_fix.click()
    assert p.editor.toPlainText() == mal + "\nLIMIT 1" and p.problem is not None
    p.btn_fix.click()
    assert p.editor.toPlainText() == bien + "\nLIMIT 1"
    # Los ejemplos nuevos están en el menú y lo que escriben no tiene errores.
    grupos = {a.text(): a.menu() for a in p.btn_examples.menu().actions() if a.menu()}
    p._pick = lambda titulo, campo: (p.tables[0], "CLIENTE")
    for nombre, cuantos in (("Convertir tipos de datos", 3), ("Funciones de ventana", 4)):
        acciones = grupos[nombre].actions()
        assert len(acciones) == cuantos
        for a in acciones:
            a.trigger()
            p.check_now()
            assert p.problem is None and "VENTAS_2024" in p.editor.toPlainText(), (a.text(), p.problem)


def test_vista_consultar(tmp: Path, chico: Path, grande: Path) -> None:
    """La pestaña arma, ejecuta, exporta, cancela y explica los errores, sin mezclar resultados."""
    import pyarrow.parquet as pq

    w = ventana(tmp / "out", *tienda(tmp))
    p = w.query_panel
    assert not p.tables
    w.tabs.setCurrentWidget(p)
    assert [t.name for t in p.tables] == ["VENTAS_2024", "VENTAS_2025", "CLIENTES", "T_3_zonas"]
    campos = {(a := p.tree.topLevelItem(0).child(i)).text(0): a for i in range(p.tree.topLevelItem(0).childCount())}
    assert (campos["NRO"].text(1), campos["CLIENTE"].text(1), campos["NOTA"].text(1)) == ("PK", "FK", "")
    assert all(not a.icon(0).isNull() for a in campos.values()) and "FK) de CLIENTES" in campos["CLIENTE"].toolTip(1)
    assert "PK y FK" in p.lbl_tables.text()
    assert w.btn_convert.isHidden() and w.btn_cancel.isHidden() and not p.btn_run.isEnabled()
    assert p.folder() == str(tmp / "out")
    # Ejemplos: cruce sugerido y unión; Ctrl+Z recupera lo escrito.
    p.set_sql("SELECT 1")
    next(a for a in p.menu_join.actions() if a.text().startswith("VENTAS_2024 y CLIENTES")).trigger()
    assert "JOIN CLIENTES b ON a.CLIENTE = b.CLIENTE" in p.editor.toPlainText()
    p.editor.undo()
    assert p.editor.toPlainText() == "SELECT 1"
    p.menu_union.actions()[0].trigger()
    assert p.editor.toPlainText().count("UNION ALL BY NAME") == 1
    p.editor.clear()
    clientes = p.tree.topLevelItem(2)
    p._insert_name(clientes.child(3))
    assert p.editor.toPlainText() == '"ORDER"'
    # Ejecutar con Ctrl+Enter.
    p.set_sql("SELECT CLIENTE, sum(IMPORTE_NUMERO) AS TOTAL FROM VENTAS_2024 WHERE CLIENTE < 3 GROUP BY ALL ORDER BY CLIENTE")
    assert w._estimated is None  # todavía sin calcular: se tiene que retomar después de la consulta
    w._run_main_action()
    assert w._is_busy() and not p.btn_run.isEnabled() and w.btn_cancel.isVisibleTo(w)
    esperar_consulta(w)
    assert p.results.rowCount() == 3 and p.results.item(2, 0).text() == "2", p.lbl_status.text()
    assert [w.tabs.tabText(i) for i in range(w.tabs.count())] == ["Archivos", "Explorar", "Preparar salida", "Consultar", "Convertir", "Resultados"]
    # Número de registro e ícono del tipo en cada encabezado.
    assert p.results.verticalHeader().isVisibleTo(p.results)
    assert p.results.model().headerData(2, gui.Qt.Vertical) == 3
    assert not p.results.horizontalHeaderItem(1).icon().isNull()
    assert p.results.horizontalHeaderItem(1).toolTip().startswith("TOTAL\nNúmero\n")
    assert p.lbl_status.text().startswith("3 filas") and w.progress_bar.maximum() == 1000
    # Ordenar: solo cambia lo que se ve, con los vacíos al final.
    p.set_sql("SELECT * FROM (VALUES (1, 'nube', 10), (2, 'Árbol', NULL), (3, 'ñandú', 9), (4, 'azul', 100), (5, NULL, 9)) t(ID, TX, N)")
    p.btn_run.click()
    esperar_consulta(w)
    ids = lambda: [p.results.item(r, 0).text() for r in range(p.results.rowCount())]  # noqa: E731
    clic = lambda c: p.results.type_header.sectionClicked.emit(c)  # noqa: E731
    vistos = []
    for c in (2, 2, 2, 1, 1, 0):
        clic(c)
        vistos.append("".join(ids()))
        assert not p.results.selectedItems()
    assert vistos == ["41352", "35142", "12345", "31425", "24135", "54321"], vistos
    assert p.results.type_header.sorted_by == (0, True) and p.results.item(4, 1).text() == "nube"
    # Arrastrar varios campos: separados por comas y sin pegarse a lo ya escrito.
    from PyQt5.QtCore import QPoint
    from PyQt5.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
    arbol, ventas = p.tree, p.tree.topLevelItem(0)
    p.editor.setPlainText("SELECT ")
    datos = arbol.mimeData([ventas.child(1), ventas.child(0)])
    assert datos.text() == "NRO, CLIENTE"
    punto = QPoint(p.editor.viewport().width() - 5, 12)
    for evento in (QDragEnterEvent, QDragMoveEvent, QDropEvent):  # la secuencia que manda Windows
        e = evento(punto, gui.Qt.CopyAction, datos, gui.Qt.LeftButton, gui.Qt.NoModifier)
        app.sendEvent(p.editor.viewport(), e)
        assert e.isAccepted(), evento.__name__
    assert p.editor.toPlainText() == "SELECT NRO, CLIENTE", p.editor.toPlainText()
    p.editor.moveCursor(QTextCursor.End)
    p.editor.insertFromMimeData(arbol.mimeData([ventas.child(5)]))
    assert p.editor.toPlainText() == "SELECT NRO, CLIENTE, NOTA"
    p.editor.setPlainText("SELECTFROM VENTAS_2024")
    cursor = p.editor.textCursor()
    cursor.setPosition(6)
    p.editor.setTextCursor(cursor)
    p._insert_name(ventas.child(0))
    assert p.editor.toPlainText() == "SELECT NRO FROM VENTAS_2024", p.editor.toPlainText()
    assert arbol.sql_text([ventas, ventas.child(1), clientes, clientes.child(3)]) == 'VENTAS_2024.CLIENTE, CLIENTES."ORDER"'
    assert arbol.sql_text([clientes, ventas]) == "VENTAS_2024, CLIENTES"
    assert ventas.childCount() == 6
    p.set_sql("SELECT 'a' AS T, 1.5 AS N, 2::HUGEINT AS H, DATE '2024-01-02' AS F, TIMESTAMP '2024-01-02 03:04:05' AS FH, "
              "TIME '03:04:05' AS HO, true AS L, INTERVAL 1 DAY AS I, [1, 2] AS LI, NULL AS NU")
    p.btn_run.click()
    esperar_consulta(w)
    tipos = [p.results.horizontalHeaderItem(c).toolTip().split("\n")[1] for c in range(p.results.columnCount())]
    assert tipos[:9] == ["Texto", "Número", "Número", "Fecha", "Fecha y hora", "Hora", "Verdadero o falso", "Otro tipo", "Otro tipo"], tipos
    p.set_sql("SELECT NRO FROM VENTAS_2024 ORDER BY NRO DESC")
    p.btn_run.click()
    esperar_consulta(w)
    assert p.results.rowCount() == 1000 and "Primeras 1.000 filas" in p.lbl_status.text()
    # La lista de tablas se oculta con la flecha, y vuelve.
    p.btn_tables.click()
    assert not p.tables_card.isVisible() and p.btn_tables.accessibleName().startswith("Mostrar")
    p.btn_tables.click()
    assert p.tables_card.isVisible() and p.btn_tables.accessibleName().startswith("Ocultar")
    esperar(lambda: w._estimated is not None, 20)
    # Un error no deja a la vista el resultado anterior, y el registro para compartir no muestra la consulta.
    p.set_sql("SELECT NOMBR FROM CLIENTES WHERE NOMBRE = 'Persona Secreta'")
    p.btn_run.click()
    esperar_consulta(w)
    assert "¿Quisiste escribir NOMBRE" in p.lbl_status.text() and p.results.rowCount() == 0, p.lbl_status.text()
    assert p.lbl_status.property("estado") == "error" and not w._is_busy()
    assert "Persona Secreta" in w.log.to_text() and "Persona Secreta" not in w.log.to_text(hide=True)
    # Cancelar.
    p.set_sql("SELECT count(*) FROM range(100000000000)")
    p.btn_run.click()
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    w.btn_cancel.click()
    esperar_consulta(w)
    assert p.lbl_status.text() == "Consulta cancelada.", p.lbl_status.text()
    # Volver a la primera pestaña muestra sus acciones; al quitar un archivo cambian las tablas.
    w.tabs.setCurrentIndex(gui.CONVERT)
    assert w.btn_convert.isVisibleTo(w)
    w.tbl_files.selectRow(0)
    w._remove_selected_file()
    w.tabs.setCurrentWidget(p)
    assert [t.name for t in p.tables] == ["VENTAS_2025", "CLIENTES", "T_3_zonas"]
    w._clear_all_files()
    w.tabs.setCurrentIndex(gui.CONVERT)
    w.tabs.setCurrentWidget(p)
    assert not p.tables and not p.btn_run.isEnabled()


def test_cli_consulta(tmp: Path, chico: Path, grande: Path) -> None:
    import subprocess

    tienda(tmp)
    (tmp / "q.sql").write_text("SELECT CLIENTE, count(*) AS N FROM VENTAS_2024 GROUP BY ALL", encoding="utf-8")
    raiz = Path(__file__).resolve().parents[1]

    def cli(*args) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(raiz / "conversor_qvd.py"), *map(str, args)], capture_output=True, encoding="utf-8")

    r = cli(tmp, "--query", "SELECT NOMBRE FROM CLIENTES WHERE CLIENTE = 7")
    assert r.returncode == 0 and "Persona 7" in r.stdout and "1 fila." in r.stdout, r.stdout + r.stderr
    r = cli(tmp, "--query", tmp / "q.sql", "-o", tmp / "sal" / "por_cliente.csv", "--log", tmp / "q.log")
    assert r.returncode == 0 and len((tmp / "sal" / "por_cliente.csv").read_text("utf-8-sig").splitlines()) == 222, r.stderr
    assert "Código de salida: 0" in (tmp / "q.log").read_text("utf-8")
    assert cli(tmp, "--query", "SELECT X FROM CLIENTES").returncode == 1
    assert cli(tmp, "--query", tmp / "no_existe.sql").returncode == 2
    assert cli(tmp, "--query", "SELECT 1", "-o", tmp / "carpeta").returncode == 2
    r = cli(tmp, "--query", "SELECT 1", "--rename", "A=B")
    assert r.returncode == 2 and "--rename" in r.stderr
    # Convertir como siempre no cambió.
    assert cli(tmp / "CLIENTES.qvd", "-o", tmp / "sal").returncode == 0 and (tmp / "sal" / "CLIENTES.parquet").exists()


def test_consultas_restos_de_un_corte(tmp: Path, chico: Path, grande: Path) -> None:
    """Si el programa se corta en medio de una consulta, la próxima borra lo que quedó, pero no lo que otra usa."""
    import subprocess

    raiz = Path(__file__).resolve().parents[1]
    codigo = (f"import sys, os, pathlib; sys.path.insert(0, {str(raiz)!r}); import consultas\n"
              f"cm = consultas._sandbox(pathlib.Path({str(tmp)!r})); cm.__enter__()\n"
              "carpeta = next(pathlib.Path(sys.argv[1]).glob('cqvd_sql_*')); (carpeta / 'datos.tmp').write_text('x')\n"
              "os._exit(0)")
    subprocess.run([sys.executable, "-B", "-c", codigo, str(tmp)], check=True)
    ajena = tmp / "cqvd_sql_ajena"  # sin la marca no se puede saber de quién es
    ajena.mkdir()
    assert len(list(tmp.glob("cqvd_sql_*"))) == 2
    with consultas._sandbox(tmp):
        assert len(list(tmp.glob("cqvd_sql_*"))) == 2  # la ajena y la propia
        with consultas._sandbox(tmp):
            assert len(list(tmp.glob("cqvd_sql_*"))) == 3
    assert list(tmp.glob("cqvd_sql_*")) == [ajena]


def test_distribucion_contra_duckdb(tmp: Path, chico: Path, grande: Path) -> None:
    """Las barras suman todas las filas con dato, y los más frecuentes son los de DuckDB."""
    for q in (chico, grande):
        pq_out = _parquet(q, tmp / "out")
        for s in analisis.compute_field_stats(q):
            if s.kind != "texto" and s.distinct > 1:
                assert s.bars and sum(b.count for b in s.bars) == s.rows - s.nulls, s.name
                assert 2 <= len(s.bars) <= 60 and len({b.label for b in s.bars}) == len(s.bars), s.name
            for valor, n in s.top:
                assert _duck(pq_out, f'SELECT count(*) FROM @ WHERE "{s.name}" = ?', [valor])[0] == n, (s.name, valor)
            assert [n for _v, n in s.top] == sorted((n for _v, n in s.top), reverse=True)
        meses = {s.name: s for s in analisis.compute_field_stats(q)}["FECHA_ALTA"].bars
        assert [b.label for b in meses][0] == "2019" and all(
            _duck(pq_out, f"SELECT count(*) FROM @ WHERE year(FECHA_ALTA) = {b.label}")[0] == b.count for b in meses
        )


def test_distribucion_casos_limite(tmp: Path, chico: Path, grande: Path) -> None:
    n = 2_000
    q = crear_qvd(tmp / "D.qvd", {
        # Un valor absurdo no aplasta el resto del gráfico: queda en una barra aparte.
        "IMPORTE": ("REAL", [float(i % 100) + 0.5 for i in range(n - 1)] + [1e12]),
        "FECHA": ("DATE", [45_292 + i % 366 for i in range(n - 1)] + [2_958_465]),  # 2024 y 31/12/9999
        "DIA": ("DATE", [45_292 + i % 10 for i in range(n)]),
        "NACE": ("DATE", [18_264 + (i * 17) % 25_000 for i in range(n)]),
        "UNICO": ("FIX", [7] * n),
        "ENORME": ("REAL", [1e300 if i % 2 else -1e300 for i in range(n)]),
        "SIGNO": ("FIX", [i % 7 - 3 for i in range(n)]),
        "TEXTO": ("UNKNOWN", [f"cliente {i}" for i in range(n)]),
        "LARGO": ("UNKNOWN", ["x" * 5000 if i % 2 else "y" for i in range(n)]),
    })
    s = {x.name: x for x in analisis.compute_field_stats(q)}
    imp = s["IMPORTE"].bars
    assert imp[-1].tail and imp[-1].count == 1 and len(imp) > 10 and sum(b.count for b in imp) == n, imp
    fec = s["FECHA"].bars
    assert [b.label for b in fec[:12]] == [f"{m:02d}/2024" for m in range(1, 13)] and fec[-1].tail and fec[-1].count == 1, fec
    assert [b.label for b in s["DIA"].bars] == [f"{d:02d}/01/2024" for d in range(1, 11)] and s["DIA"].bars[0].count == 200
    assert s["NACE"].bars[0].detail.count(" a ") == 1 and sum(b.count for b in s["NACE"].bars) == n
    assert s["UNICO"].bars == [] and s["UNICO"].top == [(7, n)]
    assert s["ENORME"].top and isinstance(s["ENORME"].bars, list)
    assert [(b.label, b.count) for b in s["SIGNO"].bars][0] == ("-3", 286)
    assert s["TEXTO"].top == [] and s["TEXTO"].bars == [], "si ninguno se repite no hay más frecuentes"
    assert max(len(v) for v, _ in s["LARGO"].top) == 301, "los textos largos se recortan"


def _datos_calidad(dst: Path) -> Path:
    n = 400
    return crear_qvd(dst, {
        "ID": ("FIX", [1 if i < 3 else i for i in range(n)]),
        "EDAD": ("FIX", [-4 if i == 5 else None if i == 6 else 20 + i % 60 for i in range(n)]),
        "ALTA": ("DATE", [109_575 if i == 9 else 45_000 + i for i in range(n)]),  # una fecha del año 2200
        "ESTADO": ("UNKNOWN", ["Activo", "Baja", "activo", " "] * (n // 4)),
        "CODIGO": ("UNKNOWN", ["AB12"] * (n - 2) + ["ABC123", "ñandú"]),
        "VACIO": ("UNKNOWN", [None] * n),
    })


def test_calidad_reglas(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad
    from calidad import Rule

    q = _datos_calidad(tmp / "PERSONAS.qvd")

    def probar(*args, **kw):
        res = calidad.check_file(q, [Rule(*args, **kw)]).results[0]
        assert not res.problem, res.problem
        return res.failed, res.examples

    assert probar("ID", "unique") == (3, [(1, 3)])
    assert probar("ID", "not_empty") == (0, [])
    assert probar("EDAD", "not_empty") == (1, [])
    assert probar("EDAD", "ge", "0") == (1, [(-4, 1)]), "la fila vacía no cuenta como negativa"
    assert probar("EDAD", "between", "0", "50")[0] == sum(1 for i in range(400) if i != 6 and (i == 5 or 20 + i % 60 > 50))
    assert probar("ALTA", "between", "01/01/1900", "hoy")[0] == 1 and probar("ALTA", "le", "Hoy")[0] == 1
    assert probar("ESTADO", "not_empty") == (100, []), "un texto con solo espacios está vacío"
    assert probar("ESTADO", "in", "Activo\nBaja") == (0, [])
    assert probar("ESTADO", "in", "Activo\nBaja", exact=True) == (100, [("activo", 100)])
    assert probar("CODIGO", "length", "4") == (2, [("ABC123", 1), ("ñandú", 1)]), "el largo se cuenta en caracteres"
    assert probar("CODIGO", "max_length", "5") == (1, [("ABC123", 1)])
    assert probar("CODIGO", "starts", "AB")[0] == 1
    assert probar("VACIO", "not_empty")[0] == 400 and probar("VACIO", "unique")[0] == 0

    rep = calidad.check_file(q, [
        Rule("ID", "unique"), Rule("EDAD", "ge", "0", severity="aviso"), Rule("ID", "not_empty"), Rule("NO_ESTA", "unique"),
        Rule("EDAD", "contains", "x"),
    ])
    assert [r.state for r in rep.results] == ["error", "aviso", "ok", "sin_comprobar", "sin_comprobar"]
    assert rep.summary == "1 error · 1 aviso · 2 sin comprobar · 1 regla cumplida" and rep.has_errors
    assert not calidad.check_file(q, [Rule("EDAD", "ge", "0", severity="aviso")]).has_errors, "un aviso no es un error"
    con, sin = tmp / "con.html", tmp / "sin.html"
    calidad.export_html([rep], con)
    calidad.export_html([rep], sin, examples=False)
    assert "«-4» (1)" in con.read_text(encoding="utf-8") and "«" not in sin.read_text(encoding="utf-8").split("<table>")[1]
    ev = cqvd.threading.Event()
    ev.set()
    assert calidad.check_file(q, [Rule("ID", "unique")], ev) is None
    for regla in (Rule("ID", "contains", "1"), Rule("EDAD", "ge", "x"), Rule("CODIGO", "length", "4,5"), Rule("X", "unique")):
        try:
            calidad.validate_rule(regla, {"ID": "numero", "EDAD": "numero", "CODIGO": "texto"})
        except ValueError:
            continue
        raise AssertionError(regla)


def test_calidad_sugerencias(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad

    q = _datos_calidad(tmp / "PERSONAS.qvd")
    sug = {(r.field, r.check): r for r in calidad.suggest_rules(analisis.compute_field_stats(q))}
    assert sug["ID", "not_empty"].severity == "error" and sug["ID", "unique"].severity == "aviso"
    assert sug["EDAD", "not_empty"].severity == "aviso" and sug["EDAD", "ge"].severity == "aviso"
    assert sug["ALTA", "between"].value2 == "hoy"
    assert not any(c == "VACIO" for c, _ in sug)
    rep = calidad.check_file(q, sug.values())
    assert not rep.count("sin_comprobar"), [r.problem for r in rep.results]
    # Lo sugerido sobre el catálogo también se puede comprobar.
    otro = calidad.suggest_rules(analisis.compute_field_stats(chico))
    assert otro and not calidad.check_file(chico, otro).count("sin_comprobar")


def test_calidad_en_recetas(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad
    import recetas

    q = _datos_calidad(tmp / "PERSONAS.qvd")
    reglas = [calidad.Rule("ID", "unique"), calidad.Rule("EDAD", "between", "0", "120", severity="aviso"),
              calidad.Rule("ESTADO", "in", "Activo\nBaja", exact=True)]
    receta = recetas.Recipe("Control", [recetas.FileRecipe(q.name, str(q), rules=reglas)], str(tmp / "sal"))
    ruta, informe = tmp / "control.receta.json", tmp / "inf" / "calidad.html"
    recetas.save(receta, ruta)
    assert recetas.load(ruta) == receta
    codigo, texto = cli("--recipe", ruta, "--quality", informe)
    assert codigo == 1 and "2 errores · 1 aviso" in texto and informe.exists(), texto
    assert not (tmp / "sal").exists(), "controlar no convierte"
    receta.files[0].rules = reglas[1:2]
    recetas.save(receta, ruta)
    assert cli("--recipe", ruta, "--quality", informe)[0] == 0, "con solo avisos termina bien"
    # Una regla sobre un campo que ya no está no frena la conversión.
    receta.files[0].rules = [calidad.Rule("NO_ESTA", "unique")]
    recetas.save(receta, ruta)
    assert cli("--recipe", ruta)[0] == 0 and (tmp / "sal" / "PERSONAS.parquet").exists()
    assert cli("--recipe", ruta, "--quality", informe)[0] == 1
    assert cli(q, "--quality", informe)[0] == 2 and cli("--recipe", ruta, "--quality", tmp / "x.txt")[0] == 2
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    for mal in ({"campo": "ID", "regla": "inventada"}, {"campo": "ID", "regla": "unique", "gravedad": "grave"},
                {"regla": "unique"}, {"campo": "ID", "regla": "unique", "otra": 1}):
        datos["archivos"][0]["calidad"] = [mal]
        try:
            recetas.from_dict(datos)
        except recetas.RecipeError:
            continue
        raise AssertionError(mal)


def test_comparar_estadisticas(tmp: Path, chico: Path, grande: Path) -> None:
    base = {"ID": ("FIX", list(range(100))), "MONTO": ("REAL", [float(i) + 0.5 for i in range(100)]),
            "NOTA": ("UNKNOWN", ["a"] * 100), "VIEJO": ("FIX", [1] * 100)}
    a = analisis.compute_field_stats(crear_qvd(tmp / "A.qvd", base))
    assert all(d.status == "Igual" for d in analisis.compare_stats(a, a))
    otro = {"NOTA": ("UNKNOWN", ["a"] * 80 + [None] * 20), "ID": ("FIX", list(range(1, 101))),
            "MONTO": ("UNKNOWN", ["x"] * 100), "NUEVO": ("FIX", [1] * 100)}
    d = {x.name: x for x in analisis.compare_stats(a, analisis.compute_field_stats(crear_qvd(tmp / "B.qvd", otro)))}
    assert {n: x.status for n, x in d.items()} == {
        "ID": "Cambió", "MONTO": "Revisar", "NOTA": "Revisar", "VIEJO": "Solo en el primero", "NUEVO": "Solo en el segundo",
    }
    assert "Nulos: 0 % → 20 %" in d["NOTA"].notes and "Mínimo: 0 → 1" in d["ID"].notes and d["MONTO"].notes[0] == "Tipo: Número → Texto"


def test_informacion_tecnica(tmp: Path, chico: Path, grande: Path) -> None:
    q = tmp / "T.qvd"
    raw = chico.read_bytes()
    origen = (b"<QvBuildNo>50500</QvBuildNo><CreatorDoc>C:\\demo\\ventas.qvw</CreatorDoc><Lineage><LineageInfo><Discriminator>"
              b"RESIDENT T;</Discriminator><Statement>SELECT 1 &lt; 2</Statement></LineageInfo></Lineage></QvdTableHeader>")
    q.write_bytes(raw.replace(b"</QvdTableHeader>", origen, 1))
    info = analisis.technical_info(q)
    general = dict(info.general)
    assert general["Filas"] == "1.200" and general["Documento que lo generó"].endswith("ventas.qvw")
    assert info.lineage == [("RESIDENT T;", "SELECT 1 < 2")]
    assert [f[0] for f in info.fields][:2] == ["COD_PRODUCTO", "DESCRIPCION"] and info.fields[1][2] == "640"
    assert all(len(f) == len(analisis.TECH_HEADERS) for f in info.fields)
    assert "Documento que lo generó" not in dict(analisis.technical_info(chico).general), "lo que falta no se muestra"


def _ventanas_abiertas(gui_mod) -> list:
    """Reemplaza `exec_` en las ventanas de datos: se guardan sin esperar a que alguien las cierre."""
    abiertas: list = []
    for clase in (gui_mod.FieldExplorer, gui_mod.CompareDialog):
        clase.exec_ = lambda self: (self.show(), app.processEvents(), abiertas.append(self), 0)[-1]
    return abiertas


def test_vista_calidad(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad

    q = _datos_calidad(tmp / "PERSONAS.qvd")
    w = ventana(tmp / "s", q, chico)
    w.resize(1040, 700)
    w.tbl_files.selectRow(0)
    w.view_buttons[gui.QUALITY_VIEW].click()
    panel = w.quality_panel
    assert panel.lbl_empty.isVisible() and w.btn_add_rule.isVisible() and not w.btn_check.isEnabled()
    assert not w.txt_field_filter.isVisible() and not w.btn_add_condition.isVisible() and not w.btn_calc_stats.isVisible()
    # Una regla incompleta dice qué falta y no deja comprobar.
    w.btn_add_rule.click()
    fila = panel.editor
    fila.cmb_field.setCurrentText("EDAD")
    fila.cmb_op.setCurrentIndex(fila.cmb_op.findData("ge"))
    assert not w.btn_check.isEnabled() and "Falta el número" in fila.lbl_problem.text() and panel.table.item(0, 0).text() == "! Incompleta"
    fila.txt_value.setText("0")
    assert panel.table.item(0, 0).text() == "Pendiente" and panel.cards["pendiente"].lbl_value.text() == "1"
    assert w.btn_check.isEnabled() and w.items[0].rules == [calidad.Rule("EDAD", "ge", "0")]
    w.btn_check.click()
    assert w._is_busy() and not panel.isEnabled()
    esperar(lambda: w._detect_worker is None)
    assert [panel.table.item(0, c).text() for c in (0, 1, 2, 3)] == ["✕ Error", "EDAD", "Es mayor o igual a 0", "1"]
    assert "1 fila no cumple" in panel.lbl_result.text() and panel.cards["error"].lbl_value.text() == "1" and w.btn_quality_report.isEnabled()
    ejemplo = panel.rows_view.table
    esperar(lambda: ejemplo.rowCount() == 1)
    assert [ejemplo.item(0, c).text() for c in (1, 2)] == ["-4", "Menor que 0"], [ejemplo.item(0, c).text() for c in range(3)]
    assert "EDAD es mayor o igual a 0" in w._log_full_text()
    # El informe se guarda con o sin ejemplos; si no se pide, sin datos.
    assert not panel.chk_examples.isChecked()
    for ejemplos in (True, False):
        panel.chk_examples.setChecked(ejemplos)
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(tmp / "c.html"), "Página HTML (*.html)"))
        w.btn_quality_report.click()
        assert mensajes[-1][0] == "Exportado" and ("«-4»" in (tmp / "c.html").read_text(encoding="utf-8")) == ejemplos
    # Al cambiar una regla, su resultado deja de valer.
    fila.cmb_severity.setCurrentIndex(1)
    assert panel.lbl_result.isHidden() and ejemplo.rowCount() == 0 and not w.btn_quality_report.isEnabled() and "Comprobar" in panel.lbl_status.text()
    # Sugerir calcula las estadísticas si hace falta, deja elegir y no repite lo que ya está.
    vistas = []

    def aceptar(dialogo) -> int:
        vistas.append(len(dialogo.chosen()))
        dialogo.btn_all.click()
        assert not dialogo.btn_add.isEnabled()
        dialogo.btn_all.click()
        dialogo.table.item(0, 0).setCheckState(Qt.Unchecked)
        assert len(dialogo.chosen()) == vistas[-1] - 1 and str(vistas[-1] - 1) in dialogo.btn_add.text()
        return QDialog.Accepted

    original, gui.SuggestDialog.exec_ = gui.SuggestDialog.exec_, aceptar
    w.btn_suggest.click()
    esperar(lambda: w._detect_worker is None and bool(vistas))
    app.processEvents()
    gui.SuggestDialog.exec_ = lambda _d: QDialog.Rejected
    antes = list(w.items[0].rules)
    w.btn_suggest.click()
    assert w.items[0].rules == antes and len(antes) == vistas[0], "al cancelar no agrega nada"
    gui.SuggestDialog.exec_ = lambda _d: QDialog.Accepted
    w.btn_suggest.click()
    reglas = [(r.field, r.check) for r in w.items[0].rules]
    assert len(reglas) > 4 and len(set(reglas)) == len(reglas) == panel.table.rowCount() and reglas[0] == ("EDAD", "ge")
    w.btn_suggest.click()
    gui.SuggestDialog.exec_ = original
    assert panel.table.rowCount() == len(reglas) and w.lbl_stage.text() == "No hay más reglas para sugerir."
    app.processEvents()
    assert panel.table.horizontalScrollBar().maximum() == 0, "en la ventana más chica se ven todas las columnas"
    # Cada archivo tiene sus reglas.
    w.tbl_files.selectRow(1)
    assert panel.rules() == [] and w.items[1].rules == []
    w.tbl_files.selectRow(0)
    assert len(panel.rules()) == len(reglas)
    panel.edit(0).btn_remove.click()
    assert len(w.items[0].rules) == len(reglas) - 1
    # Viajan en la receta y no cambian la conversión.
    w.items[1].included = False
    receta = w._build_recipe("r")
    assert receta.files[0].rules == w.items[0].rules and not w.items[0].is_partial
    w2 = ventana(tmp / "s2")
    gui.recetas.save(receta, tmp / "r.receta.json")
    w2._open_recipe(tmp / "r.receta.json")
    assert w2.items[0].rules == w.items[0].rules
    # Una regla sobre un campo que no está se conserva y se avisa.
    w.items[0].rules = [calidad.Rule("OTRO", "unique"), calidad.Rule("ID", "not_empty")]
    w._refresh_extra_views()
    assert len(panel.rules()) == 2 and "OTRO" in panel.lbl_status.text()
    panel.edit(1).cmb_severity.setCurrentIndex(1)
    assert {r.field for r in w.items[0].rules} == {"OTRO", "ID"}


def test_cada_accion_dice_cuanto_tardo(tmp: Path, chico: Path, grande: Path) -> None:
    """Al terminar, la barra de abajo dice el tiempo de esa acción; no queda el de la anterior."""
    import calidad

    a = crear_qvd(tmp / "A.qvd", {"ID": ("INTEGER", list(range(50))), "N": ("INTEGER", [i % 5 for i in range(50)])})
    b = crear_qvd(tmp / "B.qvd", {"ID": ("INTEGER", list(range(1, 51))), "N": ("INTEGER", [i % 5 for i in range(50)])})
    w = ventana(tmp / "s", a, b)
    w.tbl_files.selectRow(0)
    it = w.items[0]
    it.rules = [calidad.Rule("ID", "not_empty")]
    it.row_filter = gui.filtros.RowFilter((gui.filtros.Condition("ID", "gt", "10"),))
    comparar = lambda: w._start_compare("Comparando", lambda _r: "Listo.", lambda _e: None, lambda _c, _p: None)

    def fallar(_cancel, _report) -> None:
        raise ValueError("no")

    fallida = lambda: w._start_compare("Comparando", lambda _r: "", lambda _e: None, fallar)
    for accion, dice in ((w._run_stats, "Estadísticas listas: 2 campos."), (w._run_quality, "Calidad: "), (w._run_count, "Cumplen el filtro 39 de 50"),
                         (lambda: w._run_count(True), "39 de 50"), (w._run_autodetect, "Autodetección finalizada"), (comparar, "Listo."),
                         (fallida, "No se pudo terminar")):
        accion()
        assert w._is_busy() and w.lbl_metrics.text() == "", "al empezar se borra el tiempo anterior"
        esperar(lambda: not w._is_busy())
        tarea = w.log.tasks[-1]
        assert dice in w.lbl_stage.text(), w.lbl_stage.text()
        assert w.lbl_metrics.text() == f"Tiempo total: {gui.registro.format_secs(tarea.secs)}", (dice, w.lbl_metrics.text())
    w._run_stats()
    w._cancel_batch()
    esperar(lambda: not w._is_busy())
    assert w.lbl_metrics.text().startswith("Tiempo total: ")
    w._say("Otra cosa.")
    assert w.lbl_metrics.text() == ""
    # La consulta dice el mismo tiempo abajo y en su resultado, también al volver a la sección.
    w.tabs.setCurrentIndex(gui.QUERY)
    w._run_query("SELECT * FROM A")
    esperar(lambda: not w._is_busy())
    tiempo = w.lbl_metrics.text()
    assert w.lbl_stage.text() == "Consulta terminada." and tiempo.startswith("Tiempo total: ")
    assert w._query_status["metrics"] == tiempo and tiempo[len("Tiempo total: "):] in w.log.tasks[-1].steps[0].detail
    w.tabs.setCurrentIndex(gui.FILES)
    assert w.lbl_metrics.text() == ""
    w.tabs.setCurrentIndex(gui.QUERY)
    assert w.lbl_metrics.text() == tiempo


def test_calidad_cancelar_y_cerrar(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad

    w = ventana(tmp / "s", grande)
    w.tbl_files.selectRow(0)
    w.view_buttons[gui.QUALITY_VIEW].click()
    w.items[0].rules = [calidad.Rule(f.name, "not_empty") for f in w.items[0].header.fields]
    w._refresh_extra_views()
    w.btn_check.click()
    w._cancel_batch()
    esperar(lambda: w._detect_worker is None)
    assert w.items[0].quality is None and "cancelada" in w.lbl_stage.text(), w.lbl_stage.text()
    w._confirm_close = lambda: True
    w.btn_check.click()
    w.close()
    esperar(lambda: not w.isVisible())


def test_vista_graficos_y_comparar(tmp: Path, chico: Path, grande: Path) -> None:
    from PyQt5.QtCore import QPoint

    otro = crear_qvd(tmp / "OTRO.qvd", {"ORDEN": ("FIX", [1, 2, None, None]), "NUEVO": ("UNKNOWN", ["a", "b", "c", "d"])})
    w = ventana(tmp / "s", chico, otro)
    abiertas = _ventanas_abiertas(gui)
    w.tbl_files.selectRow(0)
    w.view_buttons[1].click()
    assert not w.chart_panel.btn_enlarge.isVisible() and w.btn_compare.isEnabled()
    w._show_charts()
    assert abiertas == [], "sin estadísticas no hay gráficos"
    # Comparar calcula lo que falte de los dos archivos y abre la ventana una sola vez.
    w._fill_compare_menu()
    accion, = w.menu_compare.actions()
    assert accion.text() == "Con OTRO.qvd"
    accion.trigger()
    esperar(lambda: abiertas and w._detect_worker is None)
    d = abiertas.pop()
    filas = {d.table.item(r, 0).text(): d.table.item(r, 1).text() for r in range(d.table.rowCount())}
    assert filas["ORDEN"] == "Revisar" and filas["NUEVO"] == "Solo en el segundo" and filas["VIGENTE"] == "Solo en el primero"
    assert d.table.item(0, 0).text() == "ORDEN", "primero, los campos que están en los dos"
    visibles = lambda: {d.table.item(r, 0).text() for r in range(d.table.rowCount()) if not d.table.isRowHidden(r)}  # noqa: E731
    total = len(filas)
    for i, (cuantos, esperado) in enumerate(((total, set(filas)), (1, {"ORDEN"}), (0, set()), (total - 2, set(filas) - {"ORDEN", "NUEVO"}),
                                             (1, {"NUEVO"}))):
        assert d.cmb_show.itemText(i).endswith(f"({cuantos})") and d.cmb_show.model().item(i).isEnabled() == (cuantos > 0)
        d.cmb_show.setCurrentIndex(i)
        assert visibles() == esperado, d.cmb_show.itemText(i)
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(tmp / "dif.csv"), "CSV para Excel (*.csv)"))
    w._export_comparison(d.diffs, "a.qvd", "b.qvd")
    lineas = (tmp / "dif.csv").read_text(encoding="utf-8-sig").splitlines()
    assert lineas[0] == "Primer archivo;a.qvd" and lineas[3].startswith("Campo;Resultado;Qué cambió;Tipo (1.º);Tipo (2.º)")
    assert len(lineas) == 4 + len(d.diffs) and len({len(x.split(";")) for x in lineas[3:4]}) == 1
    # Gráficos: abre en el campo elegido, sin volver a leer el archivo.
    fila = [f.name for f in w.items[0].header.fields].index("FECHA_ALTA")
    w.tbl_stats.cellDoubleClicked.emit(fila, 2)
    g = abiertas.pop()
    assert g.lbl_name.text() == "FECHA_ALTA" and g.histogram.isVisible() and g.top_values.isVisible()
    assert "2019" in g.histogram.accessibleDescription() and "filas" in g.histogram._tip(0)
    assert g.histogram._bar_at(QPoint(g.histogram.width() // 2, 5)) >= 0 and g.histogram._bar_at(QPoint(0, 5)) == -1
    g.lst_fields.setCurrentRow(0)  # COD_PRODUCTO: nunca se repite
    assert g.histogram.isVisible() and not g.top_values.isVisible() and "Ningún valor se repite" in g.lbl_none.text()
    for r in range(g.lst_fields.count()):
        g.lst_fields.setCurrentRow(r)
        assert not g.grab().isNull()
    # Información técnica.
    w.view_buttons[gui.TECH_VIEW].click()
    x = w.technical_panel
    assert x.table.isVisible() and x.table.rowCount() == len(w._current_item().header.fields) and "1.200" in x.browser.toPlainText()
    w.btn_copy_tech.click()
    assert "COD_PRODUCTO\tFIX" in app.clipboard().text()
    w.txt_field_filter.setText("orden")
    assert [x.table.item(r, 0).text() for r in range(x.table.rowCount()) if not x.table.isRowHidden(r)] == ["ORDEN"]
    w.txt_field_filter.clear()
    for ventana_abierta in (d, g):
        ventana_abierta.close()


def test_ventanas_sin_boton_de_ayuda(tmp: Path, chico: Path, grande: Path) -> None:
    """Ninguna ventana secundaria muestra el «?» de Qt, que no hace nada."""
    from PyQt5.QtWidgets import QInputDialog, QProgressDialog

    import panel_comparar
    import tabla_reemplazos

    w = ventana(tmp / "s", chico)
    w.tabs.setCurrentWidget(w.query_panel)  # carga la lista de tablas
    stats = analisis.compute_field_stats(chico)
    ventanas = [
        gui.ReviewDialog(w.clean_panel, "x"), gui.HelpDialog(w), gui.FieldDialog(w, "A", "A", None, lambda _n, _m: ""), gui.FieldExplorer(w, "x", stats),
        gui.CompareDialog(w, ("a", stats), ("b", stats), None),
        panel_consulta.PickDialog(w, "x", w.query_panel.tables, True), gui.SuggestDialog(w, "x", [], {}),
        panel_comparar.FieldsDialog(w, "x", "y", ["A"], ["A"]), gui.ExportDialog(w),
        tabla_reemplazos.TableDialog(w, "A", ""),
        gui.RowsDialog(w, "x", "y"), QProgressDialog(w), QInputDialog(w), QMessageBox(w),
    ]
    propias = {c for m in list(sys.modules.values()) if getattr(m, "__file__", None)
               and Path(m.__file__).parent == Path(gui.__file__).parent
               for c in vars(m).values() if isinstance(c, type) and issubclass(c, gui.QDialog) and c.__module__ == m.__name__}
    assert propias <= {type(v) for v in ventanas}, "hay una ventana nueva sin revisar"
    for v in ventanas:
        assert not v.windowFlags() & Qt.WindowContextHelpButtonHint, type(v).__name__
        v.close()


def test_consultar_durante_otro_proceso(tmp: Path, chico: Path, grande: Path) -> None:
    """Entrar a Consultar mientras se comprueba la calidad: al terminar, están las tablas y se puede ejecutar."""
    import calidad

    original = calidad.check_file
    for caso in ("termina", "falla", "se cancela"):
        w = ventana(tmp, chico)
        w.query_panel.editor.setPlainText("SELECT 1")
        w.items[0].rules = [calidad.Rule("ORDEN", "not_empty")]
        seguir = gui.threading.Event()

        def comprobar(*a, caso=caso, seguir=seguir, **k):
            seguir.wait(30)
            if caso == "falla":
                raise OSError("prueba")
            return None if caso == "se cancela" else original(*a, **k)

        calidad.check_file = comprobar
        try:
            w._set_fields_view(gui.QUALITY_VIEW)
            w._run_quality()
            assert w._is_busy(), caso
            w.tabs.setCurrentWidget(w.query_panel)
            assert not w.query_panel.tables and not w.query_panel.btn_run.isEnabled(), caso
            seguir.set()
            esperar(lambda: w._detect_worker is None)
        finally:
            seguir.set()
            calidad.check_file = original
        assert [t.rows for t in w.query_panel.tables] == [FILAS], caso
        assert w.query_panel.btn_run.isEnabled() and w.query_panel.editor.toPlainText() == "SELECT 1", caso


def test_vista_de_campos_por_programa(tmp: Path, chico: Path, grande: Path) -> None:
    """Un lector de pantalla activa el botón sin hacer clic: tiene que cambiar también lo que se ve."""
    w = ventana(tmp, chico)
    for i in (gui.QUALITY_VIEW, 1, gui.FILTER_VIEW, 2, gui.OUTPUT_VIEW, gui.TECH_VIEW, 0):
        for activar in (w.view_buttons[i].toggle, w.view_buttons[i].click, lambda: w._set_fields_view(i)):
            w._set_fields_view(1 if i == 0 else 0)
            activar()
            assert w.view_group.checkedId() == w.fields_stack.currentIndex() == i, (i, w.fields_stack.currentIndex())
    assert w.btn_more.isVisible() and not w.btn_check.isVisible()


def test_la_rueda_no_cambia_opciones(tmp: Path, chico: Path, grande: Path) -> None:
    """Pasar con la rueda sobre una lista o unas pestañas no cambia lo elegido, aunque tengan el foco; se desplaza la página."""
    from PyQt5.QtCore import QPoint, QPointF
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QComboBox, QTabBar

    import calidad

    def girar(c) -> None:
        centro = QPointF(c.rect().center())
        for paso in (-120, 120):
            antes = c.currentIndex()
            app.sendEvent(c, QWheelEvent(centro, QPointF(c.mapToGlobal(centro.toPoint())), QPoint(), QPoint(0, paso),
                                         Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
            assert c.currentIndex() == antes, (c.objectName() or c.accessibleName(), type(c).__name__)

    w = ventana(tmp / "s", chico)
    w.resize(1040, 600)
    w.items[0].rules = [calidad.Rule("ORDEN", "not_empty") for _ in range(12)]
    w._set_fields_view(gui.FILTER_VIEW)
    condicion(w, "ORDEN", "gt", "5")
    w._set_fields_view(gui.QUALITY_VIEW)
    app.processEvents()
    stats = analisis.compute_field_stats(chico)
    sueltas = [gui.FieldDialog(w, "A", "A", "texto", lambda _n, _m: ""), gui.CompareDialog(w, ("a", stats), ("b", stats), None)]
    listas = {c for v in (w, *sueltas) for clase in (QComboBox, QTabBar) for c in v.findChildren(clase)}
    assert len(listas) > 15 and w.quality_panel.editor.cmb_severity in listas, len(listas)
    w.activateWindow()
    for c in listas:
        girar(c)
        c.setFocus()
        girar(c)
    # En Calidad, la página se desplaza con la rueda sobre una lista.
    w.resize(1000, 520)
    barra, c = w.quality_panel.side.scroll.verticalScrollBar(), w.quality_panel.edit(0).cmb_field
    esperar(lambda: barra.maximum() > 0)
    barra.setValue(0)
    centro = QPointF(c.rect().center())
    while c is not w:  # con el ratón real, Qt pasa el giro de cada control que lo rechaza al que lo contiene
        ev = QWheelEvent(centro, QPointF(c.mapToGlobal(centro.toPoint())), QPoint(), QPoint(0, -120), Qt.NoButton,
                         Qt.NoModifier, Qt.NoScrollPhase, False)
        app.sendEvent(c, ev)
        if ev.isAccepted():
            break
        c = c.parentWidget()
    assert barra.value() > 0, "la página se desplaza"


def test_pantalla_chica(tmp: Path, chico: Path, grande: Path) -> None:
    """1366 × 768 al 125 % y al 150 %: la barra inferior se ve entera y se llega a todas las opciones."""
    from PyQt5.QtCore import QPoint, QPointF
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtTest import QTest

    w = ventana(tmp, chico)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    for ancho, alto in ((1093, 555), (911, 460)):
        w.resize(ancho, alto)
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            app.processEvents()
            assert (w.width(), w.height()) == (ancho, alto), (i, w.width(), w.height())
            for b in (w.btn_convert, w.btn_next, w.btn_cancel, w.btn_inspect, w.btn_back, w.btn_new_batch, w.btn_help):
                if b.isVisible():
                    assert w.rect().contains(b.rect().translated(b.mapTo(w, QPoint(0, 0)))), (ancho, i, b.text())
        w.tabs.setCurrentIndex(gui.CONVERT)
        app.processEvents()
        w.chk_save_report.setFocus()
        QTest.keyClick(w.chk_save_report, Qt.Key_Tab)
        app.processEvents()
        assert w.chk_receipt.hasFocus()
        assert not w.chk_receipt.visibleRegion().isEmpty(), "al llegar con el teclado, la opción queda a la vista"
        w._set_fields_view(0)
        app.processEvents()
        assert w.tbl_files.height() >= 90 and w.tbl_fields.height() >= 90, (w.tbl_files.height(), w.tbl_fields.height())
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            app.processEvents()
            if isinstance(w.tabs.currentWidget(), gui.ayudas_qt.QScrollArea):
                sobra = w.tabs.currentWidget().horizontalScrollBar().maximum()
                assert sobra == 0, f"{w.tabs.tabText(i)} a {ancho} px: sobran {sobra} px a lo ancho"
        for c in (w.btn_recipes, w.btn_help):
            assert w.rect().contains(c.rect().translated(c.mapTo(w, QPoint(0, 0)))), (ancho, c.text())
    w.resize(1040, 820)
    esperar(lambda: w._scan_worker is None and not w._delim_timer.isActive())  # el aviso del separador cambia de alto
    for _ in range(3):
        app.processEvents()
    w.tabs.setCurrentIndex(gui.CONVERT)
    app.processEvents()
    assert w.tab_convert.verticalScrollBar().maximum() == 0, f"con el alto inicial de la ventana no hace falta desplazarse: sobran {w.tab_convert.verticalScrollBar().maximum()} px"
    # Desplazarse con la rueda no cambia el formato por pasar sobre la lista.
    w.txt_out_dir.setFocus()
    centro = QPointF(w.cmb_format.rect().center())
    app.sendEvent(w.cmb_format, QWheelEvent(centro, QPointF(w.cmb_format.mapToGlobal(centro.toPoint())), QPoint(), QPoint(0, 120),
                                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    assert w.cmb_format.currentData() == "csv"


def test_panel_derecho_contraible(tmp: Path, chico: Path, grande: Path) -> None:
    """El panel de la derecha se oculta en cada vista por separado, se recuerda y vuelve solo si hace falta para editar."""
    from PyQt5.QtTest import QTest

    w = ventana(tmp / "s", chico)
    w.resize(1300, 800)
    w.activateWindow()
    w.tbl_files.selectRow(0)
    for vista, tabla in ((gui.STATS_VIEW, w.tbl_stats), (gui.FILTER_VIEW, w.filter_panel.table), (gui.QUALITY_VIEW, w.quality_panel.table),
                         (gui.CLEAN_VIEW, w.clean_panel.table)):
        w._set_fields_view(vista)
        app.processEvents()
        panel, antes = w._panes()[vista], tabla.width()
        ancho = panel.width()
        assert panel.side.isVisible() and panel.button.accessibleName().startswith("Ocultar "), vista
        panel.button.click()
        app.processEvents()
        assert not panel.side.isVisible() and tabla.width() > antes + 180 and panel.width() == panel.button.width(), (vista, antes, tabla.width())
        assert panel.button.isVisible() and panel.button.accessibleName().startswith("Mostrar ")
        QTest.keyClick(w, Qt.Key_B, Qt.ControlModifier | Qt.ShiftModifier)
        app.processEvents()
        assert panel.side.isVisible() and abs(panel.width() - ancho) <= 2, (vista, ancho, panel.width())
    # El foco no queda en un control oculto, y los otros paneles no cambian.
    esperar(lambda: w.clean_panel.btn_output.isEnabled())  # hasta que se lee la muestra no puede tener el foco
    w.clean_panel.btn_output.setFocus()
    w.clean_panel.pane.toggle()
    assert w.focusWidget() is w.clean_panel.pane.button and not w.filter_panel.pane.hidden_side
    w.resize(911, 460)
    app.processEvents()
    w.resize(1300, 800)
    app.processEvents()
    assert w.clean_panel.pane.width() == w.clean_panel.pane.button.width(), "sigue oculto al cambiar el tamaño de la ventana"
    # Para completar una condición nueva hace falta el editor.
    w._set_fields_view(gui.FILTER_VIEW)
    w.filter_panel.pane.set_hidden(True)
    w.btn_add_condition.click()
    assert not w.filter_panel.pane.hidden_side
    w._settings = QSettings(str(tmp / "p.ini"), QSettings.IniFormat)
    w._save_settings()
    w._settings = None
    otra = gui.MainWindow(settings=QSettings(str(tmp / "p.ini"), QSettings.IniFormat))
    _ventanas.append(otra)
    otra.show()
    assert [v for v, p in otra._panes().items() if p.hidden_side] == [gui.CLEAN_VIEW]
    otra._settings = None


def test_lista_contraible(tmp: Path, chico: Path, grande: Path) -> None:
    """La lista de archivos se oculta y se muestra sin perder nada; se recuerdan su estado y su ancho."""
    from PyQt5.QtTest import QTest

    w = ventana(tmp / "s", chico, con_duales(tmp / "VENTAS.qvd"))
    w.resize(1300, 800)
    w.activateWindow()
    w.tbl_files.selectRow(1)
    w.items[0].included = False
    w._set_fields_view(0)
    app.processEvents()
    antes = w.tbl_fields.width()
    w.tbl_files.setFocus()
    QTest.keyClick(w.tbl_files, Qt.Key_B, Qt.ControlModifier)
    app.processEvents()
    assert not w.side_panel.isVisible() and w.tbl_fields.width() > antes + 200 and w.btn_side.accessibleName() == "Mostrar lista"
    assert w.focusWidget() is w.btn_side, "el foco no queda en un control oculto"
    assert w._current_item() is w.items[1] and not w.items[0].included and w.lbl_fields_title.text() == "VENTAS.qvd"
    for i in range(w.tabs.count()):
        w.tabs.setCurrentIndex(i)
        assert not w.side_panel.isVisible() and w.btn_side.isVisible() == (i != gui.QUERY), i
    # Con la lista oculta se pueden seguir agregando archivos con el teclado.
    pedidos = []
    original, gui.QFileDialog.getOpenFileNames = gui.QFileDialog.getOpenFileNames, lambda *a, **k: (pedidos.append(1), ([], ""))[1]
    try:
        QTest.keyClick(w, Qt.Key_O, Qt.ControlModifier)
    finally:
        gui.QFileDialog.getOpenFileNames = original
    assert pedidos and "flecha" in w.files_page.lbl_how.text()
    w.btn_side.click()
    app.processEvents()
    assert w.side_panel.isVisible() and w.tbl_files.currentRow() == 1 and w.btn_side.accessibleName() == "Ocultar lista"
    # Ancho elegido: una ventana angosta lo achica por un rato, sin olvidarlo.
    w._body.setSizes([380, 880])
    w._body.splitterMoved.emit(380, 1)
    elegido = w.side_panel.width()
    assert 370 <= elegido <= 390
    w.resize(911, 460)
    app.processEvents()
    assert w.side_panel.width() <= 240
    w.resize(1300, 800)
    app.processEvents()
    assert abs(w.side_panel.width() - elegido) <= 2, w.side_panel.width()
    w.btn_side.click()
    w._settings = QSettings(str(tmp / "prefs.ini"), QSettings.IniFormat)
    w._save_settings()
    w._settings = None
    otra = gui.MainWindow(settings=QSettings(str(tmp / "prefs.ini"), QSettings.IniFormat))
    _ventanas.append(otra)
    otra.show()
    otra.resize(1300, 800)
    app.processEvents()
    assert not otra.side_panel.isVisible()
    otra.btn_side.click()
    app.processEvents()
    assert abs(otra.side_panel.width() - elegido) <= 2, otra.side_panel.width()
    # Un valor dañado en la configuración no impide abrir.
    danada = QSettings(str(tmp / "mala.ini"), QSettings.IniFormat)
    danada.setValue("ventana/ancho_lista", "hola")
    tercera = gui.MainWindow(settings=danada)
    _ventanas.append(tercera)
    assert tercera._side_width == gui.SIDE_WIDTH
    for v in (otra, tercera):
        v._settings = None


def test_tildar_varios_campos(tmp: Path, chico: Path, grande: Path) -> None:
    """Con varias filas elegidas, una casilla, la barra espaciadora o los botones las cambian a todas de una vez."""
    from PyQt5.QtCore import QItemSelectionModel, QPoint
    from PyQt5.QtTest import QTest

    w = ventana(tmp / "s", con_duales(tmp / "VENTAS.qvd"))
    w._set_fields_view(gui.FIELDS_VIEW)
    app.processEvents()
    t, it = w.tbl_fields, w.items[0]
    nombres = [f.name for f in it.header.fields]

    def elegir(*filas):
        t.clearSelection()
        for f in filas:
            t.selectionModel().select(t.model().index(f, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def clic(fila, col, doble=False):
        r = t.visualRect(t.model().index(fila, col))
        QTest.mouseClick(t.viewport(), Qt.LeftButton, Qt.NoModifier, r.adjusted(4, 0, 0, 0).topLeft() + QPoint(8, r.height() // 2))

    elegir(1, 2, 4)
    assert w.btn_skip_chosen.isVisible() and w.lbl_chosen.text() == "3 elegidos:"
    clic(2, 0)
    assert it.excluded == {nombres[1], nombres[2], nombres[4]} and t.chosen_rows() == [1, 2, 4], (it.excluded, t.chosen_rows())
    assert [t.item(r, 0).checkState() == Qt.Checked for r in range(5)] == [True, False, False, True, False]
    clic(4, 0)
    assert not it.excluded
    t.setFocus()
    QTest.keyClick(t, Qt.Key_Space)
    assert it.excluded == {nombres[1], nombres[2], nombres[4]}
    w.btn_export_chosen.click()
    assert not it.excluded and t.chosen_rows() == [1, 2, 4]
    clic(0, 0)  # fuera de lo elegido: cambia solo esa, sin perder la selección
    assert it.excluded == {nombres[0]} and t.chosen_rows() == [1, 2, 4]
    t.selectRow(3)
    assert not w.btn_skip_chosen.isVisible() and w.btn_rename.isVisible()
    # Los que un filtro de nombre oculta no se tocan.
    it.excluded.clear()
    w._refresh_fields_table(it)
    t.selectAll()
    w.txt_field_filter.setText(nombres[1])
    w.btn_skip_chosen.click() if w.btn_skip_chosen.isVisible() else w._set_checked(0, False)
    assert it.excluded == {n for n in nombres if nombres[1].lower() in n.lower()}, it.excluded


def test_graficos_al_lado(tmp: Path, chico: Path, grande: Path) -> None:
    """El gráfico del campo elegido, el diagrama de caja y el largo de los textos salen bien calculados."""
    import numpy as np

    azar = np.random.default_rng(7)
    importe = np.round(azar.normal(1000, 100, 3000), 2)
    importe[:3], importe[3] = 5000.25, -900.5
    textos = ["a" * int(n) for n in azar.integers(1, 40, 3000)]
    q = crear_qvd(tmp / "M.qvd", {
        "IMPORTE": ("REAL", [None if i == 9 else float(v) for i, v in enumerate(importe)]),
        "COD_X": ("FIX", [int(v) for v in azar.integers(1, 500, 3000)]),
        "CANTIDAD": ("FIX", [int(v) for v in azar.integers(1, 500, 3000)]),
        "NIVEL": ("FIX", [int(v) for v in azar.integers(1, 6, 3000)]), "NOTA": ("UNKNOWN", textos),
        "VACIO": ("UNKNOWN", [None] * 3000),
    })
    st = {s.name: s for s in gui.analisis.compute_field_stats(q)}
    datos = np.delete(importe, 9)
    caja, (q1, q2, q3) = st["IMPORTE"].box, np.percentile(datos, [25, 50, 75])
    assert np.allclose([caja.q1, caja.median, caja.q3], [q1, q2, q3])
    bajos, altos = datos < q1 - 1.5 * (q3 - q1), datos > q3 + 1.5 * (q3 - q1)
    assert (caja.below, caja.above) == (bajos.sum(), altos.sum()) and {5000.25, -900.5} <= set(caja.points)
    assert (caja.low, caja.high) == (datos[~bajos & ~altos].min(), datos[~bajos & ~altos].max())
    assert [n for n, s in st.items() if s.box] == ["IMPORTE", "CANTIDAD"], "los códigos y las categorías no llevan caja"
    assert sum(b.count for b in st["NOTA"].length_bars) == 3000 and not st["NOTA"].bars and not st["IMPORTE"].length_bars
    corto = st["NOTA"].length_bars[0]
    assert corto.count == sum(len(x) <= 1 for x in textos) or "a" in corto.detail, corto
    w = ventana(tmp / "s", q)
    w._set_fields_view(gui.STATS_VIEW)
    p = w.chart_panel
    assert p.isVisible() and "Calculá" in p.lbl_note.text() and not p.histogram.isVisible()
    w.btn_calc_stats.click()
    esperar(lambda: w._detect_worker is None)
    assert p.lbl_name.text() == "IMPORTE" and p.histogram.isVisible() and p.box_plot.isVisible()
    w.tbl_stats.selectRow(4)
    assert p.lbl_name.text() == "NOTA" and "largo" in p.lbl_bars.text() and not p.box_plot.isVisible()
    w.tbl_stats.selectRow(5)
    assert not p.histogram.isVisible() and p.lbl_note.text() == "El campo no tiene datos."
    w.tbl_stats.selectRow(0)
    abiertas = _ventanas_abiertas(gui)
    p.btn_enlarge.click()
    g = abiertas.pop()
    assert g.lbl_name.text() == "IMPORTE" and g.box_plot.isVisible() and f"{caja.outliers} fila" in g.lbl_box_text.text()
    assert "atípico" in g.box_plot._tip(1) and not g.lengths.isVisible()
    g.lst_fields.setCurrentRow(4)
    assert g.lengths.isVisible() and not g.box_plot.isVisible()
    for r in range(6):
        g.lst_fields.setCurrentRow(r)
        w.tbl_stats.selectRow(r)
        assert not g.grab().isNull() and not p.grab().isNull()


def test_foco_visible(tmp: Path, chico: Path, grande: Path) -> None:
    """Todo control al que llega el teclado se ve distinto cuando tiene el foco."""
    import numpy as np
    from PyQt5.QtCore import QPoint, QRect
    from PyQt5.QtWidgets import QPlainTextEdit, QTreeWidget

    w = ventana(tmp / "s", con_duales(tmp / "VENTAS.qvd"))
    w.resize(1300, 860)
    convertir(w)
    w.activateWindow()
    w._set_fields_view(gui.FILTER_VIEW)
    condicion(w, "ID", "gt", "1")
    tipos = (gui.QPushButton, gui.QRadioButton, gui.QCheckBox, gui.QLineEdit, gui.QComboBox, gui.QTableWidget, gui.QTabBar, QTreeWidget,
             QPlainTextEdit)

    def foto(c):
        app.processEvents()
        r = QRect(c.mapTo(w, QPoint(0, 0)), c.size()).adjusted(-3, -3, 3, 3)
        im = w.grab(r).toImage().convertToFormat(4)
        return np.frombuffer(im.bits().asstring(im.byteCount()), np.uint8).reshape(im.height(), im.bytesPerLine())[:, : im.width() * 4].astype(int)

    vistas = [lambda i=i: w.tabs.setCurrentIndex(i) for i in range(6)] + [lambda v=v: w._set_fields_view(v) for v in range(7)]
    apagados, vistos = [], set()
    for ir in vistas:
        ir()
        app.processEvents()
        for c in w.findChildren(gui.QWidget):
            if not isinstance(c, tipos) or c in vistos or not c.isVisible() or not c.isEnabled() or not c.focusPolicy() & Qt.TabFocus:
                continue
            vistos.add(c)
            aparte = w.btn_help if c is not w.btn_help else w.btn_recipes
            aparte.setFocus()
            sin = foto(c)
            c.setFocus(Qt.TabFocusReason)
            distintos = int((np.abs(foto(c) - sin) > 24).sum()) // 3
            if distintos < 60:
                apagados.append((c.objectName(), c.accessibleName() or (c.text() if hasattr(c, "text") else ""), distintos))
    assert len(vistos) > 45 and not apagados, (len(vistos), apagados)


def test_acciones_segun_el_resultado(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "s", chico)
    w.start_batch(inspect_only=True)
    esperar(lambda: w._worker is None)
    acciones = lambda: (w.btn_open_folder.isEnabled(), w.btn_export_csv.isEnabled(), w.txt_res_filter.isEnabled())
    assert acciones() == (False, True, True), "al inspeccionar hay tabla, pero ninguna salida"
    abiertas: list = []
    original, gui.ayudas_qt.show_in_folder = gui.ayudas_qt.show_in_folder, lambda p: abiertas.append(p) or True
    try:
        w._open_result_folder()
        assert not abiertas, "no abre la carpeta del QVD"
        convertir(w)
        assert acciones() == (True, True, True)
        w._open_result_folder()
        assert abiertas == [tmp / "s" / f"{chico.stem}.parquet"], "el archivo, para que quede seleccionado"
        # Un lote cancelado: cada archivo ofrece solo lo que tiene.
        bueno = w.results[0]
        cancelado = {"qvd_path": str(chico), "status": "CANCELLED", "inspect_only": False, "output_path": str(tmp / "s" / "x.parquet")}
        w._clear_results()
        assert acciones() == (False, False, False)
        w._on_worker_file_finished(0, cancelado)
        assert acciones() == (False, False, False)
        w._on_worker_file_finished(1, bueno)
        w.cmb_result_file.setCurrentIndex(1)
        assert acciones() == (True, True, True)
        w.cmb_result_file.setCurrentIndex(0)
        assert acciones() == (False, False, False)
        w._open_result_folder()
        assert len(abiertas) == 1
    finally:
        gui.ayudas_qt.show_in_folder = original


def test_abrir_carpeta_con_el_archivo(tmp: Path, chico: Path, grande: Path) -> None:
    """El Explorador abre otra carpeta, sin avisar, si la ruta es relativa o no existe."""
    ayudas = gui.ayudas_qt
    archivo = tmp / "con espacio, y coma" / "salida.parquet"
    archivo.parent.mkdir()
    archivo.write_bytes(b"")
    ordenes: list[str] = []
    carpetas: list[str] = []
    originales = ayudas.subprocess.Popen, ayudas.QDesktopServices.openUrl, gui.QMessageBox.warning, os.getcwd()
    ayudas.subprocess.Popen = lambda orden: ordenes.append(orden)
    ayudas.QDesktopServices.openUrl = staticmethod(lambda u: carpetas.append(u.toLocalFile()) or True)
    try:
        assert ayudas.show_in_folder(archivo) and ordenes[-1].endswith(f'/select,"{archivo}"'), ordenes
        os.chdir(tmp)
        assert ayudas.show_in_folder(Path(archivo.parent.name) / archivo.name) and ordenes[1] == ordenes[0], ordenes
        archivo.unlink()
        assert ayudas.show_in_folder(archivo) and Path(carpetas[0]) == archivo.parent and len(ordenes) == 2
        archivo.parent.rmdir()
        assert not ayudas.show_in_folder(archivo) and len(ordenes) == 2 and len(carpetas) == 1
        # La ventana avisa en lugar de no hacer nada.
        avisos: list[str] = []
        gui.QMessageBox.warning = staticmethod(lambda *a, **k: avisos.append(a[2]))
        w = ventana(tmp, chico)
        w._on_worker_file_finished(0, {"qvd_path": str(chico), "status": "OK", "output_path": str(archivo)})
        w.btn_open_folder.click()
        assert len(avisos) == 1 and str(archivo.parent) in avisos[0], avisos
    finally:
        ayudas.subprocess.Popen, ayudas.QDesktopServices.openUrl, gui.QMessageBox.warning = originales[:3]
        os.chdir(originales[3])


def test_contraste_de_textos_de_ayuda(tmp: Path, chico: Path, grande: Path) -> None:
    from PyQt5.QtGui import QPalette
    from PyQt5.QtWidgets import QLineEdit, QPlainTextEdit

    import dialogos

    def luz(c) -> float:
        partes = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in (c.redF(), c.greenF(), c.blueF())]
        return 0.2126 * partes[0] + 0.7152 * partes[1] + 0.0722 * partes[2]

    w = ventana(tmp, chico)
    w._set_fields_view(gui.FILTER_VIEW)
    w.btn_add_condition.click()
    dialogo = dialogos.FieldDialog(w, "ORDEN", "", None, lambda *_a: "")
    dialogo.show()
    w.txt_field_filter.setEnabled(False)
    w.txt_field_filter.setEnabled(True)
    w._set_state(w.txt_field_filter, "estado", "x")  # Qt refresca el estilo y vuelve a calcular los colores
    w.setStyleSheet(w.styleSheet())
    app.processEvents()
    campos = [e for v in (w, dialogo) for t in (QLineEdit, QPlainTextEdit) for e in v.findChildren(t) if e.placeholderText()]
    assert len(campos) >= 6, len(campos)
    for e in campos:
        color = e.palette().color(QPalette.PlaceholderText)
        assert color.alpha() == 255 and 1.05 / (luz(color) + 0.05) >= 4.5, (e.placeholderText(), color.getRgb())
    dialogo.close()


def test_boton_actualizar_se_anuncia_igual(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp)
    assert w.act_update.text() == "Buscar actualizaciones…" and w.act_update in w.btn_help.menu().actions()
    assert "pregunta" in w.act_update.toolTip()


def test_registro_vacio_sin_acciones(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, grande)
    estado = lambda: [b.isEnabled() for b in (w.btn_log_copy, w.btn_log_tech, w.btn_log_save, w.btn_log_clear)]
    assert estado() == [False] * 4
    QApplication.clipboard().setText("antes")
    w._copy_log()
    assert QApplication.clipboard().text() == "antes", "sin contenido no pisa el portapapeles"
    w.start_batch(inspect_only=False)
    esperar(lambda: w.log.tasks)
    assert estado() == [True, True, True, False], "lo que está en curso no se puede limpiar"
    w._worker.request_cancel()
    esperar(lambda: w._worker is None)
    assert estado() == [True] * 4
    w.btn_log_clear.click()
    assert estado() == [False] * 4
    w._log_message("Aviso", "algo")
    assert estado() == [True] * 4


def test_tiempos_cortos(tmp: Path, chico: Path, grande: Path) -> None:
    import registro

    casos = {0.03: "menos de 0,1 s", 0.3: "0,3 s", 0.9: "0,9 s", 1: "1,0 s", 60: "1 min 00 s"}
    assert {k: registro.format_secs(k) for k in casos} == casos
    w = ventana(tmp, chico)
    convertir(w)
    for segundos, texto in casos.items():
        w.results[0]["elapsed_seconds"] = segundos
        w.last_batch_elapsed = segundos
        w._fill_batch_table()
        w._on_result_selected(0)
        assert w.kpi_time.text() == texto == w.tbl_batch.item(0, 6).text(), (segundos, w.kpi_time.text())
        assert w.kpi_time_sub.text() == f"Lote total: {texto}"
        app.processEvents()
        assert w.kpi_time.width() >= w.kpi_time.sizeHint().width() or w.kpi_time.wordWrap(), texto
    assert "00:00" not in w._outcome["metrics"] and w._outcome["metrics"].startswith("Tiempo total: ")


def contraste(a: str, b: str) -> float:
    """Contraste entre dos colores «#RRGGBB», según WCAG."""

    def luz(color: str) -> float:
        partes = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in partes)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    x, y = sorted((luz(a), luz(b)))
    return (y + 0.05) / (x + 0.05)


def test_contraste_en_la_ventana(tmp: Path, chico: Path, grande: Path) -> None:
    """Mide los píxeles de cada texto visible: el fondo es el color más común; la letra, el que más se aparta."""
    from collections import Counter

    w = ventana(tmp, chico)
    w.resize(1440, 900)
    w.show()
    bajos, medidos = [], 0
    for pestana in range(w.tabs.count()):
        w.tabs.setCurrentIndex(pestana)
        QApplication.processEvents()
        foto = w.grab().toImage()
        for c in w.findChildren(gui.QWidget):
            texto = c.text() if isinstance(c, (gui.QLabel, gui.QPushButton, gui.QCheckBox)) else ""
            if not texto.strip() or not c.isVisible() or not c.isEnabled() or c.visibleRegion().isEmpty():
                continue
            area = c.visibleRegion().boundingRect().adjusted(3, 3, -3, -3)
            o = c.mapTo(w, area.topLeft())
            k = foto.devicePixelRatioF()  # con la escala de Windows, la foto tiene más píxeles que la ventana
            colores = Counter(foto.pixelColor(x, y).name() for x in range(int(o.x() * k), int((o.x() + area.width()) * k))
                              for y in range(int(o.y() * k), int((o.y() + area.height()) * k)))
            if len(colores) < 2:
                continue
            fondo = colores.most_common(1)[0][0]
            medidos += 1
            valor = max(contraste(fondo, x) for x in colores)
            if valor < 4.5:
                bajos.append((texto[:40], fondo, round(valor, 2)))
    w.close()
    assert medidos > 40, medidos
    assert not bajos, bajos


def test_foco_vuelve_al_terminar(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    w.activateWindow()
    w._set_fields_view(1)
    w.btn_calc_stats.setFocus()
    w.btn_calc_stats.click()
    assert w.focusWidget() is not w.btn_calc_stats
    esperar(lambda: w._detect_worker is None)
    assert w.focusWidget() is w.btn_calc_stats, w.focusWidget()
    w.tabs.setCurrentIndex(gui.CONVERT)
    w.tbl_files.setFocus()
    convertir(w)
    assert w.tabs.currentIndex() == gui.RESULTS and w.focusWidget() is w.tbl_files, w.focusWidget()


def test_foco_inicial(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    w.show()
    w.activateWindow()
    QApplication.processEvents()
    assert w.focusWidget() is w.tbl_files, w.focusWidget()
    w.close()


def test_tema_contraste(tmp: Path, chico: Path, grande: Path) -> None:
    import tema

    t = tema
    textos = [
        (t.TEXT, t.CANVAS), (t.TEXT, t.PANEL), (t.TEXT, t.PRESSED), (t.TEXT, t.PROGRESS), (t.TEXT, t.PROGRESS_ERROR),
        (t.TEXT, t.PROGRESS_WARNING), (t.MUTED, t.CANVAS), (t.MUTED, t.PANEL), (t.MUTED, t.TAB_IDLE), (t.HEADING_TEXT, t.HEADING),
        (t.ACTION_TEXT, t.ACTION), (t.ACTION_TEXT, t.ACTION_DARK), (t.ACTION_DARK, t.PANEL), (t.SELECTED_TEXT, t.SELECTED),
        (t.CAUTION, t.PANEL), (t.CAUTION, t.SELECTED), (t.CRITICAL, t.PANEL), (t.CRITICAL, t.CRITICAL_SOFT), (t.POSITIVE_TEXT, t.PANEL),
        (t.SHELL_TEXT, t.SHELL), (t.SHELL_IDLE, t.SHELL), (t.SHELL_TEXT, t.SHELL_HOVER), (t.MINT, t.SHELL), (t.NOTICE_TEXT, t.NOTICE),
        (t.SQL_TEXT, t.SQL), (t.SQL_KEYWORD, t.SQL), (t.SQL_LITERAL, t.SQL), (t.MUTED, t.SQL), (t.FOCUS, t.PANEL),
        *((ink, back) for back, ink in (*t.TYPE_COLORS.values(), t.NEUTRAL)),
    ]
    senales = [
        (t.CONTROL_EDGE, t.PANEL), (t.CONTROL_EDGE, t.CANVAS), (t.FOCUS, t.CANVAS), (t.FOCUS_DARK, t.SHELL), (t.FOCUS_ACTION, t.ACTION), (t.FOCUS_ACTION, t.PANEL),
        (t.CAUTION, t.NOTICE), (t.GRAPH_TAIL, t.PANEL), (t.CRITICAL_EDGE, t.PANEL), (t.CRITICAL_EDGE, t.CANVAS),
        (t.SHELL_EDGE, t.SHELL), (t.GRAPH, t.PANEL), (t.DISABLED_TEXT, t.DISABLED),
    ]
    malos = [(a, b, round(contraste(a, b), 2)) for minimo, pares in ((4.5, textos), (3, senales)) for a, b in pares
             if contraste(a, b) < minimo]
    assert not malos, malos
    assert "@" not in t.stylesheet("flecha", "tilde"), "quedó un nombre sin reemplazar"


def test_tema_unico_lugar_de_los_colores(tmp: Path, chico: Path, grande: Path) -> None:
    """Fuera del tema solo tienen colores el registro, que imita una consola, y los informes HTML."""
    raiz = Path(gui.__file__).parent
    permitidos = {"tema.py", "registro.py", "calidad.py", "analisis.py"}
    sueltos = [f"{p.name}: {c}" for p in raiz.glob("*.py") if p.name not in permitidos
               for c in re.findall(r"#[0-9A-Fa-f]{6}\b", p.read_text(encoding="utf-8")) if c != "#000000"]
    assert not sueltos, sueltos


def test_iconos(tmp: Path, chico: Path, grande: Path) -> None:
    import iconos
    import tema

    nombres = sorted(p.stem for p in iconos.FOLDER.glob("*.svg"))
    assert nombres and "Lucide" in (iconos.FOLDER / "LICENCIA.txt").read_text(encoding="utf-8")
    for nombre in nombres:
        for escala in (1.0, 1.25, 2.0):
            pix = iconos.pixmap(nombre, tema.ACTION, 16, escala)
            img = pix.toImage()
            assert pix.width() == round(16 * escala) and pix.devicePixelRatio() == escala
            assert sum(img.pixelColor(x, y).alpha() > 120 for x in range(img.width()) for y in range(img.height())) > 15, nombre
    w = ventana(tmp, chico)
    for b in (w.btn_convert, w.btn_inspect, w.btn_add_files, w.btn_add_folder, w.btn_recipes, w.btn_help, w.btn_open_folder,
              w.btn_export_csv, w.query_panel.btn_run):
        assert not b.icon().isNull() and b.text()[0].isalpha(), b.text()
    fuente = "".join(p.read_text(encoding="utf-8") for p in Path(gui.__file__).parent.glob("*.py"))
    assert not [n for n in nombres if f'"{n}"' not in fuente], "hay íconos sin usar"


def test_espacios_raros_iguales_en_todos_lados(tmp: Path, chico: Path, grande: Path) -> None:
    """Un texto que solo tiene espacios está vacío en Estadísticas, Limpieza, Filtrar y Calidad por igual."""
    import calidad, filtros, limpieza
    raros = ["\x0b", "\x1c", "\x85", "\u1680", "\u2000", "\u200a", "\u2028", "\u202f", "\u205f", "\u3000", "\xa0", " \t"]
    q = crear_qvd(tmp / "R.qvd", {"T": ("ASCII", ["dato", *raros])})
    vacias = filtros.count_rows(q, filtros.RowFilter((filtros.Condition("T", "empty"),)))
    assert list(vacias) == list(range(1, len(raros) + 1))
    assert gui.analisis.compute_field_stats(q)[0].empties == len(raros)
    assert calidad.check_file(q, [calidad.Rule("T", calidad.NOT_EMPTY)]).results[0].failed == len(raros)
    assert limpieza.suggest(["\u200bN/A", "hola"]).ops == ("invisibles", "vacios")
    assert limpieza.suggest(["\u200b1,5", "\u200b2,5"]).ops == ("invisibles", "numero_coma")
    assert limpieza.to_number("\u0661\u0662", "numero_coma") is None and not limpieza.not_converted("\ufeff", None, ("numero_coma",))
    # El mismo texto con entidades coincide con cualquier operador.
    q = crear_qvd(tmp / "E.qvd", {"T": ("ASCII", ["&nbsp;&nbsp;&nbsp;a", "&#xF3;", "&oacute;", "otro"])})
    for valor, filas in (("a", [0]), ("ó", [1, 2])):
        for op in ("in", "eq"):
            hay = filtros.count_rows(q, filtros.RowFilter((filtros.Condition("T", op, valor),)))
            assert list(hay) == filas, (valor, op, list(hay))


def test_entradas_dudosas_de_filtros(tmp: Path, chico: Path, grande: Path) -> None:
    import calidad, filtros
    F = filtros.FilterError
    una = (filtros.Condition("N", "gt", "10"),)
    for llamada in (lambda: filtros._numbers_in_list("1,5,2,5"), lambda: filtros.parse_formula("1" * 5000, 1),
                    lambda: filtros.parse_number("9" * 310), lambda: filtros._tree(filtros.RowFilter(una, "otro")),
                    lambda: calidad._length_limit(calidad.Rule("N", "length", "²"))):
        try:
            llamada()
        except F:
            continue
        raise AssertionError("tenía que avisar")
    assert filtros._numbers_in_list("10,20,30") == [10, 20, 30] and filtros._numbers_in_list("1, 2, 3, 4") == [1, 2, 3, 4]
    assert "mayor que" in filtros.describe(filtros.RowFilter(una))[0]
    assert "posterior a" in filtros.describe(filtros.RowFilter((filtros.Condition("N", "gt", "01/02/2024"),)))[0]
    # Dos condiciones sobre el mismo campo, y el mensaje según el tipo real.
    q = crear_qvd(tmp / "N.qvd", {"N": ("INTEGER", [5, 7, 9]), "F": ("DATE", [(45000, "15/03/2023")] * 3)})
    dos = filtros.RowFilter((filtros.Condition("N", "ne", "5"), filtros.Condition("N", "gt", "7")))
    assert list(filtros.count_rows(q, dos)) == [2]
    try:
        filtros.count_rows(q, filtros.RowFilter((filtros.Condition("F", "gt", ""),)))
        raise AssertionError("falta la fecha")
    except F as exc:
        assert "Falta la fecha" in str(exc), exc
    # Un campo de fecha sin datos ya dice qué reglas no le corresponden.
    vacio = crear_qvd(tmp / "V.qvd", {"F": ("DATE", [None, None])})
    res = calidad.check_file(vacio, [calidad.Rule("F", "gt", "10"), calidad.Rule("F", "length", "5"), calidad.Rule("F", "gt", "01/01/2020")])
    assert [r.state for r in res.results] == [calidad.NOT_CHECKED, calidad.NOT_CHECKED, calidad.OK]
    for mala in ({"campo": "", "regla": "unique"}, {"campo": "A", "regla": ["x"]}, {"campo": "A", "regla": "unique", "gravedad": {}}):
        try:
            calidad.from_dict(mala)
        except ValueError:
            continue
        raise AssertionError(mala)


def test_ocultar_valores_sin_comillas(tmp: Path, chico: Path, grande: Path) -> None:
    import registro
    for texto, secreto in (
        ("[ERROR] Out of Range Error: value 98765 is out of range", "98765"),
        ("[ERROR] Invalid Input Error: Failed to cast value 98765432101", "98765432101"),
        ("Conversion Error: Type VARCHAR with value abc123def can't be cast to INT64", "abc123def"),
        ("Conversion Error: Type VARCHAR with value Juana Paz can't be cast to INT64", "Paz"),
        ("Conversion Error: Could not convert value 123e10 to INT32", "123e10"),
        ("Conversion Error: with value --123.45 can't be cast", "123"),
        ("Conversion Error: with value 2026-12-31T10:20:30 can't be cast", "12-31"),
        ("Conversion Error: invalid timestamp 2026-12-31 10:20:30 found", "12-31"),
        ("[ERROR] El texto «$» no se puede convertir a DOUBLE.", "$"),
        ("valores=[1, 'a] b'] fin", "b'"),
    ):
        assert secreto not in registro.hide_values(texto), registro.hide_values(texto)
    assert registro.hide_values("Conversion Error: value is out of range") == "Conversion Error: value is out of range"


def test_registro_no_escribe_sobre_un_qvd(tmp: Path, chico: Path, grande: Path) -> None:
    import hashlib, os
    q = tmp / "A.qvd"
    q.write_bytes(chico.read_bytes())
    antes = hashlib.sha256(q.read_bytes()).hexdigest()
    os.link(q, tmp / "corrida.log")
    assert cqvd.main([str(q), "-o", str(tmp / "s"), "--log", str(tmp / "corrida.log")]) == 2
    try:
        (tmp / "enlace.log").symlink_to(q)
    except OSError:  # Windows sin permiso para crear enlaces simbólicos
        pass
    else:
        assert cqvd.main([str(q), "-o", str(tmp / "s"), "--log", str(tmp / "enlace.log")]) == 2
    assert hashlib.sha256(q.read_bytes()).hexdigest() == antes


def test_qvd_que_cambia_durante_la_conversion(tmp: Path, chico: Path, grande: Path) -> None:
    """Se avisa aunque no se guarde la constancia, y la salida anterior queda como estaba."""
    import os
    q = tmp / "A.qvd"
    q.write_bytes(chico.read_bytes())
    salida = Path(procesar(q, tmp / "s")["output_path"])
    antes = salida.read_bytes()

    def tocar(aviso: dict) -> None:
        if aviso["stage"] == "writing":
            os.utime(q, ns=(1, 1))

    try:
        procesar(q, tmp / "s", progress_callback=tocar)
        raise AssertionError("tenía que avisar")
    except cqvd.SelectionError as exc:
        assert "cambió mientras" in str(exc)
    assert salida.read_bytes() == antes
    # Un reporte que no se puede escribir no hace fallar una conversión que salió bien.
    (tmp / "r").mkdir()
    (tmp / "r" / "A.report.json").mkdir()
    res = cqvd.process_qvd_file(q, tmp / "r", "zstd", 128, False, False, False, False, 1000, True)
    assert res["status"] == "OK" and res["report_error"], res


def test_limpieza_filtros_y_comparacion(tmp: Path, chico: Path, grande: Path) -> None:
    import seccion_limpieza as sl

    # El cambio queda a la vista y marcado en el mismo lugar de los dos textos.
    largo = "x" * 80
    (a, desde, hasta), (b, desde_b, hasta_b) = sl.compared(f"{largo}  fin", f"{largo} fin", 40)
    assert len(a) <= 40 and a[desde:hasta] == "·" * (hasta - desde) and hasta > desde, (a, desde, hasta)
    assert a[:desde] == b[:desde_b] and a[hasta:] == b[hasta_b:]
    assert sl.compared("N/A", None)[1][0] == "vacío" and sl.compared("igual", "igual")[0] == ("igual", 5, 5)
    for antes, despues in (("aaa", "aa"), (" a ", "a"), ("", "x"), ("JOSÉ", "José"), ("a\r\nb", "a b"), ("1.234,56", 1234.56)):
        for texto, i, j in sl.compared(antes, despues):
            assert 0 <= i <= len(texto) and 0 <= j <= len(texto), (antes, despues)

    q = crear_qvd(tmp / "F.qvd", {
        "CLIENTE": ("ASCII", ["  Ana", "Luis "]), "TASA": ("ASCII", ["0.125", "0.250"]), "RUBRO": ("ASCII", ["uno", "dos"]),
        "IMPORTE": ("ASCII", ["$ 1,50", "sin precio"]), "ID": ("FIX", [1, 2]), "NRO": ("FIX", [3, None]), "ALTA": ("DATE", [45000, 45001]),
    })
    w = ventana(tmp / "s", q)
    p, it = abrir_limpieza(w), w.items[0]

    def visibles() -> list[str]:
        return [row.name for r, row in enumerate(p._rows) if not p.table.isRowHidden(r)]

    p.scope.buttons[sl.REVIEW].click()
    assert visibles() == ["TASA"] and p.lbl_name.text() == "TASA"
    p.scope.buttons[sl.ALL].click()
    # El buscador ofrece lo que sirve para cada tipo.
    ofrece = {n: set(p.choices([p._rows[p.row_of(n)]])) for n in ("CLIENTE", "NRO", "ALTA")}
    assert {"tildes", "numero_coma", "digitos", "completar_moda", "completar"} <= ofrece["CLIENTE"] and "completar_media" not in ofrece["CLIENTE"]
    assert {"completar_media", "completar_mediana", "completar_moda", "completar", "redondear_2", "atipicos_vacios"} <= ofrece["NRO"]
    assert not {"tildes", "html", "sin_hora"} & ofrece["NRO"] and "completar" in ofrece["ALTA"] and not {"redondear_0", "tildes"} & ofrece["ALTA"]
    p.select(p.row_of("CLIENTE"))
    p._open_picker()
    lista = p.picker.list
    assert lista.item(0).text() == "Sugeridas" and lista.item(1).data(Qt.UserRole) == "extremos"
    p.picker.txt_find.setText("PESOS")
    assert {lista.item(i).data(Qt.UserRole) for i in range(lista.count()) if not lista.item(i).isHidden()} - {None} == {"numero_coma", "numero_punto", "numero_mixto"}
    p.picker.txt_find.setText("espacios")
    p.picker.txt_find.returnPressed.emit()
    assert it.clean_specs == {"CLIENTE": ("extremos",)} and not p.picker.isVisible()
    p.btn_reset.click()
    assert not it.clean_specs
    # Un número no tiene tildes ni mayúsculas: al convertir se quitan y dejan de ofrecerse.
    p.select(p.row_of("IMPORTE"))
    p.add_action("tildes")
    p.add_action("numero_coma")
    fila = p._rows[p.row_of("IMPORTE")]
    assert it.clean_specs["IMPORTE"] == ("numero_coma",) and not {"tildes", "mayusculas"} & set(p.choices([fila]))
    assert p.columns(fila) == [("IMPORTE", "texto"), ("IMPORTE_LIMPIO", "numero")]
    # Completar con el promedio espera a leer todas las filas y se ve en la tabla y en la salida.
    p.select(p.row_of("NRO"))
    p.add_action("completar_mediana")
    assert p.table.item(p.row_of("NRO"), sl.STATE).text() == "Calculando…"
    esperar(lambda: p.table.item(p.row_of("NRO"), sl.STATE).text() == "Listo")
    assert [p.examples.item(0, c).text() for c in range(3)] == ["Vacío", "3", "Completado"], p.examples.item(0, 1).text()
    w._set_fields_view(gui.OUTPUT_VIEW)
    esperar(lambda: w.tbl_output.rowCount() == 2)
    columna = next(c for c in range(w.tbl_output.columnCount()) if w.tbl_output.horizontalHeaderItem(c).text() == "NRO_LIMPIO")
    assert w.tbl_output.item(1, columna).text() == "3" and "vacíos con «3»" in w.lbl_out_clean.text(), w.lbl_out_clean.text()
    w._set_fields_view(gui.CLEAN_VIEW)
    # El campo que se edita no desaparece del grupo elegido.
    p.scope.buttons[sl.CHANGES].click()
    p.select(p.row_of("NRO"))
    p.btn_reset.click()
    assert "NRO" not in it.clean_specs and "NRO" in visibles()


def test_detectar_html_en_un_archivo(tmp: Path, chico: Path, grande: Path) -> None:
    uno, dos = (crear_qvd(tmp / f"{n}.qvd", {"T": ("ASCII", ["<p>hola</p>", "<br>chau"])}) for n in ("UNO", "DOS"))
    w = ventana(tmp / "s", uno, dos)
    w.tbl_files.selectRow(1)
    w.items[0].included = w.items[1].included = True
    w.act_detect_one.trigger()
    esperar(lambda: w._detect_worker is None)
    assert [bool(it.clean_cols) for it in w.items] == [False, True]
    w.act_detect_all.trigger()
    esperar(lambda: w._detect_worker is None)
    assert all(it.clean_cols for it in w.items)


def test_borrar_condicion_de_la_formula(tmp: Path, chico: Path, grande: Path) -> None:
    import panel_filtro

    p = panel_filtro.FilterPanel()
    _ventanas.append(p)
    conds = tuple(filtros.Condition("N", "eq", str(n)) for n in (1, 2, 3))
    p.load({"N": "numero"}, filtros.RowFilter(conds, "formula", "1 O (2 Y 3)"))
    p.select(1)
    p._remove()
    assert p.txt_formula.text() == "1 O (? Y 2)", p.txt_formula.text()
    try:
        filtros.parse_formula(p.txt_formula.text(), 2)
        raise AssertionError("tenía que avisar")
    except filtros.FilterError as exc:
        assert "Se quitó una condición" in str(exc)


def test_campo_oculto_no_se_edita(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp / "s", crear_qvd(tmp / "A.qvd", {"UNO": ("FIX", [1]), "DOS": ("FIX", [2])}))
    w.tbl_files.selectRow(0)
    w.tabs.setCurrentIndex(gui.PREPARE)
    w._set_fields_view(gui.FIELDS_VIEW)
    w.tbl_fields.setCurrentCell(0, 0)
    assert w.btn_rename.isEnabled()
    w.txt_field_filter.setText("dos")
    assert not w.btn_rename.isEnabled()
    w._edit_name()
    assert w.tbl_fields.state() != w.tbl_fields.EditingState


def test_recarga_que_falla_se_reintenta(tmp: Path, chico: Path, grande: Path) -> None:
    import os

    q = tmp / "A.qvd"
    datos = chico.read_bytes()
    q.write_bytes(datos)
    w = ventana(tmp / "s", q)
    q.write_bytes(b"a medio escribir")
    os.utime(q, ns=(5, 5))
    avisos: list = []
    w._log_message = lambda *a: avisos.append(a)
    w._reload_changed()
    w._reload_changed()
    assert len(avisos) == 1 and w.items[0].stamp != gui._file_stamp(q), "se avisa una vez y queda pendiente"
    q.write_bytes(datos)
    os.utime(q, ns=(5, 5))
    w._reload_changed()
    assert w.items[0].stamp == gui._file_stamp(q)


def test_limpieza_que_repite_un_nombre(tmp: Path, chico: Path, grande: Path) -> None:
    q = crear_qvd(tmp / "A.qvd", {"A": ("ASCII", ["x", "y"]), "a": ("ASCII", ["z", "w"])})
    try:
        procesar(q, tmp / "s", clean_html_cols=["A"])
        raise AssertionError("dos columnas con el mismo nombre")
    except cqvd.SelectionError as exc:
        assert "más de una columna" in str(exc)


def test_totales_de_128_bits(tmp: Path, chico: Path, grande: Path) -> None:
    import consultas
    from decimal import Decimal
    import pyarrow.parquet as pq
    q = crear_qvd(tmp / "N.qvd", {"N": ("INTEGER", [1, 2, 3])})
    tablas = consultas.make_tables([q])
    grandes = "SELECT sum(x) AS t FROM (VALUES (9000000000000000000::BIGINT), (9000000000000000000::BIGINT)) v(x), N LIMIT 1"
    assert consultas.preview(tablas, grandes).rows == [(54 * 10**18,)]
    comun = consultas.preview(tablas, "SELECT sum(N) AS t FROM N")
    assert comun.rows == [(6,)] and comun.types == ["int64"]
    consultas.export(tablas, grandes, tmp / "g.parquet")
    assert pq.read_table(tmp / "g.parquet").column("t").to_pylist() == [Decimal(54 * 10**18)]
    # Un archivo que se llama como los nombres internos no molesta.
    for nombre in ("lote_actual.qvd", "__qvd_1.qvd"):
        (tmp / nombre).write_bytes(q.read_bytes())
    dos = consultas.make_tables([tmp / "lote_actual.qvd", tmp / "__qvd_1.qvd"])
    assert consultas.export_database(dos, tmp / "b.duckdb").rows == 6


def test_corrector_no_empeora_la_consulta(tmp: Path, chico: Path, grande: Path) -> None:
    import consultas, corrector
    from types import SimpleNamespace as N
    c = corrector.Checker([N(name="VENTAS", columns=[N(name="NOMBRE", type="string"), N(name="ID", type="int64")]),
                           N(name="VACIA", columns=[])], consultas.ident)

    def fijo(sql: str) -> str:
        p = c.check(sql)
        return " ".join(p.fixed.split()) if p else "-"

    assert fijo("SELECT * FROM VENTAS WHERE NOT (NOMBRE = NULL)") == ""
    assert fijo("SELECT * FROM VENTAS WHERE NOMBRE = NULL") == "SELECT * FROM VENTAS WHERE NOMBRE IS NULL"
    assert fijo("SELECT NOMBRE, count(*) FROM VENTAS OFFSET 5") == "SELECT NOMBRE, count(*) FROM VENTAS GROUP BY ALL OFFSET 5"
    assert fijo("SELECT * FROM (SELECT TOP 5 * FROM VENTAS) t JOIN VENTAS v USING (ID)") == (
        "SELECT * FROM (SELECT * FROM VENTAS LIMIT 5) t JOIN VENTAS v USING (ID)")
    assert fijo("SELECT TOP 5 * FROM VENTAS; -- nota") == "SELECT * FROM VENTAS LIMIT 5; -- nota"
    assert "LIMIT" not in fijo("SELECT TOP 5 * FROM VENTAS UNION SELECT * FROM VENTAS")
    assert fijo("SELECT * FROM VENTAS VENTA WHERE VENTA.NOMBRE = 'x' UNION SELECT * FROM VENTA").endswith(
        "FROM VENTAS VENTA WHERE VENTA.NOMBRE = 'x' UNION SELECT * FROM VENTAS")
    assert "no tiene campos" in c.check("SELECT * FROM VACIA").message
    assert fijo("SELECT $t$FORM$t$ FORM VENTAS") == "SELECT $t$FORM$t$ FROM VENTAS" and fijo("SELECT E'it\\'s' FROM VENTAS") == "-"
    c.close()


def test_estadisticas_de_numeros_extremos(tmp: Path, chico: Path, grande: Path) -> None:
    import analisis
    import numpy as np
    uno = np.ones(2, dtype=np.int64)
    assert analisis._number_bars(np.array([1e-12, 5e-12]), uno) == [] == analisis._number_bars(np.array([0.0, 1e307]), uno)
    assert analisis._relative_change(float("inf"), 5.0) == 1.0
    q = crear_qvd(tmp / "A.qvd", {"A": ("ASCII", ["x ", "y"]), "A_LIMPIO": ("ASCII", ["x", "y"])})
    assert analisis.estimate_output_size(q, export_cols=(n for n in ["A"])) > 0
    assert [s.name for s in analisis.compute_field_stats(q, clean={"A": ("extremos",)})] == ["A", "A_LIMPIO"]


def _versiones(tmp: Path) -> tuple[Path, Path, set[tuple[int, str]]]:
    """Dos versiones inventadas de unas ventas, desordenadas, y qué valor cambió de qué fila."""
    import random

    azar = random.Random(3)
    tipos = {"NRO": "INTEGER", "ESTADO": "ASCII", "IMPORTE": "REAL", "FECHA": "DATE", "CUOTAS": "INTEGER", "PRECIO": "MONEY"}

    def fila(i: int) -> dict:
        return {"NRO": i, "ESTADO": f"estado {i % 7}", "IMPORTE": i * 1.5, "FECHA": 45_000 + i % 90,
                "CUOTAS": None if i % 5 == 0 else i % 3, "PRECIO": (i + 0.5, f"$ {i},50")}

    def guardar(nombre: str, filas: list[dict], solo: str) -> Path:
        return crear_qvd(tmp / nombre, {**{c: (k, [f[c] for f in filas]) for c, k in tipos.items()}, solo: ("ASCII", ["x"] * len(filas))})

    antes, cambios = [fila(i) for i in range(300)], set()
    nuevos = {"ESTADO": "otro", "IMPORTE": -1.0, "FECHA": 46_000, "PRECIO": (7.5, "cambiado")}
    despues = [dict(f) for f in antes if f["NRO"] % 50 != 1]
    for f in despues:
        for campo in list(tipos)[1:]:
            if azar.random() < 0.05:
                f[campo] = nuevos.get(campo, 9 if f[campo] is None else None)
                cambios.add((f["NRO"], campo))
    despues += [fila(i) for i in range(1000, 1010)]
    azar.shuffle(despues)
    return guardar("VENTAS_noviembre.qvd", antes, "VIEJO"), guardar("VENTAS_diciembre.qvd", despues, "CANAL"), cambios


def test_comparador_da_las_diferencias_exactas(tmp: Path, chico: Path, grande: Path) -> None:
    """Dos versiones con cambios conocidos: ni uno más ni uno menos, también al exportar y al cancelar."""
    import threading

    import comparador as cmp
    import pyarrow.parquet as pq

    antes, despues, cambios = _versiones(tmp)
    forma = cmp.structure(*consultas.make_tables([antes, despues]))
    assert forma.only_old == ["VIEJO"] and forma.only_new == ["CANAL"] and forma.keys[0] == "NRO" and "ESTADO" not in forma.keys
    res = cmp.compare(antes, despues, ["NRO"])
    filas = {n for n, _c in cambios}
    assert res.counts == {cmp.NEW: 10, cmp.REMOVED: 6, cmp.CHANGED: len(filas), cmp.EQUAL: 294 - len(filas)}
    assert {(c[0], c[1]) for c in res.changes()} == cambios and len(res.changes()) == len(cambios)
    assert dict(res.by_field()) == {c: sum(x == c for _n, x in cambios) for c in {x for _n, x in cambios}}
    assert all(a != d for _n, _c, a, d in res.changes()) and all(c[1] == "FECHA" for c in res.changes("FECHA"))
    assert sorted(f[0] for f in res.rows(cmp.NEW)) == list(range(1000, 1010))
    assert sorted(f[0] for f in res.rows(cmp.REMOVED)) == [1, 51, 101, 151, 201, 251]
    assert cmp.export(res, tmp / "lista.parquet").rows == len(cambios) + 16
    lista = pq.read_table(tmp / "lista.parquet").to_pylist()
    assert {(f["NRO"], f["CAMPO"]) for f in lista if f["ESTADO"] == "Cambiada"} == cambios
    assert cmp.export(res, tmp / "filas.csv", whole_rows=True).rows == len(filas) + 16
    titulos = (tmp / "filas.csv").read_text("utf-8-sig").splitlines()[0]
    assert "IMPORTE_ANTES" in titulos and "IMPORTE_DESPUES" in titulos and "CAMPOS_CAMBIADOS" in titulos
    assert not any("IMPORTE" == c[1] for c in cmp.compare(antes, despues, ["NRO"], ["FECHA"]).changes())
    iguales = cmp.compare(despues, despues, ["NRO"])
    assert iguales.counts[cmp.EQUAL] == iguales.new_rows and not iguales.changes()
    corte = threading.Event()
    try:
        cmp.compare(antes, despues, ["NRO"], cancel=corte, progress=lambda _t: corte.set())
        raise AssertionError("tenía que cancelarse")
    except cqvd.ConversionCancelledError:
        pass
    try:
        cmp.export(res, antes)
        raise AssertionError("no puede pisar un original")
    except cmp.CompareError:
        pass


def test_comparador_claves_y_tipos(tmp: Path, chico: Path, grande: Path) -> None:
    """Claves repetidas, vacías o de varios campos, y campos que cambian de tipo sin cambiar de valor."""
    import itertools

    import comparador as cmp

    numero = itertools.count()

    def comparar(a: dict, b: dict, clave: list[str]) -> "cmp.Comparison":
        k = next(numero)
        return cmp.compare(crear_qvd(tmp / f"a{k}.qvd", a), crear_qvd(tmp / f"b{k}.qvd", b), clave)

    k4 = ("INTEGER", [1, 2, 3, 4])
    res = comparar({"K": k4, "V": ("REAL", [5.5, 6.0, 7.25, None])}, {"K": k4, "V": ("ASCII", ["5,50", "6", "ocho", "x"])}, ["K"])
    assert [c[0] for c in res.changes()] == [3, 4] and res.retyped == ["V"] and "Cambió el tipo de V" in res.notices[0]
    k3 = ("INTEGER", [1, 2, 3])
    res = comparar({"K": k3, "V": ("DATE", [46_000, 46_001, 46_002])}, {"K": k3, "V": ("ASCII", ["09/12/2025", "2025-12-10", "ayer"])}, ["K"])
    assert [c[0] for c in res.changes()] == [3]
    res = comparar({"K": ("INTEGER", [1, 2]), "V": ("INTEGER", [1, 2])}, {"K": ("ASCII", ["1", "2"]), "V": ("REAL", [1.0, 2.5])}, ["K"])
    assert res.counts[cmp.CHANGED] == res.counts[cmp.EQUAL] == 1 and res.retyped == ["K"]
    res = comparar({"K": ("INTEGER", [1]), "P": ("MONEY", [(5.5, "$ 5,50")])}, {"K": ("INTEGER", [1]), "P": ("REAL", [5.5])}, ["K"])
    assert res.counts[cmp.EQUAL] == 1, "un campo con número y texto contra uno de solo números"
    res = comparar({"K": ("INTEGER", [1, None]), "V": ("INTEGER", [1, 2])}, {"K": ("INTEGER", [1, None]), "V": ("INTEGER", [1, 3])}, ["K"])
    assert res.changes() == [(None, "V", 2, 3)], "una sola clave vacía también identifica"
    dos = ({"K": ("INTEGER", [1, 1, 2]), "J": ("ASCII", ["a", "b", "a"]), "V": ("INTEGER", [1, 2, 3])},
           {"K": ("INTEGER", [1, 1, 2]), "J": ("ASCII", ["a", "b", "b"]), "V": ("INTEGER", [1, 9, 3])})
    res = comparar(*dos, ["K", "J"])
    assert res.changes() == [(1, "b", "V", 2, 9)] and list(res.counts.values()) == [1, 1, 1, 1]
    try:
        comparar(*dos, ["K"])
        raise AssertionError("la clave se repite")
    except cmp.RepeatedKey as exc:
        assert "K no identifica a cada fila" in str(exc) and "K = 1 aparece 2 veces" in str(exc)
    res = comparar({"K": ("INTEGER", [1, 2]), "A": ("INTEGER", [1, 5]), "B": ("INTEGER", [2, 5])},
                   {"K": ("INTEGER", [1, 2]), "A": ("INTEGER", [2, 5]), "B": ("INTEGER", [1, 5])}, ["K"])
    assert res.by_field() == [("A", 1), ("B", 1)], "dos valores intercambiados son un cambio"


def test_comparar_en_la_ventana(tmp: Path, chico: Path, grande: Path) -> None:
    """Propone versiones y clave, filtra por tarjeta y por campo, avisa si la clave se repite y exporta."""
    import comparador as cmp

    antes, despues, cambios = _versiones(tmp)
    w = ventana(tmp / "s", antes)
    w.resize(1260, 840)
    w.show()
    w._set_fields_view(gui.COMPARE_VIEW)
    p = w.compare_panel
    assert not p.btn_compare.isEnabled() and "las dos versiones" in p.rows_view.lbl_message.text(), "con un solo archivo lo explica"
    w._add_input_paths([str(despues)])
    esperar(lambda: not w._is_busy())
    w._set_fields_view(gui.COMPARE_VIEW)
    w._refresh_extra_views()
    vieja, nueva, clave, campos = p.choice()
    assert (vieja.name, nueva.name, clave) == (antes.name, despues.name, ["NRO"]) and len(campos) == 5 and p.btn_compare.isEnabled()
    assert w.lbl_fields_title.text() == "Comparar versiones" and not p.btn_export.isEnabled()
    p.btn_compare.click()
    assert w._is_busy() and not p.btn_compare.isEnabled()
    sueltas: list[str] = []
    app.focusWindowChanged.connect(lambda v: v is not None and v is not w.windowHandle() and sueltas.append(v.objectName()))
    esperar(lambda: not w._is_busy())
    app.processEvents()
    assert not sueltas and not [x for x in app.topLevelWidgets() if x.isVisible() and isinstance(x, gui.QPushButton)], "nada se muestra como ventana suelta"
    tabla = p.rows_view.table
    assert p.cards[cmp.NEW].lbl_value.text() == "10" and p.cards[cmp.CHANGED].isChecked() and tabla.rowCount() == len(cambios)
    assert "CANAL" in p.lbl_structure.text() and "VIEJO" in p.lbl_structure.text()
    barra = p.bars.buttons()[0]
    barra.click()
    assert {tabla.item(r, 1).text() for r in range(tabla.rowCount())} == {barra.name}
    barra.click()
    assert tabla.rowCount() == len(cambios), "otro clic muestra todos"
    tabla._sort_by(0)
    assert int(tabla.item(0, 0).text()) == max(n for n, _c in cambios)
    p.cards[cmp.REMOVED].click()
    assert tabla.rowCount() == 6 and tabla.columnCount() == 6
    # Cambiar de vista o de archivo no pierde el resultado.
    w._set_fields_view(gui.PREVIEW_VIEW)
    w.tbl_files.selectRow(1)
    w._set_fields_view(gui.COMPARE_VIEW)
    assert p.is_current() and p.btn_export.isEnabled()
    salida = tmp / "diferencias.csv"
    elegir, dialogo = gui.QFileDialog.getSaveFileName, gui.ExportDialog.exec_
    gui.QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(salida), ""))
    gui.ExportDialog.exec_ = lambda self: gui.QDialog.Accepted
    try:
        p.btn_export.click()
        esperar(lambda: not w._is_busy())
    finally:
        gui.QFileDialog.getSaveFileName, gui.ExportDialog.exec_ = elegir, dialogo
    assert len(salida.read_text("utf-8-sig").splitlines()) == 1 + len(cambios) + 16 and "Se guardó" in p.lbl_status.text()
    # Otra clave: el resultado que se ve ya no corresponde; si se repite, no queda ningún número a la vista.
    p.set_choice(vieja, nueva, ["ESTADO"])
    assert not p.btn_export.isEnabled() and "Cambió lo elegido" in p.lbl_status.text()
    p.btn_compare.click()
    esperar(lambda: not w._is_busy())
    assert "no identifica a cada fila" in p.lbl_status.text() and p.cards[cmp.CHANGED].lbl_value.text() == "—" and tabla.rowCount() == 0
    p.set_choice(vieja, vieja, ["NRO"])
    assert not p.btn_compare.isEnabled() and "distintos" in p.lbl_status.text()
    w.close()


def _ventas_repetidas(ruta: Path) -> Path:
    """4.000 ventas inventadas: 80 números repetidos, 10 importes disparatados y provincias escritas de varias formas."""
    n = 4000
    formas = ["Córdoba", "CORDOBA", "cordoba", "Santa Fe", "Santa Fe", " Salta"]
    return crear_qvd(ruta, {
        "NRO": ("INTEGER", [i if i % 50 else i - 1 for i in range(1, n + 1)]),
        "PROVINCIA": ("ASCII", [formas[i % 6] for i in range(n)]),
        "IMPORTE": ("REAL", [90000.5 if i % 400 == 7 else 1000.5 + i % 100 for i in range(n)]),
        "FECHA": ("DATE", [45000 + i // 40 for i in range(n)]),
        "SUCURSAL": ("ASCII", [f"Suc {i // 200}" if i % 200 == 0 else "" for i in range(n)]),
    })


def test_quitar_filas(tmp: Path, chico: Path, grande: Path) -> None:
    """Repetidas y atípicos: el resultado coincide con hacerlo a mano, con y sin filtro y con bloques chicos."""
    import pyarrow.parquet as pq

    import filas
    from filtros import Condition, FilterError, RowFilter

    azar, n = random.Random(1), 3000
    a = [azar.choice([None, "", "a", "b", "á"] + [f"x{i}" for i in range(600)]) for _ in range(n)]
    b = [azar.choice([1, 2, 3, None]) for _ in range(n)]
    v = [azar.choice([None, 9999.5] + [i + 0.5 for i in range(40)] * 4) for _ in range(n)]
    q = crear_qvd(tmp / "A.qvd", {"A": ("UNKNOWN", a), "B": ("INTEGER", b), "V": ("REAL", v)})
    todo = list(zip(a, b, v))

    def a_mano(cuales: tuple[int, ...], queda: str, cumple) -> list[int]:
        grupos: dict = {}
        sale = []
        for i, fila in enumerate(todo):
            if not cumple(fila):
                continue
            clave = tuple(fila[k] or None for k in cuales)
            if len(cuales) < 3 and not any(clave):
                sale.append(i)  # sin ningún dato en la clave no se puede decir que se repite
            else:
                grupos.setdefault(clave, []).append(i)
        elegir = {"primera": min, "ultima": max, "mayor": lambda g: max(g, key=lambda i: (-1 if v[i] is None else v[i], -i))}[queda]
        return sorted(sale + [elegir(g) for g in grupos.values()])

    antes = filas._BLOCK_ROWS, filas._PART_ROWS
    try:
        for filas._BLOCK_ROWS, filas._PART_ROWS in (antes, (97, 200)):
            for campos, cuales in ((("A",), (0,)), (("A", "B"), (0, 1)), ((), (0, 1, 2))):
                for queda in filas.KEEPS:
                    for conds, cumple in (((), lambda _f: True), ((Condition("B", "gt", "1"),), lambda f: (f[1] or 0) > 1)):
                        regla = filas.RowDrop(True, campos, queda, "V" if queda == "mayor" else "")
                        found = filas.Findings()
                        sale = list(filtros.count_rows(q, RowFilter(conds, drop=regla), found=found, examples=10))
                        assert sale == a_mano(cuales, queda, cumple), (campos, queda)
                        assert found.kept == len(sale) and found.extra == found.filtered - len(sale)
                        resto = filtros.count_rows(q, RowFilter(conds, drop=dataclasses.replace(regla, removed=True)))
                        assert len(resto) + len(sale) == found.filtered and not set(resto) & set(sale)
    finally:
        filas._BLOCK_ROWS, filas._PART_ROWS = antes
    found = filas.Findings()
    sale = filtros.count_rows(q, RowFilter(drop=filas.RowDrop(drop_outliers=True, outliers=("V",))), found=found, examples=5)
    assert list(sale) == [i for i in range(n) if v[i] != 9999.5] and found.outlier_rows == v.count(9999.5)
    assert found.outlier_examples["V"] == [i for i in range(n) if v[i] == 9999.5][:100]
    # Mirar no quita nada.
    found = filas.Findings()
    assert len(filtros.count_rows(q, RowFilter(drop=filas.RowDrop(False, ("A",), outliers=("V",))), found=found, examples=3)) == n
    assert found.extra and found.outlier_rows and len(found.examples) == 3 and all(e.values for e in found.examples)
    # Con los valores limpios, «ana» y «ANA » son la misma; el importe escrito como texto decide cuál queda.
    q = crear_qvd(tmp / "B.qvd", {"C": ("ASCII", [" ana", "Ana", "ANA ", "beto"]), "I": ("ASCII", ["1,5", "2", "2,5", "900"])})
    limpias = (("C", ("extremos", "mayusculas")), ("I", ("numero_coma",)))
    assert list(filtros.count_rows(q, RowFilter(drop=filas.RowDrop(True, ("C",))))) == [0, 1, 2, 3]
    assert list(filtros.count_rows(q, RowFilter(drop=filas.RowDrop(True, ("C",), "mayor", "I", clean=limpias)))) == [2, 3]
    try:
        filtros.count_rows(q, RowFilter(drop=filas.RowDrop(True, ("C",), "mayor", "I")))
        raise AssertionError("«mayor» no sirve con un texto")
    except FilterError:
        pass
    # Por línea de comandos.
    (tmp / "t.csv").write_text("Dice;Debe decir\nBETO;Bruno\n", encoding="utf-8")
    res = subprocess.run(
        [sys.executable, "-B", str(Path(cqvd.__file__)), str(q), "--output-dir", str(tmp / "o"), "--clean", "C=extremos+mayusculas", "--clean",
         "I=numero_coma", "--drop-duplicates", "C", "--keep", "mayor=I", "--replace", f"C={tmp / 't.csv'}"],
        capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
    assert res.returncode == 0, res.stdout + res.stderr
    assert pq.read_table(next((tmp / "o").glob("*.parquet"))).column("C_LIMPIO").to_pylist() == ["ANA", "Bruno"]


def test_reemplazar_y_valor_anterior(tmp: Path, chico: Path, grande: Path) -> None:
    import pyarrow.parquet as pq

    import recetas
    from filtros import Condition, RowFilter

    tabla = limpieza.replacing({"beto": "Bruno", "ana": ""}, None)
    ops = limpieza.normalize([tabla, "extremos"])
    assert [limpieza.limpiar(x, ops) for x in (" ana", "Ana", "beto", None)] == [None, "Ana", "Bruno", None]
    assert limpieza.limpiar("zz", (limpieza.replacing({"a": "b"}, "Otros"),)) == "Otros"
    parecidos = limpieza.similar({"Córdoba": 9, "CORDOBA": 2, "cordoba ": 1, "Salta": 3})
    assert parecidos == {"CORDOBA": "Córdoba", "cordoba ": "Córdoba"}, parecidos
    assert set(limpieza.similar(dict.fromkeys(("CORDOBA", "Córdoba", "cordoba", "Córdoba "), 5)).values()) == {"Córdoba"}
    # El valor anterior se busca en todo el archivo, aunque el filtro deje afuera la fila que lo tiene.
    a = ["x", None, "", "y", None, None, "z"] * 500
    b = [1, 2, 2, 1, 2, 1, 1] * 500
    q = crear_qvd(tmp / "A.qvd", {"A": ("ASCII", a), "B": ("INTEGER", b)})
    ops = limpieza.normalize([limpieza.PREVIOUS, "mayusculas"])
    regla = RowFilter((Condition("B", "eq", "2"),))
    res = procesar(q, tmp / "s", clean_html_cols={"A": ops}, row_filter=regla, verify_full=True)
    esperado = ["X", "X", "Y"] * 500
    assert pq.read_table(res["output_path"]).column("A_LIMPIO").to_pylist() == esperado and res["verification"]["mismatches"] == 0
    ver = analisis.preview_rows(q, 50, row_numbers=filtros.count_rows(q, regla), carry={"A": ops})
    assert {n: v for n, v, _ in analisis.output_columns(ver, [], {"A": ops}, {}, {})}["A_LIMPIO"] == esperado[:50]
    # Ida y vuelta por una receta.
    import filas

    parte = recetas.FileRecipe("A.qvd", str(q), ["A", "B"], None, ["A"], dataclasses.replace(regla, drop=filas.RowDrop(True, ("A",), clean=(("A", (tabla,)),)).active),
                               clean_ops={"A": (tabla,)})
    vuelta = recetas.from_dict(json.loads(json.dumps(recetas.to_dict(recetas.Recipe("r", [parte]))))).files[0]
    assert vuelta.row_filter == parte.row_filter and vuelta.clean_ops == parte.clean_ops


def test_limpieza_filas_en_la_ventana(tmp: Path, chico: Path, grande: Path) -> None:
    import pyarrow.parquet as pq

    import seccion_limpieza as sl
    import tabla_reemplazos

    w = ventana(tmp / "s", _ventas_repetidas(tmp / "VENTAS.qvd"))
    p, it, r = abrir_limpieza(w), w.items[0], w.rows_panel
    libre = lambda: esperar(lambda: w._detect_worker is None and it.found is not None)
    assert p.alone(p._rows[p.row_of("SUCURSAL")]) == "casi" and "Casi vacía: el 99,5 %" in sl.alone_text(p.sample("SUCURSAL"))
    # Todas las acciones tienen categoría, color e ícono.
    assert {op.key for op in limpieza.OPERATIONS} == set(sl._ICONS)
    for clave, icono in sl._ICONS.values():
        assert clave in sl.tema.ACTION_COLORS and (icono[0] == "«" or (sl.iconos.FOLDER / f"{icono}.svg").is_file()), icono
    p.select(p.row_of("PROVINCIA"))
    p._open_picker()
    lista = p.picker.list
    titulos = [lista.item(i).text() for i in range(lista.count()) if not lista.item(i).data(Qt.UserRole)]
    assert titulos == ["Sugeridas", "Espacios y caracteres", "Mayúsculas y tildes", "Reemplazar", "Convertir el tipo", "Vacíos"], titulos
    p.picker.txt_find.setText("homologar")
    assert [lista.item(i).text() for i in range(lista.count()) if not lista.item(i).isHidden()] == ["Reemplazar", "Reemplazar valores"]
    p.picker.hide()
    # La tabla de reemplazos parte de los valores ya limpios, y propone los parecidos sin aplicarlos.
    p.add_action("extremos")
    vistas = []

    def aceptar(d) -> int:
        esperar(lambda: bool(d._found))
        vistas.append(dict(d._found))
        assert d.btn_ok.isEnabled() == bool(d.operation()) == (len(vistas) == 2)
        d.btn_similar.click()
        d.table.item([d.table.item(f, 0).text() for f in range(d.table.rowCount())].index("Salta"), tabla_reemplazos.SHOULD).setText("SALTA")
        d.save_file(tmp / "tabla.csv")
        return d.Accepted if d.btn_ok.isEnabled() else d.Rejected

    original, tabla_reemplazos.TableDialog.exec_ = tabla_reemplazos.TableDialog.exec_, aceptar
    try:
        p.add_action("reemplazar")
        assert "Salta" in vistas[0] and " Salta" not in vistas[0]
        cambios, resto = limpieza.replacements(it.clean_specs["PROVINCIA"][1])
        assert len(cambios) == 3 and cambios["Salta"] == "SALTA" and resto is None, cambios
        assert limpieza.read_table(tmp / "tabla.csv") == cambios
        p.step_cards[it.clean_specs["PROVINCIA"][1]].edit.click()
        assert len(vistas) == 2
    finally:
        tabla_reemplazos.TableDialog.exec_ = original
    # Filas: buscar no quita nada.
    w.clean_mode.buttons[True].click()
    assert r.isVisible() and not p.isVisible() and not w.txt_field_filter.isVisible() and not it.active_filter
    r._change(keys=("NRO",), outliers=("IMPORTE",))
    r.btn_search.click()
    libre()
    assert it.active_filter is None and not r.btn_save.isEnabled()
    assert (it.found.extra, it.found.outlier_rows, it.found.kept) == (80, 10, 4000), it.found
    assert r.table.item(0, 0).text() == "Atípico" and r.table.item(1, 0).text() == "Repetida" and r.table.item(1, 4).text() == "Se dejan"
    r.repeated.buttons[True].click()
    libre()
    r.odd.buttons[True].click()
    libre()
    quedan = len(it.matched)
    assert quedan == it.found.kept == 3910 and ("Quita filas" in [t for t, _c in gui.file_marks(it)]), (quedan, it.found)
    r.select(1)
    esperar(lambda: r.rows_view.table.rowCount() == 2)
    assert [r.rows_view.table.item(f, 0).text() for f in (0, 1)] == ["Queda", "Se quita"]
    # Lo quitado, aparte; lo demás, en la conversión.
    destino = tmp / "s" / "quitadas.parquet"
    w.query_panel._ask_path = lambda *_a: destino
    r.btn_save.click()
    esperar(lambda: w._detect_worker is None)
    app.processEvents()
    assert pq.read_metadata(destino).num_rows == 4000 - quedan and "Se guardó" in r.lbl_status.text(), r.lbl_status.text()
    receta = it.to_recipe()
    nuevo = gui.QvdFileItem(it.path, it.header)
    nuevo.load_kinds()
    nuevo.apply_recipe(receta)
    assert nuevo.active_filter == it.active_filter and nuevo.drop == it.drop.active
    w.start_batch(inspect_only=False)
    esperar(lambda: w._worker is None and w.results)
    assert pq.read_metadata(w.results[0]["output_path"]).num_rows == quedan
    # Cambiar una limpieza cambia el resultado solo si se comparan los valores limpios.
    assert it.drop_clean and nuevo.drop_clean
    it.drop_clean = False
    sin = it.active_filter
    it.clean_ops["PROVINCIA"] = ("mayusculas",)
    assert it.active_filter == sin
    it.drop_clean = True
    assert it.active_filter == sin and len(it.matched) == quedan, "PROVINCIA no se compara"
    it.drop = dataclasses.replace(it.drop, keys=("NRO", "PROVINCIA"))
    assert it.active_filter != sin and it.matched is None
    for limpios in (True, False):  # la receta recuerda la elección
        it.drop_clean = limpios
        nuevo.apply_recipe(it.to_recipe())
        assert nuevo.drop_clean is limpios and nuevo.active_filter == it.active_filter


def test_reglas_de_filas_entran_en_el_panel(tmp: Path, chico: Path, grande: Path) -> None:
    """Los nombres largos se abrevian: no ensanchan el panel ni cortan los botones."""
    nombres = [f"CODIGO_DE_IDENTIFICACION_INTERNA_{i}" for i in range(5)]
    w = ventana(tmp / "s", crear_qvd(tmp / "L.qvd", {n: ("INTEGER", [i % 3 for i in range(60)]) for n in nombres}))
    abrir_limpieza(w)
    w.clean_mode.buttons[True].click()
    r = w.rows_panel
    r._change(keys=tuple(nombres), outliers=tuple(nombres), duplicates=True, keep="mayor", by=nombres[0], drop_outliers=True)
    for ancho in (1500, 1260, 960):
        w.resize(ancho, 800)
        app.processEvents()
        app.processEvents()
        zona = r.side.scroll
        assert zona.widget().width() <= zona.viewport().width(), (ancho, zona.widget().width(), zona.viewport().width())
        for boton in (r.btn_keys, r.btn_outliers):
            assert boton.text().endswith("…") and all(n in boton.toolTip() for n in nombres), boton.text()


def test_avisos_de_cual_repetida_queda(tmp: Path, chico: Path, grande: Path) -> None:
    """Se avisa si ningún campo puede decidir cuál queda, y si el que decide empata siempre porque también tiene que coincidir."""
    import filas

    w = ventana(tmp / "s", crear_qvd(tmp / "T.qvd", {"A": ("ASCII", ["x", "x", "y"]), "MONTO": ("ASCII", ["1,5", "2,5", "3,5"])}))
    p, it, r = abrir_limpieza(w), w.items[0], w.rows_panel
    w.clean_mode.buttons[True].click()
    nota = r.lbl_keep_note
    assert not nota.isVisibleTo(r)
    for how in ("duplicates", "mark_duplicates"):
        r._change(**{"keys": ("A",), "keep": filas.GREATEST, "duplicates": False, "mark_duplicates": False, how: True})
        assert r.cmb_by.count() == 0 and not r.cmb_by.isEnabled() and not r.btn_search.isEnabled()
        assert nota.isVisibleTo(r) and nota.text().startswith("Ningún campo es numérico ni fecha") and r.lbl_status.text() == nota.text()
    r._change(keep=filas.LAST)
    assert not nota.isVisibleTo(r) and r.btn_search.isEnabled()
    # Lo que propone el aviso lo resuelve.
    r._change(keep=filas.GREATEST)
    it.clean_cols.add("MONTO")
    it.clean_ops["MONTO"] = ("numero_coma",)
    it.drop_clean = True
    w._load_rows_panel()
    assert not nota.isVisibleTo(r) and r.cmb_by.isEnabled() and r.cmb_by.findText("MONTO") == 0, nota.text()

    w = ventana(tmp / "s2", crear_qvd(tmp / "N.qvd", {"A": ("ASCII", ["x", "x", "y"]), "N": ("INTEGER", [1, 2, 3])}))
    abrir_limpieza(w)
    w.clean_mode.buttons[True].click()
    r, nota = w.rows_panel, w.rows_panel.lbl_keep_note
    for keys, dice in ((("A", "N"), "sacalo de los campos"), ((), "elegí «Algunos campos»"), (("A",), "")):
        r._change(keys=keys, keep=filas.GREATEST, by="N", duplicates=True)
        assert nota.isVisibleTo(r) == bool(dice) and dice in nota.text() and r.btn_search.isEnabled(), (keys, nota.text())
    r._change(keys=("A", "N"), keep=filas.FIRST)
    assert not nota.isVisibleTo(r)


def test_marcar_filas(tmp: Path, chico: Path, grande: Path) -> None:
    """Marcar agrega columnas y no quita nada; lo marcado es justo lo que se quitaría, en todos los formatos."""
    import itertools
    from dataclasses import replace

    import duckdb
    import filas
    import recetas

    n = 400
    q = crear_qvd(tmp / "V.qvd", {
        "ID": ("FIX", [i % 150 for i in range(n)]), "MONTO": ("ASCII", [f"{i % 7},5" if i % 2 else f"{i % 7}.5" for i in range(n - 2)] + ["99999,5", "88888.5"]),
        "ATIPICO": ("ASCII", ["ya estaba"] * n)})
    limpia = {"MONTO": ("numero_mixto",)}
    regla = filas.RowDrop(keys=("ID",), outliers=("MONTO",), clean=tuple(limpia.items()), mark_duplicates=True, mark_outliers=True)
    assert regla.marks == ("REPETIDA", "ATIPICO") and regla.only_removes is None
    quitar = filas.RowDrop(True, ("ID",), clean=regla.clean)
    quedan = set(filtros.count_rows(q, filtros.RowFilter(drop=quitar)).tolist())
    conds = (filtros.Condition("ID", "gt", "20"),)
    for formato, filtro in (("parquet", filtros.RowFilter(drop=regla)), ("csv", filtros.RowFilter(conds, drop=regla))):
        r = cqvd.process_qvd_file(q, tmp / "s", "zstd", 1, False, False, False, False, 1000, False, clean_html_cols=limpia, output_format=formato,
                                  csv_compression="none", row_filter=filtro, verify_full=True, csv_sep=";", csv_quoting="needed")
        assert r["status"] == "OK" and r["verification"]["mismatches"] == 0, r
        salida = duckdb.sql(f"SELECT * FROM '{Path(r['output_path']).as_posix()}'")
        assert salida.columns == ["ID", "MONTO", "MONTO_LIMPIO", "ATIPICO", "REPETIDA", "ATIPICO_2"], salida.columns
        filas_ = salida.fetchall()
        if formato == "parquet":
            assert len(filas_) == n and {i for i, f in enumerate(filas_) if not f[4]} == quedan, "sobran las mismas que se quitarían"
        assert sum(f[5] for f in filas_) == 2 and all(f[5] == (f[2] > 1000) for f in filas_)
        assert r["mark_columns"]["ATIPICO_2"] == 2 and "dropped_rows" not in r
        assert [p["parquet_type"] for p in r["profiles"][-2:]] == ["bool", "bool"]
    # Al buscar una vez se puede cambiar qué se hace, y da lo mismo que buscar de nuevo.
    for filtro in (filtros.RowFilter(), filtros.RowFilter(conds)):
        for clave in (("ID",), ("ID", "MONTO"), ()):
            base = replace(regla, keys=clave)
            hallado = filas.Findings()
            filtros.count_rows(q, replace(filtro, drop=base), found=hallado, examples=5)
            for rep, odd in itertools.product(("", "quita", "marca"), repeat=2):
                otra = replace(base, duplicates=rep == "quita", mark_duplicates=rep == "marca", drop_outliers=odd == "quita", mark_outliers=odd == "marca")
                if otra.active is None:
                    continue
                assert otra.search == base.search
                filas_rapido, f1 = hallado.search.choose(otra)
                f2 = filas.Findings()
                filas_lento = filtros.count_rows(q, replace(filtro, drop=otra), found=f2)
                assert filas_rapido.tolist() == filas_lento.tolist() and f1.kept == f2.kept, (clave, rep, odd)
                assert {k: v.tolist() for k, v in f1.marks.items()} == {k: v.tolist() for k, v in f2.marks.items()}, (clave, rep, odd)
    # Receta y línea de comandos.
    receta = recetas._drop_to_dict(regla)
    assert receta["marcar"] == ["repetidas", "atipicos"] and recetas._drop_from_dict(receta, "V.qvd", limpia) == regla.active
    assert cqvd.main([str(q), "-o", str(tmp / "c"), "--mark-duplicates", "ID", "--clean", "MONTO=numero_mixto", "--mark-outliers", "MONTO"]) == 0
    hecho = duckdb.sql(f"SELECT count(*), count(*) FILTER (REPETIDA), count(*) FILTER (ATIPICO_2) FROM '{(tmp / 'c' / 'V.parquet').as_posix()}'").fetchall()[0]
    assert hecho == (n, n - 150, 2), hecho


def test_reglas_que_marcan_o_quitan(tmp: Path, chico: Path, grande: Path) -> None:
    """Una regla de Calidad marca o quita justo las filas que cuenta Comprobar, y se combina con el filtro y las repetidas."""
    from dataclasses import replace

    import duckdb
    import calidad
    import filas
    import recetas

    bueno = lambda i: f"{2000000000 + i}{calidad.cuit_digit(str(2000000000 + i))}"  # noqa: E731
    buenos = [bueno(i) for i in range(400) if calidad.cuit_digit(str(2000000000 + i)) is not None]
    n = 300
    cuits = [None if i % 50 == 7 else "30-12345678-9" if i % 10 == 3 else buenos[i] for i in range(n)]
    q = crear_qvd(tmp / "V.qvd", {"CUIT": ("ASCII", cuits), "ID": ("FIX", [i % 100 for i in range(n)]), "MONTO": ("FIX", [-5 if i % 60 == 1 else i for i in range(n)])})
    malos = {i for i, c in enumerate(cuits) if c == "30-12345678-9"}
    cuit, positivo, vacio = calidad.Rule("CUIT", "cuit"), calidad.Rule("MONTO", "ge", "0"), calidad.Rule("CUIT", "not_empty")
    marca, quita = (lambda r: replace(r, action=calidad.MARK)), (lambda r: replace(r, action=calidad.REMOVE))

    def quedan(drop: filas.RowDrop, *conds, **kw) -> tuple[set[int], filas.Findings]:
        hallado = filas.Findings()
        return set(filtros.count_rows(q, filtros.RowFilter(conds, drop=drop), found=hallado, **kw).tolist()), hallado

    assert calidad.check_file(q, [cuit]).results[0].failed == len(malos)
    sin, f = quedan(filas.RowDrop(checks=(quita(cuit),)))
    assert sin == set(range(n)) - malos and f.rejected == len(malos) and f.kept == n - len(malos)
    sin, f = quedan(filas.RowDrop(checks=(quita(cuit), marca(positivo), marca(vacio))), filtros.Condition("ID", "lt", "50"))
    assert sin == {i for i in range(n) if i % 100 < 50} - malos and {k: int(v.sum()) for k, v in f.marks.items()} == {
        "MONTO_ERROR": sum(i % 60 == 1 for i in sin), "CUIT_ERROR": sum(cuits[i] is None for i in sin)}
    # Las repetidas se buscan entre las que siguen, y cambiar de idea da lo mismo que buscar otra vez.
    regla = filas.RowDrop(keys=("ID",), checks=(quita(cuit), marca(vacio)))
    _r, f = quedan(regla, examples=5)
    for otra in (replace(regla, duplicates=True), replace(regla, mark_duplicates=True), regla):
        rapido, f1 = f.search.choose(otra)
        lento, f2 = quedan(otra)
        assert set(rapido.tolist()) == lento and {k: v.tolist() for k, v in f1.marks.items()} == {k: v.tolist() for k, v in f2.marks.items()}
    sobran, f = quedan(replace(regla, duplicates=True, removed=True, checks=(quita(cuit),)))
    assert sobran == set(range(n)) - quedan(replace(regla, duplicates=True))[0] and malos <= sobran and f.kept == len(sobran)
    # En la conversión, con receta.
    receta = recetas.Recipe("r", files=[recetas.FileRecipe("V.qvd", str(q), ["CUIT", "ID", "MONTO"], None, [], None, {}, {}, [quita(positivo), marca(cuit)], {})])
    otra = recetas.from_dict(recetas.to_dict(receta)).files[0]
    assert otra.rules == receta.files[0].rules and otra.row_filter.drop.checks == tuple(otra.rules) and "quitar_filas" not in recetas.to_dict(receta)["archivos"][0]
    for formato in ("parquet", "csv"):
        r = cqvd.process_qvd_file(q, tmp / "s", "zstd", 1, False, False, False, False, 1000, False, output_format=formato, csv_compression="none",
                                  verify_full=True, csv_sep=";", csv_quoting="needed", row_filter=otra.row_filter)
        assert r["status"] == "OK" and r["verification"]["mismatches"] == 0 and r["dropped_rows"]["rules"] == 5, r
        hecho = duckdb.sql(f"SELECT CUIT, CUIT_ERROR FROM '{Path(r['output_path']).as_posix()}'").fetchall()
        assert len(hecho) == n - 5 and all(e == (c == "30-12345678-9") for c, e in hecho)
    # Un filtro y una limpieza por CUIT. Los vacíos no son válidos ni inválidos.
    cuenta = lambda op: set(filtros.count_rows(q, filtros.RowFilter((filtros.Condition("CUIT", op),))).tolist())  # noqa: E731
    assert cuenta("not_cuit") == malos and cuenta("cuit") == {i for i, c in enumerate(cuits) if c} - malos
    assert filtros.parse_cli_condition("CUIT no es cuit", ["CUIT"]).op == "not_cuit" and filtros.parse_cli_condition("CUIT es CUIT", ["CUIT"]).op == "cuit"
    assert limpieza.limpiar("30-12345678-9", ("solo_cuit",)) is None and limpieza.limpiar(buenos[0], ("solo_cuit",)) == buenos[0]
    assert limpieza.limpiar(float(buenos[0]), ("solo_cuit",)) == float(buenos[0]) and limpieza.limpiar(5, ("solo_cuit",)) is None
    try:
        filtros.count_rows(q, filtros.RowFilter(drop=filas.RowDrop(checks=(quita(calidad.Rule("MONTO", "ge", "")),))))
        raise AssertionError("una regla incompleta no se aplica")
    except filtros.FilterError as exc:
        assert "Regla de Calidad de MONTO" in str(exc), exc
    # En la ventana.
    w = ventana(tmp / "v", q)
    w.tbl_files.selectRow(0)
    w.tabs.setCurrentIndex(gui.EXPLORE)
    w._set_fields_view(gui.QUALITY_VIEW)
    it, panel = w.items[0], w.quality_panel
    editor = panel.add_rule()
    editor.cmb_field.setCurrentText("CUIT")
    editor.cmb_op.setCurrentIndex(editor.cmb_op.findData("cuit"))
    w._run_quality()
    esperar(lambda: not w._is_busy())
    editor.action.buttons["marcar"].click()
    assert it.rules == [marca(cuit)] and it.drop.marks == ("CUIT_ERROR",) and it.output_width == 4 and not it.is_partial
    assert panel.table.item(0, 3).text() == str(len(malos)) and panel.table.item(0, 5).text() == "Se marcan" and not panel.table.isColumnHidden(5), "el resultado sigue valiendo"
    assert "CUIT_ERROR" in editor.lbl_action.text() and w.btn_quality_report.isEnabled()
    editor.action.buttons["quitar"].click()
    assert it.is_partial and "Quita filas" in [t for t, _c in gui.file_marks(it)] and it.to_recipe().row_filter.drop.checks == (quita(cuit),)
    w._run_count()
    esperar(lambda: not w._is_busy() and it.matched is not None)
    assert len(it.matched) == n - len(malos)
    editor.action.buttons[""].click()
    assert it.active_filter is None and not it.is_partial and panel.table.isColumnHidden(5)


def test_los_numeros_chicos_no_se_ven_como_cero(tmp: Path, chico: Path, grande: Path) -> None:
    from seccion_limpieza import _decimals, shown

    valores = {7.639947e-08: "0,00000007639947", 8.893592603e-05: "0,00008893592603", 12.5: "12,5000", 1234.25: "1.234,2500", 0.1 + 0.2: "0,3000", 0.0: "0,0000"}
    decimales = max(map(_decimals, valores))
    assert {v: shown(v, decimales) for v in valores} == valores and shown(1234.5, 2) == "1.234,50" and shown(1000.1, 1) == "1.000,1"
    f = analisis.format_value
    assert f(7.639947e-08, thousands=False) == "0,00000007639947" and f(1234.5, thousands=False) == "1234,5"
    assert f(7.639947e-08) == "0,0000000764" and f(0.00017779545) == "0,0001778" and f(1234.56789) == "1.234,5679" and f(-0.5) == "-0,5"


def test_calidad_email(tmp: Path, chico: Path, grande: Path) -> None:
    """Un e-mail mal escrito se reconoce igual de a uno y de a muchos, y cada uno dice por qué."""
    import calidad

    bien = ["ana@ejemplo.com", "ana.paz+ventas@mail.ejemplo.com.ar", "a_b-c@sub-dominio.org", "ANA@EJEMPLO.COM", "o'higgins@ejemplo.ie", "x@xn--ejmplo-9ua.com"]
    mal = {
        "ana.ejemplo.com": "No tiene @", "ana@@ejemplo.com": "Tiene más de una @", "ana@ejemplo.com; luis@ejemplo.com": "Tiene más de una @",
        "ana paz@ejemplo.com": "Tiene espacios", " ana@ejemplo.com": "Tiene espacios al principio o al final", "ana@ejemplo.com\n": "Tiene espacios al principio o al final",
        "@ejemplo.com": "Falta lo que va antes de la @", "ana@": "Falta lo que va después de la @", "peña@ejemplo.com": "«ñ» no puede ir en un e-mail",
        "ana..paz@ejemplo.com": "Tiene un punto de más", "ana.@ejemplo.com": "Tiene un punto de más", "ana@ejemplo": "Después de la @ falta la terminación, como .com",
        "ana@ejemplo.c": "Lo que va después de la @ no es un dominio válido", "ana@-ejemplo.com": "Lo que va después de la @ no es un dominio válido",
        "a" * 65 + "@ejemplo.com": "Es demasiado largo", "a@" + "b." * 130 + "com": "Es demasiado largo", "-": "No tiene @"}
    for texto in bien:
        assert calidad.email_problem(texto) == "", texto
    for texto, motivo in mal.items():
        assert calidad.email_problem(texto) == motivo, (texto, calidad.email_problem(texto))
    valores = [*bien, *mal, None, "  "]
    q = crear_qvd(tmp / "M.qvd", {"EMAIL": ("ASCII", valores), "N": ("FIX", list(range(len(valores))))})
    regla = calidad.Rule("EMAIL", calidad.EMAIL)
    res = calidad.check_file(q, [regla]).results[0]
    malas = set(range(len(bien), len(bien) + len(mal)))
    assert set(res.rows.tolist()) == malas and res.failed == len(mal), "los vacíos no cuentan"
    cuenta = lambda op: set(filtros.count_rows(q, filtros.RowFilter((filtros.Condition("EMAIL", op),))).tolist())  # noqa: E731
    assert cuenta("not_email") == malas and cuenta("email") == set(range(len(bien)))
    assert filtros.parse_cli_condition("EMAIL no es e-mail", ["EMAIL"]).op == "not_email" and filtros.parse_cli_condition("EMAIL es email", ["EMAIL"]).op == "email"
    assert limpieza.clean_batch(valores, ("solo_email",)) == [*bien, *[None] * (len(mal) + 2)]
    assert limpieza.limpiar(" ana@ejemplo.com ", ("extremos", "solo_email")) == "ana@ejemplo.com", "primero se quitan los espacios"
    assert calidad.looks_like_email("CONTACTO", bien) and calidad.looks_like_email("E_MAIL", ["a@b.com", "no tiene"]) and not calidad.looks_like_email("NOTA", ["hola", "a@b.com"])
    assert "email" not in dict(calidad.CHECKS["numero"]) and calidad.from_dict(calidad.to_dict(regla)) == regla


def test_marcar_filas_en_la_ventana(tmp: Path, chico: Path, grande: Path) -> None:
    n = 300
    q = crear_qvd(tmp / "V.qvd", {"ID": ("FIX", [i % 100 for i in range(n)]), "MONTO": ("ASCII", [f"{i % 9},5" for i in range(n - 1)] + ["9999.5"])})
    w = ventana(tmp / "s", q)
    p, it = abrir_limpieza(w), w.items[0]
    w._set_rows_mode(True)
    r = w.rows_panel
    w._set_rows_mode(False)
    p.select(p.row_of("MONTO"))
    p._convert("numero")
    p.format.buttons["numero_mixto"].click()
    assert it.clean_specs == {"MONTO": ("numero_mixto",)}, it.clean_specs
    w._set_rows_mode(True)
    r._change(keys=("ID",), outliers=("MONTO",))
    r.btn_search.click()
    esperar(lambda: not w._is_busy() and it.found is not None)
    vueltas, original = [], w._run_count
    w._run_count = lambda *a: vueltas.append(a)
    for boton, filas_, marcas in ((r.repeated.buttons["marcar"], n, ("REPETIDA",)), (r.odd.buttons["marcar"], n, ("REPETIDA", "ATIPICO")),
                                  (r.odd.buttons[True], n - 1, ("REPETIDA",)), (r.repeated.buttons[True], 100, ()),
                                  (r.odd.buttons["marcar"], 100, ("ATIPICO",)), (r.repeated.buttons["marcar"], n, ("REPETIDA", "ATIPICO"))):
        boton.click()
        app.processEvents()
        assert w.lbl_stage.text() == f"Salen {filas_} de {n} filas.", w.lbl_stage.text()
        assert len(it.matched) == filas_ and it.drop.marks == marcas and it.found.kept == filas_, (filas_, marcas, len(it.matched))
    assert not vueltas, "cambiar qué se hace no vuelve a buscar"
    w._run_count = original
    assert r.lbl_marks.isVisibleTo(r) and not it.is_partial and it.query_filter is None and not r.btn_save.isEnabled()
    assert "Marca filas" in [t for t, _c in gui.file_marks(it)] and it.output_width == 5
    w._set_fields_view(gui.OUTPUT_VIEW)
    esperar(lambda: w.tbl_output.columnCount() > 0)
    titulos = [w.tbl_output.horizontalHeaderItem(c).text() for c in range(w.tbl_output.columnCount())]
    assert titulos[-2:] == ["REPETIDA", "ATIPICO"] and w.tbl_output.item(0, len(titulos) - 2).text() == "Falso", titulos


def test_tipos_y_separadores_mezclados(tmp: Path, chico: Path, grande: Path) -> None:
    """Un campo se pasa a número, texto, fecha o verdadero/falso; los números pueden traer los dos separadores."""
    import datetime

    import duckdb

    to = lambda v: limpieza.to_number(v, "numero_mixto")  # noqa: E731
    assert [to(v) for v in ("19133,45", "79405.46", "1.234,5", "1,234.5", "12", "$ 7,25")] == [19133.45, 79405.46, 1234.5, 1234.5, 12.0, 7.25]
    assert to("1.234") is None, "mil doscientos o uno con decimales: no se adivina"
    assert limpieza.suggest(["19133,45", "79405.46", "5,1"]).ops == ("numero_mixto",) and limpieza.suggest(["1.234,5", "1.234", "5,5"]).ops == ("numero_coma",)
    q = crear_qvd(tmp / "T.qvd", {
        "MONTO": ("ASCII", ["19133,45", "79405.46", "103819.01", "5,5"]), "ACTIVO": ("ASCII", ["Sí", "no", None, "quizás"]),
        "FLAG": ("FIX", [1, 0, 1, 0]), "N": ("REAL", [1.5, 2.0, 1234.25, 7.0]), "F": ("DATE", [45000, 45001, 45002, 45003])})
    ops = {"MONTO": ("numero_mixto",), "ACTIVO": ("logico", "completar=no"), "FLAG": ("logico",), "N": ("texto",), "F": ("texto",)}
    for formato in ("parquet", "csv"):
        r = cqvd.process_qvd_file(q, tmp / "s", "zstd", 1, False, False, False, False, 1000, False, clean_html_cols=ops, output_format=formato,
                                  csv_compression="none", verify_full=True, csv_sep=";", csv_quoting="needed")
        assert r["status"] == "OK" and r["verification"]["mismatches"] == 0 and r["clean_not_converted"] == {"ACTIVO": 1}, r["clean_not_converted"]
    hecho = duckdb.sql(f"SELECT MONTO_LIMPIO, ACTIVO_LIMPIO, FLAG_LIMPIO, N_LIMPIO, F_LIMPIO FROM '{(tmp / 's' / 'T.parquet').as_posix()}'")
    assert [str(t) for t in hecho.types] == ["DOUBLE", "BOOLEAN", "BOOLEAN", "VARCHAR", "VARCHAR"], hecho.types
    filas_ = hecho.fetchall()
    dia = (datetime.date(1899, 12, 30) + datetime.timedelta(45000)).strftime("%d/%m/%Y")
    assert filas_[0] == (19133.45, True, True, "1,5", dia) and filas_[1][:4] == (79405.46, False, False, "2"), filas_
    assert [f[1] for f in filas_] == [True, False, False, False]
    w = ventana(tmp / "v", q)
    p, it = abrir_limpieza(w), w.items[0]
    opciones = lambda campo: (p.select(p.row_of(campo)), [p.cmb_type.itemData(i) for i in range(p.cmb_type.count())])[1]  # noqa: E731
    assert opciones("MONTO") == ["texto", "numero", "fecha", "logico"] and opciones("N") == ["texto", "numero", "logico"] and opciones("F") == ["texto", "fecha"]
    p.select(p.row_of("MONTO"))
    p.cmb_type.setCurrentIndex(p.cmb_type.findData("numero"))
    p.cmb_type.activated.emit(p.cmb_type.currentIndex())
    assert it.clean_specs == {"MONTO": ("numero_mixto",)} and p.format.buttons["numero_mixto"].isChecked(), it.clean_specs
    p.format.buttons["numero_coma"].click()
    assert "con el formato «Ambos» se convierten" in p.banner.text(), p.banner.text()
    p._convert("logico")
    assert it.clean_specs == {"MONTO": ("logico",)} and p.cmb_type.currentData() == "logico"
    p._convert("texto")
    assert not it.clean_specs, "vuelve a su tipo"


def test_consulta_nombra_la_tabla_en_los_repetidos(tmp: Path, chico: Path, grande: Path) -> None:
    a = crear_qvd(tmp / "VENTAS.qvd", {"ID": ("FIX", [1, 2]), "NOMBRE": ("ASCII", ["x", "y"])})
    b = crear_qvd(tmp / "CLIENTES.qvd", {"ID": ("FIX", [1, 2]), "nombre": ("ASCII", ["Ana", "Luis"])})
    tablas = consultas.make_tables([a, b])
    for sql, nombres in (
        ("SELECT * FROM VENTAS v JOIN CLIENTES c ON v.ID = c.ID", ["ID", "NOMBRE", "ID_CLIENTES", "nombre_CLIENTES"]),
        ("SELECT * FROM VENTAS JOIN CLIENTES USING (ID)", ["ID", "NOMBRE", "nombre_CLIENTES"]),
        ("SELECT a.*, b.* EXCLUDE (ID) FROM VENTAS a JOIN CLIENTES b ON a.ID = b.ID", ["ID", "NOMBRE", "nombre_CLIENTES"]),
        ("SELECT * FROM VENTAS a JOIN VENTAS b ON a.ID = b.ID", ["ID", "NOMBRE", "ID_b", "NOMBRE_b"]),
        ("WITH z AS (FROM CLIENTES) SELECT * FROM VENTAS JOIN z ON true", ["ID", "NOMBRE", "ID_2", "nombre_2"]),
        ("SELECT v.NOMBRE, 1 AS NOMBRE FROM VENTAS v", ["NOMBRE", "NOMBRE_2"]),
    ):
        with consultas._running(tablas, sql, None, None) as hecho:
            assert hecho.schema.names == nombres, (sql, hecho.schema.names)


def test_lo_que_se_quita_no_se_vuelve_a_sugerir(tmp: Path, chico: Path, grande: Path) -> None:
    import seccion_limpieza as sl

    q = crear_qvd(tmp / "F.qvd", {"A": ("ASCII", ["  Ana", "Luis "]), "B": ("ASCII", [" Eva", "Juan  Ríos "]), "PAIS": ("ASCII", ["AR", "AR"])})
    w = ventana(tmp / "s", q)
    p, it = abrir_limpieza(w), w.items[0]
    estado = lambda campo: p.table.item(p.row_of(campo), sl.STATE).text()  # noqa: E731
    p.select(p.row_of("A"))
    assert estado("A") == "Sugerido" and p.lbl_hint.text().startswith("Todavía no se aplica.")
    p.btn_apply.click()
    assert it.clean_specs == {"A": ("extremos",)} and estado("A") == "Listo"
    p.step_cards["extremos"].remove.click()
    assert not it.clean_specs and estado("A") == "Original" and not p.btn_apply.isVisibleTo(p), estado("A")
    w._set_fields_view(gui.FILTER_VIEW)
    w._set_fields_view(gui.CLEAN_VIEW)
    assert estado("A") == "Original", "la decisión se recuerda"
    p.add_action("extremos")
    assert it.clean_specs == {"A": ("extremos",)}, "igual se puede agregar"
    for campo in ("B", "PAIS"):
        p.select(p.row_of(campo))
        p.btn_dismiss.click()
        assert estado(campo) == "Original" and not p.btn_dismiss.isVisibleTo(p), campo
    assert w.btn_review_clean.text() == "Revisar sugerencias…" and set(it.clean_specs) == {"A"}, (w.btn_review_clean.text(), it.clean_specs)


def test_filtro_incompleto_se_explica(tmp: Path, chico: Path, grande: Path) -> None:
    """Una condición sin terminar se dice en la lista y abajo, y no figura como listo para convertir."""
    w = ventana(tmp / "s", _ventas_repetidas(tmp / "VENTAS.qvd"))
    p = abrir_limpieza(w)
    nota = lambda: p.columns_box.itemAt(p.columns_box.count() - 1).widget()  # noqa: E731
    p.table.selectAll()
    app.processEvents()
    assert nota().text() == "y 1 más", "5 campos elegidos: se ven 4"
    w._set_fields_view(gui.FILTER_VIEW)
    assert "listo para convertir" in w.lbl_stage.text()
    w.btn_add_condition.click()
    app.processEvents()
    ayuda = w.tbl_files.item(0, 1).toolTip()
    assert "Filtro incompleto" in [t for t, _c in gui.file_marks(w.items[0])] and "Falta completar el filtro. Condición 1" in ayuda, ayuda
    assert w.lbl_stage.text() == "Falta completar el filtro de VENTAS.qvd.", w.lbl_stage.text()
    w.filter_panel.editor.txt_value.setText("10")
    app.processEvents()
    assert "listo para convertir" in w.lbl_stage.text() and "Falta" not in w.tbl_files.item(0, 1).toolTip(), w.lbl_stage.text()


def test_calidad_cuit(tmp: Path, chico: Path, grande: Path) -> None:
    """El CUIT se comprueba escrito de cualquier forma, y la regla se sugiere si el campo parece tener uno."""
    import calidad

    def cuit(n: int, forma: str = "{}-{}-{}") -> str:
        base = f"30{n:08d}"
        return forma.format(base[:2], base[2:], calidad.cuit_digit(base))

    buenos = [n for n in range(10_000_000, 10_001_200) if calidad.cuit_digit(f"30{n:08d}") is not None]
    formas = ["{}-{}-{}", "{}-{}/{}", "{}{}/{}", "{}{}{}", " {}.{}.{} ", "CUIT {} {} {}"]
    textos = [cuit(n, formas[i % 6]) for i, n in enumerate(buenos)]
    assert all(calidad.cuit_problem(t) == "" for t in textos) and calidad.cuit_digit("3012345678") == 1
    malos = {
        "30-12345678-9": "El dígito verificador es 9, y tendría que ser 1", "30-1234567-1": "Tiene 10 dígitos, y tienen que ser 11",
        "sin dato": "No tiene ningún número", "00000000000": "Ningún CUIT empieza con esos 10 dígitos",
        "30-12345678-15": "Tiene 12 dígitos, y tienen que ser 11", "7": "Tiene 1 dígito, y tienen que ser 11",
    }
    assert {t: calidad.cuit_problem(t) for t in malos} == malos
    todos = [*textos, *malos, "", None]
    n = len(todos)
    numeros = [float(cuit(x, "{}{}{}")) for x in buenos] + [30123456789.0, 301234567.0, -30123456781.0, 0, 7, 30123456781.0, None, None]
    q = crear_qvd(tmp / "P.qvd", {
        "CLAVE": ("ASCII", todos), "CUIT": ("ASCII", [t if i else None for i, t in enumerate(todos)]), "NUM": ("FIX", numeros), "DECIMAL": ("REAL", [*numeros[:-1], 30123456781.5]),
        "TIENE_CUIT": ("ASCII", ["SI" if i % 2 else "NO" for i in range(n)]), "ORDEN": ("FIX", [float(10**10 + i) for i in range(n)]),
    })
    regla = lambda campo: calidad.Rule(campo, calidad.CUIT)
    rep = calidad.check_file(q, [regla("CLAVE"), regla("NUM"), regla("DECIMAL")])
    assert [r.failed for r in rep.results] == [6, 5, 6] and not any(r.problem for r in rep.results), [(r.failed, r.problem, r.examples) for r in rep.results]
    assert {v for v, _n in rep.results[0].examples} <= set(malos)
    for v, texto in malos.items():
        assert calidad.reason(regla("CLAVE"), v) == texto
    # Se sugiere por el nombre o por los valores; no en un campo de sí o no ni en un número cualquiera de 11 dígitos.
    sug = {r.field for r in calidad.suggest_rules(analisis.compute_field_stats(q)) if r.check == calidad.CUIT}
    assert sug == {"CLAVE", "CUIT", "NUM", "DECIMAL"}, sug
    assert calidad.from_dict(calidad.to_dict(regla("CUIT"))) == regla("CUIT") and "valor" not in calidad.to_dict(regla("CUIT"))
    # En la ventana: se elige sin escribir ningún valor, y cada fila dice qué tiene mal.
    w = ventana(tmp / "s", q)
    w.tbl_files.selectRow(0)
    w.items[0].load_kinds()
    w.items[0].rules = [regla("CLAVE")]
    w.tabs.setCurrentIndex(gui.EXPLORE)
    w._set_fields_view(gui.QUALITY_VIEW)
    panel = w.quality_panel
    assert not panel.editor.txt_value.isVisibleTo(panel.editor) and "CUIT" in panel.table.item(0, 2).text()
    w.btn_check.click()
    esperar(lambda: w._detect_worker is None and panel.rows_view.table.rowCount() == 6)
    ver = panel.rows_view.table
    col = [ver.horizontalHeaderItem(c).text() for c in range(ver.columnCount())].index("Motivo")
    assert ver.item(0, col).text() == "El dígito verificador es 9, y tendría que ser 1", ver.item(0, col).text()


def test_actualizacion_no_toca_lo_ajeno(tmp: Path, chico: Path, grande: Path) -> None:
    """Una carpeta de la persona al lado del programa sobrevive, y lo que quedó de otro intento no se instala."""
    act = gui.actualizacion
    app_dir, ajena = tmp / "ConversorQVD", tmp / "ConversorQVD.respaldo"
    for carpeta, nombre in ((app_dir, "ConversorQVD.exe"), (ajena, "presupuesto.xlsx")):
        carpeta.mkdir()
        (carpeta / nombre).write_text("viejo")
    nueva = act.prepare_update(zip_portable(tmp, "9.0.0"), tmp / "trabajo")
    (nueva / "_internal" / "resto.dll").write_text("de otro intento")
    nueva = act.prepare_update(zip_portable(tmp, "9.0.0"), tmp / "trabajo")
    assert not (nueva / "_internal" / "resto.dll").exists()
    act.launch_updater(app_dir, nueva, "9.0.0", 0x7FFFFFFC, tmp / "trabajo", relaunch=False).wait(60)
    r = json.loads(act.RESULT_FILE.read_text(encoding="utf-8-sig"))
    assert r["status"] == "ok" and (app_dir / "ConversorQVD.exe").read_text() == "exe 9.0.0", r
    assert (ajena / "presupuesto.xlsx").read_text() == "viejo"
    assert not [p for p in tmp.iterdir() if ".copia_" in p.name]
    act.check_writable(app_dir)
    assert not [p for p in (*tmp.iterdir(), *app_dir.iterdir()) if "prueba_escritura" in p.name]


def test_actualizacion_sin_la_api(tmp: Path, chico: Path, grande: Path) -> None:
    """Con la ficha publicada no se usa la API; sin ficha y con el límite agotado, ofrece la página."""
    import http.server
    import threading

    act, pedidos = gui.actualizacion, []
    zp = zip_portable(tmp, "9.0.0")
    ficha = act.make_sheet("9.0.0", zp, "- **Algo** nuevo")
    assert ficha["sha256"] == act.release_from_json({
        "tag_name": "v9.0.0", "assets": [{"name": zp.name, "browser_download_url": "x", "digest": "sha256:" + ficha["sha256"]}]}).sha256
    hay_ficha = [True]

    class Servidor(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            pass

        def do_HEAD(self) -> None:
            self.send_response(302)
            self.send_header("Location", "https://github.com/x/releases/tag/v9.0.0")
            self.end_headers()

        def do_GET(self) -> None:
            pedidos.append(self.path)
            if self.path == "/api":
                self.send_error(403)
            elif not hay_ficha[0]:
                self.send_error(404)
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(ficha).encode())

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Servidor)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url, antes = f"http://127.0.0.1:{srv.server_port}", (act.RELEASES_PAGE, act.RELEASES_API, act.DOWNLOADS)
    try:
        act.RELEASES_PAGE, act.RELEASES_API, act.DOWNLOADS = f"{url}/latest", f"{url}/api", f"{url}/d"
        info = act.fetch_latest()
        assert info.sha256 == ficha["sha256"] and info.size == zp.stat().st_size and info.asset_url == f"{url}/d/v9.0.0/{zp.name}", info
        assert "/api" not in pedidos and "Algo" in info.notes, pedidos
        hay_ficha[0] = False
        info = act.fetch_latest()
        assert info.version == "9.0.0" and not info.asset_url and "/api" in pedidos, info
        w = ventana(tmp)
        w._can_self_update = lambda: True
        ofrecido = []
        w._ask_update = lambda _o, i, puede: (ofrecido.append((i.version, puede)), "later")[1]
        w.check_for_updates()
        assert ofrecido == [("9.0.0", False)], ofrecido
        act.RELEASES_PAGE = f"{url}/latest?x"
        for mala in ({**ficha, "version": "8.0.0"}, {**ficha, "archivo": "otro.zip"}, {**ficha, "sha256": "x"}, {**ficha, "bytes": 0}, []):
            try:
                act.release_from_sheet("9.0.0", mala)
            except act.UpdateError:
                continue
            raise AssertionError(mala)
    finally:
        act.RELEASES_PAGE, act.RELEASES_API, act.DOWNLOADS = antes
        srv.shutdown()


def test_cancelar_gana_al_terminar(tmp: Path, chico: Path, grande: Path) -> None:
    from PyQt5.QtCore import QThread, QTimer, pyqtSignal

    class Obrero(QThread):
        listo = pyqtSignal(str)

        def run(self) -> None:
            pass

    w, obrero = ventana(tmp), Obrero()

    def las_dos() -> None:
        next(d for d in app.topLevelWidgets() if isinstance(d, gui.QProgressDialog) and d.isVisible()).canceled.emit()
        obrero.listo.emit("carpeta")

    obrero.cancel_event = gui.threading.Event()
    QTimer.singleShot(200, las_dos)
    assert w._run_with_progress(w, obrero, "x", obrero.listo) is None and obrero.cancel_event.is_set()


def test_error_inesperado_no_deja_ocupada(tmp: Path, chico: Path, grande: Path) -> None:
    """Un error fuera de la conversión de un archivo termina el lote, se cuenta en Resultados y se puede seguir."""
    import shutil

    otro = tmp / "otro.qvd"
    shutil.copy(chico, otro)
    original = gui.BatchWorker._tag
    for formato in ("parquet", "duckdb"):
        w = ventana(tmp / formato, chico, otro)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData(formato))

        def roto(self, idx: int):
            if idx == 1:
                raise RuntimeError("inventado")
            return original(self, idx)

        gui.BatchWorker._tag = roto
        try:
            convertir(w)
        finally:
            gui.BatchWorker._tag = original
        assert not w._is_busy() and len(w.results) == 2 and w.results[1]["status"] == "ERROR", (formato, w.results)
        assert w.lbl_header_badge.text() == "Con errores", formato
        convertir(w)
        assert [r["status"] for r in w.results] == ["OK", "OK"], (formato, w.results)
        assert w.close()


def test_cancelados_en_resultados(tmp: Path, chico: Path, grande: Path) -> None:
    import shutil

    otros = [Path(shutil.copy(grande, tmp / f"{n}.qvd")) for n in "abc"]
    for formato in ("parquet", "duckdb"):
        w = ventana(tmp / formato, *otros)
        w.cmb_format.setCurrentIndex(w.cmb_format.findData(formato))
        w.start_batch(inspect_only=False)
        esperar(lambda: w._batch_task is not None)
        w._cancel_batch()
        esperar(lambda: w._worker is None)
        assert [r["status"] for r in w.results] == ["CANCELLED"] * 3 and w.tbl_batch.rowCount() == 3, (formato, w.results)
        assert w.cmb_result_file.count() == 3 and w.lbl_header_badge.text() == "Cancelado"


def test_botones_en_castellano(tmp: Path, chico: Path, grande: Path) -> None:
    caja = QMessageBox(QMessageBox.Question, "x", "y", QMessageBox.Yes | QMessageBox.No | QMessageBox.Ok | QMessageBox.Cancel)
    caja.setDetailedText("z")
    textos = {b.text() for b in caja.buttons()}
    assert textos == {"Sí", "No", "Aceptar", "Cancelar", "Ver detalles…"}, textos
    from PyQt5.QtWidgets import QDialogButtonBox, QInputDialog

    pedir = QInputDialog()
    pedir.setLabelText("x")
    pedir.show()
    assert {b.text() for b in pedir.findChild(QDialogButtonBox).buttons()} == {"Aceptar", "Cancelar"}
    pedir.close()


def test_agregar_muchos_archivos(tmp: Path, chico: Path, grande: Path) -> None:
    """El tiempo de la tabla no crece con el cuadrado de la cantidad de archivos."""
    base = crear_qvd(tmp / "base.qvd", {"N": ("FIX", [1, 2])}).read_bytes()
    carpeta = tmp / "muchos"
    carpeta.mkdir()
    for i in range(300):
        (carpeta / f"archivo_{i}.qvd").write_bytes(base)
    w = ventana(tmp / "s")
    t0 = time.perf_counter()
    w._add_input_paths([str(carpeta)])
    tardo = time.perf_counter() - t0
    assert len(w.items) == 300 and w.files_page.table.rowCount() == 300 and tardo < 3, tardo
    ancho = w.files_page.table.columnWidth(0)
    assert ancho >= w.files_page.table.sizeHintForColumn(0), "las columnas se siguen ajustando al texto"


def test_formatos_descartados_por_la_muestra(tmp: Path, chico: Path, grande: Path) -> None:
    """Probar solo los formatos que pasan la muestra da las mismas recomendaciones que probar todos."""
    n = 30_000
    casi = lambda bueno, malo: [bueno(i) for i in range(n - 1)] + [malo]
    datos = {
        "ENTERO": [str(i * 7) for i in range(n)], "LARGO": [str(20_000_000_000 + i) for i in range(n)], "CASI_ENTERO": casi(str, "12,5"),
        "CERO_TARDE": casi(lambda i: str(i + 1), "007"), "DECIMAL": [f"{i},{i % 90 + 10}" for i in range(n)],
        "FECHA": [f"{i % 28 + 1:02}/{i % 12 + 1:02}/{1900 + i % 120}" for i in range(n)], "CASI_FECHA": casi(lambda i: f"2024-01-{i % 28 + 1:02}", "no"),
        "HORA": [f"2024-01-{i % 28 + 1:02} {i % 24:02}:{i % 60:02}:{i // 600:02}" for i in range(n)], "SI_NO": ["S", "N"] * (n // 2),
        "UNO_CERO": ["1", "0"] * (n // 2), "VACIOS": ["", "5"] * (n // 2), "TEXTO": [f"calle {i}" for i in range(n)], "MEZCLA": casi(lambda i: str(i % 2), "sí"),
    }
    q = crear_qvd(tmp / "tipos.qvd", {k: ("TXT", v) for k, v in datos.items()})
    original = cqvd._varchar_stats_sql
    recomendado = []
    try:
        for todos in (False, True):
            if todos:
                cqvd._varchar_stats_sql = lambda _f: original(cqvd._VARCHAR_TYPE_COUNTS)
            rep = cqvd.process_qvd_file(q, tmp / str(todos), "zstd", 128, False, False, True, False, 10, False)
            recomendado.append([(p["name"], p["null_count"], p["recommendation"], p["notes"]) for p in rep["profiles"]])
    finally:
        cqvd._varchar_stats_sql = original
    assert recomendado[0] == recomendado[1], recomendado
    tipos = {r[0]: r[2] for r in recomendado[0]}
    assert tipos["ENTERO"].startswith("INTEGER") and tipos["LARGO"].startswith("BIGINT") and tipos["CASI_ENTERO"].startswith("DOUBLE"), tipos
    assert "ceros" in tipos["CERO_TARDE"] and tipos["CASI_FECHA"].startswith("VARCHAR") and tipos["HORA"] == "TIMESTAMP", tipos


def test_gzip_en_paralelo(tmp: Path, chico: Path, grande: Path) -> None:
    """El .gz tiene un solo miembro, lo abren otros lectores y es igual con 1 o varios hilos."""
    import gzip

    datos = "".join(f"{i};texto ñandú {i * 7919 % 10007}\n" for i in range(140_000)).encode()
    vistos = set()
    for hilos in (1, 4):
        destino = tmp / f"{hilos}.gz"
        z = cqvd.escritores.ParallelGzipStream(destino, threads=hilos)
        for i in range(0, len(datos), 77_777):
            z.write(datos[i : i + 77_777])
        z.close()
        crudo = destino.read_bytes()
        d = zlib.decompressobj(31)
        assert d.decompress(crudo) == datos and d.eof and not d.unused_data and gzip.decompress(crudo) == datos
        with gui.escritores.pa.CompressedInputStream(str(destino), "gzip") as fp:
            assert fp.read() == datos
        vistos.add(crudo)
    assert len(vistos) == 1
    cqvd.escritores.ParallelGzipStream(tmp / "vacio.gz").close()
    assert gzip.decompress((tmp / "vacio.gz").read_bytes()) == b""


def test_temporales_propios(tmp: Path, chico: Path, grande: Path) -> None:
    """Convertir no toca archivos ajenos terminados en .tmp o .parcial, y limpia los de un proceso propio que se cortó."""
    import subprocess

    esc = cqvd.escritores
    salida = tmp / "chico.parquet"
    ajenos = [tmp / "chico.parquet.tmp", tmp / "chico.parquet.parcial", tmp / "chico.parquet.constancia.json.tmp", tmp / "r.html.parcial",
              tmp / f"chico.parquet.{esc._MACHINE}-4-1.tmp", tmp / "chico.parquet.00000000-999999-1.tmp"]  # el 4 es System: está abierto
    for p in ajenos:
        p.write_text("ajeno")
    terminado = subprocess.Popen([sys.executable, "-c", ""])
    terminado.wait()
    cortado = tmp / f"chico.parquet.{esc._MACHINE}-{terminado.pid}-1.tmp"
    cortado.write_text("x")
    del terminado
    rep = cqvd.process_qvd_file(chico, tmp, "zstd", 128, False, False, False, True, 10, False, save_receipt=True)
    with esc.saving(tmp / "r.html") as fp:
        fp.write("x")
    assert rep["status"] == "OK" and salida.exists() and not cortado.exists()
    assert all(p.read_text() == "ajeno" for p in ajenos)
    assert esc.temp_path(salida, ".tmp") != esc.temp_path(salida, ".tmp")
    assert {p.name for p in tmp.iterdir() if p.suffix in (".tmp", ".parcial")} == {p.name for p in ajenos}


def test_lotes_con_textos_enormes(tmp: Path, chico: Path, grande: Path) -> None:
    """Con textos de 100 KB, cada lote queda cerca del objetivo y no en 5.000 filas."""
    q = crear_qvd(tmp / "largos.qvd", {"T": ("TXT", ["x" * 100_000, "y" * 100_000] * 1000)})
    with cqvd.QvdReader(q) as reader:
        filas_lote = cqvd.choose_chunk_rows(reader.columns, 32)
        assert 200 < filas_lote < 400, filas_lote
        assert sum(b.num_rows for b in reader.batches(chunk_rows=filas_lote)) == 2000
    rep = cqvd.process_qvd_file(q, tmp, "zstd", 32, False, False, False, True, 10, False)
    assert rep["status"] == "OK" and not rep["verification"]["mismatches"]


def test_leer_sin_congelar(tmp: Path, chico: Path, grande: Path) -> None:
    """Con un disco lento se ve un aviso con Cancelar, la ventana sigue respondiendo y el resultado es el mismo."""
    from PyQt5.QtCore import QTimer

    original, latidos, avisos = cqvd.parse_qvd_header, [], []

    def lento(p):
        time.sleep(0.5)
        return original(p)

    w = ventana(tmp / "s")
    reloj = QTimer()
    reloj.timeout.connect(lambda: latidos.append(1))
    reloj.start(20)
    mirar = QTimer()
    visibles = lambda: [d for d in app.topLevelWidgets() if isinstance(d, gui.QProgressDialog) and d.isVisible()]
    mirar.timeout.connect(lambda: avisos.extend(visibles()))
    mirar.start(50)
    cqvd.parse_qvd_header = lento
    try:
        w._add_input_paths([str(chico), str(grande)])
        assert len(w.items) == 2 and len(latidos) > 10 and avisos and not visibles(), (len(w.items), len(latidos))
        assert w.tbl_files.rowCount() == 2
        # Cancelar: vuelve enseguida y no agrega nada.
        w._clear_all_files()
        QTimer.singleShot(300, lambda: visibles()[0].canceled.emit())
        t0 = time.perf_counter()
        w._add_input_paths([str(chico), str(grande)])
        assert not w.items and time.perf_counter() - t0 < 0.9
        # Al volver a la ventana se mira en otro hilo, y lo que cambió se lee.
        w._add_input_paths([str(chico)])
        w.items[0].stamp = (1, 1)
        w._check_disk()
        esperar(lambda: w.items[0].stamp != (1, 1))
    finally:
        cqvd.parse_qvd_header = original
        reloj.stop()
        mirar.stop()


def test_no_perder_lo_preparado(tmp: Path, chico: Path, grande: Path) -> None:
    """Cerrar o abrir una receta pregunta si hay algo preparado que no está guardado."""
    w = ventana(tmp, chico)
    preguntas, seguir = [], [False]
    w._ask_loss = lambda texto, perdido, boton: (preguntas.append((boton, perdido)), seguir[0])[1]
    w._warn_on_close = True
    it = w.items[0]
    w._save_recipe(tmp / "vacia")
    nombre = it.header.fields[0].name
    it.excluded = {nombre}
    w._open_recipe(tmp / "vacia.receta.json")
    assert [p[0] for p in preguntas] == ["Abrir receta"] and it.excluded == {nombre}, preguntas
    assert not w.close() and preguntas[-1][0] == "Cerrar" and w.isVisible() == w.isVisible()
    # Guardado en una receta, ya no se pierde.
    w._save_recipe(tmp / "llena")
    cuantas = len(preguntas)
    w._open_recipe(tmp / "llena.receta.json")
    assert it.excluded == {nombre} and len(preguntas) == cuantas
    it.renames = {it.header.fields[1].name: "OTRO"}
    assert not w.close() and len(preguntas) == cuantas + 1
    seguir[0] = True
    w._open_recipe(tmp / "llena.receta.json")
    assert not it.renames and w.close(), "aceptó perderlo, y lo que queda está en la receta"
    assert len(preguntas) == cuantas + 2


def _dato_secreto(tmp: Path, **opciones) -> tuple[dict, str, str]:
    """Convierte con un filtro, una limpieza y un perfil que llevan SECRETO; devuelve el resultado, el reporte y la constancia."""
    q = tmp / "s.qvd"
    if not q.exists():
        crear_qvd(q, {"NOMBRE": ("TXT", ["SECRETO", "SECRETO", "otro"]), "N": ("FIX", [1, 2, 3]), "RARO": ("TXT", ["SECRETO", None, "x"])})
    regla = filtros.RowFilter((filtros.Condition("NOMBRE", "eq", "SECRETO"),), "all", "")
    out = tmp / "s"
    rep = cqvd.process_qvd_file(
        q, out, "zstd", 128, False, False, False, False, 10, True, row_filter=regla,
        clean_html_cols={"RARO": ("completar=SECRETO",)}, save_receipt=True, **opciones)
    if rep["status"] == "SKIPPED":
        return rep, "", ""
    assert rep["status"] == "OK", rep
    return rep, (out / "s_filtrado.report.json").read_text(encoding="utf-8"), Path(rep["receipt_path"]).read_text(encoding="utf-8")


def test_archivos_sin_valores(tmp: Path, chico: Path, grande: Path) -> None:
    """El reporte y la constancia no llevan valores, la constancia igual nota un filtro distinto, y se pueden incluir."""
    rep, reporte, constancia = _dato_secreto(tmp)
    assert "SECRETO" not in reporte and "SECRETO" not in constancia, (reporte, constancia)
    assert "NOMBRE" in reporte and "(oculto)" in reporte and "(valor oculto)" in constancia
    assert "SECRETO" in json.dumps(rep["row_filter"]) and "SECRETO" in json.dumps(rep["profiles"]), "Resultados los sigue mostrando"
    pedido = json.loads(constancia)["pedido"]
    assert pedido["filtro"].keys() == {"sal", "huella"}
    assert _dato_secreto(tmp, only_changed=True)[0]["status"] == "SKIPPED", "el mismo pedido no se repite"
    con = gui.constancia
    igual = {"filtro": ["A", "x"], "formato": "csv"}
    for guardado in (json.loads(json.dumps(igual)), con.sealed(igual)):
        assert con.same_request(guardado, igual)
        assert not con.same_request(guardado, {**igual, "filtro": ["A", "y"]}) and not con.same_request(guardado, {**igual, "filtro": None})
    assert not con.same_request(con.sealed({**igual, "filtro": None}), igual) and con.sealed(igual) != con.sealed(igual)
    _rep, reporte, constancia = _dato_secreto(tmp, include_values=True)
    assert "SECRETO" in reporte and "SECRETO" in constancia


def test_registro_sin_valores(tmp: Path, chico: Path, grande: Path) -> None:
    """--log no lleva valores de los datos, tampoco los de una consulta o de las reglas; la consola sí."""
    q = crear_qvd(tmp / "s.qvd", {"NOMBRE": ("TXT", ["SECRETO", "otro"]), "N": ("FIX", [1, 2])})
    casos = (
        [str(q), "-o", str(tmp / "a"), "--filter", "NOMBRE = SECRETO", "--clean", "NOMBRE=completar=SECRETO"],
        [str(q), "--query", "SELECT NOMBRE, N FROM s"],
        [str(q), "--query", "SELECT CAST(NOMBRE AS INTEGER) FROM s"],
        [str(q), "--query", "SELECT N FROM s", "--filter", "NOMBRE = SECRETO"],
    )
    assert gui.registro.hide_values("x: vacíos con «A» + atípicos vacíos (entre 1 y 5)") == "x: vacíos con (oculto) + atípicos vacíos (oculto)"
    for i, args in enumerate(casos):
        for extra in ([], ["--include-values"]):
            log, consola = tmp / f"{i}{len(extra)}.log", io.StringIO()
            with contextlib.redirect_stdout(consola), contextlib.redirect_stderr(consola):
                cqvd.main([*args, "--log", str(log), *extra])
            texto = log.read_text(encoding="utf-8")
            assert "SECRETO" in consola.getvalue(), (i, consola.getvalue())
            assert ("SECRETO" in texto) == bool(extra), (i, extra, texto)
            assert "Código de salida" in texto and ("s (2 filas)" in texto or "s.qvd" in texto), texto


def test_cabeceras_raras(tmp: Path, chico: Path, grande: Path) -> None:
    """Nombres repetidos, bytes de más y XML con entidades."""
    q = crear_qvd(tmp / "r.qvd", {"AA": ("FIX", [1, 2, 3]), "BB": ("FIX", [4, 5, 6]), "AA_2": ("TXT", ["x", "y", "z"])})
    datos = q.read_bytes().replace(b"<FieldName>BB<", b"<FieldName>AA<")
    q.write_bytes(datos)
    hdr = cqvd.parse_qvd_header(q)
    assert [f.name for f in hdr.fields] == ["AA", "AA_3", "AA_2"] and "AA_3 (antes AA)" in hdr.notices[0], hdr
    for fmt in ("parquet", "csv"):
        rep = cqvd.process_qvd_file(q, tmp, "zstd", 128, False, False, False, False, 10, False, output_format=fmt, verify_full=True)
        assert rep["status"] == "OK" and rep["header_notices"] == list(hdr.notices), rep
    assert cqvd.pq.read_table(tmp / "r.parquet").to_pydict() == {"AA": [1, 2, 3], "AA_3": [4, 5, 6], "AA_2": ["x", "y", "z"]}
    w = ventana(tmp / "w", q)
    convertir(w)
    assert w.results[0]["status"] == "OK" and "mismo nombre" in w.lbl_result_msg.text() and gui._has_warning(w.results[0])
    # Filas que la cabecera no cuenta.
    sobra = tmp / "sobra.qvd"
    sobra.write_bytes(chico.read_bytes() + b"\0" * 12)
    aviso = cqvd.parse_qvd_header(sobra).notices
    assert len(aviso) == 1 and "12 bytes" in aviso[0] and "2 filas" in aviso[0], aviso
    assert not cqvd.parse_qvd_header(chico).notices
    assert ("Aviso", aviso[0]) in gui.analisis.technical_info(sobra).general
    # Entidades: se rechaza antes de expandirlas. Nombrar DOCTYPE en un comentario no molesta.
    bomba = b'<!DOCTYPE q [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
    mala, buena = tmp / "mala.qvd", tmp / "buena.qvd"
    mala.write_bytes(datos.replace(b"?><Qvd", b"?>" + bomba + b"<Qvd", 1))
    buena.write_bytes(datos.replace(b"?><Qvd", b"?><!-- <!DOCTYPE x> --><Qvd", 1))
    assert cqvd.parse_qvd_header(buena).no_of_records == 3
    for leer in (cqvd.parse_qvd_header, gui.analisis.technical_info):
        try:
            leer(mala)
        except cqvd.QvdCorruptError as exc:
            assert "entidades" in str(exc)
        else:
            raise AssertionError("tenía que rechazarlo")


def test_vacio_no_es_nulo_en_la_muestra(tmp: Path, chico: Path, grande: Path) -> None:
    """La verificación por muestra nota si un nulo quedó como texto vacío, o al revés."""
    q = crear_qvd(tmp / "v.qvd", {"A": ("TXT", ["", None, "x;\"y"]), "B": ("FIX", [1, 2, 3])})
    una = crear_qvd(tmp / "u.qvd", {"A": ("TXT", ["", None, "x"])})
    for comillas in ("needed", "all_valid"):
        for archivo in (q, una):
            rep = cqvd.process_qvd_file(archivo, tmp, "zstd", 128, False, False, False, False, 10, False, output_format="csv",
                                        csv_quoting=comillas, verify_full=True)
            assert rep["status"] == "OK", rep["verification"]
    bien = (tmp / "v.csv").read_bytes()
    for antes, despues in ((b'\n"";', b"\n;"), (b"\n;", b'\n"";')):
        mal = bien.replace(antes, despues, 1)
        assert mal != bien
        (tmp / "v.csv").write_bytes(mal)
        with cqvd.QvdReader(q) as r:
            v = cqvd.verify_csv_vs_qvd(r.header, r.mm, r.columns, tmp / "v.csv", ";", "none", "")
        assert v["mismatches"] == 1, (antes, v)
    assert cqvd._quoted_cells('"a;""b";;"";x\r\n', ";") == [True, False, True, False]


def leer_xlsx(ruta: Path) -> list[list]:
    """Las filas de la hoja, leídas con el XML completo y sin usar `excel.py`: (tipo, contenido, estilo) o None."""
    import xml.etree.ElementTree as ET
    import zipfile

    with zipfile.ZipFile(ruta) as z:
        assert z.testzip() is None
        for nombre in z.namelist():
            ET.fromstring(z.read(nombre))
        assert all(i.extract_version == 20 for i in z.infolist()), "Excel ofrece reparar los libros en ZIP64"
        hoja = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    filas = []
    for i, fila in enumerate(hoja.iter(f"{ns}row"), 1):
        assert fila.get("r") == str(i), (i, fila.attrib)
        celdas = {}
        for c in fila:
            letra = c.get("r").rstrip("0123456789")
            assert c.get("r") == f"{letra}{i}", c.attrib
            texto = c.findtext(f"{ns}is/{ns}t") if c.get("t") == "inlineStr" else c.findtext(f"{ns}v")
            celdas[letra] = (c.get("t", "n"), texto, int(c.get("s", 0)))
        filas.append(celdas)
    return filas


def test_excel_valores(tmp: Path, chico: Path, grande: Path) -> None:
    """Cada tipo llega como corresponde, y lo que Excel no admite queda como texto o vacío y se avisa."""
    import datetime as dt
    from decimal import Decimal

    import excel

    pa = cqvd.pa
    t = pa.table({
        "E": pa.array([1, None, -999_999_999_999_999, 10**15, 20_123_456_789]),
        "F": [1.5, float("nan"), -0.1, 1e300, None],
        "T": ["=1+1", "", "ñ😀 <b>&amp;</b>\r\nx\ty", "_x0041_ \x01", None],
        "C": ["007", "  a  ", "'x", "1/2", "TRUE"],
        "D": pa.array([dt.date(2024, 2, 29), dt.date(1900, 2, 28), dt.date(1900, 3, 1), None, dt.date(9999, 12, 31)]),
        "H": pa.array([dt.datetime(2024, 1, 1, 18), dt.datetime(2024, 1, 1, 23, 59, 59, 999000), dt.datetime(1850, 1, 1, 1), None,
                       dt.datetime(2000, 1, 1, 0, 0, 1)], pa.timestamp("us")),
        "B": [True, False, None, True, False],
        "HORA": pa.array([dt.time(12, 30), None, dt.time(0, 0), dt.time(6, 0), None], pa.time64("us")),
        "DEC": pa.array([Decimal("12.50"), None, Decimal("-0.01"), Decimal("123456789012345.67"), Decimal("1.00")], pa.decimal128(20, 2)),
        "a & <b>": ["a\nb", "c", "d", "e", "f"],
        "N": pa.nulls(5),
    })
    w = cqvd.open_writer(tmp / "v.xlsx", t.schema, "xlsx", zip_threads=4)
    for lote in t.to_batches(max_chunksize=2):
        w.write_batch(lote)
    w.close()
    assert w.changes == {"numeros_largos": {"E": 1, "DEC": 1}, "fechas_antiguas": {"D": 1, "H": 1}, "no_numericos": {"F": 1}}, w.changes
    titulos, *f = leer_xlsx(tmp / "v.xlsx")
    assert [v[1] for v in titulos.values()] == t.schema.names and {v[2] for v in titulos.values()} == {1}, titulos
    columna = lambda letra: [x.get(letra) and x[letra][:2] for x in f]  # noqa: E731
    assert columna("A") == [("n", "1"), None, ("n", "-999999999999999"), ("inlineStr", "1000000000000000"), ("n", "20123456789")]
    assert columna("B") == [("n", "1.5"), None, ("n", "-0.1"), ("n", "1e+300"), None], columna("B")
    assert columna("C") == [("inlineStr", x) for x in ("=1+1", "", "ñ😀 <b>&amp;</b>\r\nx\ty", "_x005F_x0041_ _x0001_")] + [None], columna("C")
    assert [x[1] for x in columna("D")] == ["007", "  a  ", "'x", "1/2", "TRUE"]
    assert columna("E") == [("n", "45351"), ("inlineStr", "1900-02-28"), ("n", "61"), None, ("n", "2958465")], columna("E")
    horas = columna("F")
    assert horas[0] == ("n", "45292.75") and horas[2] == ("inlineStr", "1850-01-01 01:00:00") and horas[3] is None, horas
    assert columna("G") == [("b", "1"), ("b", "0"), None, ("b", "1"), ("b", "0")]
    assert [x and float(x[1]) for x in columna("H")] == [12.5 / 24, None, 0.0, 0.25, None]
    assert columna("I")[3] == ("inlineStr", "123456789012345.67") and float(columna("I")[0][1]) == 12.5
    assert all("K" not in x for x in f)
    # El control de la muestra distingue lo que se parece.
    _n, filas = excel.read_rows(tmp / "v.xlsx", list(range(6)))
    celda = lambda i, c: excel.parse_row(filas[i], 11)[c]  # noqa: E731
    for i, c, bien, mal in ((1, 0, 1, 2), (1, 0, 1, "1"), (4, 0, 10**15, 10**15 + 1), (2, 2, "", None), (2, 0, None, ""), (1, 3, "007", 7),
                            (1, 4, dt.date(2024, 2, 29), dt.date(2024, 3, 1)), (1, 4, dt.date(2024, 2, 29), dt.datetime(2024, 2, 29)),
                            (2, 5, dt.datetime(2024, 1, 1, 23, 59, 59, 999000), dt.datetime(2024, 1, 2)), (1, 6, True, 1),
                            (4, 2, "_x0041_ \x01", "A \x01"), (1, 1, 1.5, 1.6)):
        assert excel.cell_matches(bien, celda(i, c)) and not excel.cell_matches(mal, celda(i, c)), (i, c, bien, mal, celda(i, c))
    assert [excel.column_letters(i) for i in (0, 25, 26, 701, 702, 16_383)] == ["A", "Z", "AA", "ZZ", "AAA", "XFD"]


def test_excel_desde_el_qvd(tmp: Path, chico: Path, grande: Path) -> None:
    """Conversión completa: filtro, limpieza, marcas, constancia, tamaño estimado y los dos niveles de verificación."""
    import analisis
    import filtros

    n = 30_000
    q = crear_qvd(tmp / "g.qvd", {"ID": ("FIX", list(range(n))), "T": ("TXT", [f"<b>x{i % 50}</b>" for i in range(n)]),
                                  "D": ("DATE", [45_000 + i % 90 for i in range(n)]), "H": ("TIMESTAMP", [45_000.123456 + i % 7 for i in range(n)])})
    for origen in (q, raro(tmp), chico):
        for completa in (False, True):
            r = procesar(origen, tmp / "o", "xlsx", verify_full=completa)
            total = cqvd.parse_qvd_header(origen).no_of_records
            assert r["status"] == "OK" and r["verification"]["checked_rows"] == (total if completa or total <= 2000 else 1000), r["verification"]
            assert len(leer_xlsx(tmp / "o" / f"{origen.stem}.xlsx")) == total + 1
    assert procesar(raro(tmp), tmp / "o", "xlsx")["excel_changes"] == {"no_numericos": {"F": 1}, "fechas_antiguas": {"H": 1}}
    regla = filtros.RowFilter((filtros.Condition("ID", "ge", "29990"),))
    r = procesar(q, tmp / "f", "xlsx", row_filter=regla, clean_html_cols=["T"], export_cols=["ID"], verify_full=True, only_changed=True)
    filas = leer_xlsx(Path(r["output_path"]))
    assert r["status"] == "OK" and len(filas) == 11, r
    assert [c[1] for c in filas[0].values()] == ["ID", "T_LIMPIO"] and filas[1]["A"][1] == "29990" and filas[1]["B"][1] == "x40", filas[:2]
    assert {p["name"]: p["parquet_type"] for p in r["profiles"]} and r["receipt_path"].endswith("xlsx.constancia.json")
    assert procesar(q, tmp / "f", "xlsx", row_filter=regla, clean_html_cols=["T"], export_cols=["ID"], verify_full=True, only_changed=True)["status"] == "SKIPPED"
    real, estimado = (tmp / "o" / "g.xlsx").stat().st_size, analisis.estimate_output_size(q, "xlsx")
    assert 0.5 < estimado / real < 2, (estimado, real)
    try:
        analisis.estimate_output_size(q, "ods")
    except ValueError:
        pass
    else:
        raise AssertionError("un formato desconocido no se trata como CSV")


def test_excel_detecta_diferencias(tmp: Path, chico: Path, grande: Path) -> None:
    """Un valor cambiado en el libro hace fallar la verificación, con la fila y el campo; una fila de menos, también."""
    import excel

    n, fila = 30_000, 12_345
    q = crear_qvd(tmp / "g.qvd", {"ID": ("FIX", list(range(n))), "T": ("TXT", ["a<b", "c&d"] * (n // 2))})
    original, dibujar = excel.ExcelWriter._render, excel.render

    def con_error(pieza, primera):
        datos, cambios = original(pieza, primera)
        return memoryview(bytes(datos).replace(f"<v>{fila}</v>".encode(), b"<v>7</v>")), cambios

    def con_menos(pieza, primera):
        datos, cambios = original(pieza, primera)
        return memoryview(bytes(datos).replace(bytes(dibujar(pieza.slice(3, 1), primera + 3, {})), b"")), cambios

    try:
        excel.ExcelWriter._render = staticmethod(con_error)
        assert procesar(q, tmp / "a", "xlsx")["status"] == "OK", "esa fila no está en la muestra"
        r = procesar(q, tmp / "a", "xlsx", verify_full=True)
        assert r["status"] == "VERIFY_FAIL" and r["verification"]["mismatches"] == 1 and r["verification"]["checked_rows"] == n, r["verification"]
        assert r["verification"]["details"] == [f"Fila {fila}, col 'ID': QVD='{fila}' vs Excel='7'"], r["verification"]
        assert cqvd.DIFF_SUFFIX in r["output_path"]
        excel.ExcelWriter._render = staticmethod(con_menos)
        try:
            procesar(q, tmp / "b", "xlsx")
        except AssertionError as exc:
            assert "Cantidad de filas" in str(exc), exc
        else:
            raise RuntimeError("tenía que fallar")
    finally:
        excel.ExcelWriter._render = staticmethod(original)
    assert not list((tmp / "b").iterdir()), "no queda nada a medias"


def test_excel_limites(tmp: Path, chico: Path, grande: Path) -> None:
    """Lo que no entra se rechaza antes de escribir y no toca el libro anterior."""
    import excel
    import filtros

    assert excel.size_problem(1_048_575, 16_384) == "" and "1.048.576" in excel.size_problem(1_048_576, 1)
    q = crear_qvd(tmp / "l.qvd", {"ID": ("FIX", [1, 2, 3, 4]), "T": ("TXT", ["a", "b", "😀" * 16_383, "😀" * 16_384])})
    salida = tmp / "o" / "l.xlsx"
    salida.parent.mkdir()
    salida.write_bytes(b"anterior")

    def falla(texto: str, **extra) -> None:
        try:
            procesar(q, tmp / "o", "xlsx", output_stem="l", **extra)
        except cqvd.SelectionError as exc:
            assert texto in cqvd.describe_error(exc), exc
        else:
            raise AssertionError(f"tenía que fallar: {texto}")
        assert salida.read_bytes() == b"anterior" and [p.name for p in salida.parent.iterdir()] == ["l.xlsx"]

    falla("T hay un texto de 32.768 (fila 4 de la salida)")
    tres = filtros.RowFilter((filtros.Condition("ID", "lt", "4"),))
    with salida.open("r+b"):
        pass
    maximo, escribir = excel.MAX_ROWS, cqvd.open_writer
    try:
        excel.MAX_ROWS = 2
        cqvd.open_writer = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no tenía que empezar a escribir"))
        falla("admite 2 filas y hay 4")
        falla("admite 2 filas y hay 3", row_filter=tres)
        excel.MAX_ROWS, cqvd.open_writer = 3, escribir
        assert procesar(q, tmp / "o", "xlsx", output_stem="l", row_filter=tres, verify_full=True)["status"] == "OK"
        # Una consulta se sabe cuántas filas da recién al ejecutarla.
        import consultas
        try:
            consultas.export(consultas.make_tables([q]), "SELECT ID FROM l UNION ALL SELECT ID FROM l", tmp / "c.xlsx")
        except consultas.QueryError as exc:
            assert "admite 3 filas" in str(exc), exc
        else:
            raise AssertionError("no entra")
        assert not list(tmp.glob("c.xlsx*"))
    finally:
        excel.MAX_ROWS, cqvd.open_writer = maximo, escribir
    if os.name == "nt":  # Excel bloquea el libro que tiene abierto
        import ctypes

        abrir = ctypes.windll.kernel32.CreateFileW
        abrir.restype = ctypes.c_void_p
        manija = ctypes.c_void_p(abrir(str(salida), 0x80000000, 1, None, 3, 0, None))
        try:
            procesar(q, tmp / "o", "xlsx", output_stem="l", row_filter=tres)
        except cqvd.SelectionError as exc:
            assert "está en uso en Excel" in str(exc), exc
        else:
            raise AssertionError("estaba abierto")
        finally:
            ctypes.windll.kernel32.CloseHandle(manija)
    evento = __import__("threading").Event()
    avisar = lambda p: p["stage"] == "writing" and evento.set()  # noqa: E731
    r = procesar(chico, tmp / "x", "xlsx", cancel_event=evento, progress_callback=avisar)
    assert r["status"] == "CANCELLED" and not list((tmp / "x").iterdir()), r


def test_excel_en_pantalla(tmp: Path, chico: Path, grande: Path) -> None:
    """Procesados, originales y consulta; el plan dice qué no entra; receta, consola, diferencias y filas quitadas."""
    import comparador
    import consultas
    import excel

    w = ventana(tmp / "out", chico)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("xlsx"))
    w.tabs.setCurrentIndex(gui.CONVERT)
    assert w.btn_convert.text() == "Convertir a Excel" and w.convert_page.lbl_excel_info.isVisible()
    assert not w.convert_page.w_csv_opts.isVisible() and not w.convert_page.w_parquet_opts.isVisible()
    assert "1 archivo de Excel" in w.lbl_stage.text(), w.lbl_stage.text()
    tabla = w._original_tables()[0].name
    w.query_panel.set_sql(f"SELECT COUNT(*) AS N, DATE '1850-01-01' AS D FROM {tabla}")
    w._run_query(w.query_panel.editor.toPlainText())
    esperar(lambda: w._query_run is not None and not w._is_busy())
    w.convert_page.set_selected("files", "query")
    w.chk_receipt.setChecked(True)
    convertir(w)
    assert [r["status"] for r in w.results] == ["OK", "OK"], w.results
    filas = leer_xlsx(tmp / "out" / "consulta.xlsx")
    assert filas[1]["A"][1] == str(FILAS) and filas[1]["B"][1] == "1850-01-01", filas
    assert any("marzo de 1900" in x for x in w.results[1]["query_notices"]), w.results[1]
    assert "libro de Excel" in w.txt_log.toPlainText()
    # Receta y consola.
    receta = w._build_recipe("r")
    assert receta.output_format == "xlsx"
    import recetas
    recetas.save(receta, tmp / "r.receta.json")
    codigo, texto = cli("--recipe", tmp / "r.receta.json", "-o", tmp / "cli", "--verify-full")
    assert codigo == 0 and "[XLSX]" in texto and len(leer_xlsx(tmp / "cli" / f"{chico.stem}.xlsx")) == FILAS + 1, texto
    codigo, texto = cli(chico, "--query", f"SELECT 1 AS A FROM {tabla}", "-o", tmp / "cli" / "q.xlsx")
    assert codigo == 0 and len(leer_xlsx(tmp / "cli" / "q.xlsx")) == FILAS + 1, texto
    # Lo que no entra.
    otro = crear_qvd(tmp / "corto.qvd", {"A": ("FIX", [1, 2])})
    maximo = excel.MAX_ROWS
    try:
        excel.MAX_ROWS = 10
        w.convert_page.set_selected("files")
        w.tabs.setCurrentIndex(gui.CONVERT)
        w._refresh_plan()
        assert not w.btn_convert.isEnabled() and "admite 10 filas" in w._convert_problem()[0], w._convert_problem()
        w._add_input_paths([str(otro)])
        w.tabs.setCurrentIndex(gui.CONVERT)
        w._refresh_plan()
        plan = w.convert_page.tbl_plan
        notas = [plan.item(i, 4).text() for i in range(plan.rowCount())]
        assert w.btn_convert.isEnabled() and notas[0] == "No entra en Excel: pasa las 10 filas", notas
        assert "1 archivo de Excel" in w.lbl_stage.text(), w.lbl_stage.text()
        convertir(w)
        assert [r["status"] for r in w.results] == ["ERROR", "OK"] and "admite 10 filas" in w.results[0]["user_message"], w.results
    finally:
        excel.MAX_ROWS = maximo
    # Diferencias entre dos versiones.
    a = crear_qvd(tmp / "a.qvd", {"ID": ("FIX", [1, 2, 3]), "V": ("TXT", ["x", "y", "z"])})
    b = crear_qvd(tmp / "b.qvd", {"ID": ("FIX", [1, 2, 4]), "V": ("TXT", ["x", "=2", "n"])})
    res = comparador.compare(a, b, ["ID"])
    for enteras in (False, True):
        hecho = comparador.export(res, tmp / "dif.xlsx", enteras)
        assert len(leer_xlsx(tmp / "dif.xlsx")) == hecho.rows + 1 == 4, hecho
    try:
        consultas.export(consultas.make_tables([a]), "SELECT [1, 2] AS L", tmp / "l.xlsx")
    except consultas.QueryError as exc:
        assert "Excel no admite listas" in str(exc), exc
    else:
        raise AssertionError("no admite listas")


def test_zip_con_varios_archivos(tmp: Path, chico: Path, grande: Path) -> None:
    """El compresor escribe varios archivos en un ZIP, con ZIP64 y sin él."""
    import zipfile

    datos = {"a.txt": b"hola", "b/vacio": b"", "c.bin": os.urandom(1000) * 3000}
    for zip64 in (True, False):
        z = cqvd.ParallelZipStream(tmp / "z.zip", "a.txt", threads=3, zip64=zip64)
        for i, (nombre, contenido) in enumerate(datos.items()):
            if i:
                z.next_file(nombre)
            z.write(contenido)
        z.close()
        with zipfile.ZipFile(tmp / "z.zip") as leido:
            assert leido.testzip() is None and {n: leido.read(n) for n in leido.namelist()} == datos


def consola(*args, pantalla: bool = False) -> tuple[int, str]:
    """La línea de comandos en este mismo proceso. Con `pantalla`, como si la salida se viera."""
    from contextlib import redirect_stderr, redirect_stdout

    class Salida(io.StringIO):
        def isatty(self) -> bool:
            return pantalla

    todo = Salida()
    with redirect_stdout(todo), redirect_stderr(todo):
        codigo = cqvd.main([str(a) for a in args])
    return codigo, todo.getvalue()


def test_ctrl_c_en_la_consola(tmp: Path, chico: Path, grande: Path) -> None:
    """Se detiene con un mensaje breve y código 130, sin temporales, sin tocar lo anterior y sin seguir con el lote."""
    import signal

    import consultas
    import terminal

    otro = crear_qvd(tmp / "otro.qvd", {"A": ("FIX", list(range(50)))})
    veces = [0]
    original = cqvd.escritores.open_writer

    def con_ctrl_c(*a, **k):
        escritor = original(*a, **k)
        escribir = escritor.write_batch

        class Corta:
            def write_batch(self, lote):
                escribir(lote)
                veces[0] += 1
                signal.raise_signal(signal.SIGINT)
                time.sleep(0.01)

            def close(self):
                escritor.close()

            def abort(self):
                signal.raise_signal(signal.SIGINT)  # otro Ctrl+C no interrumpe la limpieza
                getattr(escritor, "abort", escritor.close)()

            def __getattr__(self, nombre):
                return getattr(escritor, nombre)

        return Corta()

    antes = signal.getsignal(signal.SIGINT)
    cqvd.open_writer = cqvd.escritores.open_writer = con_ctrl_c
    try:
        for nombre, salida, args in (
            ("csv", "chico.csv", ("--format", "csv", "-o", "DIR")), ("parquet", "chico.parquet", ("-o", "DIR")),
            ("xlsx", "chico.xlsx", ("--format", "xlsx", "-o", "DIR")),
            ("base", "b.duckdb", ("--format", "duckdb", "-o", "DIR/b.duckdb")),
            ("consulta", "c.csv", ("--query", "SELECT * FROM chico", "-o", "DIR/c.csv")),
            ("registro", "chico.csv", ("--format", "csv", "-o", "DIR", "--log", tmp / "r.log")),
        ):
            carpeta = tmp / nombre
            carpeta.mkdir()
            (carpeta / salida).write_bytes(b"anterior")
            veces[0] = 0
            codigo, texto = consola(chico, otro, *(str(a).replace("DIR", str(carpeta)) for a in args))
            assert codigo == 130 and "[CANCELADO] Se detuvo con Ctrl+C" in texto and "Traceback" not in texto, (nombre, codigo, texto)
            assert veces[0] == 1 and "RESUMEN" not in texto, (nombre, "siguió con el lote", texto)
            assert (carpeta / salida).read_bytes() == b"anterior" and len(list(carpeta.iterdir())) == 1, (nombre, list(carpeta.iterdir()))
        assert "Código de salida: 130" in (tmp / "r.log").read_text(encoding="utf-8")
    finally:
        cqvd.open_writer = cqvd.escritores.open_writer = original
    assert signal.getsignal(signal.SIGINT) is antes
    # DuckDB convierte el Ctrl+C en un error propio: tampoco se toma como un archivo que falló.
    perfil = cqvd.profile_parquet_types

    def interrumpido(*_a, **_k):
        try:
            signal.raise_signal(signal.SIGINT)
            time.sleep(0.01)
        except KeyboardInterrupt:
            raise RuntimeError("Query interrupted") from None

    cqvd.profile_parquet_types = interrumpido
    try:
        codigo, texto = consola(chico, otro, "-o", tmp / "perfil")
        assert codigo == 130 and "Falló" not in texto and not list((tmp / "perfil").iterdir()), texto
    finally:
        cqvd.profile_parquet_types = perfil
    assert consola(chico, "-o", tmp / "perfil")[0] == 0 and not terminal.stop.is_set(), "el pedido anterior no queda"
    assert consultas.terminal is terminal


def test_salida_en_uso(tmp: Path, chico: Path, grande: Path) -> None:
    """Si otro programa tiene tomada la salida, se avisa antes de escribir y se nombra a la salida, no al QVD."""
    import ctypes

    import consultas

    abrir = ctypes.windll.kernel32.CreateFileW
    abrir.restype = ctypes.c_void_p
    original = cqvd.open_writer
    cqvd.open_writer = cqvd.escritores.open_writer = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no tenía que empezar a escribir"))
    try:
        for fmt, compartir in (("csv", 3), ("parquet", 3), ("xlsx", 1), ("csv", 0)):  # 3: deja leer y escribir, pero no reemplazar
            salida = tmp / f"chico.{fmt}"
            salida.write_bytes(b"anterior")
            manija = ctypes.c_void_p(abrir(str(salida), 0x80000000, compartir, None, 3, 0, None))
            try:
                codigo, texto = consola(chico, "--format", fmt, "-o", tmp)
                assert codigo == 1 and f"No se puede reemplazar chico.{fmt}: está en uso en" in texto, texto
                assert "Convertido" not in texto and "No se puede leer" not in texto, texto
                try:
                    consultas.export(consultas.make_tables([chico]), "SELECT 1 AS A", salida)
                except consultas.QueryError as exc:
                    assert "está en uso en" in str(exc), exc
                else:
                    raise AssertionError("estaba en uso")
            finally:
                ctypes.windll.kernel32.CloseHandle(manija)
            assert salida.read_bytes() == b"anterior" and sorted(p.suffix for p in tmp.glob("chico.*tmp*")) == []
            salida.unlink()
    finally:
        cqvd.open_writer = cqvd.escritores.open_writer = original
    solo_lectura = tmp / "chico.csv"
    solo_lectura.write_bytes(b"x")
    solo_lectura.chmod(0o444)
    try:
        assert "de solo lectura" in consola(chico, "--format", "csv", "-o", tmp)[1]
    finally:
        solo_lectura.chmod(0o666)
    assert consola(chico, "--format", "csv", "-o", tmp)[0] == 0


def test_avance_en_la_consola(tmp: Path, chico: Path, grande: Path) -> None:
    """Se ve solo en una pantalla, calcula lo que falta y no ensucia los demás mensajes ni el registro."""
    import terminal

    n = 300_000
    q = crear_qvd(tmp / "g.qvd", {"ID": ("FIX", list(range(n)))})
    quieto, cada = terminal.QUIET_SECONDS, terminal.REFRESH_SECONDS
    terminal.QUIET_SECONDS = terminal.REFRESH_SECONDS = 0
    try:
        sin_pantalla = consola(q, "--format", "csv", "-o", tmp / "a", "--verify-full")[1]
        assert "\r" not in sin_pantalla and " %" not in sin_pantalla, sin_pantalla
        con_pantalla = consola(q, "--format", "csv", "-o", tmp / "a", "--verify-full", "--log", tmp / "r.log")[1]
        assert "\r" not in con_pantalla
        codigo, texto = consola(q, "--format", "csv", "-o", tmp / "a", "--verify-full", "--log", tmp / "r.log", pantalla=True)
        assert codigo == 0 and "300.000/300.000 filas) · 100 %" in texto and "Verificando todas las filas" in texto, texto
        # Lo que queda a la vista: cada renglón, desde su último retorno de carro.
        visto = [linea.rsplit("\r", 1)[-1] for linea in texto.split("\n")]
        assert any(x.startswith("Convertido en") for x in visto) and not any("Escribiendo CSV (lote" in x for x in visto), visto
        assert "\r" not in (tmp / "r.log").read_text(encoding="utf-8") and "(lote 1/" not in (tmp / "r.log").read_text(encoding="utf-8")
        for args in (("--format", "duckdb", "-o", tmp / "b.duckdb"), ("--query", "SELECT * FROM g", "-o", tmp / "q.csv")):
            codigo, texto = consola(q, *args, pantalla=True)
            assert codigo == 0 and "\rGuardando" in texto, texto
    finally:
        terminal.QUIET_SECONDS, terminal.REFRESH_SECONDS = quieto, cada
    assert "\r" not in consola(chico, "-o", tmp / "a", "--skip-profile", "--skip-verify", pantalla=True)[1], "un archivo corto no muestra avance"
    # Cuánto falta.
    salida = io.StringIO()
    linea, reloj = terminal.Live(salida), [100.0]
    original = terminal.time.monotonic
    terminal.time.monotonic = lambda: reloj[0]
    try:
        for reloj[0], hechas in ((100.0, 0), (110.0, 100), (120.0, 200)):
            linea.event({"file": "a", "stage": "writing", "message": "Escribiendo", "rows_done": hechas, "total_rows": 1000})
    finally:
        terminal.time.monotonic = original
    assert salida.getvalue().rstrip().endswith("Escribiendo · 20 % · faltan unos 80 s"), salida.getvalue()
    assert [terminal.duration(s) for s in (0.2, 89, 600, 7500)] == ["1 s", "89 s", "10 min", "2 h 5 min"]


def test_avisos_de_la_consola(tmp: Path, chico: Path, grande: Path) -> None:
    """Espacio que puede no alcanzar, y nulos en un CSV de un solo campo."""
    import analisis
    import consultas

    libre = analisis.free_space
    try:
        analisis.free_space = lambda _c: ("C:", 1000)
        for args in (("--format", "csv", "-o", tmp / "a"), ("-o", tmp / "a"), ("--format", "duckdb", "-o", tmp / "b.duckdb")):
            codigo, texto = consola(chico, *args)
            assert codigo == 0 and texto.count("[AVISO] Puede no alcanzar el espacio en C:") == 1, texto
        assert "espacio" not in consola(chico, "--format", "csv", "-o", tmp / "a", "--filter", "ID = 1", "--columns", "ID")[1], "con el filtro entra"
        analisis.free_space = lambda _c: ("C:", 10**12)
        assert "espacio" not in consola(chico, "-o", tmp / "a")[1]
        analisis.free_space = lambda _c: None  # una carpeta de red que no lo dice
        assert "espacio" not in consola(chico, "-o", tmp / "a")[1]
    finally:
        analisis.free_space = libre
    q = crear_qvd(tmp / "u.qvd", {"P": ("TXT", ["a", None, "", "d"]), "Q": ("FIX", [1, 2, 3, 4])})
    r = procesar(q, tmp / "u", "csv", export_cols=["P"], verify_full=True)
    assert r["status"] == "OK" and "P tiene 1 valor nulo" in r["header_notices"][0], r
    for fmt, campos in (("csv", None), ("csv", ["Q"]), ("parquet", ["P"])):
        assert "header_notices" not in procesar(q, tmp / "u", fmt, export_cols=campos), (fmt, campos)
    hecho = consultas.export(consultas.make_tables([q]), "SELECT P FROM u", tmp / "c.csv")
    assert any("línea vacía" in n for n in hecho.notices), hecho


def test_opciones_del_csv(tmp: Path, chico: Path, grande: Path) -> None:
    """Decimales con coma y textos que parecen fórmulas, con la verificación completa y en la receta."""
    valores = [-1234.5, 0.1, None, 1e22]
    textos = ["=1+1", "-5,20", "@x", None]
    otros = ["+54 11 4", "-", "normal", "-a\nb"]
    q = crear_qvd(tmp / "c.qvd", {"D": ("REAL", valores), "T": ("TXT", textos), "=U": ("TXT", otros)})
    extras = cqvd.escritores.CSV_EXTRAS
    for sep, comillas, comp in ((";", "needed", "none"), (",", "all_valid", "gzip"), (",", "needed", "zip")):
        rep = cqvd.process_qvd_file(q, tmp, "zstd", 128, False, False, False, False, 10, False, output_format="csv", csv_sep=sep,
                                    csv_quoting=comillas, csv_compression=comp, csv_extras=extras, verify_full=True)
        assert rep["status"] == "OK" and rep["csv_options"]["extras"] == list(extras), rep["verification"]
    filas = list(csv.reader(io.StringIO((tmp / "c.csv").read_text(encoding="utf-8-sig"), newline=""), delimiter=";"))
    assert filas[0] == ["D", "T", "'=U"], filas
    assert [f[1] for f in filas[1:]] == ["'=1+1", "-5,20", "'@x", ""] and [f[2] for f in filas[1:]] == ["'+54 11 4", "-", "normal", "'-a\nb"], filas
    assert filas[1][0] == "-1234,5" and filas[2][0] == "0,1" and filas[3][0] == "" and float(filas[4][0]) == 1e22, filas
    # Apagadas, el pedido es el de siempre: las constancias anteriores siguen sirviendo.
    rep = cqvd.process_qvd_file(q, tmp, "zstd", 128, False, False, False, False, 10, False, output_format="csv", save_receipt=True)
    assert json.loads(Path(rep["receipt_path"]).read_text(encoding="utf-8"))["pedido"]["opciones"] == [";", "none", "needed"]
    # Una salida mal escrita no pasa.
    with cqvd.QvdReader(q) as r:
        assert cqvd.verify_csv_vs_qvd(r.header, r.mm, r.columns, tmp / "c.csv", ";", "none", "", extras=(extras[0],))["mismatches"] > 0
    # Desde la ventana: conversión, receta y consulta.
    w = ventana(tmp / "w", q)
    w.cmb_format.setCurrentIndex(w.cmb_format.findData("csv"))
    for caja in (w.chk_decimal_comma, w.chk_safe_formulas, w.chk_values):
        assert not caja.isChecked()
        caja.setChecked(True)
    convertir(w)
    assert "-1234,5" in (tmp / "w" / "c.csv").read_text(encoding="utf-8-sig"), w.results
    w._save_recipe(tmp / "r")
    receta = gui.recetas.load(tmp / "r.receta.json")
    assert receta.csv_extras == extras and receta.include_values
    for caja in (w.chk_decimal_comma, w.chk_safe_formulas, w.chk_values):
        caja.setChecked(False)
    w._save_recipe(tmp / "sin")
    assert "opciones_csv" not in (tmp / "sin.receta.json").read_text(encoding="utf-8")
    w._open_recipe(tmp / "r.receta.json")
    assert w.chk_decimal_comma.isChecked() and w.chk_safe_formulas.isChecked() and w.chk_values.isChecked()
    with contextlib.redirect_stdout(io.StringIO()):
        assert cqvd.main(["--recipe", str(tmp / "r.receta.json")]) == 0
        assert cqvd.main([str(q), "--query", "SELECT D, D::DECIMAL(10,2) AS E FROM c WHERE D < 1", "-o", str(tmp / "q.csv"), "--csv-decimal-comma"]) == 0
    assert "-1234,50" in (tmp / "q.csv").read_text(encoding="utf-8-sig")


def test_redondeo_sin_menos_cero(tmp: Path, chico: Path, grande: Path) -> None:
    for valor in (-0.001, -0.0, 0.0):
        assert str(gui.limpieza._rounded(valor, "0.01")) == "0.0"
    assert gui.limpieza._rounded(-0.006, "0.01") == -0.01


def main() -> int:
    fallas = 0
    out = sys.__stdout__
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as base:
        chico, grande = Path(base) / "chico.qvd", Path(base) / "grande.qvd"
        # Carpeta propia: no pisa otra corrida ni una actualización real en curso.
        act = gui.actualizacion
        act.WORK_DIR, act.RESULT_FILE, act.LOG_FILE = (Path(base) / n for n in ("act", "act.json", "act.log"))
        crear_catalogo(chico)
        agrandar(chico, grande, 2000)
        pruebas = [(n, f) for n, f in globals().items() if n.startswith("test_")]
        parte = next((a.split("=")[1] for a in sys.argv if a.startswith("--parte=")), "1/1")
        k, de = map(int, parte.split("/"))
        solo = next((a.split("=")[1].split(",") for a in sys.argv if a.startswith("--solo=")), None)
        elegidas = [p for p in pruebas if any(s in p[0] for s in solo)] if solo else pruebas[k - 1 :: de]
        assert elegidas, "ninguna prueba tiene ese nombre"
        for nombre, fn in elegidas:
            carpeta = Path(base) / nombre
            carpeta.mkdir()
            try:
                fn(carpeta, chico, grande)
                print(f"[OK]    {nombre}", file=out, flush=True)
            except Exception as exc:
                fallas += 1
                print(f"[FALLA] {nombre}: {type(exc).__name__}: {str(exc)[:200]}", file=out, flush=True)
                if "-v" in sys.argv:
                    traceback.print_exc(file=out)
            for w in app.topLevelWidgets():
                if isinstance(w, gui.MainWindow):
                    soltar(w)
    print(f"{fallas} falla(s)", file=out, flush=True)
    return 1 if fallas else 0


if __name__ == "__main__":
    raise SystemExit(main())
