"""Recorrido guiado: carteles con flechas sobre una ventana de ejemplo, desde agregar archivos hasta los de salida.

Usa una ventana aparte, con archivos inventados en una carpeta temporal. La ventana de la persona no cambia, y al terminar
se borra todo lo que generó el recorrido.
"""

from __future__ import annotations

import html
import logging
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Union

from PyQt5.QtCore import QEasingCurve, QEvent, QObject, QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QKeySequence, QPainter, QPainterPath, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QShortcut, QTableWidget, QVBoxLayout, QWidget,
)

import calidad
import conversor_qvd as cqvd
import ejemplo
import filtros
import iconos
import tema

TIP, WARN, DANGER = "consejo", "atencion", "cuidado"
# Palabra, ícono y color. El color nunca va solo: lo acompañan la palabra y el dibujo.
STYLES = {
    TIP: ("Consejo", "verificado", tema.ACTION),
    WARN: ("Atención", "alerta", tema.CAUTION),
    DANGER: ("Cuidado", "peligro", tema.CRITICAL),
}
PREFIX = "ConversorQVD_recorrido_"
WAIT = 90  # segundos que se espera a que termine lo que muestra un paso
FILES, EXPLORE, PREPARE, QUERY, CONVERT, RESULTS = range(6)
SECTIONS = ("Archivos", "Explorar", "Preparar salida", "Consultar", "Convertir", "Resultados")
SQL = (
    "SELECT S.SUCURSAL, COUNT(*) AS VENTAS, ROUND(SUM(V.IMPORTE), 2) AS TOTAL\n"
    "FROM VENTAS_EJEMPLO V\nJOIN SUCURSALES_EJEMPLO S ON S.COD_SUCURSAL = V.COD_SUCURSAL\nGROUP BY S.SUCURSAL\nORDER BY TOTAL DESC"
)

Condition = Callable[[], bool]


@dataclass(frozen=True)
class Cells:
    """Parte de una tabla para iluminar: de una columna a otra, en un renglón o en todos los que tienen datos."""

    table: QTableWidget
    first: int
    last: int
    row: Optional[int] = None

    def rect(self) -> QRect:
        """El recuadro, medido desde la tabla."""
        t = self.table
        left, right = t.columnViewportPosition(self.first), t.columnViewportPosition(self.last) + t.columnWidth(self.last)
        top = 0 if self.row is None else t.rowViewportPosition(self.row)
        height = t.verticalHeader().length() if self.row is None else t.rowHeight(self.row)
        seen = QRect(left, top, right - left, height).intersected(t.viewport().rect())
        seen.translate(t.viewport().mapTo(t, seen.topLeft()) - seen.topLeft())
        return seen if self.row is not None else seen.adjusted(0, -t.horizontalHeader().height(), 0, 0)  # con sus títulos


Target = Union[QWidget, Cells]


@dataclass(frozen=True)
class Step:
    """Un cartel. `prepare` deja la ventana lista y entrega lo que hay que esperar; se puede repetir sin problema."""

    section: str
    kind: str
    title: str
    text: Union[str, Callable[["Tour"], str]]
    target: Callable[[Any], tuple[Target, ...]]  # lo que se ilumina; vacío: cartel en el centro
    prepare: Callable[["Tour"], Iterator[Condition]]
    keep: Callable[[Any], tuple[Target, ...]] = lambda w: ()  # lo que el texto nombra y el cartel no debería tapar


# -- cómo se llega a cada paso --------------------------------------------------


def _files(tour: "Tour") -> Iterator[Condition]:
    w = tour.window
    if not w.items:
        w._add_input_paths([str(p) for p in tour.sources])
        w.txt_out_dir.setText(str(tour.output))
    extra = next((i for i, it in enumerate(w.items) if it.path.name.endswith("_ANTERIOR.qvd")), None)
    if extra is not None:  # solo hace falta en el paso de Comparar
        w.tbl_files.selectRow(extra)
        w._remove_selected_file()
    row = next(i for i, it in enumerate(w.items) if it.path.name.startswith("VENTAS"))
    if w.tbl_files.currentRow() != row:
        w.tbl_files.selectRow(row)
    yield lambda: not w._is_busy()


def _section(index: int) -> Callable[["Tour"], Iterator[Condition]]:
    def prepare(tour: "Tour") -> Iterator[Condition]:
        yield from _files(tour)
        tour.window.tabs.setCurrentIndex(index)

    return prepare


def _view(name: str) -> Callable[["Tour"], Iterator[Condition]]:
    """Una vista de Explorar o de Preparar salida, por el nombre de su solapa."""
    def prepare(tour: "Tour") -> Iterator[Condition]:
        yield from _files(tour)
        w = tour.window
        w._set_fields_view(next(i for i, b in enumerate(w.view_buttons) if b.text() == name))

    return prepare


def _preview(tour: "Tour") -> Iterator[Condition]:
    yield from _view("Vista previa")(tour)
    yield lambda: tour.window.tbl_preview.rowCount() > 0


def _stats(tour: "Tour") -> Iterator[Condition]:
    w = tour.window
    yield from _view("Estadísticas")(tour)
    if not w._stats_for(w._current_item()):
        w._run_stats()
        yield lambda: not w._is_busy()


def _compare(tour: "Tour") -> Iterator[Condition]:
    yield from _files(tour)
    w, panel = tour.window, tour.window.compare_panel
    old = ejemplo.create_previous(tour.folder)
    w._add_input_paths([str(old)])
    yield lambda: not w._is_busy()
    row = next(i for i, it in enumerate(w.items) if it.path.name == "VENTAS_EJEMPLO.qvd")
    w.tbl_files.selectRow(row)
    w._set_fields_view(next(i for i, b in enumerate(w.view_buttons) if b.text() == "Comparar"))
    paths = {it.path.name: it.header.path for it in w.items}
    panel.set_choice(paths[old.name], paths["VENTAS_EJEMPLO.qvd"], ["NRO_VENTA"])
    w._run_compare()
    yield lambda: not w._is_busy()


def _quality(tour: "Tour") -> Iterator[Condition]:
    w = tour.window
    yield from _view("Calidad")(tour)
    it = w._current_item()
    if not it.rules:
        it.rules = [calidad.Rule("IMPORTE", "ge", "0"), calidad.Rule("NRO_VENTA", "unique"), calidad.Rule("NOTA", "not_empty", severity="aviso")]
        w._refresh_extra_views()
    if it.quality is None:
        w._run_quality()
        yield lambda: not w._is_busy()
    w.quality_panel.select(0)
    yield lambda: w._rows_worker is None


def _fields(tour: "Tour") -> Iterator[Condition]:
    yield from _view("Campos")(tour)
    w = tour.window
    w.tbl_fields.item(_row(w, "COD_SUCURSAL"), 0).setCheckState(Qt.Unchecked)


def _row(w: Any, name: str) -> int:
    return [f.name for f in w._current_item().header.fields].index(name)


def _rename(tour: "Tour") -> Iterator[Condition]:
    yield from _fields(tour)
    w = tour.window
    w._rename_field(_row(w, "FECHA"), "FECHA_VENTA")
    w.tbl_fields.selectRow(_row(w, "FECHA"))  # con un campo elegido se activa «Cambiar campo…»


def _clean(tour: "Tour") -> Iterator[Condition]:
    yield from _view("Limpieza")(tour)
    w = tour.window
    w._set_rows_mode(False)
    if "NOTA" not in w._current_item().clean_cols:
        w._change_clean({"NOTA": ("html", "extremos")})
    table = w.clean_panel.table
    yield lambda: w._sample_worker is None and table.rowCount() > 0  # la muestra se lee aparte
    w.clean_panel.select(w.clean_panel.row_of("NOTA"))


def _clean_field(name: str, op: str = "") -> Callable[["Tour"], Iterator[Condition]]:
    """Limpieza con ese campo elegido y, si hace falta, con una acción."""
    def prepare(tour: "Tour") -> Iterator[Condition]:
        yield from _clean(tour)
        w = tour.window
        if op and name not in w._current_item().clean_cols:
            w._change_clean({name: (op,)})
        yield lambda: w._values_worker is None and not w._values_wanted  # el promedio y los demás se calculan aparte
        panel = w.clean_panel
        panel.select(panel.row_of(name))
        panel.table.scrollToItem(panel.table.item(panel.row_of(name), 0))

    return prepare


def _drop_rows(tour: "Tour") -> Iterator[Condition]:
    """Limpieza → Filas, con una búsqueda hecha. No se quita ninguna."""
    yield from _clean(tour)
    w = tour.window
    w._set_rows_mode(True)
    if w._current_item().found is None:
        w.rows_panel._change(keys=("FECHA", "COD_SUCURSAL", "PRODUCTO"), outliers=("IMPORTE",))
        w._run_count(True)
        yield lambda: not w._is_busy()
    yield lambda: w._rows_worker is None


def _clean_row(w: Any, name: str) -> Cells:
    table = w.clean_panel.table
    return Cells(table, 0, table.columnCount() - 1, w.clean_panel.row_of(name))


def _filter(tour: "Tour") -> Iterator[Condition]:
    w = tour.window
    yield from _view("Filtrar")(tour)
    it = w._current_item()
    if it.active_filter is None:
        w.filter_panel.add_condition(filtros.Condition("FECHA", "gt", "31/12/2024"))
        w.filter_panel.add_condition(filtros.Condition("IMPORTE", "gt", "0"))
    if it.matched is None:
        w._run_count()
        yield lambda: not w._is_busy()
    yield lambda: w._rows_worker is None


def _query(tour: "Tour") -> Iterator[Condition]:
    w = tour.window
    yield from _section(QUERY)(tour)
    if w._query_run is None:
        w.query_panel.set_sql(SQL)
        w._run_query(SQL)
        yield lambda: not w._is_busy()
    w.query_panel.tree.expandAll()  # empiezan cerradas, y se explican los campos filtrados


def _convert(tour: "Tour") -> Iterator[Condition]:
    """Convertir, con todo lo anterior hecho aunque el recorrido empiece acá."""
    w = tour.window
    if not w._current_item() or w._current_item().active_filter is None:
        yield from _rename(tour)
        yield from _clean(tour)
        yield from _filter(tour)
    yield from _query(tour)
    w._set_source("files", "query")
    w.convert_page.txt_name.setText("ventas_por_sucursal")
    w.tabs.setCurrentIndex(CONVERT)
    yield lambda: w._estimated is not None and not w._estimate_pending()


def _results(tour: "Tour") -> Iterator[Condition]:
    w = tour.window
    if not w.results:
        yield from _convert(tour)
        w.start_batch(inspect_only=False)
        yield lambda: not w._is_busy()
    w.tabs.setCurrentIndex(RESULTS)
    w.btn_show_sql.setChecked(False)
    w.cmb_result_file.setCurrentIndex(0)


def _query_result(tour: "Tour") -> Iterator[Condition]:
    """El renglón de la consulta, con su texto a la vista."""
    yield from _results(tour)
    w = tour.window
    w.cmb_result_file.setCurrentIndex(next((i for i, r in enumerate(w.results) if r.get("kind") == "query"), 0))
    w.btn_show_sql.setChecked(True)


def _fewer_rows(tour: "Tour") -> str:
    it = tour.window._current_item()
    count = "menos filas" if it.matched is None else (
        f"<b>{cqvd.format_number(len(it.matched))} de sus {cqvd.format_number(it.header.no_of_records)} filas</b>")
    return (
        f"El filtro que cargaste en <b>Preparar salida</b> sigue activo acá. VENTAS_EJEMPLO aporta {count}, y los totales <b>no "
        "son los del archivo completo</b>.<br>Se reconoce así: la tabla está en <b>naranja</b> y dice <b>con "
        "filtro</b>. Las <b>tres rayas</b> marcan los campos filtrados: FECHA e IMPORTE."
    )


def _saved(tour: "Tour") -> str:
    files = sorted(p for p in tour.output.glob("*") if p.is_file())
    if not files:
        return "Esta vez no se guardó ningún archivo. En <b>Registro de ejecución</b> figura el motivo."
    rows = "".join(f"<br>• <b>{p.name}</b>, {cqvd._format_size(p.stat().st_size)}" for p in files)
    return f"Estos archivos se acaban de crear de verdad:{rows}<br><b>Abrir carpeta</b> muestra el archivo elegido en el Explorador."


STEPS = (
    Step("Archivos", TIP, "Te damos la bienvenida",
         "Vamos a convertir dos archivos inventados, de principio a fin. Es una ventana de práctica: <b>tus archivos y tus "
         "opciones no se tocan</b>, y al terminar se borra todo lo que se genere.<br>Avanzá con <b>Siguiente</b>, volvé con "
         "<b>Anterior</b> y salí cuando quieras. También podés usar las flechas del teclado y Esc.",
         lambda w: (), _section(FILES)),
    Step("Archivos", TIP, "1. Agregá los archivos",
         "Elegí uno o varios QVD, o una carpeta entera. También podés arrastrarlos hasta la ventana.",
         lambda w: (w.btn_add_files, w.btn_add_folder), _section(FILES)),
    Step("Archivos", TIP, "La lista te acompaña",
         "El archivo elegido es el que ves en las otras secciones. La <b>casilla</b> decide si entra en la conversión.",
         lambda w: (w.tbl_files,), _section(FILES)),
    Step("Archivos", DANGER, "Quitar y Vaciar lista",
         "Se pierden los filtros, las limpiezas y las reglas que hayas preparado. Si hay algo cargado, la aplicación pregunta "
         "antes. Los QVD <b>no</b> se borran del disco.",
         lambda w: (w.btn_remove_file, w.btn_clear_files), _section(FILES)),
    Step("Explorar", TIP, "2. Conocé los datos",
         "La <b>Vista previa</b> muestra las primeras 100 filas del original. Mirar no cambia nada.",
         lambda w: (w.tbl_preview,), _preview),
    Step("Explorar", TIP, "Estadísticas",
         "<b>Calcular</b> revisa todas las filas: distintos, vacíos, mínimo, máximo y el valor más frecuente. Al costado se "
         "dibuja el campo elegido.",
         lambda w: (w.btn_calc_stats, w.btn_compare, w.btn_export_stats), _stats),
    Step("Explorar", TIP, "Más lugar para la tabla",
         "Esta flecha <b>oculta el panel de la derecha</b>, y con otro clic vuelve. También con <b>Ctrl+Mayús+B</b>. La tienen "
         "Estadísticas, Calidad, Comparar, Filtrar y Limpieza, y cada una recuerda cómo la dejaste.<br>La lista de archivos se oculta igual, "
         "con la flecha de la izquierda o <b>Ctrl+B</b>.",
         lambda w: (w.stats_pane.button,), _stats),
    Step("Explorar", TIP, "Calidad",
         "Escribís qué tiene que cumplir cada campo y <b>Comprobar</b> cuenta las filas que fallan. Acá encontró 3 importes "
         "negativos: abajo se ven cuáles son.<br>También comprueba si un <b>CUIT</b> está bien escrito, con su dígito verificador.",
         lambda w: (w.quality_panel.table, w.quality_panel.rows_view), _quality),
    Step("Explorar", TIP, "Comparar dos versiones",
         "¿Qué cambió desde el mes pasado? Elegís los dos archivos y la <b>clave</b>, que identifica a cada fila. <b>Comparar</b> "
         "muestra las filas nuevas, las eliminadas y cada valor antes y después. Acá cambiaron 12 importes.",
         lambda w: (w.compare_panel.cards_box, w.compare_panel.rows_view), _compare),
    Step("Preparar salida", TIP, "3. Elegí los campos",
         "Destildá en <b>Exportar</b> los que no necesites. En el ejemplo, <b>COD_SUCURSAL</b> queda tachado: no va a estar en la "
         "salida.",
         lambda w: (Cells(w.tbl_fields, 0, 2),), _fields),
    Step("Preparar salida", TIP, "Cambiar el nombre de un campo",
         "Por ejemplo, para que <b>FECHA</b> salga como <b>FECHA_VENTA</b>:<br>1. Hacé <b>doble clic</b> en su celda de <b>Nombre en "
         "la salida</b>. También podés elegir el campo y apretar <b>F2</b> o <b>Cambiar campo…</b><br>2. Escribí FECHA_VENTA y "
         "aceptá.<br>El nombre nuevo queda en verde. Para volver al original, borralo.",
         lambda w: (Cells(w.tbl_fields, 2, 6, _row(w, "FECHA")),), _rename, lambda w: (w.btn_rename, Cells(w.tbl_fields, 6, 6, _row(w, "FECHA")))),
    Step("Preparar salida", TIP, "Limpieza: todos los campos, de un vistazo",
         "Cada renglón muestra un valor y cómo queda. <b>Revisión</b> dice qué falta:<br>• <b>Listo:</b> tiene acciones y no hay "
         "problemas.<br>• <b>Sugerido</b>, en gris: una propuesta. No se aplica sola y se puede descartar.<br>• <b>Elegir</b> o <b>1 aviso:</b> hay algo "
         "para mirar. <b>Con avisos</b>, arriba, muestra solo esos.",
         lambda w: (w.clean_panel.table,), _clean, lambda w: (w.clean_panel.scope,)),
    Step("Preparar salida", TIP, "Limpieza: elegí qué hacer",
         "1. Elegí el campo en la tabla. Acá, <b>NOTA</b>.<br>2. <b>Agregar acción…</b> abre un buscador con lo que sirve para ese "
         "campo, por categoría y con un color para cada una. Por ejemplo, <b>Reemplazar valores</b> cambia CORDOBA por Córdoba "
         "con una tabla.<br>3. Las acciones quedan numeradas, en el orden en que se hacen. Con la <b>✕</b> se quitan.",
         lambda w: (w.clean_panel.side,), _clean),
    Step("Preparar salida", TIP, "Limpieza: qué se genera",
         "Se agrega una columna con el mismo nombre terminado en <b>_LIMPIO</b>. Si limpiás <b>NOTA</b>, se crea "
         "<b>NOTA_LIMPIO</b>:<br>• NOTA: &lt;p&gt;Pedido repetido&lt;/p&gt;<br>• NOTA_LIMPIO: Pedido repetido<br>NOTA también sale, "
         "salvo que elijas <b>Solo copia</b>.",
         lambda w: (_clean_row(w, "NOTA"),), _clean),
    Step("Preparar salida", WARN, "Completar los vacíos",
         "<b>DESCUENTO</b> tiene filas sin dato. Se pueden completar con el <b>promedio</b>, la <b>mediana</b> (el valor del medio), "
         "el <b>más frecuente</b> o uno fijo, como 0. Acá se usó la mediana, calculada con todas las filas del archivo.<br>Es un dato "
         "que no estaba: dejá también la columna original, para distinguirlo.",
         lambda w: (_clean_row(w, "DESCUENTO"),), _clean_field("DESCUENTO", "completar_mediana")),
    Step("Preparar salida", TIP, "Columnas que no dicen nada",
         "<b>MONEDA</b> vale siempre ARS. Si una columna está vacía o tiene un solo valor, se propone <b>no exportarla</b>. El botón "
         "<b>No exportar la columna</b> la saca de la salida. El QVD no cambia.",
         lambda w: (_clean_row(w, "MONEDA"),), _clean_field("MONEDA")),
    Step("Preparar salida", WARN, "Filas repetidas y valores atípicos",
         "En <b>Filas</b> se buscan las que repiten los mismos datos y las que tienen un valor muy alejado del resto. Elegís en qué "
         "campos mirar y apretás <b>Buscar</b>: abajo se ven las filas.<br><b>Buscar no quita nada.</b> <b>Dejar una</b> y <b>Quitar</b> las "
         "sacan de la salida. <b>Marcar</b> las deja y agrega una columna que dice cuáles son.",
         lambda w: (w.rows_panel.table, w.rows_panel.side), _drop_rows, lambda w: (w.clean_mode, w.rows_panel.btn_search)),
    Step("Preparar salida", TIP, "Revisar sugerencias",
         "Abre una ventana para decidir campo por campo, viendo cómo quedaría:<br>• <b>Aceptar y seguir</b> guarda la decisión y pasa "
         "al siguiente.<br>• <b>Posponer</b> deja el campo como estaba.<br>• <b>Aceptar los … sin avisos</b> resuelve juntos los que no "
         "tienen dudas.<br>En <b>TASA</b>, <code>0.105</code> puede ser 105 o 0,105: eso lo elegís vos.",
         lambda w: (w.btn_review_clean,), _clean_field("TASA"), lambda w: (_clean_row(w, "TASA"),)),
    Step("Preparar salida", TIP, "Filtrar",
         "Cada condición es un renglón, y <b>Contar filas</b> dice cuántas cumplen. Acá quedan las ventas posteriores a 2024 "
         "con importe positivo.",
         lambda w: (w.filter_panel.table, w.filter_panel.w_combine), _filter),
    Step("Preparar salida", WARN, "El filtro cambia lo que se exporta",
         "Las filas que quedan fuera no van a la salida. Por eso el archivo termina en <b>_filtrado</b> y no reemplaza al "
         "completo. <b>Quitar filtro</b> vuelve a incluir todas.",
         # En ventanas bajas las tarjetas no se muestran.
         lambda w: (w.filter_panel.cards_box if w.filter_panel.cards_box.isVisible() else w.btn_clear_filter,), _filter),
    Step("Consultar", TIP, "4. Consultá, si lo necesitás",
         "Es opcional. Cada archivo es una tabla, a la izquierda; con la flecha se ven sus campos. Se pueden cruzar y resumir con SQL. Esta consulta suma las ventas de cada "
         "sucursal.",
         lambda w: (w.query_panel.editor,), _query),
    Step("Consultar", TIP, "Ejecutar la consulta",
         "Apretá <b>Ejecutar</b>, o <b>Ctrl + Enter</b> mientras escribís. En <b>Ejemplos</b> hay consultas armadas para empezar.",
         lambda w: (w.query_panel.btn_run,), _query),
    Step("Consultar", DANGER, "Con un filtro, la consulta usa menos filas", _fewer_rows, lambda w: (w.query_panel.tree,), _query),
    Step("Consultar", WARN, "Elegí qué filas usa la consulta",
         "• <b>Con filtros de filas:</b> solo las que cumplen los filtros de Preparar salida. Es lo que viene elegido.<br>"
         "• <b>Originales completos:</b> todas, aunque haya filtros.<br>Si lo cambiás, volvé a ejecutar la consulta.",
         lambda w: (w.query_panel.cmb_rows,), _query),
    Step("Consultar", WARN, "Revisá el resultado",
         "El renglón de arriba dice cuántas filas dio y <b>con qué filtro</b>. La pantalla muestra hasta 1.000 filas; al guardar "
         "salen todas.",
         lambda w: (w.query_panel.lbl_status, w.query_panel.results), _query),
    Step("Consultar", TIP, "Guardar la consulta o su resultado",
         "• <b>Archivo:</b> guarda el <b>texto</b> de la consulta en un .sql, o abre uno guardado.<br>• <b>Elegir formato y guardar…</b> "
         "lleva a <b>Convertir</b>, para guardar todas las filas en Parquet, CSV, Excel o DuckDB.",
         lambda w: (w.query_panel.btn_file,), _query,
         lambda w: (w.query_panel.btn_convert,)),
    Step("Convertir", TIP, "5. Elegí qué convertir",
         "Podés tildar una, dos o las tres tarjetas. Las de archivos usan los marcados en la lista: <b>procesados</b>, con lo "
         "preparado; <b>originales</b>, sin ningún cambio. En el ejemplo van los archivos procesados y la consulta.",
         lambda w: tuple(w.convert_page.cards.values()), _convert),
    Step("Convertir", TIP, "Formato y destino",
         "<b>Parquet</b> ocupa poco y conserva los tipos; <b>CSV</b> se abre en cualquier programa; <b>Excel</b> da un libro con números y fechas; <b>DuckDB</b> junta todo en "
         "una sola base. Más abajo se elige la carpeta.",
         lambda w: (w.cmb_format,), _convert),
    Step("Convertir", DANGER, "Si el archivo ya existe",
         "<b>Reemplazar</b> pisa la salida anterior y no se puede deshacer. La aplicación siempre pregunta antes. Con estas "
         "casillas podés omitir los que ya están.",
         lambda w: (w.convert_page.w_existing,), _convert),
    Step("Convertir", TIP, "Revisá antes de empezar",
         "Esta tabla dice qué archivos se van a escribir, con cuántas filas y qué va a pasar con cada uno.",
         lambda w: (w.tbl_plan,), _convert),
    Step("Convertir", TIP, "6. Convertí",
         "Al apretar <b>Siguiente</b> se convierte de verdad el ejemplo, en una carpeta temporal. Con tus archivos, el botón es "
         "este, y se puede cancelar en cualquier momento.",
         lambda w: (w.btn_convert,), _convert),
    Step("Resultados", TIP, "7. Mirá cómo salió",
         "Un renglón por cada cosa que se convirtió, también la <b>consulta</b>. Elegí uno para ver su detalle, arriba de la tabla. En los "
         "QVD, <b>0</b> diferencias significa que la salida coincide con el original.",
         lambda w: (w.tbl_batch,), _results),
    Step("Resultados", TIP, "El detalle de una consulta",
         "Al elegir la consulta, esta parte cambia:<br>• Aparece <b>Ver consulta</b>, que muestra u oculta el SQL usado.<br>• El "
         "mensaje dice <b>con qué filtros</b> se hizo, o que no hubo ninguno.",
         lambda w: (w.btn_show_sql, w.lbl_result_msg, w.txt_result_sql), _query_result),
    Step("Resultados", WARN, "Una consulta no se verifica",
         "Dice <b>No aplica</b> porque no hay un QVD igual para comparar: el resultado se arma con la consulta. Revisá vos que los "
         "números tengan sentido.",
         lambda w: (w.kpi_verify.parentWidget(),), _query_result),
    Step("Resultados", TIP, "Los archivos generados", _saved, lambda w: (w.btn_open_folder,), _results),
    Step("Resultados", DANGER, "Nuevo lote",
         "Vacía la lista y los resultados para empezar de cero. Si preparaste algo, pregunta antes. Los archivos ya guardados "
         "<b>no</b> se borran.",
         lambda w: (w.btn_new_batch,), _results),
    Step("Resultados", TIP, "Para repetirlo igual",
         "Una <b>receta</b> guarda los campos, los filtros, las limpiezas y las opciones, para usarlos otra vez sin cargar "
         "todo de nuevo.",
         lambda w: (w.btn_recipes,), _results),
    Step("Resultados", TIP, "Eso es todo",
         "Al terminar se borran los archivos de ejemplo y volvés a tu ventana, que quedó como estaba. El recorrido está siempre "
         "en <b>Ayuda</b>, completo o por sección.",
         lambda w: (w.btn_help,), _results),
)


# -- carteles ---------------------------------------------------------------------


class Bubble(QFrame):
    """El cartel. El foco no sale de sus botones: lo de atrás es solo para mirar."""

    WIDTH = 380

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("TourBubble")
        self.setFixedWidth(self.WIDTH)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(7)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.lbl_icon, self.lbl_kind, self.lbl_count = QLabel(), QLabel(), QLabel()
        self.lbl_kind.setObjectName("TourKind")
        self.lbl_count.setObjectName("TourCount")
        head.addWidget(self.lbl_icon)
        head.addWidget(self.lbl_kind, 1)
        head.addWidget(self.lbl_count)
        self.lbl_place = QLabel()
        self.lbl_place.setObjectName("TourPlace")
        self.lbl_title, self.lbl_text = QLabel(), QLabel()
        self.lbl_title.setObjectName("TourTitle")
        self.lbl_text.setTextFormat(Qt.RichText)
        for label in (self.lbl_place, self.lbl_title, self.lbl_text):
            label.setWordWrap(True)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.btn_exit, self.btn_back, self.btn_next = QPushButton("Salir"), QPushButton("Anterior"), QPushButton("Siguiente")
        self.btn_next.setObjectName("PrimaryBtn")
        self.btn_exit.setToolTip("Termina el recorrido y borra los archivos de ejemplo (Esc).")
        buttons.addWidget(self.btn_exit)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_back)
        buttons.addWidget(self.btn_next)
        lay.addLayout(head)
        lay.addWidget(self.lbl_place)
        lay.addWidget(self.lbl_title)
        lay.addWidget(self.lbl_text)
        lay.addSpacing(4)
        lay.addLayout(buttons)

    def focusNextPrevChild(self, forward: bool) -> bool:
        buttons = [b for b in (self.btn_exit, self.btn_back, self.btn_next) if b.isEnabled()]
        now = next((i for i, b in enumerate(buttons) if b.hasFocus()), 0)
        if buttons:
            buttons[(now + (1 if forward else -1)) % len(buttons)].setFocus(Qt.TabFocusReason)
        return True

    def show_step(self, step: Step, text: str, number: int, total: int, place: str) -> None:
        word, icon, color = STYLES[step.kind]
        self.setProperty("tipo", step.kind)
        for widget in (self, self.lbl_kind):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self.lbl_icon.setPixmap(iconos.pixmap(icon, color, 16, self.devicePixelRatioF()))
        self.lbl_kind.setText(word)
        self.lbl_count.setText(f"{number} de {total}")
        self.lbl_place.setText(f"Estás en: {place}")
        self.lbl_title.setText(step.title)
        self.lbl_text.setText(text)
        self.setAccessibleName(f"{word}: {step.title}. {place}")
        plain = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())
        self.setAccessibleDescription(plain)
        self.btn_next.setAccessibleDescription(f"{word}. {step.title}. {plain}")  # es lo que lee un lector de pantalla
        # Con renglones que se parten, la altura depende del ancho: `adjustSize` se queda corto.
        self.ensurePolished()
        self.setFixedHeight(self.layout().totalHeightForWidth(self.WIDTH))


class Overlay(QWidget):
    """Oscurece la ventana, ilumina un control y une el cartel con una flecha. Lo de atrás no recibe clics."""

    MARGIN, GAP = 12, 30
    DURATION = 260  # milisegundos del movimiento

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self.setObjectName("TourOverlay")
        self.setFocusPolicy(Qt.NoFocus)
        self.bubble = Bubble(self)
        self.spot = QRectF()
        self._targets: tuple[Target, ...] = ()
        self.keep: tuple[Target, ...] = ()
        self._from: tuple[QRectF, QPointF] = (QRectF(), QPointF())
        self._to = self._from
        self._move = QVariantAnimation(self)
        self._move.setStartValue(0.0)
        self._move.setEndValue(1.0)
        self._move.setEasingCurve(QEasingCurve.InOutCubic)
        self._move.valueChanged.connect(self._on_move)
        window.installEventFilter(self)
        self.setGeometry(window.rect())

    def eventFilter(self, widget, event) -> bool:
        if event.type() == QEvent.Resize:
            self.setGeometry(self.parentWidget().rect())
            QTimer.singleShot(0, lambda: self.point_to(self._targets, animate=False))
        return False

    def mousePressEvent(self, event) -> None:
        event.accept()

    mouseReleaseEvent = mouseDoubleClickEvent = mousePressEvent

    def wheelEvent(self, event) -> None:
        event.accept()

    def keyPressEvent(self, event) -> None:
        event.accept()  # Ctrl+Tab cambiaría de sección detrás del cartel

    def target_rect(self) -> QRectF:
        """El recuadro que encierra lo que se explica, recortado a lo que está a la vista."""
        found = QRect()
        for target in self._targets:
            widget = target.table if isinstance(target, Cells) else target
            if widget.isVisible() and not widget.visibleRegion().isEmpty():
                seen = widget.visibleRegion().boundingRect()
                if isinstance(target, Cells):
                    seen = target.rect()
                elif isinstance(widget, QTableWidget) and widget.rowCount():  # solo los renglones con datos
                    used = widget.horizontalHeader().height() + widget.verticalHeader().length() + 2 * widget.frameWidth()
                    seen.setHeight(min(seen.height(), used))
                found = found.united(QRect(widget.mapTo(self.parentWidget(), seen.topLeft()), seen.size()))
        return QRectF(found.adjusted(-6, -6, 6, 6).intersected(self.rect().adjusted(2, 2, -2, -2))) if found.isValid() else QRectF()

    def places(self) -> list[tuple[QRectF, str, QFont]]:
        """La solapa principal y la de adentro en las que se está, con su nombre."""
        w = self.parentWidget()
        bar = w.tabs.tabBar()
        found = [(bar, bar.tabRect(w.tabs.currentIndex()), bar.tabText(w.tabs.currentIndex()))]
        found += [(b, b.rect(), b.text()) for b in w.view_buttons if b.isVisible() and b.isChecked()]
        return [(QRectF(QRect(b.mapTo(w, r.topLeft()), r.size())), text.strip(), b.font()) for b, r, text in found]

    def place(self, spot: QRectF) -> QPointF:
        """Dónde va el cartel: al lado de lo que explica si entra; si no, donde menos lo tape."""
        w, h, m = self.bubble.width(), self.bubble.height(), self.MARGIN
        top = m + self.places()[0][0].bottom()  # la solapa principal queda siempre a la vista
        free = QRectF(m, top, max(0, self.width() - w - 2 * m), max(0, self.height() - h - m - top))

        def inside(x: float, y: float) -> QPointF:
            return QPointF(min(max(x, free.left()), free.right()), min(max(y, free.top()), free.bottom()))

        if spot.isEmpty():
            return inside((self.width() - w) / 2, (self.height() - h) / 2)
        cx, cy = spot.center().x() - w / 2, spot.center().y() - h / 2
        options = [
            inside(spot.right() + self.GAP, cy), inside(cx, spot.bottom() + self.GAP), inside(cx, spot.top() - h - self.GAP),
            inside(spot.left() - w - self.GAP, cy),
            # Sobre algo muy grande, abajo a la derecha: lo primero que se lee queda libre.
            inside(spot.right() - w - m, spot.bottom() - h - m), inside(spot.left() + m, spot.bottom() - h - m),
            # En ventanas bajas, a un costado y lo más abajo posible: así no se tapan las solapas.
            inside(spot.right() + self.GAP, self.height()), inside(spot.left() - w - self.GAP, self.height()),
        ]

        # Tapar la solapa es peor que tapar una parte de algo grande: con eso se sabe dónde se está.
        avoid = [(spot, 10), *((r, 50) for r, _text, _font in self.places())]
        for item in self.keep:
            widget, rect = (item.table, item.rect()) if isinstance(item, Cells) else (item, item.rect())
            if widget.isVisible():
                corner = widget.mapTo(self.parentWidget(), rect.topLeft())
                avoid.append((QRectF(QRect(corner, rect.size())), 30 if isinstance(item, Cells) else 3))

        def covered(p: QPointF) -> float:
            parts = [(QRectF(p.x(), p.y(), w, h).intersected(r), weight) for r, weight in avoid]
            return sum(max(0.0, part.width()) * max(0.0, part.height()) * weight for part, weight in parts)

        return min(options, key=covered)

    def point_to(self, targets: tuple[Target, ...], animate: bool = True) -> None:
        self._targets = targets
        for target in targets:
            widget = target.table if isinstance(target, Cells) else target
            parent = widget.parentWidget()
            while parent is not None:
                if isinstance(parent, QScrollArea):
                    parent.ensureWidgetVisible(widget)
                parent = parent.parentWidget()
        spot = self.target_rect()
        self._from = (QRectF(self.spot), QPointF(self.bubble.pos()))
        self._to = (spot, self.place(spot))
        self._move.stop()
        if animate and self.DURATION:
            if self._from[0].isEmpty():  # viene del centro: la luz se abre desde lo que se explica
                self._from = (QRectF(spot.center(), spot.center()), self._from[1])
            self._move.setDuration(self.DURATION)
            self._move.start()
        else:
            self._on_move(1.0)

    def _on_move(self, k: float) -> None:
        (r0, p0), (r1, p1) = self._from, self._to
        self.spot = QRectF(r0.topLeft() + (r1.topLeft() - r0.topLeft()) * k, r0.bottomRight() + (r1.bottomRight() - r0.bottomRight()) * k)
        self.bubble.move((p0 + (p1 - p0) * k).toPoint())
        self.update()

    def arrow(self) -> Optional[tuple[QPointF, QPointF]]:
        """De dónde a dónde va la flecha, o None si el cartel está encima de lo que explica."""
        box = QRectF(self.bubble.geometry())
        if self.spot.isEmpty() or box.intersects(self.spot):
            return None

        def near(rect: QRectF, p: QPointF) -> QPointF:
            return QPointF(min(max(p.x(), rect.left()), rect.right()), min(max(p.y(), rect.top()), rect.bottom()))

        end = near(self.spot, box.center())
        start = near(box.adjusted(14, 14, -14, -14), end)
        return start, end

    def _paint_places(self, painter: QPainter) -> None:
        """Las solapas en las que se está se ven como etiquetas blancas: así resaltan sobre lo oscurecido."""
        for rect, text, font in self.places():
            painter.setFont(font)
            pill = rect.adjusted(2, 3, -2, -3)
            painter.setPen(QPen(QColor(tema.ACTION), 2))
            painter.setBrush(QColor(tema.PANEL))
            painter.drawRoundedRect(pill, 6, 6)
            painter.setPen(QColor(tema.ACTION_DARK))
            painter.drawText(pill, Qt.AlignCenter, text)
        painter.setBrush(Qt.NoBrush)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        light = QPainterPath()
        if not self.spot.isEmpty():
            light.addRoundedRect(self.spot, 8, 8)
        dark = QColor(tema.SHELL)
        dark.setAlpha(150)
        painter.fillPath(shade.subtracted(light), dark)
        self._paint_places(painter)
        color = QColor(STYLES[self.bubble.property("tipo") or TIP][2])
        if self.spot.isEmpty():
            return
        painter.setPen(QPen(QColor(tema.PANEL), 5))
        painter.drawPath(light)
        painter.setPen(QPen(color, 3))
        painter.drawPath(light)
        line = self.arrow()
        if line is None:
            return
        start, end = line
        step = end - start
        size = max(1.0, (step.x() ** 2 + step.y() ** 2) ** 0.5)
        unit = QPointF(step.x() / size, step.y() / size)
        side = QPointF(-unit.y(), unit.x())
        head = QPolygonF([end, end - unit * 15 + side * 9, end - unit * 15 - side * 9])
        for ink, extra in ((QColor(tema.PANEL), 4), (color, 0)):  # borde blanco, para que se vea sobre cualquier fondo
            painter.setPen(QPen(ink, 4 + extra, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawLine(start, end - unit * 12)
            painter.setPen(QPen(ink, 1 + extra, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(ink)
            painter.drawPolygon(head)


# -- recorrido ----------------------------------------------------------------------


def remove_old() -> None:
    """Borra carpetas de recorridos que no terminaron bien. Las de hoy pueden ser de otra ventana abierta."""
    for folder in Path(tempfile.gettempdir()).glob(PREFIX + "*"):
        try:
            if folder.is_dir() and not folder.is_symlink() and time.time() - folder.stat().st_mtime > 86_400:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass


class Tour(QObject):
    """Lleva la ventana de ejemplo de un paso a otro. `finished` avisa cuando ya se borró lo generado."""

    finished = pyqtSignal(bool)  # si se pudo borrar todo

    def __init__(self, make_window: Callable[[], Any], section: str = "") -> None:
        """`make_window` crea una ventana principal nueva, sin configuración. `section`: solo los pasos de esa sección."""
        super().__init__()
        remove_old()
        self.folder = Path(tempfile.mkdtemp(prefix=PREFIX))
        self.output = self.folder / "salida"
        self.output.mkdir()
        self.sources = ejemplo.create(self.folder)
        self.steps = tuple(s for s in STEPS if not section or s.section == section)
        self.index = -1
        self._pending: Optional[Iterator[Condition]] = None
        self._condition: Optional[Condition] = None
        self._deadline, self._tries, self._ended = 0.0, 0, False
        w = self.window = make_window()
        w.setWindowTitle("Recorrido guiado · ventana de práctica, con archivos inventados")
        w.setWindowModality(Qt.ApplicationModal)
        w.setAcceptDrops(False)
        w._confirm_close = lambda: True  # es una práctica: no hay nada que perder
        w._ask_existing_outputs = lambda _paths: "replace"
        for shortcut in w.findChildren(QShortcut):
            shortcut.setEnabled(False)
        self.overlay = Overlay(w)
        self.bubble = self.overlay.bubble
        self.bubble.btn_next.clicked.connect(self.forward)
        self.bubble.btn_back.clicked.connect(self.back)
        self.bubble.btn_exit.clicked.connect(self.stop)
        for key, action in ((Qt.Key_Right, self.forward), (Qt.Key_Left, self.back), (Qt.Key_Escape, self.stop)):
            QShortcut(QKeySequence(key), w, activated=action)
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._advance)
        w.installEventFilter(self)

    def eventFilter(self, widget, event) -> bool:
        if event.type() == QEvent.Hide and not event.spontaneous() and not self._ended:
            self._ended = True  # se cerró, con Salir o con la cruz
            self._timer.stop()
            QTimer.singleShot(0, self._clean_up)
        return False

    def start(self) -> None:
        self.window.show()
        self.overlay.setGeometry(self.window.rect())
        self.overlay.show()
        self.overlay.raise_()
        self.go(0)

    def forward(self) -> None:
        if not self.bubble.btn_next.isEnabled():
            return
        if self.index + 1 < len(self.steps):
            self.go(self.index + 1)
        else:
            self.stop()

    def back(self) -> None:
        if self.bubble.btn_back.isEnabled():
            self.go(self.index - 1)

    def stop(self) -> None:
        """Se puede salir siempre, también a mitad de una conversión: se cancela y después se borra todo."""
        self._timer.stop()
        self.bubble.setEnabled(False)
        self.window.close()

    def go(self, index: int) -> None:
        self.index = index
        for button in (self.bubble.btn_next, self.bubble.btn_back):
            button.setEnabled(False)
        self.bubble.lbl_count.setText("Un momento…")
        self._pending, self._condition = self.steps[index].prepare(self), None
        self._deadline = time.monotonic() + WAIT
        self._advance()

    def _advance(self) -> None:
        """Sigue con lo que falta para el paso. Mientras espera algo, vuelve cada 40 ms."""
        while self._pending is not None:
            if self._condition is not None and not self._condition() and time.monotonic() < self._deadline:
                self._timer.start()
                return
            try:
                self._condition = next(self._pending)
            except StopIteration:
                self._pending = None
            except Exception:  # noqa: BLE001 - si un paso no se pudo preparar, el cartel se muestra igual y se puede seguir
                logging.getLogger(__name__).exception("Paso del recorrido: %s", self.steps[self.index].title)
                self._pending = None
        self._timer.stop()
        QTimer.singleShot(0, self._show_step)  # primero se acomoda lo que cambió en la ventana

    def _show_step(self) -> None:
        if self._ended or self._pending is not None:
            return
        step, last = self.steps[self.index], self.index + 1 == len(self.steps)
        text = step.text if isinstance(step.text, str) else step.text(self)
        place = " › ".join(name for _rect, name, _font in self.overlay.places())
        self.bubble.show_step(step, text, self.index + 1, len(self.steps), place)
        self.bubble.btn_back.setEnabled(self.index > 0)
        self.bubble.btn_next.setEnabled(True)
        self.bubble.btn_next.setText("Terminar" if last else "Siguiente")
        self.overlay.raise_()
        self.overlay.keep = step.keep(self.window)
        self.overlay.point_to(step.target(self.window))
        self.bubble.btn_next.setFocus()

    def _clean_up(self) -> None:
        """Borra la carpeta temporal. Si otro programa tiene un archivo tomado, insiste unos segundos."""
        shutil.rmtree(self.folder, ignore_errors=True)
        self._tries += 1
        if self.folder.exists() and self._tries < 20:
            QTimer.singleShot(250, self._clean_up)
            return
        self.finished.emit(not self.folder.exists())
