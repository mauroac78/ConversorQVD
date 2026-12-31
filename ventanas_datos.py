"""Para mirar los datos de cerca: gráficos de un campo, comparación entre archivos e información técnica."""

from __future__ import annotations

import html
from typing import Callable, Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

import analisis
import conversor_qvd as cqvd
import graficos
import iconos
import tema
from ayudas_qt import ElidedLabel, ignore_wheel, resize_to_screen
from panel_consulta import TYPE_ICON_SIZE, TYPE_NAMES, type_icon


def _table(headers: tuple[str, ...]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setAlternatingRowColors(True)
    table.setWordWrap(False)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(26)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    return table


def _close_row(dialog: QDialog, *buttons: QPushButton) -> QHBoxLayout:
    row = QHBoxLayout()
    for button in buttons:
        button.setAutoDefault(False)
        row.addWidget(button)
    row.addStretch(1)
    close = QPushButton("Cerrar")
    close.setDefault(True)
    close.clicked.connect(dialog.accept)
    row.addWidget(close)
    return row


class ChartPanel(QFrame):
    """Al lado de las estadísticas: el gráfico principal del campo elegido y sus valores más frecuentes."""

    enlarge_requested = pyqtSignal()
    TOP = 5

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("class", "Card")
        self.setMinimumWidth(210)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 8)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        picture = QLabel()
        picture.setPixmap(iconos.pixmap("grafico", tema.ACTION, 20, self.devicePixelRatioF()))
        self.lbl_name = ElidedLabel("")
        self.lbl_name.setProperty("class", "CardTitle")
        head.addWidget(picture)
        head.addWidget(self.lbl_name, 1)
        lay.addLayout(head)
        page = QWidget()
        page.setObjectName("ChartPage")
        p_lay = QVBoxLayout(page)
        p_lay.setContentsMargins(0, 0, 4, 0)
        p_lay.setSpacing(6)
        self.lbl_bars, self.lbl_top, self.lbl_note = QLabel(""), QLabel("Valores más frecuentes"), QLabel("")
        self.lbl_box = QLabel("Diagrama de caja")
        self.histogram, self.box_plot, self.top_values = graficos.Histogram(), graficos.BoxPlot(), graficos.TopValues()
        self.histogram.setFixedHeight(150)
        for label in (self.lbl_bars, self.lbl_box, self.lbl_top, self.lbl_note):
            label.setProperty("class", "Muted")
            label.setWordWrap(True)
        for widget in (self.lbl_bars, self.histogram, self.lbl_box, self.box_plot, self.lbl_top, self.top_values, self.lbl_note):
            p_lay.addWidget(widget)
        p_lay.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("ChartScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(page)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        lay.addWidget(self.scroll, 1)
        self.btn_enlarge = QPushButton("Ampliar gráficos")
        self.btn_enlarge.setObjectName("AccentBtn")
        self.btn_enlarge.setToolTip("Todos los gráficos de este campo, y los de los demás. También con doble clic en la tabla.")
        self.btn_enlarge.clicked.connect(self.enlarge_requested)
        lay.addWidget(self.btn_enlarge)
        self.show_field(None)

    def show_field(self, s: Optional[analisis.FieldStats]) -> None:
        self.lbl_name.setText(s.name if s is not None else "Gráficos")
        self.btn_enlarge.setVisible(s is not None)
        if s is None:
            for widget in (self.lbl_bars, self.histogram, self.lbl_box, self.box_plot, self.lbl_top, self.top_values):
                widget.setVisible(False)
            self.lbl_note.setText("Calculá las estadísticas y elegí un campo de la tabla para ver su gráfico.")
            self.lbl_note.setVisible(True)
            return
        used = s.used
        bars = s.bars or s.length_bars
        self.lbl_bars.setText(graficos.bars_title(s) if s.bars else graficos.LENGTH_TITLE)
        self.histogram.show_bars(bars, used)
        self.box_plot.show_box(s.box, s.minimum, s.maximum, used)
        top = s.repeated[: self.TOP]
        self.lbl_top.setText("Valores más frecuentes" + (f"\n{s.used_note}" if s.used_note else ""))
        self.top_values.show_values(top, used)
        for widgets, visible in (
            ((self.lbl_bars, self.histogram), bool(bars)), ((self.lbl_box, self.box_plot), s.box is not None),
            ((self.lbl_top, self.top_values), bool(top)),
        ):
            for widget in widgets:
                widget.setVisible(visible)
        self.lbl_note.setText("El campo no tiene datos." if not used else "" if top else "Ningún valor se repite.")
        self.lbl_note.setVisible(bool(self.lbl_note.text()))
        self.scroll.verticalScrollBar().setValue(0)


class FieldExplorer(QDialog):
    """Gráficos de cada campo, a partir de las estadísticas ya calculadas: no vuelve a leer el archivo."""

    def __init__(self, parent: Optional[QWidget], title: str, stats: list[analisis.FieldStats], start: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Gráficos de {title}")
        self.setMinimumSize(640, 320)
        resize_to_screen(self, 900, 640)
        self._stats = stats
        self.lst_fields = QListWidget()
        self.lst_fields.setObjectName("FieldList")
        self.lst_fields.setAccessibleName("Campos")
        self.lst_fields.setIconSize(TYPE_ICON_SIZE)
        icons = {k: type_icon(k, self.devicePixelRatioF()) for k in TYPE_NAMES}
        for s in stats:
            entry = QListWidgetItem(icons.get(s.icon_kind, icons["otro"]), s.name)
            entry.setToolTip(f"{s.name}\n{analisis.KIND_LABELS[s.kind]}")
            self.lst_fields.addItem(entry)

        page = QWidget()
        page.setObjectName("ChartPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(6)
        self.lbl_name = QLabel("")
        self.lbl_name.setObjectName("ChartTitle")
        self.lbl_summary = QLabel("")
        self.lbl_summary.setProperty("class", "Muted")
        self.lbl_bars, self.lbl_top = QLabel(""), QLabel("")
        self.lbl_tail, self.lbl_rest, self.lbl_none = QLabel(""), QLabel(""), QLabel("")
        self.lbl_box, self.lbl_box_text, self.lbl_lengths = QLabel("Diagrama de caja"), QLabel(""), QLabel(graficos.LENGTH_TITLE)
        for label in (self.lbl_bars, self.lbl_top, self.lbl_box, self.lbl_lengths):
            label.setProperty("class", "CardTitle")
        for label in (self.lbl_summary, self.lbl_tail, self.lbl_rest, self.lbl_none, self.lbl_box_text):
            label.setProperty("class", "Muted")
            label.setWordWrap(True)
        self.histogram, self.top_values = graficos.Histogram(), graficos.TopValues()
        self.box_plot, self.lengths = graficos.BoxPlot(), graficos.Histogram()
        self.lengths.setAccessibleName("Histograma del largo de los textos")
        for chart in (self.histogram, self.lengths):
            chart.setFixedHeight(230)
        for widget in (
            self.lbl_name, self.lbl_summary, self.lbl_bars, self.histogram, self.lbl_tail, self.lbl_box,
            self.box_plot, self.lbl_box_text, self.lbl_lengths, self.lengths, self.lbl_top, self.top_values,
            self.lbl_rest, self.lbl_none,
        ):
            if isinstance(widget, QLabel):
                widget.setTextFormat(Qt.PlainText)
            lay.addWidget(widget)
        lay.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("FilterScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidget(page)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self.lst_fields)
        split.addWidget(self.scroll)
        split.setSizes([230, 670])
        split.setStretchFactor(1, 1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.addWidget(split, 1)
        outer.addLayout(_close_row(self))
        self.lst_fields.currentRowChanged.connect(self._show_field)
        names = [s.name for s in stats]
        self.lst_fields.setCurrentRow(names.index(start) if start in names else 0)
        self.lst_fields.setFocus()

    def _show_field(self, row: int) -> None:
        if not 0 <= row < len(self._stats):
            return
        s = self._stats[row]
        used = s.used
        self.lbl_name.setText(s.name)
        self.lbl_summary.setText(graficos.field_summary(s))
        self.lbl_bars.setText(graficos.bars_title(s))
        self.histogram.show_bars(s.bars, used)
        self.lbl_tail.setText(graficos.tail_note(s) or "")
        for widget in (self.lbl_bars, self.histogram):
            widget.setVisible(bool(s.bars))
        self.lbl_tail.setVisible(bool(self.lbl_tail.text()))
        self.box_plot.show_box(s.box, s.minimum, s.maximum, used)
        self.lbl_box_text.setText(graficos.box_text(s.box, used) if s.box is not None else graficos.no_box_note(s))
        for widget in (self.lbl_box, self.box_plot):
            widget.setVisible(s.box is not None)
        self.lbl_box_text.setVisible(bool(self.lbl_box_text.text()))
        self.lengths.show_bars(s.length_bars, used)
        for widget in (self.lbl_lengths, self.lengths):
            widget.setVisible(bool(s.length_bars))
        self.lbl_top.setText("Valores más frecuentes" + (f"\n{s.used_note}" if s.used_note else ""))
        top = s.repeated
        self.top_values.show_values(top, used)
        rest = used - sum(n for _v, n in top)
        self.lbl_rest.setText(
            f"El resto suma {cqvd.format_number(rest)} filas, con {cqvd.format_number(s.distinct - len(top))} valores."
            if rest > 0 else ""
        )
        for widget in (self.lbl_top, self.top_values):
            widget.setVisible(bool(top))
        self.lbl_rest.setVisible(bool(top) and rest > 0)
        self.lbl_none.setText(
            "El campo no tiene datos." if not used else "Ningún valor se repite: no hay más frecuentes para mostrar."
        )
        self.lbl_none.setVisible(not top)
        self.scroll.verticalScrollBar().setValue(0)


class CompareDialog(QDialog):
    """Estadísticas de dos archivos, campo por campo."""

    HEADERS = ("Campo", "Resultado", "Qué cambió")

    def __init__(
        self, parent: Optional[QWidget], first: tuple[str, list[analisis.FieldStats]],
        second: tuple[str, list[analisis.FieldStats]], export: Callable[[list[analisis.FieldDiff], str, str], None],
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Comparar estadísticas")
        self.setMinimumSize(560, 320)
        resize_to_screen(self, 860, 520)
        # Primero los campos que están en los dos archivos: son los que se pueden comparar.
        self.diffs = sorted(analisis.compare_stats(first[1], second[1]), key=lambda d: d.first is None or d.second is None)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        rows = [s[1][0].rows if s[1] else 0 for s in (first, second)]
        lbl = QLabel(
            f"Primero: {first[0]} · {cqvd.format_number(rows[0])} filas\n"
            f"Segundo: {second[0]} · {cqvd.format_number(rows[1])} filas"
        )
        lbl.setTextFormat(Qt.PlainText)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(lbl)
        self._groups = {
            "Todos los campos": lambda d: True,
            "En los dos archivos, con cambios": lambda d: d.status in ("Revisar", "Cambió"),
            "En los dos archivos, sin cambios": lambda d: d.status == "Igual",
            "Solo en el primero": lambda d: d.second is None,
            "Solo en el segundo": lambda d: d.first is None,
        }
        self.cmb_show = QComboBox()
        ignore_wheel(self.cmb_show)
        self.cmb_show.setAccessibleName("Qué campos mostrar")
        for i, (text, belongs) in enumerate(self._groups.items()):
            count = sum(map(belongs, self.diffs))
            self.cmb_show.addItem(f"{text} ({cqvd.format_number(count)})", text)
            self.cmb_show.model().item(i).setEnabled(count > 0)
        self.cmb_show.currentIndexChanged.connect(self._apply_filter)
        lbl_show = QLabel("Mostrar:")
        lbl_show.setBuddy(self.cmb_show)
        show_row = QHBoxLayout()
        show_row.addWidget(lbl_show)
        show_row.addWidget(self.cmb_show)
        show_row.addStretch(1)
        lay.addLayout(show_row)
        self.table = _table(self.HEADERS)
        self.table.setAccessibleName("Diferencias por campo")
        self.table.setRowCount(len(self.diffs))
        for r, d in enumerate(self.diffs):
            changes = "; ".join(d.notes)
            for c, text in enumerate((d.name, d.status, changes)):
                cell = QTableWidgetItem(text)
                cell.setToolTip("\n".join(d.notes) if c == 2 else text)
                if c == 1 and d.notable:
                    cell.setForeground(QColor(tema.CAUTION))
                self.table.setItem(r, c, cell)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        note = QLabel("Que las estadísticas de un campo sean iguales no asegura que los datos lo sean.")
        note.setProperty("class", "Muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        btn = QPushButton("Exportar…")
        btn.setToolTip("Guarda la comparación en CSV, para abrir con Excel.")
        btn.clicked.connect(lambda: export(self.diffs, first[0], second[0]))
        lay.addLayout(_close_row(self, btn))

    def _apply_filter(self) -> None:
        belongs = self._groups[self.cmb_show.currentData()]
        for r, d in enumerate(self.diffs):
            self.table.setRowHidden(r, not belongs(d))
        self.table.scrollToTop()


class TechnicalPanel(QWidget):
    """Lo que el encabezado del QVD dice del archivo."""

    def __init__(self) -> None:
        super().__init__()
        self._info: Optional[analisis.TechnicalInfo] = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.lbl_msg = QLabel("")
        self.lbl_msg.setObjectName("EmptyMsg")
        self.lbl_msg.setWordWrap(True)
        self.browser = QTextBrowser()
        self.browser.setAccessibleName("Datos generales y origen")
        lbl = QLabel("Campos")
        lbl.setProperty("class", "CardTitle")
        self.table = _table(analisis.TECH_HEADERS)
        self.table.setAccessibleName("Información técnica de los campos")
        for c in range(2, 6):
            self.table.horizontalHeaderItem(c).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lower = QWidget()
        lower.setObjectName("InlineOpts")  # deja ver el fondo de la tarjeta
        lower_lay = QVBoxLayout(lower)
        lower_lay.setContentsMargins(0, 4, 0, 0)
        lower_lay.addWidget(lbl)
        lower_lay.addWidget(self.table, 1)
        self._split = QSplitter(Qt.Vertical)
        self._split.setChildrenCollapsible(False)
        self._split.addWidget(self.browser)
        self._split.addWidget(lower)
        self._split.setSizes([220, 320])
        for widget in (self.browser, self.table):
            widget.setMinimumHeight(60)  # las dos partes se desplazan: así entran en una pantalla chica
        lay.addWidget(self.lbl_msg)
        lay.addWidget(self._split, 1)
        self.show_message("")

    def show_message(self, text: str) -> None:
        """Sin datos para mostrar: dice por qué."""
        self._info = None
        self.lbl_msg.setText(text)
        self.lbl_msg.setVisible(True)
        self._split.setVisible(False)

    def load(self, info: analisis.TechnicalInfo) -> None:
        self._info = info
        esc = html.escape
        general = "".join(
            f'<tr><td style="color:{tema.MUTED}; padding-right:14px;">{esc(k)}</td><td>{esc(v)}</td></tr>' for k, v in info.general
        )
        lineage = "".join(
            f"<p><b>{esc(source or 'Origen')}</b><br>{esc(statement).replace(chr(10), '<br>')}</p>"
            for source, statement in info.lineage
        )
        self.browser.setHtml(
            f"<table>{general}</table>"
            + (f'<h3 style="color:{tema.ACTION_DARK};">De dónde salieron los datos</h3>{lineage}' if lineage else "")
        )
        self.table.setRowCount(len(info.fields))
        for r, values in enumerate(info.fields):
            for c, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                if 2 <= c <= 5:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, cell)
        for c in range(self.table.columnCount()):
            self.table.setColumnHidden(c, not any(f[c] for f in info.fields))
        self.table.resizeColumnsToContents()
        for c in range(self.table.columnCount()):
            if not self.table.isColumnHidden(c):
                self.table.setColumnWidth(c, min(260, self.table.columnWidth(c) + 8))
        self.lbl_msg.setVisible(False)
        self._split.setVisible(True)

    def filter_fields(self, text: str) -> None:
        """Deja a la vista los campos cuyo nombre contiene `text`, en minúsculas."""
        for r in range(self.table.rowCount()):
            self.table.setRowHidden(r, text not in self.table.item(r, 0).text().lower())

    def copy(self) -> None:
        """Copia todo como texto, para pegarlo en un documento o en Excel."""
        if self._info is None:
            return
        lines = [f"{k}\t{v}" for k, v in self._info.general]
        lines += ["", "\t".join(analisis.TECH_HEADERS), *("\t".join(f) for f in self._info.fields)]
        for source, statement in self._info.lineage:
            lines += ["", source, statement]
        QApplication.clipboard().setText("\n".join(lines))
