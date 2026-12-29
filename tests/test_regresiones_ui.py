"""Pruebas de regresión de ConversorQVD.

Uso:  python tests/test_regresiones_ui.py [--parte=1/4] [-v]
`--solo=test_a,test_b` corre esas pruebas; `--parte=k/n` corre solo esa parte, para lanzar varias a la vez; `-v` muestra el detalle de cada falla.
No necesita ningún archivo: los QVD tienen datos inventados y se crean en una carpeta temporal.
Corre sin mostrar ventanas. Para verlas: QT_QPA_PLATFORM=windows.
"""

from __future__ import annotations

import json
import os
import random
import re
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
from PyQt5.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

import analisis  # noqa: E402
import consultas  # noqa: E402
import panel_consulta  # noqa: E402
import conversor_qvd as cqvd  # noqa: E402
import conversor_qvd_gui as gui  # noqa: E402

os.environ["PYTHONIOENCODING"] = "utf-8"  # los programas que lanzan las pruebas escriben en UTF-8

app = QApplication.instance() or QApplication(["test"])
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
    for boton in (w.btn_cancel, w.btn_autodetect):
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
        for c in range(tabla.columnCount()):
            necesario = max(tabla.sizeHintForColumn(c), tabla.horizontalHeader().sectionSizeHint(c))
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
    for campo, motivo in (("DESCRIPCION", "(ya existe)"), ("COD_CATEGORIA", "(no es texto)"), ("FECHA_ALTA", "(no es texto)")):
        casilla, texto = fila_campo(w, campo)
        assert not casilla.flags() & Qt.ItemIsUserCheckable and texto == motivo, (campo, texto)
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
    assert destino.read_text(encoding="utf-8-sig").startswith("Columna;QVD XML;")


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
    ejecutar, cierre = (w.btn_inspect, w.btn_convert), (w.btn_back, w.btn_new_batch)
    assert all(b.isVisible() for b in ejecutar) and not any(b.isVisible() for b in cierre)
    assert not w.progress_bar.isVisible() and w.lbl_note.text() == f"1.200 filas · {cqvd._format_size(chico.stat().st_size)}", w.lbl_note.text()
    w.start_batch(inspect_only=False)
    assert w.progress_bar.isVisible() and w.btn_cancel.isVisible()
    w.tabs.setCurrentWidget(w.tab_results)
    assert w.btn_cancel.isVisible() and not w.btn_new_batch.isVisible()
    esperar(lambda: w._worker is None)
    assert all(b.isVisible() for b in cierre) and not any(b.isVisible() for b in (*ejecutar, w.btn_cancel, w.progress_bar))
    assert w.lbl_header_badge.text() == "Completado" and str(tmp / "out") in w.lbl_note.text()
    w.btn_back.click()
    assert w.lbl_header_badge.text() == "Preparado" and "listo" in w.lbl_stage.text() and w.btn_convert.isVisible()
    w.tabs.setCurrentWidget(w.tab_results)
    assert w.lbl_stage.text() == "Finalizado: 1 convertido.", w.lbl_stage.text()
    w.cmb_format.setCurrentIndex(1)
    w.btn_new_batch.click()
    assert not w.items and not w.results and w.tbl_results.rowCount() == 0 and w.kpi_rows.text() == "—"
    assert w.tabs.currentWidget() is w.tab_setup and w.cmb_format.currentData() == "csv" and w.txt_out_dir.text()


def test_atajo_no_relanza(tmp: Path, chico: Path, grande: Path) -> None:
    w = ventana(tmp, chico)
    atajo = next(s for s in w.findChildren(gui.QShortcut) if s.key().toString() == "Ctrl+Return")
    w.tabs.setCurrentWidget(w.tab_results)
    atajo.activated.emit()
    assert w._worker is None
    w.tabs.setCurrentWidget(w.tab_setup)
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


def test_tablas_a_la_par(tmp: Path, chico: Path, grande: Path) -> None:
    def comparar(w, caso: str) -> None:
        for _ in range(3):
            app.processEvents()
        izq, der = (t.mapTo(w, t.rect().topLeft()).y() for t in (w.tbl_files, w.tbl_fields))
        assert izq == der, (caso, izq, der)
        altos = {t.horizontalHeader().height() for t in (w.tbl_files, w.tbl_fields)}
        assert len(altos) == 1, (caso, altos)

    w = ventana(tmp)
    comparar(w, "sin archivos")
    w._add_input_paths([str(chico)])
    comparar(w, "con archivo")
    assert w.lbl_files_meta.text() == "1 archivo · 1 incluido", w.lbl_files_meta.text()
    w.resize(w.minimumSize())
    comparar(w, "tamaño mínimo")
    w.txt_field_filter.setText("zzz")
    assert w.lbl_fields_empty.isVisible()
    comparar(w, "filtro sin coincidencias")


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


def test_actualizacion_conserva_anterior(tmp: Path, chico: Path, grande: Path) -> None:
    """Corre el reemplazo real sobre carpetas de prueba: instala la nueva y deja la anterior al lado."""
    act = gui.actualizacion
    app_dir, anterior = tmp / "Mi programa", tmp / "Mi programa.anterior"
    app_dir.mkdir()
    (app_dir / "propio.txt").write_text("mío")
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
            assert [p.name for p in anterior.iterdir()] == ["propio.txt"], "conserva también lo ajeno al programa"
        else:
            assert (anterior / "ConversorQVD.exe").read_text() == f"exe {previo}" and not (anterior / "propio.txt").exists()
        previo = version
    mensajes.clear()
    gui._show_update_result(None, r)
    assert str(anterior) in mensajes[-1][1], mensajes
    # Si no se puede instalar, vuelve a la que estaba.
    act.launch_updater(app_dir, tmp / "no existe", "10.0.0", 0x7FFFFFFC, trabajo, relaunch=False).wait(60)
    r = json.loads(act.RESULT_FILE.read_text(encoding="utf-8-sig"))
    assert r["status"] == "error" and (app_dir / "ConversorQVD.exe").read_text() == "exe 9.0.0", r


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
        assert w.btn_update.text().endswith("Actualizar") and not hasattr(gui.HelpDialog(w), "btn_update")
        w.btn_update.click()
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
        assert aviso.geometry().right() < w.lbl_header_badge.geometry().left()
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
    assert not w.btn_autodetect.isVisible()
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
    texto = next(f.name for f in w.items[1].header.fields if not w.items[1].clean_blocker(f))
    w.items[1].clean_cols.add(texto)
    w._refresh_fields_table(w.items[1])
    assert w.tbl_preview.columnCount() == campos + 1
    w.view_buttons[0].click()
    assert w.btn_autodetect.isVisible() and w.fields_stack.currentWidget() is w.tbl_fields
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
    for parte in ("✓ Limpieza de HTML", "✓ Escritura del CSV y compresión ZIP", "sin diferencias", "Tiempo total:", "TXT_LIMPIO"):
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
                cqvd._VARCHAR_SAMPLE_ROWS = n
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
    assert len(panel.rows) == 1 and it.is_partial and "parcial" in w.tbl_files.item(0, 1).text()
    assert w.btn_count.isEnabled() and "Contar filas" in panel.lbl_status.text()
    condicion(w, "FECHA_ALTA", "ge", "31/02/2020")
    assert "Condición 2" in panel.lbl_status.text() and not w.btn_count.isEnabled()
    # Con un error no convierte: lleva a la vista del filtro y explica qué corregir.
    w._set_fields_view(0)
    w.start_batch(inspect_only=False)
    assert w._worker is None and "Condición 2" in mensajes[-1][1] and w.fields_stack.currentIndex() == gui.FILTER_VIEW
    panel.rows[1].txt_value.setText("01/01/2020")
    panel.cmb_mode.setCurrentIndex(panel.cmb_mode.findData("formula"))
    assert panel.txt_formula.text() == "1 Y 2" and panel.txt_formula.isVisible()
    panel.txt_formula.setText("NO (1 Y 2)")
    w.btn_count.click()
    assert not panel.isEnabled() and not w.btn_count.isEnabled() and w.btn_cancel.isEnabled()
    esperar(lambda: w._detect_worker is None)
    n = len(it.matched)
    assert 0 < n < FILAS and f"Cumplen {cqvd.format_number(n)} de 1.200" in panel.lbl_status.text(), panel.lbl_status.text()
    assert w.log.tasks[-1].title == "Filtro de filas" and w.log.tasks[-1].state == "ok"
    w._set_fields_view(2)
    esperar(lambda: w.tbl_preview.rowCount() == min(100, n))
    # La vista previa es el comienzo de la salida.
    convertir(w)
    res = w.results[0]
    assert res["status"] == "OK" and res["no_of_records"] == n and res["output_path"].endswith("chico_filtrado.parquet"), res
    salida = cqvd.pq.read_table(res["output_path"])
    previa = w._previews[w._preview_key(it)]
    assert previa.columns == [c.to_pylist() for c in salida.slice(0, 100).columns]
    assert w.kpi_rows.text() == cqvd.format_number(n) and w.kpi_rows_sub.text().startswith("de 1.200")
    texto = w.txt_log.toPlainText()
    assert "Filtro de filas" in texto and "Combinación: NO (1 Y 2)" in texto, texto
    # Al cambiar una condición, lo contado deja de valer.
    w._set_fields_view(gui.FILTER_VIEW)
    panel.rows[0].txt_value.setText("200")
    assert it.matched is None and "Contar filas" in panel.lbl_status.text()
    w._set_fields_view(2)
    assert w.tbl_preview.rowCount() == 0 and "tiene un filtro" in w.lbl_preview_msg.text()
    w._set_fields_view(gui.FILTER_VIEW)
    fila = panel.rows[0]
    fila.txt_value.setText("2001")
    assert panel.rows[0] is fila, "el panel no se rearma mientras se escribe"
    # Sin resultados.
    panel.clear_conditions()
    assert not it.is_partial and "parcial" not in w.tbl_files.item(0, 1).text()
    condicion(w, "COD_CATEGORIA", "in", "99999998\n99999999")
    assert "2 valores" in panel.rows[0].btn_list.text()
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
    w._set_fields_view(2)
    esperar(lambda: w.tbl_preview.columnCount() > 0)
    assert [w.tbl_preview.horizontalHeaderItem(c).text() for c in range(w.tbl_preview.columnCount())] == ["DESCRIPCION_LIMPIO", "ORDEN"]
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


def test_version_en_documentos(tmp: Path, chico: Path, grande: Path) -> None:
    raiz = Path(__file__).resolve().parents[1]
    assert f"**Versión {cqvd.__version__}**" in (raiz / "README.md").read_text(encoding="utf-8")
    cambios = re.findall(r"^## (\S+)", (raiz / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    assert cambios[0] == cqvd.__version__, cambios[0]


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
    ficha = constancia.read(out / "VENTAS.constancia.json")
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
    (out / "VENTAS.constancia.json").write_text("{", encoding="utf-8")
    assert otra() == "OK"
    # Sin pedirla, una constancia que ya existe se actualiza: no puede describir una salida anterior.
    procesar(q, out, export_cols=["ID"], output_stem="VENTAS")
    ficha = constancia.read(out / "VENTAS.constancia.json")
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


def cli(*args) -> "tuple[int, str]":
    import subprocess

    r = subprocess.run([sys.executable, "-B", str(Path(cqvd.__file__)), *map(str, args)], capture_output=True, timeout=120)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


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
    assert json.loads((out / "VENTAS_filtrado.constancia.json").read_text(encoding="utf-8"))["receta"] == "Ventas del mes"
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
    assert (tmp / "s" / "VENTAS_filtrado.constancia.json").exists()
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
    assert (out / "VENTAS_filtrado.constancia.json").exists()
    assert "solo texto" in w.lbl_result_msg.text() and "MIXTO" in w.lbl_result_msg.text()
    texto = w._log_full_text()
    assert "Constancia" in texto and "ID → CLAVE" in texto, texto
    # Volver al original deja el campo como estaba.
    assert editar_campo(w, 0, "") == "" and "ID" not in it.renames and w.tbl_fields.item(0, 5).text() == "(no es texto)"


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
    (out / "VENTAS.constancia.json").unlink()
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
        "SELEC 1": "error de escritura cerca de «SELEC»",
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
    assert res.rows == len(filas) == t.num_rows > 4000 and t.column_names == ["NRO", "NRO_2", "NOMBRE", "NOTA", "TOTAL"]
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
    assert [w.tabs.tabText(i) for i in range(3)] == ["1. Archivos y Campos", "2. Consultar", "3. Resultado de la conversión"]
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
    # Exportar guarda todas.
    destino = tmp / "out" / "todas.parquet"
    p.export_requested.emit(p.editor.toPlainText(), destino)
    esperar_consulta(w)
    assert pq.read_metadata(destino).num_rows == 5000 and p.btn_open.isVisibleTo(w), p.lbl_status.text()
    assert p.results.rowCount() == 1000
    p.database_requested.emit(tmp / "out" / "todo.duckdb")
    esperar_consulta(w)
    assert "10.300 filas" in p.lbl_status.text(), p.lbl_status.text()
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
    w.tabs.setCurrentWidget(w.tab_setup)
    assert w.btn_convert.isVisibleTo(w)
    w.tbl_files.selectRow(0)
    w._remove_selected_file()
    w.tabs.setCurrentWidget(p)
    assert [t.name for t in p.tables] == ["VENTAS_2025", "CLIENTES", "T_3_zonas"]
    w._clear_all_files()
    w.tabs.setCurrentWidget(w.tab_setup)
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
    for clase in (gui_mod.FieldExplorer, gui_mod.CompareDialog, gui_mod.TechnicalDialog):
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
    fila = panel.rows[0]
    fila.line.cmb_field.setCurrentText("EDAD")
    fila.line.cmb_op.setCurrentIndex(fila.line.cmb_op.findData("ge"))
    assert not w.btn_check.isEnabled() and "Falta el número" in fila.lbl_result.text()
    fila.line.txt_value.setText("0")
    assert w.btn_check.isEnabled() and w.items[0].rules == [calidad.Rule("EDAD", "ge", "0")]
    w.btn_check.click()
    assert w._is_busy() and not panel.isEnabled()
    esperar(lambda: w._detect_worker is None)
    assert panel.rows[0] is fila, "no se rearma mientras se usa"
    assert fila.lbl_result.property("estado") == "error" and "1 fila no cumple" in fila.lbl_result.text() and "«-4»" in fila.lbl_result.text()
    assert panel.lbl_status.text() == "1 error" and w.btn_quality_report.isEnabled()
    assert "EDAD es mayor o igual a 0" in w._log_full_text()
    # El informe se guarda con o sin ejemplos.
    for ejemplos in (True, False):
        panel.chk_examples.setChecked(ejemplos)
        QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(tmp / "c.html"), "Página HTML (*.html)"))
        w.btn_quality_report.click()
        assert mensajes[-1][0] == "Exportado" and ("«-4»" in (tmp / "c.html").read_text(encoding="utf-8")) == ejemplos
    # Al cambiar una regla, su resultado deja de valer.
    fila.cmb_severity.setCurrentIndex(1)
    assert fila.lbl_result.text() == "" and not w.btn_quality_report.isEnabled() and "Comprobar" in panel.lbl_status.text()
    # Sugerir calcula las estadísticas si hace falta, y no repite lo que ya está.
    w.btn_suggest.click()
    esperar(lambda: w._detect_worker is None)
    reglas = [(r.field, r.check) for r in w.items[0].rules]
    assert len(reglas) > 4 and len(set(reglas)) == len(reglas) == len(panel.rows) and reglas[0] == ("EDAD", "ge")
    w.btn_suggest.click()
    assert len(panel.rows) == len(reglas) and w.lbl_stage.text() == "No hay más reglas para sugerir."
    app.processEvents()
    ancho = panel.scroll.viewport().width()
    assert all(f.line.btn_remove.mapTo(panel.scroll, f.line.btn_remove.rect().topRight()).x() < ancho for f in panel.rows), \
        "en la ventana más chica se ve el botón de quitar"
    # Cada archivo tiene sus reglas.
    w.tbl_files.selectRow(1)
    assert panel.rows == [] and w.items[1].rules == []
    w.tbl_files.selectRow(0)
    assert len(panel.rows) == len(reglas)
    panel.rows[0].line.btn_remove.click()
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
    assert len(panel.rows) == 1 and "OTRO" in panel.lbl_status.text()
    panel.rows[0].cmb_severity.setCurrentIndex(1)
    assert {r.field for r in w.items[0].rules} == {"OTRO", "ID"}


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
    assert not w.btn_charts.isEnabled() and w.btn_compare.isEnabled()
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
    w._show_technical()
    x = abiertas.pop()
    assert x.table.rowCount() == len(w.items[0].header.fields) and "1.200" in x.browser.toPlainText()
    x._copy()
    assert "COD_PRODUCTO\tFIX" in app.clipboard().text()
    for ventana_abierta in (d, g, x):
        ventana_abierta.close()


def test_ventanas_sin_boton_de_ayuda(tmp: Path, chico: Path, grande: Path) -> None:
    """Ninguna ventana secundaria muestra el «?» de Qt, que no hace nada."""
    from PyQt5.QtWidgets import QInputDialog, QProgressDialog

    w = ventana(tmp / "s", chico)
    w.tabs.setCurrentWidget(w.query_panel)  # carga la lista de tablas
    stats = analisis.compute_field_stats(chico)
    ventanas = [
        gui.HelpDialog(w), gui.FieldDialog(w, "A", "A", None, lambda _n, _m: ""), gui.FieldExplorer(w, "x", stats),
        gui.CompareDialog(w, ("a", stats), ("b", stats), None),
        gui.TechnicalDialog(w, chico, analisis.technical_info(chico)),
        panel_consulta.PickDialog(w, "x", w.query_panel.tables, True), QProgressDialog(w), QInputDialog(w), QMessageBox(w),
    ]
    propias = {c for m in list(sys.modules.values()) if getattr(m, "__file__", None)
               and Path(m.__file__).parent == Path(gui.__file__).parent
               for c in vars(m).values() if isinstance(c, type) and issubclass(c, gui.QDialog) and c.__module__ == m.__name__}
    assert propias <= {type(v) for v in ventanas}, "hay una ventana nueva sin revisar"
    for v in ventanas:
        assert not v.windowFlags() & Qt.WindowContextHelpButtonHint, type(v).__name__
        v.close()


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
        for nombre, fn in [p for p in pruebas if p[0] in solo] if solo else pruebas[k - 1 :: de]:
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
