"""Lista de archivos: cómo se ve cada uno en el panel lateral, y la sección «Archivos» con el resumen del lote."""

from __future__ import annotations

from typing import Any

from PyQt5.QtCore import QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt5.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import conversor_qvd as cqvd
import filtros
import iconos
import tema
from ayudas_qt import filling, font

FILE_ROLE = Qt.UserRole + 20  # (nombre, filas y tamaño, marcas)

Mark = tuple[str, tuple[str, str]]  # texto y sus colores: fondo y letra


def file_marks(it: Any) -> list[Mark]:
    """Qué tiene de particular un archivo de la lista."""
    marks: list[Mark] = []
    if it.row_filter.conditions:
        try:
            if it.kinds:  # sin los tipos todavía no se puede saber si está bien
                filtros.validate(it.row_filter, it.kinds)
            marks.append(("Con filtro", tema.TYPE_COLORS["fecha"]))
        except filtros.FilterError:
            marks.append(("Filtro incompleto", (tema.CAUTION_SOFT, tema.CAUTION)))
    if it.drop.active is not None:
        marks.append(("Quita filas" if it.drop.only_removes is not None else "Marca filas", tema.TYPE_COLORS["fecha"]))
    if it.new_fields:
        n = len(it.new_fields)
        marks.append((f"{n} campo{'' if n == 1 else 's'} nuevo{'' if n == 1 else 's'}", (tema.CAUTION_SOFT, tema.CAUTION)))
    if it.excluded:
        marks.append((f"{len(it.excluded)} sin exportar", tema.NEUTRAL))
    if it.renames or it.duals:
        n = len(it.renames.keys() | it.duals.keys())
        marks.append((f"{n} cambiado{'' if n == 1 else 's'}", tema.TYPE_COLORS["numero"]))
    if it.clean_cols:
        marks.append((f"{len(it.clean_cols)} con limpieza", (tema.POSITIVE, tema.POSITIVE_TEXT)))
    if not it.included:
        marks.append(("Fuera del lote", tema.NEUTRAL))
    return marks


def rows_text(it: Any) -> str:
    """Filas del archivo; con un filtro ya contado, cuántas lo cumplen."""
    total = cqvd.format_number(it.header.no_of_records)
    if it.query_filter is None:
        return f"{total} filas"
    if it.matched is None:
        return f"{total} filas, {'filtro' if it.row_filter.conditions else 'salida'} sin contar"
    return f"{cqvd.format_number(len(it.matched))} de {total} filas"


class FileDelegate(QStyledItemDelegate):
    """Dibuja un archivo en dos o tres renglones: nombre, filas y tamaño, y marcas."""

    PAD, LINE, CHIP = 6, 18, 18

    @classmethod
    def height(cls, marks: list[Mark]) -> int:
        return 2 * cls.PAD + 2 * cls.LINE + (cls.CHIP + 5 if marks else 0)

    def sizeHint(self, option, index) -> QSize:
        data = index.data(FILE_ROLE)
        return QSize(120, self.height(data[2])) if data else super().sizeHint(option, index)

    def paint(self, painter: QPainter, option, index) -> None:
        option.state &= ~QStyle.State_HasFocus  # el foco ya se ve en la fila resaltada y en el borde de la lista
        data = index.data(FILE_ROLE)
        if not data:
            super().paint(painter, option, index)
            return
        name, detail, marks = data
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        selected, enabled = bool(opt.state & QStyle.State_Selected), bool(opt.state & QStyle.State_Enabled)
        painter.save()
        area = option.rect.adjusted(4, self.PAD, -6, -self.PAD)
        line = QRect(area.left(), area.top(), area.width(), self.LINE)
        for text, weight, points, color in (
            (name, QFont.DemiBold, tema.PT, tema.SELECTED_TEXT if selected else tema.TEXT),
            (detail, QFont.Normal, tema.PT_SMALL, tema.MUTED),
        ):
            painter.setFont(font(weight, points))
            painter.setPen(QColor(color if enabled else tema.DISABLED_TEXT))
            painter.drawText(line, Qt.AlignLeft | Qt.AlignVCenter, painter.fontMetrics().elidedText(text, Qt.ElideMiddle, line.width()))
            line.translate(0, self.LINE)
        self._paint_marks(painter, marks, area.left(), line.top() + 4, area.right())
        painter.restore()

    def _paint_marks(self, painter: QPainter, marks: list[Mark], x: int, y: int, right: int) -> None:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(font(QFont.DemiBold, tema.PT_SMALL))
        metrics = QFontMetrics(painter.font())
        for i, (text, (back, ink)) in enumerate(marks):
            width = metrics.horizontalAdvance(text) + 12
            rest = metrics.horizontalAdvance(f"+{len(marks) - i}") + 12 if i < len(marks) - 1 else 0
            last = x + width + (rest + 4 if rest else 0) > right and i > 0
            if last:  # no entran todas: dice cuántas faltan
                text, (back, ink) = f"+{len(marks) - i}", tema.NEUTRAL
                width = metrics.horizontalAdvance(text) + 12
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(back))
            painter.drawRoundedRect(QRectF(x, y, width, self.CHIP), 5, 5)
            painter.setPen(QColor(ink))
            painter.drawText(QRect(x, y, width, self.CHIP), Qt.AlignCenter, text)
            if last:
                return
            x += width + 4


class FilesPage(QFrame):
    """Sección «Archivos»: totales, cómo agregar y la configuración de cada archivo del lote."""

    recipe_requested = pyqtSignal()
    include_all_requested = pyqtSignal(bool)
    file_selected = pyqtSignal(int)
    file_opened = pyqtSignal(int)

    COLUMNS = ("Archivo", "Lote", "Filas", "Columnas en la salida", "Tamaño", "Cambios")

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("class", "Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        title = QLabel("Archivos de entrada")
        title.setProperty("class", "PageTitle")
        lay.addWidget(title)

        self.tiles = QWidget()
        self.tiles.setObjectName("InlineOpts")
        row = QHBoxLayout(self.tiles)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self._values: list[QLabel] = []
        for text, icon, tip in (
            ("Cargados", "carpeta", "Archivos de la lista."),
            ("Incluidos en el lote", "verificado", "Archivos tildados: los que se van a convertir."),
            ("Con filtro", "filtro", "Archivos de los que se exporta solo una parte de las filas."),
            ("Filas cargadas", "filas", "Suma de las filas de todos los archivos de la lista."),
            ("Filas incluidas", "convertir", "Suma de las filas de los archivos tildados, antes de aplicar los filtros."),
        ):
            tile = QFrame()
            tile.setProperty("class", "KpiCard")
            tile.setToolTip(tip)
            across = QHBoxLayout(tile)
            across.setContentsMargins(10, 8, 10, 8)
            across.setSpacing(10)
            picture = QLabel()
            picture.setPixmap(iconos.pixmap(icon, tema.ACTION, 24, self.devicePixelRatioF()))
            t_lay = QVBoxLayout()
            t_lay.setSpacing(0)
            across.addStretch(1)
            across.addWidget(picture)
            across.addLayout(t_lay)
            across.addStretch(1)
            value, label = QLabel("0"), QLabel(text)
            value.setProperty("class", "KpiValue")
            label.setProperty("class", "KpiTitle")
            t_lay.addWidget(value)
            t_lay.addWidget(label)
            row.addWidget(tile, 1)
            self._values.append(value)
        lay.addWidget(self.tiles)

        drop = QFrame()
        drop.setObjectName("DropHint")
        d_lay = QHBoxLayout(drop)
        d_lay.setContentsMargins(16, 10, 16, 10)
        d_lay.setSpacing(14)
        picture = QLabel()
        picture.setPixmap(iconos.pixmap("carpeta_nueva", tema.ACTION, 32, self.devicePixelRatioF()))
        texts = QVBoxLayout()
        texts.setSpacing(2)
        head = QLabel("Arrastrá tus QVD o una carpeta a esta ventana")
        head.setProperty("class", "CardTitle")
        self.lbl_how = QLabel("")
        self.set_list_visible(True)
        self.lbl_how.setProperty("class", "Muted")
        self.lbl_how.setWordWrap(True)
        texts.addWidget(head)
        texts.addWidget(self.lbl_how)
        self.btn_recipe = QPushButton("Abrir receta…")
        iconos.set_icon(self.btn_recipe, "recetas")
        self.btn_recipe.clicked.connect(self.recipe_requested)
        d_lay.addWidget(picture)
        d_lay.addLayout(texts, 1)
        d_lay.addWidget(self.btn_recipe)
        lay.addWidget(drop)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        sub = QLabel("Configuración por archivo")
        sub.setProperty("class", "CardTitle")
        self.btn_include_all = QPushButton("Incluir todos")
        self.btn_exclude_all = QPushButton("Excluir todos")
        self.btn_include_all.clicked.connect(lambda: self.include_all_requested.emit(True))
        self.btn_exclude_all.clicked.connect(lambda: self.include_all_requested.emit(False))
        bar.addWidget(sub)
        bar.addStretch(1)
        for button in (self.btn_include_all, self.btn_exclude_all):
            bar.addWidget(button)
        lay.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setAccessibleName("Configuración por archivo")
        self.table.setToolTip("Doble clic o Enter en un archivo para preparar su salida.")
        for c in range(len(self.COLUMNS)):
            side = Qt.AlignRight if c in (2, 3, 4) else Qt.AlignLeft
            self.table.horizontalHeaderItem(c).setTextAlignment(side | Qt.AlignVCenter)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setMinimumHeight(96)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setStretchLastSection(True)
        self.table.currentCellChanged.connect(lambda r, _c, before, _b: r != before and r >= 0 and self.file_selected.emit(r))
        self.table.itemActivated.connect(lambda item: self.file_opened.emit(item.row()))
        self.table.setTabKeyNavigation(False)
        lay.addWidget(self.table, 1)
        self.refresh([], -1)

    def refresh(self, items: list, current: int) -> None:
        included = [it for it in items if it.included]
        for label, value in zip(self._values, (
            len(items), len(included), sum(it.query_filter is not None for it in items),
            sum(it.header.no_of_records for it in items), sum(it.header.no_of_records for it in included),
        )):
            label.setText(cqvd.format_number(value))
        self.btn_include_all.setEnabled(len(included) < len(items))
        self.btn_exclude_all.setEnabled(bool(included))
        self.table.blockSignals(True)
        self.table.setRowCount(len(items))
        with filling(self.table):
            self._fill(items)
        self.table.blockSignals(False)
        self.select(current)

    def _fill(self, items: list) -> None:
        for r, it in enumerate(items):
            try:
                columns = cqvd.format_number(it.output_width)
            except cqvd.SelectionError:
                columns = "Revisar"
            changes = ", ".join(text for text, _colors in file_marks(it) if text != "Fuera del lote")
            cells = (
                it.path.name, "Incluido" if it.included else "Excluido", rows_text(it).replace(" filas", ""), columns,
                cqvd._format_size(it.header.file_size), changes or "—",
            )
            for c, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setTextAlignment((Qt.AlignRight if c in (2, 3, 4) else Qt.AlignLeft) | Qt.AlignVCenter)
                if c == 0:
                    cell.setFont(font(QFont.DemiBold))
                    cell.setToolTip(str(it.path))
                elif c == 1:
                    cell.setForeground(QColor(tema.POSITIVE_TEXT if it.included else tema.MUTED))
                self.table.setItem(r, c, cell)

    def set_list_visible(self, visible: bool) -> None:
        """Dice cómo agregar archivos según esté a la vista o no la lista lateral, que tiene los botones."""
        self.lbl_how.setText(
            "También podés elegirlos con «Archivos…» y «Carpeta…», a la izquierda, o repetir una receta guardada." if visible
            else "Para elegirlos, usá Ctrl+O o mostrá la lista con la flecha de la izquierda. También podés repetir una receta guardada."
        )

    def select(self, row: int) -> None:
        """Marca el archivo elegido en el panel lateral, sin volver a avisar."""
        self.table.blockSignals(True)
        if 0 <= row < self.table.rowCount():
            self.table.selectRow(row)
        else:
            self.table.clearSelection()
        self.table.blockSignals(False)
