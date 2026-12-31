"""Pestaña para consultar los QVD de la lista con SQL: tablas disponibles, editor, ejemplos y resultado."""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from PyQt5.QtCore import QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionHeader,
    QTableWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import consultas
import corrector
import conversor_qvd as cqvd
import escritores
import iconos
import tema
from ayudas_qt import ignore_wheel, set_hint_color, show_in_folder

SAVE_FILTERS = {
    "Parquet (*.parquet)": ".parquet",
    "CSV (*.csv)": ".csv",
    "CSV comprimido en ZIP (*.zip)": ".zip",
    "Base DuckDB (*.duckdb)": ".duckdb",
}
CHECK_DELAY_MS = 700  # pausa al escribir antes de revisar la consulta
NAMES_MIME = "application/x-conversorqvd-nombres"
_KEYWORDS = (
    "select from where group by order having limit offset join left right full inner outer cross on using as and or not "
    "in is null like ilike between case when then else end distinct union all name with exclude replace asc desc cast "
    "try_cast qualify over partition except intersect exists natural true false filter "
    "rows preceding following unbounded current row"
).split()


TYPE_NAMES = {
    "numero": "Número", "texto": "Texto", "fecha": "Fecha", "fecha_hora": "Fecha y hora", "hora": "Hora",
    "logico": "Verdadero o falso", "otro": "Otro tipo", "vacio": "Sin datos",
}
TYPE_ICON_SIZE = QSize(28, 16)


def type_kind(arrow_type: str) -> str:
    """Clase de dato de una columna del resultado, a partir del nombre de su tipo en Arrow."""
    for kind, prefixes in (
        ("numero", ("int8", "int16", "int32", "int64", "uint", "float", "double", "halffloat", "decimal")),
        ("fecha_hora", ("timestamp",)),
        ("hora", ("time",)),
        ("fecha", ("date",)),
        ("texto", ("string", "large_string", "dictionary")),
        ("logico", ("bool",)),
    ):
        if arrow_type.startswith(prefixes):
            return kind
    return "otro"


def paint_type(p: QPainter, kind: str) -> None:
    """Dibuja en el origen la etiqueta del tipo de dato, con un color por tipo.

    El fondo la separa del nombre del campo: con letras sueltas, «ABC» parecía parte de él.
    """
    size = TYPE_ICON_SIZE
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    back, ink = tema.TYPE_COLORS.get(kind, tema.NEUTRAL)
    p.setBrush(QColor(back))
    p.drawRoundedRect(QRectF(0, 0, size.width(), size.height()), 4, 4)
    p.setBrush(Qt.NoBrush)
    pen = QPen(QColor(ink), 1.4)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    lines: tuple = ()
    if kind in ("hora", "fecha_hora"):  # reloj
        p.drawEllipse(QRectF(9, 3, 10, 10))
        lines = ((14, 5.3, 14, 8), (14, 8, 16, 9.2))
    elif kind == "fecha":  # calendario
        p.drawRoundedRect(QRectF(9, 4, 10, 9), 1, 1)
        lines = ((9, 7, 19, 7), (11.7, 2.8, 11.7, 4.6), (16.3, 2.8, 16.3, 4.6))
    elif kind == "logico":  # tilde
        lines = ((10, 8.3, 12.8, 11), (12.8, 11, 18, 5))
    else:
        font = QFont(tema.FONT)
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRectF(0, 0, size.width(), size.height()), Qt.AlignCenter, {"numero": "123", "texto": "ABC"}.get(kind, "—" if kind == "vacio" else "{ }"))
    for x1, y1, x2, y2 in lines:
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def paint_filter(p: QPainter) -> None:
    """Tres rayas, de la más larga y gruesa a la más corta y fina, como un embudo."""
    p.setRenderHint(QPainter.Antialiasing)
    for y, half, width in ((3.5, 6, 2.6), (8, 3.8, 2.0), (12, 1.6, 1.5)):
        pen = QPen(QColor(tema.FILTERED), width)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(8 - half, y), QPointF(8 + half, y))


def paint_table(p: QPainter, color: str = tema.ACTION) -> None:
    """Grilla de una tabla, solo con contorno para distinguirla de los tipos de los campos."""
    p.setRenderHint(QPainter.Antialiasing)
    green = QColor(color)
    p.setPen(Qt.NoPen)
    p.setBrush(green)
    p.drawRect(QRectF(1.5, 2, 15, 3.5))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(green, 1.3))
    p.drawRoundedRect(QRectF(1.5, 2, 15, 12), 1.5, 1.5)
    p.drawLine(QPointF(1.5, 9.8), QPointF(16.5, 9.8))
    p.drawLine(QPointF(7, 5.5), QPointF(7, 14))


def _icon(size: QSize, ratio: float, paint: Callable[[QPainter], None]) -> QIcon:
    pix = QPixmap(round(size.width() * ratio), round(size.height() * ratio))
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    paint(p)
    p.end()
    icon = QIcon()
    for mode in (QIcon.Normal, QIcon.Active, QIcon.Selected, QIcon.Disabled):
        icon.addPixmap(pix, mode)
    return icon


def type_icon(kind: str, ratio: float = 1.0) -> QIcon:
    """La etiqueta del tipo como ícono, para la escala `ratio` de la pantalla."""
    return _icon(TYPE_ICON_SIZE, ratio, lambda p: paint_type(p, kind))


def fill_fields(combo: QComboBox, fields: Iterable[tuple[str, str]]) -> None:
    """Llena un desplegable de campos, cada uno (nombre, tipo) con la etiqueta de su tipo a la izquierda."""
    icons = {k: type_icon(k, combo.devicePixelRatioF()) for k in TYPE_NAMES}
    combo.setIconSize(TYPE_ICON_SIZE)
    combo.setItemDelegate(QStyledItemDelegate(combo))  # con el común, la lista no toma los márgenes de la hoja de estilos
    combo.clear()
    for n, (name, kind) in enumerate(fields):
        combo.addItem(icons[kind], name)
        combo.setItemData(n, f"{name}\n{TYPE_NAMES[kind]}", Qt.ToolTipRole)
        combo.setItemData(n, f"{name}, {TYPE_NAMES[kind]}", Qt.AccessibleTextRole)


def table_icon(ratio: float = 1.0, filtered: bool = False) -> QIcon:
    return _icon(QSize(18, 16), ratio, lambda p: paint_table(p, tema.FILTERED if filtered else tema.ACTION))


def filter_icon(ratio: float = 1.0) -> QIcon:
    return _icon(QSize(16, 16), ratio, paint_filter)


@dataclass(frozen=True)
class FilterInfo:
    """El filtro de un archivo: su descripción y, por campo, las condiciones que lo usan."""

    text: str
    fields: dict[str, str]


class TypeHeader(QHeaderView):
    """Encabezado con el tipo a la izquierda y la flecha para ordenar a la derecha.

    Qt reduce a 16 px los íconos de un encabezado común.
    """

    PAD, GAP, ARROW = 6, 6, 9

    def __init__(self, parent: QWidget) -> None:
        super().__init__(Qt.Horizontal, parent)
        self.setSectionsClickable(True)
        self.sorted_by: Optional[tuple[int, bool]] = None  # columna y si va de mayor a menor

    def set_sorted(self, sorted_by: Optional[tuple[int, bool]]) -> None:
        self.sorted_by = sorted_by
        self.viewport().update()

    def _data(self, index: int, role: int) -> Any:
        return self.model().headerData(index, Qt.Horizontal, role)

    def _font(self) -> QFont:
        font = QFont(self.font())
        font.setBold(True)
        return font

    def sectionSizeFromContents(self, index: int) -> QSize:
        text = QFontMetrics(self._font()).horizontalAdvance(str(self._data(index, Qt.DisplayRole) or ""))
        height = super().sectionSizeFromContents(index).height()
        return QSize(text + TYPE_ICON_SIZE.width() + self.ARROW + 2 * self.GAP + 2 * self.PAD + 2, height)

    def paintSection(self, painter: QPainter, rect: QRect, index: int) -> None:
        if not rect.isValid():
            return
        option = QStyleOptionHeader()
        self.initStyleOption(option)
        option.rect, option.section = rect, index
        painter.save()
        self.style().drawControl(QStyle.CE_HeaderSection, option, painter, self)
        inner = rect.adjusted(self.PAD, 0, -self.PAD, 0)
        icon = self._data(index, Qt.DecorationRole)
        if icon is not None:
            top = inner.top() + (inner.height() - TYPE_ICON_SIZE.height()) // 2
            icon.paint(painter, QRect(QPoint(inner.left(), top), TYPE_ICON_SIZE))
            inner.setLeft(inner.left() + TYPE_ICON_SIZE.width() + self.GAP)
        self._paint_arrow(painter, inner, index)
        inner.setRight(inner.right() - self.ARROW - self.GAP)
        font = self._font()
        painter.setFont(font)
        painter.setPen(QColor(tema.HEADING_TEXT))
        text = QFontMetrics(font).elidedText(str(self._data(index, Qt.DisplayRole) or ""), Qt.ElideRight, inner.width())
        painter.drawText(inner, Qt.AlignLeft | Qt.AlignVCenter, text)
        painter.restore()

    def _paint_arrow(self, painter: QPainter, inner: QRect, index: int) -> None:
        """Contorno gris hacia abajo; verde y llena, en el sentido del orden, en la columna que ordena."""
        active = self.sorted_by is not None and self.sorted_by[0] == index
        x, y = inner.right() - self.ARROW + 1.0, inner.center().y() + 0.5
        d = 1 if not active or self.sorted_by[1] else -1
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(tema.ACTION if active else tema.CONTROL_EDGE), 1.2))
        painter.setBrush(QColor(tema.ACTION) if active else Qt.NoBrush)
        w = self.ARROW - 1
        painter.drawPolygon(QPolygonF([QPointF(x, y - 2.5 * d), QPointF(x + w, y - 2.5 * d), QPointF(x + w / 2, y + 2.5 * d)]))


def sort_order(values: list[Any], descending: bool) -> list[int]:
    """Posiciones de `values` ya ordenadas. Los vacíos van siempre al final y los empates conservan su orden."""

    def text_key(value: str) -> tuple[str, str]:
        # «á» va con la «a», y la «ñ» después de la «n»
        plain = "".join(c for c in unicodedata.normalize("NFD", value.casefold()) if c == "\u0303" or not unicodedata.combining(c))
        return plain, value

    empty = [i for i, v in enumerate(values) if v is None or v != v]
    skip = set(empty)
    full = [i for i in range(len(values)) if i not in skip]
    if all(isinstance(values[i], str) for i in full):
        full.sort(key=lambda i: text_key(values[i]), reverse=descending)
    else:
        try:
            full.sort(key=lambda i: values[i], reverse=descending)
        except TypeError:  # listas y estructuras con vacíos adentro
            full.sort(key=lambda i: str(values[i]), reverse=descending)
    return full + empty


class DataTable(QTableWidget):
    """Filas de datos numeradas, con el tipo en cada encabezado y orden con un clic."""

    def __init__(self) -> None:
        super().__init__(0, 0)
        self._columns: list[list[Any]] = []  # filas que se ven, en su orden original
        self._order: list[int] = []  # posición original de cada fila de la tabla
        self.type_header = TypeHeader(self)
        self.setHorizontalHeader(self.type_header)
        for signal in (self.type_header.sectionPressed, self.type_header.sectionEntered):
            signal.disconnect()  # el clic ordena, no selecciona toda la tabla
        self.type_header.sectionClicked.connect(self._sort_by)
        numbers = self.verticalHeader()
        numbers.setDefaultAlignment(Qt.AlignRight | Qt.AlignVCenter)
        numbers.setSectionResizeMode(QHeaderView.Fixed)

    def show_types(self, types: list[str], columns: list[list[Any]], note: str = "") -> None:
        """Agrega a la tabla, que ya tiene los datos, el tipo de cada columna y lo necesario para ordenarla."""
        icons = {k: type_icon(k, self.devicePixelRatioF()) for k in set(map(type_kind, types))}
        self._columns = columns
        self._order = list(range(self.rowCount()))
        self.type_header.set_sorted(None)
        tip = "\n".join(filter(None, ("Clic: de mayor a menor, de menor a mayor o el orden original.", note)))
        for c, arrow_type in enumerate(types):
            kind = type_kind(arrow_type)
            head = self.horizontalHeaderItem(c)
            head.setIcon(icons[kind])
            head.setToolTip(f"{head.text()}\n{TYPE_NAMES[kind]}\n{tip}")

    def _sort_by(self, column: int) -> None:
        """Ordena las filas que se ven. No vuelve a leer los datos ni cambia lo que se exporta."""
        if not 0 <= column < len(self._columns) or not self._order:
            return
        previous = self.type_header.sorted_by
        if previous is None or previous[0] != column:
            state: Optional[tuple[int, bool]] = (column, True)
        else:
            state = (column, False) if previous[1] else None
        order = list(range(len(self._order))) if state is None else sort_order(self._columns[column], state[1])
        table = self
        table.setUpdatesEnabled(False)
        try:
            table.clearSelection()
            for c in range(table.columnCount()):
                cells = {original: table.takeItem(r, c) for r, original in enumerate(self._order)}
                for r, original in enumerate(order):
                    table.setItem(r, c, cells[original])
        finally:
            table.setUpdatesEnabled(True)
        self._order = order
        self.type_header.set_sorted(state)
        table.scrollToTop()


class TablesTree(QTreeWidget):
    """Tablas y campos. Lo seleccionado se arrastra como texto SQL."""

    def sql_text(self, items: list[QTreeWidgetItem]) -> str:
        """Campos separados por comas, con el nombre de la tabla si son de varias; o los nombres de las tablas."""
        chosen = {id(i) for i in items}
        fields, tops = [], []
        for n in range(self.topLevelItemCount()):  # en el orden en que se ven
            top = self.topLevelItem(n)
            if id(top) in chosen:
                tops.append(top.data(0, Qt.UserRole))
            fields += [(top.data(0, Qt.UserRole), top.child(k).data(0, Qt.UserRole))
                       for k in range(top.childCount()) if id(top.child(k)) in chosen]
        if not fields:
            return ", ".join(tops)
        several = len({table for table, _ in fields}) > 1
        return ", ".join(f"{table}.{name}" if several else name for table, name in fields)

    def mimeTypes(self) -> list[str]:
        return ["text/plain", NAMES_MIME]

    def mimeData(self, items: list[QTreeWidgetItem]) -> QMimeData:
        data = QMimeData()
        text = self.sql_text(items)
        data.setText(text)
        data.setData(NAMES_MIME, text.encode("utf-8"))
        return data

    def startDrag(self, _actions) -> None:
        super().startDrag(Qt.CopyAction)  # con «mover», Qt sacaría los campos de la lista


class SqlEditor(QPlainTextEdit):
    def insert_names(self, text: str) -> None:
        """Agrega nombres en el cursor. Pone la coma o el espacio que falte: «SELECT A B» llamaría B al campo A."""
        cursor = self.textCursor()
        everything = self.toPlainText()
        before, after = everything[:cursor.selectionStart()], everything[cursor.selectionEnd():]
        left = re.search(r'([\w"]+|\))\s*\Z', before)
        right = re.match(r'\s*([\w"]+)', after)
        if left:
            if left.group(1).lower() not in _KEYWORDS:
                text = ", " + text
            elif not before[-1].isspace():
                text = " " + text
        if right:
            if right.group(1).lower() not in _KEYWORDS:
                text += ", "
            elif not after[0].isspace():
                text += " "
        cursor.insertText(text)
        self.setTextCursor(cursor)

    def insertFromMimeData(self, source: QMimeData) -> None:
        if source.hasFormat(NAMES_MIME):
            self.insert_names(source.text())
        else:
            super().insertFromMimeData(source)


class QueryWorker(QThread):
    """Ejecuta `func(cancelar, avisar)` en segundo plano. `finished_task`: resultado, error y si se canceló."""

    progress = pyqtSignal(str)
    finished_task = pyqtSignal(object, str, bool)

    def __init__(self, func: Callable[[threading.Event, Callable[[str], None]], Any]) -> None:
        super().__init__()
        self._func = func
        self._last = 0.0
        self.problem: Optional[corrector.Problem] = None
        self.cancel_event = threading.Event()

    def _report(self, text: str) -> None:
        now = time.monotonic()
        if now - self._last >= 0.1:  # el motor avisa en cada lote: la ventana no necesita tantos
            self._last = now
            self.progress.emit(text)

    def run(self) -> None:
        result, error, cancelled = None, "", False
        try:
            result = self._func(self.cancel_event, self._report)
        except cqvd.ConversionCancelledError:
            cancelled = True
        except consultas.QueryError as exc:
            error, self.problem = str(exc), exc.problem
        except Exception as exc:
            error = cqvd.describe_error(exc)
        self.finished_task.emit(result, error, cancelled)


class SqlHighlighter(QSyntaxHighlighter):
    def __init__(self, document) -> None:
        super().__init__(document)
        self._rules = []
        for pattern, color, bold in (
            (r"(?i)\b(?:" + "|".join(_KEYWORDS) + r")\b", tema.SQL_KEYWORD, True),
            (r"\b\d+(?:\.\d+)?\b", tema.SQL_LITERAL, False),
            (r"'(?:[^']|'')*'", tema.SQL_LITERAL, False),
            (r"--.*", tema.MUTED, False),
        ):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            if bold:
                fmt.setFontWeight(QFont.Bold)
            self._rules.append((re.compile(pattern), fmt))

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self._rules:
            for m in pattern.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), fmt)


class PickDialog(QDialog):
    """Elige una tabla y, si `with_field`, uno de sus campos."""

    def __init__(
        self, parent: QWidget, title: str, tables: list[consultas.Table], with_field: bool, table: str = "", field: str = ""
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self._tables = tables
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 14)
        lay.setSpacing(8)
        self.cmb_table, self.cmb_field = QComboBox(), QComboBox()
        ignore_wheel(self.cmb_table, self.cmb_field)
        for text, combo, visible in (("Tabla:", self.cmb_table, True), ("Campo:", self.cmb_field, with_field)):
            label = QLabel(text)
            label.setBuddy(combo)
            combo.setAccessibleName(text.rstrip(":"))
            combo.setMaxVisibleItems(20)
            for w in (label, combo):
                w.setVisible(visible)
                lay.addWidget(w)
        self.cmb_table.addItems([t.name for t in tables])
        self.cmb_table.currentIndexChanged.connect(self._fill_fields)
        self.cmb_table.setCurrentIndex(max(0, self.cmb_table.findText(table)))
        self._fill_fields()
        self.cmb_field.setCurrentIndex(max(0, self.cmb_field.findText(field)))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel, ok = QPushButton("Cancelar"), QPushButton("Aceptar")
        ok.setObjectName("AccentBtn")
        ok.setDefault(True)
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        lay.addSpacing(6)
        lay.addLayout(buttons)

    def _fill_fields(self) -> None:
        fill_fields(self.cmb_field, ((c.name, type_kind(c.type)) for c in self.table().columns))

    def table(self) -> consultas.Table:
        return self._tables[self.cmb_table.currentIndex()]

    def field(self) -> str:
        return self.cmb_field.currentText()


class QueryPanel(QWidget):
    """La ventana principal ejecuta la consulta: este panel arma el texto, pide y muestra."""

    run_requested = pyqtSignal(str)
    export_requested = pyqtSignal(str, object)  # consulta y archivo de destino
    database_requested = pyqtSignal(object)

    def __init__(self, results: DataTable) -> None:
        super().__init__()
        self.tables: list[consultas.Table] = []
        self._filters: dict[Path, FilterInfo] = {}
        self.folder: Callable[[], str] = lambda: ""  # carpeta que se propone al guardar
        self._busy = False
        self._result_path: Optional[Path] = None
        self._message, self._stale = ("", ""), ""  # texto y estado; por qué el resultado ya no corresponde
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        root.addWidget(split)

        left, lay = self._card()
        lay.addWidget(self._title("Tablas"))
        self.lbl_tables = QLabel("")
        self.lbl_tables.setProperty("class", "Muted")
        self.lbl_tables.setWordWrap(True)
        lay.addWidget(self.lbl_tables)
        self.cmb_rows = QComboBox()
        self.cmb_rows.setAccessibleName("Filas que usan las consultas")
        self.cmb_rows.setToolTip("Los filtros se cargan en Preparar salida. Los campos y las limpiezas no cambian las consultas.")
        self.cmb_rows.addItem("Con filtros de filas", True)
        self.cmb_rows.addItem("Originales completos", False)
        ignore_wheel(self.cmb_rows)
        self.cmb_rows.currentIndexChanged.connect(self._show_filters)
        lay.addWidget(self.cmb_rows)
        self.txt_tables = QLineEdit()
        self.txt_tables.setPlaceholderText("Buscar tabla o campo…")
        self.txt_tables.setAccessibleName("Buscar tabla o campo")
        self.txt_tables.setClearButtonEnabled(True)
        set_hint_color(self.txt_tables)
        self.txt_tables.textChanged.connect(self._filter_tree)
        lay.addWidget(self.txt_tables)
        self.tree = TablesTree()
        self._opened: set[str] = set()  # tablas que abrió la búsqueda
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setDragEnabled(True)
        self.tree.setDragDropMode(QAbstractItemView.DragOnly)
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(3)  # campo, posible clave y marca de filtro
        self.tree.setIconSize(TYPE_ICON_SIZE)
        self.tree.setIndentation(16)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(24)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.tree.setAccessibleName("Tablas y campos disponibles")
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.itemDoubleClicked.connect(self._insert_name)
        lay.addWidget(self.tree, 1)
        split.addWidget(left)

        right, lay = self._card()
        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(self._title("Consulta"))
        bar.addStretch(1)
        self.btn_examples = self._menu_button("Ejemplos", "Escribe por vos una consulta frecuente.")
        menu = self.btn_examples.menu()
        menu.addAction("Ver las primeras filas…", lambda: self._example("Ver las primeras filas", consultas.sql_first_rows, False))
        menu.addAction("Contar por campo…", lambda: self._example("Contar por campo", consultas.sql_count_by, True))
        menu.addAction("Buscar duplicados…", lambda: self._example("Buscar duplicados", consultas.sql_duplicates, True))
        menu.addSeparator()
        for title, entries in (
            ("Convertir tipos de datos", (
                ("Cambiar el tipo de un campo", consultas.sql_types),
                ("Texto con $ y coma decimal a número", consultas.sql_text_to_number),
                ("Texto a fecha", consultas.sql_text_to_date),
            )),
            ("Funciones de ventana", (
                ("Numerar las filas de cada grupo", consultas.sql_number_rows),
                ("Última fila de cada grupo", consultas.sql_last_of_group),
                ("Total, puesto y porcentaje de cada grupo", consultas.sql_share),
                ("Acumulado y valor anterior", consultas.sql_running_total),
            )),
        ):
            sub = menu.addMenu(title)
            for text, build in entries:
                sub.addAction(f"{text}…", lambda _=False, t=text, b=build: self._example(t, b, True))
        menu.addSeparator()
        self.menu_join = menu.addMenu("Cruzar dos archivos por")
        self.menu_union = menu.addMenu("Unir archivos con los mismos campos")
        self.btn_file = self._menu_button("Archivo", "Abre o guarda el texto de la consulta.")
        self.btn_file.menu().addAction("Abrir consulta…", self._open_sql)
        self.btn_file.menu().addAction("Guardar consulta…", self._save_sql)
        self.btn_export = self._menu_button("Exportar", "Guarda el resultado completo, no solo las filas que se ven.")
        self.act_export = self.btn_export.menu().addAction("Resultado de la consulta…", self._pick_export)
        self.act_database = self.btn_export.menu().addAction(
            "Todos los archivos de la lista a una base DuckDB…", self._pick_database
        )
        self.btn_run = QPushButton("Ejecutar")
        iconos.set_icon(self.btn_run, "ejecutar", tema.ACTION_TEXT)
        self.btn_run.setObjectName("PrimaryBtn")
        self.btn_run.setToolTip("Ejecuta la consulta y muestra las primeras filas (Ctrl+Enter)")
        self.btn_run.clicked.connect(lambda: self.run_requested.emit(self.editor.toPlainText()))
        for b in (self.btn_examples, self.btn_file, self.btn_export, self.btn_run):
            bar.addWidget(b)
        lay.addLayout(bar)

        inner = QSplitter(Qt.Vertical)
        inner.setChildrenCollapsible(False)
        self.editor = SqlEditor()
        self.editor.setObjectName("SqlEditor")
        self.editor.setAccessibleName("Consulta SQL")
        self.editor.setTabChangesFocus(True)
        set_hint_color(self.editor)
        self.editor.setPlaceholderText(
            "Escribí una consulta SQL o elegí una en «Ejemplos».\n"
            "Con doble clic en una tabla o un campo de la izquierda, su nombre se agrega acá.\n"
            "También podés seleccionar varios campos, con Ctrl o Mayús, y arrastrarlos."
        )
        self.editor.setMinimumHeight(90)
        self._highlighter = SqlHighlighter(self.editor.document())
        inner.addWidget(self.editor)
        below = QWidget()
        below.setObjectName("InlineOpts")
        blay = QVBoxLayout(below)
        blay.setContentsMargins(0, 4, 0, 0)
        blay.setSpacing(6)
        self.lbl_hint = QLabel("")
        self.lbl_hint.setObjectName("lbl_query_hint")
        self.lbl_hint.setTextFormat(Qt.PlainText)
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setAccessibleName("Aviso del corrector")
        self.btn_fix = QPushButton("Corregir")
        self.btn_fix.clicked.connect(self._apply_fix)
        self._hint_row, row = QHBoxLayout(), QHBoxLayout()
        self._status_row = row
        self._hint_row.addWidget(self.lbl_hint, 1)
        self._hint_row.addWidget(self.btn_fix, 0, Qt.AlignTop)
        blay.addLayout(self._hint_row)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("lbl_query_status")
        self.lbl_status.setTextFormat(Qt.PlainText)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.btn_open = QPushButton("Abrir carpeta")
        self.btn_open.clicked.connect(self._open_folder)
        self.btn_convert = QPushButton("Convertir resultado")
        self.btn_convert.setObjectName("AccentBtn")
        self.btn_convert.setToolTip("Va a Convertir, para elegir el formato y la carpeta y guardar el resultado completo.")
        row.addWidget(self.lbl_status, 1)
        row.addWidget(self.btn_convert, 0, Qt.AlignTop)
        row.addWidget(self.btn_open, 0, Qt.AlignTop)
        blay.addLayout(row)
        self.results = results
        self.results.setAccessibleName("Resultado de la consulta")
        blay.addWidget(self.results, 1)
        inner.addWidget(below)
        inner.setStretchFactor(0, 2)
        inner.setStretchFactor(1, 3)
        inner.setSizes([190, 330])
        lay.addWidget(inner, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([290, 950])
        self.editor.textChanged.connect(self._sync)
        self._checker: Optional[corrector.Checker] = None
        self.problem: Optional[corrector.Problem] = None
        self._checked = ""  # texto al que corresponde `problem`
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(CHECK_DELAY_MS)
        self._check_timer.timeout.connect(self.check_now)
        self.editor.textChanged.connect(self._check_later)
        self.show_message("")
        self.set_result(False)
        self.show_problem(None)
        self.set_tables([])

    # -- armado ---------------------------------------------------------------

    @staticmethod
    def _card() -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setProperty("class", "Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)
        return card, lay

    @staticmethod
    def _title(text: str) -> QLabel:
        label = QLabel(text)
        label.setProperty("class", "CardTitle")
        return label

    @staticmethod
    def _menu_button(text: str, tip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("MenuBtn")
        button.setToolTip(tip)
        button.setMenu(QMenu(button))
        return button

    # -- estado ---------------------------------------------------------------

    def set_tables(self, tables: list[consultas.Table]) -> None:
        self.tables = tables
        if self._checker is not None:
            self._checker.close()
            self._checker = None
        self._checked = ""
        self._check_timer.start()
        tops = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        opened = {top.data(0, Qt.UserRole + 1)[0] for top in tops if top.isExpanded()}
        self._opened.clear()
        self.tree.clear()
        keys = consultas.guess_keys(tables)
        icons = {k: type_icon(k, self.devicePixelRatioF()) for k in TYPE_NAMES}
        key_font = QFont(self.tree.font())
        key_font.setBold(True)
        for t in tables:
            top = QTreeWidgetItem([""])
            top.setData(0, Qt.UserRole, consultas.ident(t.name))
            top.setData(0, Qt.UserRole + 1, (t.name, ""))
            for c in t.columns:
                kind, key = type_kind(c.type), keys.get((t.name, c.name))
                child = QTreeWidgetItem([c.name, key.kind if key else ""])
                child.setIcon(0, icons[kind])
                child.setFont(1, key_font)
                child.setForeground(1, QColor(tema.ACTION if key and key.kind == "PK" else tema.CAUTION))
                tips = [c.name, TYPE_NAMES[kind]]
                child.setData(0, Qt.UserRole, consultas.ident(c.name))
                child.setData(0, Qt.UserRole + 1, (t.name, c.name))
                if c.number:
                    tips.append(f"El número de {c.source}, que también guarda un texto")
                elif c.name != c.source:
                    tips.append(f"Campo {c.source}: SQL no distingue mayúsculas y ya había otro igual")
                if key:
                    tips.append(key.detail)
                child.setData(0, Qt.UserRole + 2, "\n".join(tips))
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            top.setFirstColumnSpanned(True)
            top.setExpanded(t.name in opened)  # empiezan cerradas; al agregar otra, siguen abiertas las que estaban
        self._filter_tree()
        self._has_keys = bool(keys)
        self._show_filters()
        self.menu_join.clear()
        for join in consultas.suggest_joins(tables)[:15]:
            self.menu_join.addAction(join.describe(), lambda j=join: self.set_sql(consultas.sql_join(j)))
        self.menu_union.clear()
        for group in consultas.same_structure(tables):
            names = [t.name for t in group]
            text = ", ".join(names[:4]) + (f" y {len(names) - 4} más" if len(names) > 4 else "")
            self.menu_union.addAction(text, lambda g=group: self.set_sql(consultas.sql_union(g)))
        for menu, tip in ((self.menu_join, "No hay campos en común"), (self.menu_union, "No hay archivos con los mismos campos")):
            if menu.isEmpty():
                menu.addAction(tip).setEnabled(False)
        self._sync()

    def _filter_tree(self) -> None:
        """Deja a la vista lo que coincide. Si coincide el nombre de la tabla, se ven todos sus campos."""
        query = self.txt_tables.text().strip().lower()
        for n in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(n)
            whole = query in top.data(0, Qt.UserRole + 1)[0].lower()
            found = 0
            for k in range(top.childCount()):
                shown = whole or query in top.child(k).text(0).lower()
                top.child(k).setHidden(not shown)
                top.child(k).setSelected(top.child(k).isSelected() and shown)
                found += shown
            top.setHidden(not whole and not found)
            top.setSelected(top.isSelected() and not top.isHidden())
            name = top.data(0, Qt.UserRole + 1)[0]
            if query and found and not whole and not top.isExpanded():
                top.setExpanded(True)
                self._opened.add(name)
            elif not query and name in self._opened:
                top.setExpanded(False)  # la había abierto la búsqueda
        if not query:
            self._opened.clear()

    def use_filters(self) -> bool:
        return bool(self.cmb_rows.currentData())

    def set_filters(self, filters: dict[Path, FilterInfo]) -> None:
        """Los archivos que tienen un filtro. No rearma el árbol: conserva lo que estaba abierto."""
        if filters != self._filters:
            self._filters = filters
            self._show_filters()

    def _show_filters(self) -> None:
        active = self._filters if self.use_filters() else {}
        ratio = self.devicePixelRatioF()
        plain, filtered, mark = table_icon(ratio), table_icon(ratio, True), filter_icon(ratio)
        for i, t in enumerate(self.tables):
            top, info = self.tree.topLevelItem(i), active.get(t.path)
            top.setIcon(0, filtered if info else plain)
            top.setText(0, f"{t.name}  ({'con filtro · ' if info else ''}{cqvd.format_number(t.rows)} filas)")
            top.setToolTip(0, str(t.path) + (f"\nFiltro: {info.text}" if info else ""))
            for k, c in enumerate(t.columns):
                child, rule = top.child(k), info.fields.get(c.source) if info and not c.number else None
                child.setIcon(2, mark if rule else QIcon())
                child.setData(2, Qt.AccessibleTextRole, "con filtro" if rule else "")
                tip = child.data(0, Qt.UserRole + 2) + (f"\nFiltro: {rule}" if rule else "")
                for column in range(3):
                    child.setToolTip(column, tip)
        if not self.tables:
            text = "Agregá archivos en la sección Archivos para consultarlos."
        elif any(t.path in active for t in self.tables):
            text = "Las tablas en naranja tienen un filtro: la consulta usa solo las filas que cumplen. Las tres rayas marcan los campos filtrados."
        else:
            text = "Cada archivo de la lista es una tabla, con todas sus filas y campos."
        self.lbl_tables.setText(text + (" PK y FK son posibles claves." if self.tables and self._has_keys else ""))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync()

    def _sync(self) -> None:
        ready = not self._busy and bool(self.tables)
        written = bool(self.editor.toPlainText().strip())
        self.editor.setReadOnly(self._busy)
        self.btn_examples.setEnabled(ready)
        self.btn_file.setEnabled(not self._busy)
        self.btn_export.setEnabled(ready)
        self.act_export.setEnabled(written)
        self.btn_run.setEnabled(ready and written)
        self.btn_fix.setEnabled(not self._busy)
        self.tree.setEnabled(not self._busy)
        self.cmb_rows.setEnabled(not self._busy)
        self.btn_convert.setEnabled(not self._busy)

    def show_message(self, text: str, state: str = "", path: Optional[Path] = None) -> None:
        self._message = (text or "El resultado se ve acá.", state)
        self._result_path = path
        self.btn_open.setVisible(path is not None)
        self._show_status()

    def set_result(self, ready: bool, stale: str = "") -> None:
        """`ready`: hay un resultado que se puede convertir. `stale`: por qué el que se ve ya no corresponde."""
        self.btn_convert.setVisible(ready)
        if stale != self._stale:
            self._stale = stale
            self._show_status()

    def _show_status(self) -> None:
        text, state = self._message
        if self._stale and state != "error":
            text, state = f"{text}\n{self._stale} Volvé a ejecutarla para ver el resultado actual.", "aviso"
        self.lbl_status.setText(text)
        self.lbl_status.setProperty("estado", state)
        self.lbl_status.style().unpolish(self.lbl_status)
        self.lbl_status.style().polish(self.lbl_status)

    # -- corrector ------------------------------------------------------------

    def _check_later(self) -> None:
        if self.editor.toPlainText() != self._checked:  # el resaltado también avisa que «cambió» el texto
            self._check_timer.start()

    def check_now(self) -> None:
        """Revisa lo escrito sin leer los datos."""
        self._check_timer.stop()
        sql = self.editor.toPlainText()
        if sql == self._checked:
            return
        problem = None
        if self.tables and sql.strip():
            try:
                if self._checker is None:
                    self._checker = corrector.Checker(self.tables, consultas.ident)
                problem = self._checker.check(sql)
            except Exception:  # es una ayuda: si falla, la consulta se puede ejecutar igual
                logging.getLogger(__name__).exception("No se pudo revisar la consulta")
        self.show_problem(problem)

    def show_problem(self, problem: Optional[corrector.Problem]) -> None:
        """Subraya el error y ofrece corregirlo. Si el resultado ya lo explica, no repite el mensaje."""
        self.problem, self._checked = problem, self.editor.toPlainText()
        marks = []
        if problem is not None and problem.start >= 0:
            mark = QTextEdit.ExtraSelection()
            mark.format.setUnderlineStyle(QTextCharFormat.WaveUnderline)
            mark.format.setUnderlineColor(QColor(tema.CRITICAL))
            cursor = QTextCursor(self.editor.document())
            start, end = (len(self._checked[:n].encode("utf-16-le")) // 2 for n in (problem.start, problem.end))
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.KeepAnchor)
            mark.cursor = cursor
            marks.append(mark)
        self.editor.setExtraSelections(marks)
        repeated = problem is not None and self.lbl_status.text() == problem.message
        self.lbl_hint.setText(problem.message if problem is not None else "")
        self.lbl_hint.setVisible(problem is not None and not repeated)
        (self._status_row if repeated else self._hint_row).insertWidget(1, self.btn_fix, 0, Qt.AlignTop)
        self.btn_fix.setVisible(problem is not None and bool(problem.fixed))
        self.btn_fix.setToolTip(f"Cambia la consulta por:\n{problem.fixed}\n\nCtrl+Z la deja como estaba." if problem else "")

    def _apply_fix(self) -> None:
        if self.editor.toPlainText() != self._checked:
            self.check_now()  # se siguió escribiendo: la corrección ya no corresponde
        elif self.problem is not None and self.problem.fixed and not self._busy:
            self.set_sql(self.problem.fixed)
            self.check_now()

    def show_result(self, types: list[str], columns: list[list[Any]], partial: bool) -> None:
        note = "Ordena solo las filas que se ven. Para ordenar todas, usá ORDER BY." if partial else ""
        self.results.show_types(types, columns, note)

    def set_sql(self, sql: str) -> None:
        """Reemplaza el texto; Ctrl+Z recupera el anterior."""
        cursor = self.editor.textCursor()
        cursor.select(QTextCursor.Document)
        cursor.insertText(sql)
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()

    # -- acciones -------------------------------------------------------------

    def _insert_name(self, item: QTreeWidgetItem) -> None:
        if not self._busy:
            self.editor.insert_names(item.data(0, Qt.UserRole))
            self.editor.setFocus()

    def _selected(self) -> tuple[str, str]:
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole + 1) if item is not None else ("", "")

    def _pick(self, title: str, with_field: bool) -> Optional[tuple[consultas.Table, str]]:
        dialog = PickDialog(self, title, self.tables, with_field, *self._selected())
        return (dialog.table(), dialog.field()) if dialog.exec_() == QDialog.Accepted else None

    def _example(self, title: str, build: Callable[..., str], with_field: bool) -> None:
        picked = self._pick(title, with_field)
        if picked is not None:
            table, name = picked
            self.set_sql(build(table, name) if with_field else build(table))

    def _open_sql(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Abrir consulta", self.folder(), "Consultas SQL (*.sql);;Todos (*)")
        if path:
            try:
                self.set_sql(Path(path).read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError) as exc:
                QMessageBox.warning(self, "No se pudo abrir", cqvd.describe_error(exc))

    def _save_sql(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Guardar consulta", str(Path(self.folder()) / "consulta.sql"), "Consultas SQL (*.sql)")
        if path:
            try:
                with escritores.saving(Path(path)) as fp:
                    fp.write(self.editor.toPlainText())
            except OSError as exc:
                QMessageBox.warning(self, "No se pudo guardar", cqvd.describe_error(exc))

    def _ask_path(self, title: str, name: str, filters: dict[str, str]) -> Optional[Path]:
        raw, chosen = QFileDialog.getSaveFileName(self, title, str(Path(self.folder()) / name), ";;".join(filters))
        if not raw:
            return None
        path = Path(raw)
        try:
            if consultas.output_kind(path)[0] in {consultas.output_kind(Path("x" + s))[0] for s in filters.values()}:
                return path
        except consultas.QueryError:
            pass
        # Sin una extensión conocida se agrega la del tipo elegido; ese otro nombre todavía no se confirmó.
        path = path.with_name(path.name + filters.get(chosen, next(iter(filters.values()))))
        if path.exists() and QMessageBox.question(self, title, f"{path.name} ya existe. ¿Querés reemplazarlo?") != QMessageBox.Yes:
            return None
        return path

    def _pick_export(self) -> None:
        path = self._ask_path("Exportar el resultado", "consulta.parquet", SAVE_FILTERS)
        if path is not None:
            self.export_requested.emit(self.editor.toPlainText(), path)

    def _pick_database(self) -> None:
        path = self._ask_path("Exportar a una base DuckDB", "datos.duckdb", {"Base DuckDB (*.duckdb)": ".duckdb"})
        if path is not None:
            self.database_requested.emit(path)

    def _open_folder(self) -> None:
        if self._result_path is not None:
            if not show_in_folder(self._result_path):
                self.show_message(f"No se encontró la carpeta {self._result_path.parent}.", "error")
