"""Reglas de calidad del archivo seleccionado: se editan, se comprueban y muestran cuántas filas no cumplen."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

import analisis
import ayudas_qt
import calidad
import conversor_qvd as cqvd
import filtros
from panel_filtro import ConditionRow

_MARKS = {calidad.OK: "✓", calidad.FAILED_ERROR: "✕", calidad.FAILED_WARNING: "!", calidad.NOT_CHECKED: "?"}


class RuleRow(QFrame):
    """Una regla y, debajo, qué pasa si no se cumple y su último resultado."""

    changed = pyqtSignal()
    removed = pyqtSignal(object)

    def __init__(self, kinds: dict[str, str], rule: calidad.Rule) -> None:
        super().__init__()
        self.setObjectName("RuleRow")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 6)
        lay.setSpacing(4)
        self.line = ConditionRow(
            kinds, filtros.Condition(rule.field, rule.check, rule.value, rule.value2, rule.exact), calidad.CHECKS, "Regla"
        )
        # Una regla «entre» tiene cinco controles en la fila: con menos ancho mínimo, entran en la ventana más chica.
        self.line.cmb_field.setMinimumContentsLength(8)
        self.line.cmb_op.setMinimumContentsLength(10)
        for edit in (self.line.txt_value, self.line.txt_value2):
            edit.setMinimumWidth(56)
        lay.addWidget(self.line)
        below = QHBoxLayout()
        below.setContentsMargins(24, 0, 0, 0)
        below.setSpacing(6)
        lbl = QLabel("Si no se cumple:")
        lbl.setProperty("class", "Muted")
        self.cmb_severity = QComboBox()
        ayudas_qt.ignore_wheel(self.cmb_severity)
        for key, text in calidad.SEVERITIES.items():
            self.cmb_severity.addItem(text, key)
        self.cmb_severity.setCurrentIndex(self.cmb_severity.findData(rule.severity))
        self.cmb_severity.setToolTip(
            "Error: el dato no debería existir. Aviso: conviene revisarlo, pero puede ser correcto."
        )
        lbl.setBuddy(self.cmb_severity)
        self.lbl_result = QLabel("")
        self.lbl_result.setObjectName("RuleResult")
        self.lbl_result.setTextFormat(Qt.PlainText)
        self.lbl_result.setWordWrap(True)
        below.addWidget(lbl)
        below.addWidget(self.cmb_severity)
        below.addWidget(self.line.chk_exact)  # acá abajo hay lugar; en la fila no entra
        below.addWidget(self.lbl_result, 1)
        lay.addLayout(below)
        self.line.changed.connect(self.changed)
        self.line.removed.connect(lambda _line: self.removed.emit(self))
        self.cmb_severity.currentIndexChanged.connect(lambda _i: self.changed.emit())

    def set_number(self, n: int) -> None:
        self.line.set_number(n)
        self.cmb_severity.setAccessibleName(f"Regla {n}: si no se cumple")

    def rule(self) -> calidad.Rule:
        c = self.line.condition()
        return calidad.Rule(c.field, c.op, c.value, c.value2, c.exact, self.cmb_severity.currentData())

    def show_result(self, result: Optional[calidad.Result], rows: int, problem: str = "") -> None:
        """`problem` dice qué falta completar en la regla."""
        state, text, tip = "", "", ""
        if problem:
            state, text = calidad.FAILED_WARNING, problem
        elif result is not None:
            state = result.state
            label = "" if state == calidad.OK else f"{calidad.STATE_LABELS[state]}: "
            text = f"{_MARKS[state]} {label}{calidad.result_text(result, rows)}"
            if result.examples:
                shown = [f"«{analisis.format_value(v)}» ({cqvd.format_number(n)})" for v, n in result.examples]
                text += f". Por ejemplo: {'; '.join(s if len(s) <= 40 else s[:36] + '…»' for s in shown[:2])}"
                tip = "Los que más se repiten, con sus filas:\n" + "\n".join(shown)
        self.lbl_result.setText(text)
        self.lbl_result.setToolTip(tip)
        if (self.lbl_result.property("estado") or "") != state:
            self.lbl_result.setProperty("estado", state)
            self.lbl_result.style().unpolish(self.lbl_result)
            self.lbl_result.style().polish(self.lbl_result)


class QualityPanel(QWidget):
    """`changed` avisa cualquier cambio de las reglas hecho por la persona."""

    changed = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("FilterPanel")
        self._kinds: dict[str, str] = {}
        self.rows: list[RuleRow] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.lbl_empty = QLabel(
            "Sin reglas. Agregá lo que cada campo tiene que cumplir, por ejemplo: no está vacío, no se repite o está entre "
            "dos fechas.\nSugerir propone algunas según los datos. Las reglas no cambian la conversión."
        )
        self.lbl_empty.setObjectName("EmptyMsg")
        self.lbl_empty.setWordWrap(True)
        box = QWidget()
        box.setObjectName("FilterRows")
        self._rows_lay = QVBoxLayout(box)
        self._rows_lay.setContentsMargins(8, 8, 8, 8)
        self._rows_lay.setSpacing(6)
        self._rows_lay.addWidget(self.lbl_empty)
        self._rows_lay.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("FilterScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(box)
        lay.addWidget(self.scroll, 1)
        below = QHBoxLayout()
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("lbl_filter_status")
        self.lbl_status.setWordWrap(True)
        self.chk_examples = QCheckBox("Ejemplos en el informe")
        self.chk_examples.setChecked(True)
        self.chk_examples.setToolTip("Incluye en el informe algunos valores que no cumplen. Destildalo para no mostrar datos.")
        below.addWidget(self.lbl_status, 1)
        below.addWidget(self.chk_examples)
        lay.addLayout(below)
        self._sync()

    def load(self, kinds: dict[str, str], rules: list[calidad.Rule]) -> None:
        """Muestra las reglas de un archivo, sin emitir `changed`."""
        self.blockSignals(True)
        self._kinds = dict(kinds)
        for row in self.rows:
            row.hide()
            row.deleteLater()
        self.rows = []
        for rule in rules:
            if rule.field in kinds:
                self._append(rule)
        self._sync()
        self.blockSignals(False)

    def rules(self) -> list[calidad.Rule]:
        return [row.rule() for row in self.rows]

    def add_rule(self) -> Optional[RuleRow]:
        if not self._kinds:
            return None
        used = self.rows[-1].line.cmb_field.currentText() if self.rows else next(iter(self._kinds))
        row = self._append(calidad.Rule(used, calidad.NOT_EMPTY))
        self._sync()
        row.line.cmb_field.setFocus()
        self.changed.emit()
        return row

    def show_results(self, report: Optional[calidad.Report], problems: list[str]) -> None:
        """Resultado de cada regla que siga igual desde la última comprobación."""
        found = {res.rule: res for res in report.results} if report is not None else {}
        for row, problem in zip(self.rows, problems):
            row.show_result(found.get(row.rule()), report.rows if report is not None else 0, problem)

    def _append(self, rule: calidad.Rule) -> RuleRow:
        row = RuleRow(self._kinds, rule)
        row.changed.connect(self.changed)
        row.removed.connect(self._remove)
        self.rows.append(row)
        self._rows_lay.insertWidget(self._rows_lay.count() - 1, row)
        return row

    def _remove(self, row: RuleRow) -> None:
        self.rows.remove(row)
        row.hide()
        row.deleteLater()
        self._sync()
        self.changed.emit()

    def _sync(self) -> None:
        for i, row in enumerate(self.rows, start=1):
            row.set_number(i)
        self.lbl_empty.setVisible(not self.rows)
        self.chk_examples.setVisible(bool(self.rows))
