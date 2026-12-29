"""Ventanas para mirar los datos de cerca: gráficos de un campo, comparación entre archivos e información técnica."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Callable, Optional

from PyQt5.QtCore import Qt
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


class FieldExplorer(QDialog):
    """Gráficos de cada campo, a partir de las estadísticas ya calculadas: no vuelve a leer el archivo."""

    def __init__(self, parent: Optional[QWidget], title: str, stats: list[analisis.FieldStats], start: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Gráficos de {title}")
        self.resize(900, 640)
        self.setMinimumSize(640, 460)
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
        for label in (self.lbl_bars, self.lbl_top):
            label.setProperty("class", "CardTitle")
        for label in (self.lbl_summary, self.lbl_tail, self.lbl_rest, self.lbl_none):
            label.setProperty("class", "Muted")
            label.setWordWrap(True)
        self.histogram, self.top_values = graficos.Histogram(), graficos.TopValues()
        self.histogram.setFixedHeight(230)
        for widget in (
            self.lbl_name, self.lbl_summary, self.lbl_bars, self.histogram, self.lbl_tail, self.lbl_top, self.top_values,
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
        used = s.rows - s.nulls
        self.lbl_name.setText(s.name)
        self.lbl_summary.setText(graficos.field_summary(s))
        self.lbl_bars.setText(graficos.bars_title(s))
        self.histogram.show_bars(s.bars, used)
        self.lbl_tail.setText(graficos.tail_note(s) or "")
        for widget in (self.lbl_bars, self.histogram):
            widget.setVisible(bool(s.bars))
        self.lbl_tail.setVisible(bool(self.lbl_tail.text()))
        self.lbl_top.setText("Valores más frecuentes")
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
        self.resize(860, 520)
        self.setMinimumSize(560, 360)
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
                    cell.setForeground(QColor("#8A4B00"))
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


class TechnicalDialog(QDialog):
    """Lo que el encabezado del QVD dice del archivo."""

    def __init__(self, parent: Optional[QWidget], path: Path, info: analisis.TechnicalInfo) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Información técnica de {path.name}")
        self.resize(900, 600)
        self.setMinimumSize(600, 420)
        self._info = info
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        esc = html.escape
        general = "".join(
            f'<tr><td style="color:#52605A; padding-right:14px;">{esc(k)}</td><td>{esc(v)}</td></tr>' for k, v in info.general
        )
        lineage = "".join(
            f"<p><b>{esc(source or 'Origen')}</b><br>{esc(statement).replace(chr(10), '<br>')}</p>"
            for source, statement in info.lineage
        )
        self.browser = QTextBrowser()
        self.browser.setAccessibleName("Datos generales y origen")
        self.browser.setHtml(
            f"<table>{general}</table>"
            + (f'<h3 style="color:#175236;">De dónde salieron los datos</h3>{lineage}' if lineage else "")
        )
        lbl = QLabel("Campos")
        lbl.setProperty("class", "CardTitle")
        self.table = _table(analisis.TECH_HEADERS)
        self.table.setAccessibleName("Información técnica de los campos")
        self.table.setRowCount(len(info.fields))
        for r, values in enumerate(info.fields):
            for c, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                if 2 <= c <= 5:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, cell)
        for c in range(2, 6):
            self.table.horizontalHeaderItem(c).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.resizeColumnsToContents()
        for c in range(self.table.columnCount()):
            self.table.setColumnWidth(c, min(260, self.table.columnWidth(c) + 8))
        for c, empty in enumerate(not any(f[c] for f in info.fields) for c in range(len(analisis.TECH_HEADERS))):
            self.table.setColumnHidden(c, empty)
        lower = QWidget()
        lower_lay = QVBoxLayout(lower)
        lower_lay.setContentsMargins(0, 4, 0, 0)
        lower_lay.addWidget(lbl)
        lower_lay.addWidget(self.table, 1)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.addWidget(self.browser)
        split.addWidget(lower)
        split.setSizes([260, 280])
        lay.addWidget(split, 1)
        btn = QPushButton("Copiar")
        btn.setToolTip("Copia todo como texto, para pegarlo en un documento o en Excel.")
        btn.clicked.connect(self._copy)
        lay.addLayout(_close_row(self, btn))

    def _copy(self) -> None:
        lines = [f"{k}\t{v}" for k, v in self._info.general]
        lines += ["", "\t".join(analisis.TECH_HEADERS), *("\t".join(f) for f in self._info.fields)]
        for source, statement in self._info.lineage:
            lines += ["", source, statement]
        QApplication.clipboard().setText("\n".join(lines))
