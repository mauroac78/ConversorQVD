"""Piezas que comparten Calidad, Filtrar y Limpieza: tarjetas con un número, etiquetas de estado y filas de ejemplo."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import QItemSelectionModel, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter
from PyQt5.QtWidgets import (
    QAbstractItemView, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QScrollArea, QSizePolicy, QSplitter, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QToolButton, QVBoxLayout, QWidget,
)

import iconos
import tema
from ayudas_qt import ElidedLabel, font, resize_to_screen
from panel_consulta import DataTable

OK, ERROR, CAUTION, NEUTRAL, INFO = "ok", "error", "aviso", "neutro", "dato"
TONES = {
    OK: (tema.POSITIVE, tema.POSITIVE_TEXT), ERROR: (tema.CRITICAL_SOFT, tema.CRITICAL),
    CAUTION: (tema.CAUTION_SOFT, tema.CAUTION), NEUTRAL: tema.NEUTRAL, INFO: tema.TYPE_COLORS["fecha"],
}
ICON_COLORS = {
    "": tema.ACTION, OK: tema.ACTION, ERROR: tema.CRITICAL, CAUTION: tema.CAUTION, NEUTRAL: tema.MUTED, INFO: tema.SQL_KEYWORD,
}
TONE_ROLE = Qt.UserRole + 30


def set_state(widget: QWidget, prop: str, value: str) -> None:
    """Cambia una propiedad que usa la hoja de estilos."""
    if (widget.property(prop) or "") != value:
        widget.setProperty(prop, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


class IndicatorCard(QPushButton):
    """Un ícono, un número y su título, centrados. Si es `clickable`, sirve para filtrar y queda marcada."""

    def __init__(self, title: str, icon: str, tone: str = "", tip: str = "", clickable: bool = False) -> None:
        super().__init__()
        self.setObjectName("IndicatorCard")
        self.title = title
        self.setCheckable(clickable)
        self.setToolTip(tip)
        if not clickable:
            self.setProperty("fija", True)  # solo informa: no se ilumina como un botón
            self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay, texts = QHBoxLayout(self), QVBoxLayout()
        lay.setContentsMargins(4, 7, 4, 7)
        lay.setSpacing(8)
        texts.setSpacing(0)
        self.lbl_title, self.lbl_value, self.lbl_icon = QLabel(title), QLabel("—"), QLabel()
        self.lbl_icon.setPixmap(iconos.pixmap(icon, ICON_COLORS[tone], 24, self.devicePixelRatioF()))
        self.lbl_title.setProperty("class", "Muted")
        self.lbl_value.setObjectName("IndicatorValue")
        self.lbl_value.setProperty("tono", tone)
        texts.addWidget(self.lbl_value)
        texts.addWidget(self.lbl_title)
        lay.addStretch(1)
        lay.addWidget(self.lbl_icon)
        lay.addLayout(texts)
        lay.addStretch(1)
        for label in (self.lbl_title, self.lbl_value, self.lbl_icon):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.set_value("—")

    def sizeHint(self) -> QSize:
        return QSize(120, self.layout().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(70, self.layout().sizeHint().height())

    def resizeEvent(self, event) -> None:
        """En una tarjeta angosta queda el texto, que es lo que dice qué se cuenta."""
        super().resizeEvent(event)
        self.lbl_icon.setVisible(self.width() >= max(l.sizeHint().width() for l in (self.lbl_title, self.lbl_value)) + 24 + 8 + 8)

    def set_value(self, text: str) -> None:
        self.lbl_value.setText(text)
        self.setAccessibleName(f"{self.title}: {text}")


class PillDelegate(QStyledItemDelegate):
    """Dibuja el estado de una fila como una etiqueta de color, con su símbolo y su texto."""

    def paint(self, painter: QPainter, option, index) -> None:
        tone = index.data(TONE_ROLE)
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.State_HasFocus
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        if not tone:
            return
        back, ink = TONES[tone]
        area = option.rect.adjusted(6, 4, -6, -4)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(back))
        painter.drawRoundedRect(QRectF(area), 5, 5)
        painter.setFont(font(QFont.DemiBold, tema.PT_SMALL))
        painter.setPen(QColor(ink if opt.state & QStyle.State_Enabled else tema.DISABLED_TEXT))
        painter.drawText(area, Qt.AlignCenter, painter.fontMetrics().elidedText(text, Qt.ElideRight, area.width()))
        painter.restore()


class ListTable(QTableWidget):
    """La columna `stretch` ocupa lo que sobra, pero nunca menos que `LEAST`; sin lugar, `optional` se oculta."""

    LEAST = 130

    def __init__(self, columns: int, stretch: int, optional: int) -> None:
        super().__init__(0, columns)
        self._stretch, self._optional = stretch, optional
        self._shared: tuple[int, ...] = (stretch,)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit()

    def share_width(self, columns: tuple[int, ...]) -> None:
        """Esas columnas llevan textos largos: se reparten por igual lo que sobra."""
        self._shared = columns
        for c in columns:
            self.horizontalHeader().setSectionResizeMode(c, QHeaderView.Fixed)
        self.fit()

    def fit(self) -> None:
        """Reparte el ancho según el contenido."""
        width = self.viewport().width()
        self.setColumnHidden(self._optional, width < 520)
        flexible = [c for c in self._shared if not self.isColumnHidden(c)]
        others = sum(self.columnWidth(c) for c in range(self.columnCount()) if c not in flexible and not self.isColumnHidden(c))
        least = self.LEAST if len(flexible) == 1 else 90
        for c in flexible:
            if c != self._stretch:
                self.setColumnWidth(c, max(least, (width - others) // len(flexible)))
        taken = others + sum(self.columnWidth(c) for c in flexible if c != self._stretch)
        self.setColumnWidth(self._stretch, max(least, width - taken))


def list_table(
    name: str, columns: tuple[tuple[str, str, bool], ...], stretch: int, pill: int, optional: int
) -> ListTable:
    """Tabla de reglas o condiciones: una fila elegida, sin edición. Cada columna es (título, ayuda, a la derecha)."""
    table = ListTable(len(columns), stretch, optional)
    table.setAccessibleName(name)
    table.setHorizontalHeaderLabels([title for title, _tip, _right in columns])
    for c, (_title, tip, right) in enumerate(columns):
        head = table.horizontalHeaderItem(c)
        head.setToolTip(tip)
        head.setTextAlignment((Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignVCenter)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setTabKeyNavigation(False)
    table.setWordWrap(False)
    table.setShowGrid(False)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    table.setMinimumSize(200, 60)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(30)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.Fixed)
    table.horizontalHeader().setSectionResizeMode(pill, QHeaderView.Fixed)
    longest = QFontMetrics(font(QFont.DemiBold, tema.PT_SMALL)).horizontalAdvance("? Sin comprobar")
    table.setColumnWidth(pill, max(104, longest + 20))
    table.setItemDelegateForColumn(pill, PillDelegate(table))
    return table


def card_title(text: str, icon: str, ratio: float) -> tuple[QHBoxLayout, ElidedLabel]:
    head, picture, label = QHBoxLayout(), QLabel(), ElidedLabel(text)
    head.setSpacing(8)
    picture.setPixmap(iconos.pixmap(icon, tema.ACTION, 18, ratio))
    label.setProperty("class", "CardTitle")
    head.addWidget(picture)
    head.addWidget(label, 1)
    return head, label


class Segment(QWidget):
    """Opciones pegadas de las que se elige una. `chosen` avisa solo lo que elige la persona."""

    chosen = pyqtSignal(object)

    def __init__(self, options: tuple[tuple[object, str], ...], name: str) -> None:
        super().__init__()
        self.setAccessibleName(name)
        self.setObjectName("FilterPanel")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.buttons: dict[object, QPushButton] = {}
        for i, (key, text) in enumerate(options):
            button = QPushButton(text)
            button.setObjectName("SegmentBtn")
            button.setProperty("lugar", "primero" if i == 0 else "ultimo" if i == len(options) - 1 else "medio")
            button.setCheckable(True)
            button.clicked.connect(lambda _on, k=key: self._click(k))
            lay.addWidget(button, 1)
            self.buttons[key] = button
            self.set_text(key, text)

    def _click(self, key: object) -> None:
        self.set(key)
        self.chosen.emit(key)

    def set(self, key: object) -> None:
        """Marca una opción. None: ninguna."""
        for k, button in self.buttons.items():
            button.setChecked(key is not None and k == key)

    def set_text(self, key: object, text: str) -> None:
        button = self.buttons[key]
        button.setText(text)
        # La elegida va en negrita: se reserva ese ancho para que no se corte ni se mueva.
        button.setMinimumWidth(QFontMetrics(font(QFont.DemiBold)).horizontalAdvance(text) + 26)


_TYPE_NAMES = {"texto": "Texto", "numero": "Número", "fecha": "Fecha"}


def type_pill() -> QLabel:
    label = QLabel("")
    label.setAlignment(Qt.AlignCenter)
    label.setMinimumWidth(64)
    label.setObjectName("TypePill")
    return label


def set_type(label: QLabel, kind: str) -> None:
    """La clase de dato, con su color: texto, numero o fecha. '' la oculta."""
    label.setText(_TYPE_NAMES.get(kind, ""))
    label.setVisible(bool(kind))
    set_state(label, "clase", kind)


class SideCard(QFrame):
    """Tarjeta de la derecha, para editar lo elegido en la tabla. En ventanas bajas se desplaza."""

    def __init__(self, title: str, icon: str = "ajustes") -> None:
        super().__init__()
        self.setProperty("class", "Card")
        self.setMinimumWidth(228)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 6, 8)
        outer.setSpacing(6)
        self.head, self.lbl_title = card_title(title, icon, self.devicePixelRatioF())
        outer.addLayout(self.head)
        page = QWidget()
        page.setObjectName("ChartPage")
        self.body = QVBoxLayout(page)
        self.body.setContentsMargins(0, 0, 6, 0)
        self.body.setSpacing(6)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("ChartScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        self.scroll.setWidget(page)
        outer.addWidget(self.scroll, 1)

    def add_section(self, title: str, icon: str) -> None:
        line = QFrame()
        line.setObjectName("CardLine")
        line.setFixedHeight(1)
        self.body.addSpacing(6)
        self.body.addWidget(line)
        self.body.addSpacing(4)
        self.body.addLayout(card_title(title, icon, self.devicePixelRatioF())[0])


class EdgeToggle(QToolButton):
    """Flecha chica, al borde de un panel, para ocultarlo o volver a mostrarlo."""

    WIDTH = 14

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("SideToggle")
        self.setFixedSize(self.WIDTH, 44)
        self.setIconSize(QSize(14, 14))
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)

    def describe(self, to_left: bool, name: str, tip: str) -> None:
        self.setIcon(QIcon(iconos.pixmap("plegar" if to_left else "desplegar", tema.MUTED, 14, self.devicePixelRatioF())))
        self.setAccessibleName(name)
        self.setToolTip(tip)


class SidePane(QWidget):
    """Lo que va a la derecha de un `QSplitter`, con una flecha para ocultarlo y darle el lugar al contenido principal."""

    def __init__(self, side: QWidget, what: str) -> None:
        super().__init__()
        self.setObjectName("FilterPanel")
        self.side, self._what, self._width, self.hidden_side = side, what, 0, False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.button = EdgeToggle()
        self.button.clicked.connect(self.toggle)
        lay.addWidget(self.button, 0, Qt.AlignVCenter)
        lay.addWidget(side, 1)
        self._describe()

    def _describe(self) -> None:
        verb, tip = ("Mostrar", "Vuelve a mostrar") if self.hidden_side else ("Ocultar", "Oculta")
        self.button.describe(self.hidden_side, f"{verb} {self._what}",
                             f"{tip} {self._what}{'' if self.hidden_side else ', para ganar lugar'} (Ctrl+Mayús+B)")

    def toggle(self) -> None:
        self.set_hidden(not self.hidden_side)

    def set_hidden(self, hidden: bool) -> None:
        if hidden == self.hidden_side:
            return
        self.hidden_side = hidden
        focused = self.window().focusWidget()
        if hidden:
            self._width = self.width()
            if focused is not None and self.side.isAncestorOf(focused):
                self.button.setFocus()  # el control que tenía el foco deja de verse
        self.side.setVisible(not hidden)
        self.setMaximumWidth(EdgeToggle.WIDTH if hidden else 16777215)
        self._describe()
        split = self.parentWidget()
        if isinstance(split, QSplitter):
            split.handle(split.indexOf(self)).setEnabled(not hidden)
            total = sum(split.sizes())
            width = EdgeToggle.WIDTH if hidden else self._width
            if total and width:
                split.setSizes([total - width, width])


class RowsView(QWidget):
    """Filas del archivo, con un título, cuántas se ven y un botón."""

    def __init__(self, button: str, name: str) -> None:
        super().__init__()
        self.setObjectName("FilterPanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(4)
        head, self.lbl_title = card_title("", "inspeccionar", self.devicePixelRatioF())
        self.lbl_count = QLabel("")
        self.lbl_count.setProperty("class", "Muted")
        self.button = QPushButton(button)
        self.button.setObjectName("AccentBtn")
        head.addWidget(self.lbl_count)
        head.addWidget(self.button)
        lay.addLayout(head)
        self.table = DataTable()
        self.table.setAccessibleName(name)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setTabKeyNavigation(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setMinimumHeight(60)
        self.lbl_message = QLabel("")
        self.lbl_message.setObjectName("EmptyMsg")
        self.lbl_message.setWordWrap(True)
        QVBoxLayout(self.table.viewport()).addWidget(self.lbl_message, 0, Qt.AlignTop)
        lay.addWidget(self.table, 1)

    def show_message(self, text: str) -> None:
        self.table.setRowCount(0)
        self.table.setColumnCount(0)
        self.lbl_count.setText("")
        self.lbl_message.setText(text)
        self.lbl_message.setVisible(bool(text))

    def collapse(self, on: bool) -> None:
        self.table.setVisible(not on)
        self.setMaximumHeight(self.layout().sizeHint().height() if on else 16777215)


class DetailPanel(QWidget):
    """Tarjetas arriba, tabla y filas a la izquierda, y el editor de lo elegido a la derecha."""

    chosen = pyqtSignal()  # se eligió otra fila de la tabla
    LOW, LOWEST = 400, 290  # con menos alto se ocultan las filas de ejemplo y, después, las tarjetas

    def __init__(self, cards: list[IndicatorCard], table: QTableWidget, side: SideCard, rows: RowsView, what: str) -> None:
        """`what`: cómo se nombra el panel de la derecha en su flecha."""
        super().__init__()
        self.setObjectName("FilterPanel")
        self.setMinimumSize(320, 120)
        self._short = False
        self._sizes = [260, 200]  # cómo estaba repartido el alto antes de achicar la ventana
        self.table, self.side, self.rows_view = table, side, rows
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.cards_box = QWidget()
        self.cards_box.setObjectName("FilterPanel")
        c_lay = QHBoxLayout(self.cards_box)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(8)
        for card in cards:
            c_lay.addWidget(card, 1)
        lay.addWidget(self.cards_box)
        self._has_cards = bool(cards)
        self.cards_box.setVisible(self._has_cards)
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(6)
        lay.addLayout(self.toolbar)
        top = QWidget()
        top.setObjectName("FilterPanel")
        self.top_lay = QVBoxLayout(top)
        self.top_lay.setContentsMargins(0, 0, 0, 0)
        self.top_lay.setSpacing(6)
        self.top_lay.addWidget(table, 1)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("lbl_filter_status")
        self.lbl_status.setWordWrap(True)
        self.top_lay.addWidget(self.lbl_status)
        self.lbl_empty = QLabel("")
        self.lbl_empty.setObjectName("EmptyMsg")
        self.lbl_empty.setWordWrap(True)
        QVBoxLayout(table.viewport()).addWidget(self.lbl_empty, 0, Qt.AlignTop)
        self.left_split = QSplitter(Qt.Vertical)
        self.split = QSplitter(Qt.Horizontal)
        self.pane = SidePane(side, what)
        for split, parts, sizes in ((self.left_split, (top, rows), (260, 200)), (self.split, (self.left_split, self.pane), (560, 254))):
            split.setObjectName("FilterPanel")
            split.setHandleWidth(8 if split is self.left_split else 4)
            split.setChildrenCollapsible(False)
            for part in parts:
                split.addWidget(part)
            split.setStretchFactor(0, 1)
            split.setSizes(list(sizes))
        lay.addWidget(self.split, 1)
        table.itemSelectionChanged.connect(self.chosen)
        table.itemDoubleClicked.connect(lambda _item: self.pane.set_hidden(False))  # doble clic: se quiere editar esa fila

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.cards_box.setVisible(self._has_cards and self.height() >= self.LOWEST)
        self.set_low(self.height() < self.LOWEST)
        short = self.height() < self.LOW
        if short != self._short:
            self._short = short
            if short and self.left_split.sizes()[1] > 60:
                self._sizes = self.left_split.sizes()
            self.rows_view.collapse(short)
            self.left_split.setSizes([10000, 1] if short else self._sizes)

    def set_low(self, low: bool) -> None:
        """La ventana es muy baja: el panel puede ocultar lo que no sea imprescindible."""

    def current(self) -> int:
        """Fila elegida, o -1."""
        found = self.table.selectionModel().selectedRows()
        return found[0].row() if found else -1

    def select(self, row: int) -> None:
        if 0 <= row < self.table.rowCount():
            self.table.setRowHidden(row, False)
            # `selectRow` suma o saca la fila si Ctrl está apretado.
            self.table.selectionModel().setCurrentIndex(
                self.table.model().index(row, 0), QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            self.table.scrollToItem(self.table.item(row, 0))
        else:
            self.table.clearSelection()

    def set_status(self, text: str, state: Optional[str] = None) -> None:
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))
        if state is not None:
            set_state(self.lbl_status, "estado", state)


class RowsDialog(QDialog):
    """Filas de datos en una ventana grande."""

    def __init__(self, parent: Optional[QWidget], title: str, text: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(480, 300)
        resize_to_screen(self, 1000, 640)
        lay = QVBoxLayout(self)
        view = RowsView("Cerrar", title)
        view.lbl_title.setText(text)
        view.button.clicked.connect(self.accept)
        view.show_message("")
        self.table = view.table
        lay.addWidget(view)
