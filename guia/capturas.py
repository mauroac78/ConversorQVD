"""Genera las capturas numeradas de la guía de uso. Uso: python capturas.py RAIZ_PROYECTO QVD_ORIGINAL CARPETA_TRABAJO"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

R, ORIGEN, W = (Path(a) for a in sys.argv[1:4])
sys.argv = ["x"]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ayudantes as t  # noqa: E402  (crea la QApplication)
import ejemplo  # noqa: E402
from PyQt5.QtCore import QPoint, QRect, Qt, QTimer  # noqa: E402
from PyQt5.QtGui import QColor, QFont, QPainter, QPen  # noqa: E402

gui = t.gui
SALIDA_VISIBLE = r"D:\Datos\QVD\Salida"
OUT = W / "img"
OUT.mkdir(parents=True, exist_ok=True)
DATOS = W / "datos"
if DATOS.exists():
    shutil.rmtree(DATOS)
DATOS.mkdir()
for vieja in W.glob("out*"):
    shutil.rmtree(vieja)  # salidas de una corrida anterior: se verían como "Omitido"

tip = DATOS / "PRODUCTOS.qvd"
shutil.copy(ORIGEN, tip)
coment = DATOS / "COMENTARIOS.qvd"
t.con_html(tip, coment)
grande = DATOS / "HISTORICO.qvd"
t.agrandar(tip, grande, 30000)
notas = DATOS / "NOTAS.qvd"
t.con_separadores(tip, notas)  # textos con punto y coma, comillas y saltos de línea


def pausa(n: int = 20) -> None:
    for _ in range(n):
        t.app.processEvents()
        time.sleep(0.01)


def caja(w, obj) -> QRect:
    """Rectángulo, en coordenadas de la ventana, del elemento a señalar."""
    if isinstance(obj, QRect):
        return obj
    widget, r = obj if isinstance(obj, tuple) else (obj, None)
    if r is None:
        r = widget.rect()
        if isinstance(widget, gui.QLabel) and widget.text():
            ancho = widget.fontMetrics().horizontalAdvance(widget.text()) + 6
            r = QRect(0, 0, min(r.width(), ancho), r.height())
    return QRect(widget.mapTo(w, r.topLeft()), r.size())


def union(w, *objs) -> QRect:
    r = caja(w, objs[0])
    for o in objs[1:]:
        r = r.united(caja(w, o))
    return r


def celda(tabla, fila, col) -> tuple:
    return tabla.viewport(), tabla.visualRect(tabla.model().index(fila, col))


def encabezado(tabla, col) -> tuple:
    h = tabla.horizontalHeader()
    return h.viewport(), QRect(h.sectionViewportPosition(col), 0, h.sectionSize(col), h.height())


def guardar(w, nombre, marcas, recorte=None) -> None:
    """Recuadra cada elemento y le pone un número afuera, en la esquina superior izquierda."""
    t.esperar(lambda: not any(it.included for it in w.items) or w._estimated is not None or w._is_busy()
              or w.lbl_estimate.text().startswith("No se pudo"))
    pausa()
    guardar_ventana(w, nombre, marcas, recorte)


def guardar_ventana(w, nombre, marcas, recorte=None) -> None:
    pix = w.grab()
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    fuente = QFont("Segoe UI", 9)
    fuente.setBold(True)
    p.setFont(fuente)
    naranja = QColor("#C2410C")
    cajas = [caja(w, m) for m in marcas]
    for r in cajas:
        p.setPen(QPen(naranja, 2.5))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r.adjusted(-3, -3, 3, 3), 5, 5)
    for n, r in enumerate(cajas, 1):
        x = max(12, r.left() - 10)
        y = max(12, r.top() - 10)
        p.setPen(QPen(QColor("white"), 2))
        p.setBrush(naranja)
        p.drawEllipse(QPoint(x, y), 11, 11)
        p.setPen(QColor("white"))
        p.drawText(QRect(x - 11, y - 11, 22, 22), Qt.AlignCenter, str(n))
    p.end()
    if recorte is not None:
        pix = pix.copy(recorte.intersected(pix.rect()))
    pix.save(str(OUT / f"{nombre}.png"))
    print("captura", nombre, pix.width(), "x", pix.height())


def franja(w, desde, margen=16) -> QRect:
    """Desde el borde superior de `desde` hasta el final de la ventana."""
    return QRect(0, caja(w, desde).top() - margen, w.width(), w.height())


def arriba(w, alto) -> QRect:
    """La ventana desde la cabecera, para que se vea en qué sección está."""
    return QRect(0, 0, w.width(), alto)


def ver(w, vista) -> None:
    """Abre una vista de Explorar o de Preparar salida."""
    w._set_fields_view(vista)
    pausa()


def ocultar_rutas(w) -> None:
    """Muestra una carpeta de ejemplo en lugar de la ruta real de trabajo."""
    real = w.txt_out_dir.text()
    w.txt_out_dir.blockSignals(True)
    w.txt_out_dir.setText(SALIDA_VISIBLE)
    w.txt_out_dir.blockSignals(False)
    nota = w.lbl_note.text()
    if real and real in nota:
        w.lbl_note.setText(nota.replace(real, SALIDA_VISIBLE))
    return real


def restaurar(w, real) -> None:
    w.txt_out_dir.blockSignals(True)
    w.txt_out_dir.setText(real)
    w.txt_out_dir.blockSignals(False)


# 1 · Ventana vacía
w = t.ventana(W / "out1")
w.resize(1260, 840)
real = ocultar_rutas(w)
guardar(w, "01_inicio", [
    w.tabs.tabBar(), union(w, w.btn_add_files, w.btn_add_folder), w.tbl_files, w.btn_side, w.btn_recipes, w.btn_help,
])
w.close()

# 2 · Archivos cargados
w = t.ventana(W / "out2", tip, coment)
w.resize(1260, 840)
w.tbl_files.selectRow(1)
real = ocultar_rutas(w)
guardar(w, "02_archivos", [
    celda(w.tbl_files, 0, 0), w.chk_recursive, union(w, w.btn_remove_file, w.btn_clear_files), w.files_page.tiles,
    w.files_page.table, w.lbl_stage, w.btn_next,
])

# 13 y 14 · Estadísticas y vista previa
ver(w, gui.STATS_VIEW)
w.btn_calc_stats.click()
t.esperar(lambda: w._detect_worker is None)
w.tbl_stats.selectRow(next(i for i, s in enumerate(w._stats_for(w._current_item())) if s.name == "PRECIO"))
w.resize(1260, 640)
guardar(w, "13_estadisticas", [
    w.view_buttons[gui.STATS_VIEW], w.btn_calc_stats, encabezado(w.tbl_stats, 1), encabezado(w.tbl_stats, 3), w.chart_panel.btn_enlarge,
    w.btn_compare, w.btn_export_stats, w.stats_pane.button,
])
w.resize(1260, 840)

# 22 · Gráficos de un campo
actual = w._current_item()
explorar = gui.FieldExplorer(w, actual.path.name, w._stats[w._scan_key(actual.path)], "FECHA_ALTA")
explorar.resize(860, 640)
explorar.show()
pausa()
guardar_ventana(explorar, "22_graficos", [explorar.lst_fields, explorar.histogram, explorar.lbl_top])
explorar.close()

# 23 · Reglas de calidad
ver(w, gui.QUALITY_VIEW)
R_ = gui.calidad.Rule
actual.rules = [
    R_("COD_PRODUCTO", "unique"), R_("PRECIO", "ge", "1000", severity="aviso", action="marcar"),
    R_("FECHA_ALTA", "between", "01/01/2019", "hoy"),
]
w._refresh_extra_views()
w.btn_check.click()
t.esperar(lambda: w._detect_worker is None)
panel_q = w.quality_panel
panel_q.edit(1)
t.esperar(lambda: w._rows_worker is None and panel_q.rows_view.table.rowCount() > 0)
guardar(w, "23_calidad", [
    w.view_buttons[gui.QUALITY_VIEW], panel_q.cards_box, w.btn_add_rule, w.btn_suggest, w.btn_check, panel_q.table,
    panel_q.editor.cmb_severity, panel_q.editor.action, panel_q.rows_view, w.btn_quality_report,
])
actual.rules = []
w.tbl_files.selectRow(0)
ver(w, gui.PREVIEW_VIEW)
t.esperar(lambda: w.tbl_preview.rowCount() > 0)
guardar(w, "14_previa", [w.view_buttons[gui.PREVIEW_VIEW], w.tbl_preview], recorte=arriba(w, 470))
ver(w, gui.TECH_VIEW)
navegador = w.technical_panel.browser
navegador.setHtml(navegador.toHtml().replace(str(DATOS), r"D:\Datos\QVD"))  # sin la carpeta real de trabajo
assert str(Path.home()) not in navegador.toPlainText()
guardar(w, "24_tecnica", [w.view_buttons[gui.TECH_VIEW], w.btn_copy_tech], recorte=arriba(w, 560))
ver(w, gui.FIELDS_VIEW)

# 16 y 17 · Elegir campos y filtrar filas
def condicion(campo: str, op: str, valor: str) -> None:
    c = w.filter_panel.add_condition()
    c.cmb_field.setCurrentText(campo)
    c.cmb_op.setCurrentIndex(c.cmb_op.findData(op))
    c.txt_value.setText(valor)


for r in (0, 6):
    w.tbl_fields.item(r, 0).setCheckState(Qt.Unchecked)
guardar(w, "16_exportar", [
    encabezado(w.tbl_fields, 0), celda(w.tbl_fields, 0, 2), encabezado(w.tbl_fields, gui.NAME_COL), w.btn_more,
    celda(w.tbl_files, 0, 1),
], recorte=arriba(w, 470))
w._rename_field(1, "PRODUCTO")  # DESCRIPCION
ver(w, gui.OUTPUT_VIEW)
t.esperar(lambda: w.tbl_output.rowCount() > 0)
guardar(w, "25_salida", [w.view_buttons[gui.OUTPUT_VIEW], w.tbl_output], recorte=arriba(w, 470))
w._rename_field(1, "")
w.act_export_all.trigger()
ver(w, gui.FILTER_VIEW)
condicion("FECHA_ALTA", "gt", "01/01/2021")
condicion("DESCRIPCION", "contains", "clasico")
condicion("PRECIO", "gt", "50000")
panel = w.filter_panel
panel.cmb_mode.setCurrentIndex(panel.cmb_mode.findData("formula"))
panel.txt_formula.setText("1 Y NO (2 O 3)")
w.btn_count.click()
t.esperar(lambda: w._detect_worker is None and w._rows_worker is None and panel.rows_view.table.rowCount() > 0)
panel.edit(1)
guardar(w, "17_filtrar", [
    w.view_buttons[gui.FILTER_VIEW], panel.cards_box, w.btn_add_condition, w.btn_count, panel.table, panel.editor,
    panel.w_combine, panel.rows_view,
])
panel.clear_conditions()
w.tbl_files.selectRow(1)
ver(w, gui.FIELDS_VIEW)

# 18 y 19 · Cambiar un campo y menú de recetas
dialogo = gui.FieldDialog(w, "PRECIO", "PRECIO_LISTA", "ambos", lambda _nombre, _modo: "")
dialogo.show()
pausa()
dialogo.txt_name.deselect()
dialogo.grab().save(str(OUT / "18_campo.png"))
dialogo.reject()
menu = w.btn_recipes.menu()
menu.popup(w.btn_recipes.mapToGlobal(QPoint(0, w.btn_recipes.height())))
pausa()
menu.grab().save(str(OUT / "19_recetas.png"))
menu.close()
menu = w.btn_help.menu()
menu.popup(w.btn_help.mapToGlobal(QPoint(0, w.btn_help.height())))
pausa()
menu.grab().save(str(OUT / "26_menu_ayuda.png"))
menu.close()
print("capturas 18_campo, 19_recetas y 26_menu_ayuda")

# 3 · Limpieza: con un archivo aparte, que no pasa a las capturas siguientes
w._run_autodetect()
t.esperar(lambda: w._detect_worker is None)
facturas = DATOS / "FACTURAS.qvd"
t.facturas(facturas)
principal, w = w, t.ventana(W / "out3", tip, facturas)
w.resize(1260, 840)
w.tbl_files.selectRow(1)
ver(w, gui.CLEAN_VIEW)
limpieza = w.clean_panel
t.esperar(lambda: limpieza.table.rowCount())
limpieza.select(limpieza.row_of("IMPORTE"))
limpieza.add_action("extremos")
limpieza.add_action("numero_coma")
pausa()
guardar(w, "03_limpieza", [
    w.view_buttons[gui.CLEAN_VIEW], limpieza.scope, w.btn_clean_more, w.btn_review_clean, encabezado(limpieza.table, 4),
    limpieza.rows_view.lbl_title, union(w, *limpieza.step_cards.values()), limpieza.btn_add, limpieza.original, limpieza.btn_output,
])
limpieza.select(limpieza.row_of("CLIENTE"))
limpieza._open_picker()
pausa()
limpieza.picker.grab().save(str(OUT / "03d_acciones.png"))
limpieza.picker.hide()
revision = gui.ReviewDialog(limpieza, "FACTURAS.qvd", "TASA")
revision.show()
revision.resize(1080, 640)
pausa()
revision.cards[1].click()
pausa()
guardar_ventana(revision, "03b_revision", [
    revision.list, union(revision, *revision.cards), revision.table, revision.btn_add, revision.btn_later, revision.btn_accept,
    revision.btn_rest,
])
revision.close()
w.close()
w = t.ventana(W / "out3c", ejemplo.create(DATOS)[0])
w.resize(1260, 840)
w.tbl_files.selectRow(0)
ver(w, gui.CLEAN_VIEW)
limpieza = w.clean_panel
t.esperar(lambda: limpieza.table.rowCount())
limpieza.select(limpieza.row_of("DESCUENTO"))
limpieza.add_action("completar_mediana")
t.esperar(lambda: w._values_worker is None and not w._values_wanted)
pausa()
guardar(w, "03c_completar", [
    celda(limpieza.table, limpieza.row_of("DESCUENTO"), 0), union(w, *limpieza.step_cards.values(), limpieza.btn_add),
    encabezado(limpieza.examples, 2), limpieza.original,
])
w.close()
import tabla_reemplazos  # noqa: E402

w = t.ventana(W / "out3e", t.ventas(DATOS / "VENTAS.qvd"))
w.resize(1260, 840)
w.tbl_files.selectRow(0)
ver(w, gui.CLEAN_VIEW)
limpieza = w.clean_panel
t.esperar(lambda: w._sample_worker is None and limpieza.table.rowCount())
limpieza.select(limpieza.row_of("PROVINCIA"))
limpieza.add_action("extremos")
original = tabla_reemplazos.TableDialog.exec_


def retratar(dialogo) -> int:
    dialogo.resize(760, 470)
    dialogo.show()
    t.esperar(lambda: bool(dialogo._found))
    dialogo.table.item(0, tabla_reemplazos.SHOULD).setText("SANTA FE")
    pausa()
    guardar_ventana(dialogo, "03e_reemplazar", [
        encabezado(dialogo.table, 0), encabezado(dialogo.table, 2), encabezado(dialogo.table, 3), dialogo.btn_similar, dialogo.cmb_rest,
        dialogo.btn_load, dialogo.btn_ok,
    ])
    return dialogo.Rejected


tabla_reemplazos.TableDialog.exec_ = retratar
limpieza.add_action("reemplazar")
tabla_reemplazos.TableDialog.exec_ = original
w.clean_mode.buttons[True].click()
filas = w.rows_panel
filas._change(keys=("NRO",), outliers=("IMPORTE",))
filas.btn_search.click()
t.esperar(lambda: w._detect_worker is None)
filas.repeated.buttons[True].click()
pausa()
t.esperar(lambda: w._detect_worker is None and w.items[0].found is not None)
filas.select(1)
t.esperar(lambda: filas.rows_view.table.rowCount() == 2)
guardar(w, "03f_filas", [
    w.clean_mode, filas.whole, filas.repeated, filas.btn_outliers, filas.btn_search, filas.cards_box, filas.table, filas.rows_view.table,
    filas.btn_save,
])
w.close()
w = principal

# 4 · Opciones de CSV, con la revisión del separador
w._add_input_paths([str(notas)])
t.a_csv(w)
w.tabs.setCurrentIndex(gui.CONVERT)
w.cmb_csv_compression.setCurrentIndex(w.cmb_csv_compression.findData("zip"))
t.revisado(w)
w.resize(1260, 960)
tarjetas = w.convert_page.cards
guardar(w, "04_opciones", [
    union(w, tarjetas["files"], tarjetas["originals"]), w.cmb_format, w.cmb_csv_sep,
    w.cmb_csv_compression, w.cmb_csv_quoting, union(w, w.lbl_sep_check, w.btn_use_sep),
    w.txt_out_dir, w.btn_out_clear, w.chk_skip_existing, union(w, w.chk_verify, w.chk_verify_full), w.lbl_estimate, w.tbl_plan,
])
w.resize(1260, 840)

# 11 · Pregunta al convertir con un separador que aparece en los datos
w._ask_delimiter_conflict = gui.MainWindow._ask_delimiter_conflict.__get__(w)


def capturar_separador() -> None:
    caja = t.app.activeModalWidget()
    caja.grab().save(str(OUT / "11_separador.png"))
    print("captura 11_separador", caja.width(), "x", caja.height())
    caja.reject()


QTimer.singleShot(800, capturar_separador)
assert w._confirm_delimiter(";") is None
w.cmb_format.setCurrentIndex(0)
restaurar(w, real)
w.close()

# 5 · Proceso en curso
w = t.ventana(W / "out5", grande)
w.resize(1260, 840)
w.tabs.setCurrentIndex(gui.CONVERT)
w.start_batch(inspect_only=False)
t.esperar(lambda: w._current_rows_done > 9_000_000, 120)
real = ocultar_rutas(w)
guardar(w, "05_progreso", [
    w.lbl_stage, w.progress_bar, w.lbl_metrics, w.btn_cancel,
], recorte=franja(w, w.tbl_plan, 50))
restaurar(w, real)
w._worker.request_cancel()
t.esperar(lambda: w._worker is None, 120)
w.close()

# 6 · Resultados de un lote
incompleto = DATOS / "INCOMPLETO.qvd"
shutil.copy(tip, incompleto)
w = t.ventana(W / "out6", tip, coment, incompleto)
w.resize(1260, 840)
incompleto.write_bytes(tip.read_bytes()[:-500])
w.items[1].clean_cols = {"DESCRIPCION"}
t.convertir(w)
real = ocultar_rutas(w)
tarjetas = union(w, w.kpi_rows.parentWidget(), w.kpi_clean.parentWidget())
guardar(w, "06_resumen", [
    (w.lbl_header_badge, w.lbl_header_badge.rect()), w.cmb_result_file, tarjetas, w.tbl_batch,
    w.lbl_stage, w.btn_back, w.btn_new_batch,
])

# 7 · Tabla de campos
w.tbl_batch.selectRow(1)
w.res_subtabs.setCurrentIndex(1)
w.tbl_results.clearSelection()
guardar(w, "07_campos", [
    w.kpi_size.parentWidget(), w.kpi_verify.parentWidget(), w.kpi_clean.parentWidget(), w.txt_res_filter,
    encabezado(w.tbl_results, 3), encabezado(w.tbl_results, 5), encabezado(w.tbl_results, 6),
    w.btn_open_folder, w.btn_export_csv,
], recorte=arriba(w, 520))

# 15 · Registro de ejecución
w.res_subtabs.setCurrentIndex(2)
barra = w.res_subtabs.tabBar()
guardar(w, "15_registro", [
    (barra, barra.tabRect(2)), w.txt_log, w.btn_log_copy, w.btn_log_tech, w.chk_log_hide, w.btn_log_save,
], recorte=arriba(w, 720))
w.res_subtabs.setCurrentIndex(1)

# 8 · Un archivo con error
w.cmb_result_file.setCurrentIndex(2)
barra = w.res_subtabs.tabBar()
guardar(w, "08_error", [
    w.lbl_result_msg, (barra, barra.tabRect(2)),
], recorte=arriba(w, 330))

# 9 · Pregunta antes de reemplazar
restaurar(w, real)
w.btn_back.click()


def capturar_dialogo() -> None:
    caja = t.app.activeModalWidget()
    caja.grab().save(str(OUT / "09_reemplazar.png"))
    print("captura 09_reemplazar", caja.width(), "x", caja.height())
    caja.reject()


QTimer.singleShot(800, capturar_dialogo)
w.start_batch(inspect_only=False)
if w._worker is not None:
    t.esperar(lambda: w._worker is None)
w.close()

# 12 · Pregunta de actualización (con una versión ficticia)
w = t.ventana(W / "out12")
info = gui.actualizacion.ReleaseInfo(
    version="1.8.1", notes="- **Novedad 1** de ejemplo.\n- **Novedad 2** de ejemplo.", page_url="", asset_name="",
    asset_url="", size=95_000_000, sha256="",
)


w.resize(1260, 840)
w.update_notice.show_version("1.8.1")
guardar(w, "21_aviso", [w.update_notice], recorte=QRect(0, 0, 1260, 100))


def capturar_actualizar() -> None:
    caja = t.app.activeModalWidget()
    caja.grab().save(str(OUT / "12_actualizar.png"))
    print("captura 12_actualizar", caja.width(), "x", caja.height())
    caja.reject()


QTimer.singleShot(800, capturar_actualizar)
w._ask_update(w, info, True)
w.close()

# 20 · Consultar: cruce con un archivo de categorías inventadas
categorias = DATOS / "CATEGORIAS.qvd"
subprocess.run([sys.executable, "-B", "-c", f"""
import sys; sys.path.insert(0, {str(R / 'tests')!r}); import test_regresiones_ui as p
rubros = ['Cocina', 'Librería', 'Viaje', 'Jardín', 'Iluminación', 'Textiles', 'Almacén', 'Regalos']
p.crear_qvd(p.Path({str(categorias)!r}), {{
    'COD_CATEGORIA': ('FIX', list(range(1, 169))),
    'CATEGORIA': ('UNKNOWN', [rubros[i % 8] for i in range(168)]),
}})"""], check=True)
w = t.ventana(W / "out20", tip, categorias)
w.resize(1260, 840)
panel = w.query_panel
w.items[0].row_filter = gui.filtros.RowFilter((gui.filtros.Condition("PRECIO", "gt", "1000"),))
w.items[0].load_kinds()
w._refresh_files_table()
w.tabs.setCurrentWidget(panel)
panel.set_sql("SELECT c.CATEGORIA, count(*) AS PRODUCTOS, avg(p.PRECIO) AS PRECIO_PROMEDIO\nFROM PRODUCTOS p\n"
              "JOIN CATEGORIAS c ON p.COD_CATEGORIA = c.COD_CATEGORIA\nGROUP BY ALL\nORDER BY PRODUCTOS DESC")
panel.btn_run.click()
t.esperar(lambda: w._detect_worker is None)
assert panel.results.rowCount() == 8, panel.lbl_status.text()
panel.tree.expandAll()  # empiezan cerradas, y la guía explica los íconos de los campos
guardar(w, "20_consultar", [
    panel.tree, panel.cmb_rows, panel.btn_examples, panel.btn_run, panel.lbl_status, panel.results, panel.btn_convert,
    panel.btn_tables,
])

# 32 · Convertir a Excel
w.tabs.setCurrentIndex(gui.CONVERT)
w.cmb_format.setCurrentIndex(w.cmb_format.findData("xlsx"))
w.convert_page.set_selected("files")
t.esperar(lambda: w._tally_worker is None and w._estimated is not None)
real = ocultar_rutas(w)
pausa()
guardar(w, "32_excel", [w.cmb_format, w.convert_page.lbl_excel_info, w.tbl_plan, w.btn_convert])
restaurar(w, real)

# 27 · Convertir a una base DuckDB, con la consulta
w.tabs.setCurrentIndex(gui.CONVERT)
w.cmb_format.setCurrentIndex(w.cmb_format.findData("duckdb"))
w.convert_page.set_selected("files", "query")
t.esperar(lambda: w._tally_worker is None)
real = ocultar_rutas(w)
pausa()  # las tarjetas cambian de alto al llegar los conteos
tarjetas = w.convert_page.cards
guardar(w, "27_duckdb", [
    union(w, tarjetas["files"], tarjetas["originals"]), w.cmb_format, w.convert_page.txt_name, w.tbl_plan, w.btn_convert,
])
restaurar(w, real)

# 28 · La consulta en Resultados
w.cmb_format.setCurrentIndex(0)
t.convertir(w)
real = ocultar_rutas(w)
w.cmb_result_file.setCurrentIndex(w.cmb_result_file.count() - 1)
w.btn_show_sql.click()
pausa()
guardar(w, "28_consulta_resultado", [
    w.btn_show_sql, (w.lbl_result_msg, w.lbl_result_msg.rect()), w.txt_result_sql, w.tbl_batch,
])
restaurar(w, real)
w.close()

# 31 · Comparar dos versiones
ventas = ejemplo.create(DATOS)[0]
w = t.ventana(W / "out31", ejemplo.create_previous(DATOS), ventas)
w.resize(1260, 840)
w.tbl_files.selectRow(1)
ver(w, gui.COMPARE_VIEW)
comparar = w.compare_panel
comparar.set_choice(w.items[0].header.path, w.items[1].header.path, ["NRO_VENTA"])
comparar.btn_compare.click()
t.esperar(lambda: not w._is_busy())
pausa()
guardar(w, "31_comparar", [
    w.view_buttons[gui.COMPARE_VIEW], union(w, comparar.cmb_old, comparar.cmb_new), comparar.btn_key, comparar.btn_fields,
    comparar.btn_compare, comparar.cards_box, comparar.rows_view.table, comparar.bars.buttons()[0], comparar.btn_export,
])
w.close()

# 29 y 30 · Recorrido guiado
w = t.ventana(W / "out29")
gui.recorrido.Overlay.DURATION = 0
w.start_tour()
recorrido = w._tour
recorrido.window.resize(w.size())
for i, paso in enumerate(recorrido.steps):
    t.esperar(lambda: recorrido.bubble.btn_next.isEnabled())
    pausa(8)
    nombre = {"Calidad": "29_recorrido", "Los archivos generados": "30_recorrido_final"}.get(paso.title)
    if nombre:
        real = ocultar_rutas(recorrido.window)
        pausa()
        recorrido.window.grab().save(str(OUT / f"{nombre}.png"))
        print("captura", nombre)
        restaurar(recorrido.window, real)
    if paso.title == "Los archivos generados":
        break
    recorrido.bubble.btn_next.click()
recorrido.stop()
t.esperar(lambda: w._tour is None)
w.close()

# 10 · Ayuda
w = t.ventana(W / "out10")
ayuda = gui.HelpDialog(w)
ayuda.show()
pausa(30)
ayuda.grab().save(str(OUT / "10_ayuda.png"))
print("captura 10_ayuda", ayuda.width(), "x", ayuda.height())
ayuda.close()
w.close()
