"""Panel para armar el filtro de filas de un archivo: condiciones numeradas y cómo se combinan."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import filtros
from ayudas_qt import ignore_wheel, set_hint_color

NO_VALUE = ("empty", "not_empty", "unique")
_HINTS = {filtros.FECHA: "dd/mm/aaaa", filtros.NUMERO: "número", filtros.TEXTO: "texto a buscar"}


class ConditionRow(QWidget):
    """Una condición: campo, operador y valor."""

    changed = pyqtSignal()
    removed = pyqtSignal(object)

    def __init__(
        self, kinds: dict[str, str], cond: filtros.Condition,
        operators: dict[str, list[tuple[str, str]]] = filtros.OPERATORS, noun: str = "Condición",
    ) -> None:
        super().__init__()
        self._operators, self._noun = operators, noun
        self._kinds = kinds
        self._list_text = cond.value if cond.op == "in" else ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.lbl_number = QLabel("1")
        self.lbl_number.setProperty("class", "CardTitle")
        self.lbl_number.setFixedWidth(18)
        self.cmb_field = QComboBox()
        self.cmb_field.setMinimumContentsLength(13)
        self.cmb_field.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_field.addItems(list(kinds))
        self.cmb_field.setCurrentText(cond.field)
        self.cmb_op = QComboBox()
        ignore_wheel(self.cmb_field, self.cmb_op)
        self.cmb_op.setMinimumContentsLength(15)
        self.cmb_op.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.txt_value = QLineEdit(cond.value if cond.op != "in" else "")
        self.lbl_and = QLabel("y")
        self.txt_value2 = QLineEdit(cond.value2)
        for edit in (self.txt_value, self.txt_value2):
            set_hint_color(edit)
        self.btn_list = QPushButton("Pegar lista…")
        self.btn_list.setToolTip("Pegá los valores, uno por línea. Sirve copiar una columna de Excel.")
        self.chk_exact = QCheckBox("Exacta")
        self.chk_exact.setChecked(cond.exact)
        self.chk_exact.setToolTip(
            "Coincidencia exacta: distingue mayúsculas y acentos. Sin tildar, «finalizado» también encuentra «FINALIZADO»."
        )
        self.btn_remove = QPushButton("×")
        self.btn_remove.setObjectName("GhostBtn")
        self.btn_remove.setFixedWidth(30)
        self.btn_remove.setToolTip(f"Quitar esta {noun.lower()}")
        for widget, stretch in (
            (self.lbl_number, 0), (self.cmb_field, 3), (self.cmb_op, 3), (self.txt_value, 4), (self.lbl_and, 0),
            (self.txt_value2, 4), (self.btn_list, 4), (self.chk_exact, 0), (self.btn_remove, 0),
        ):
            lay.addWidget(widget, stretch)
        self._fill_operators(cond.op)
        self.cmb_field.currentIndexChanged.connect(self._on_field_changed)
        self.cmb_op.currentIndexChanged.connect(self._on_op_changed)
        self.txt_value.textChanged.connect(self.changed)
        self.txt_value2.textChanged.connect(self.changed)
        self.chk_exact.toggled.connect(self.changed)
        self.btn_list.clicked.connect(self._edit_list)
        self.btn_remove.clicked.connect(lambda: self.removed.emit(self))

    def kind(self) -> str:
        return self._kinds.get(self.cmb_field.currentText(), filtros.TEXTO)

    def set_number(self, n: int) -> None:
        self.lbl_number.setText(str(n))
        for widget, name in (
            (self.cmb_field, "campo"), (self.cmb_op, "operador"), (self.txt_value, "valor"),
            (self.txt_value2, "segundo valor"), (self.btn_list, "lista de valores"),
            (self.chk_exact, "coincidencia exacta"), (self.btn_remove, "quitar"),
        ):
            widget.setAccessibleName(f"{self._noun} {n}: {name}")

    def _fill_operators(self, op: str = "") -> None:
        self.cmb_op.blockSignals(True)
        self.cmb_op.clear()
        for key, label in self._operators[self.kind()]:
            self.cmb_op.addItem(label, key)
        self.cmb_op.setCurrentIndex(max(0, self.cmb_op.findData(op)))
        self.cmb_op.blockSignals(False)
        self._sync_inputs()

    def _sync_inputs(self) -> None:
        op, kind = self.cmb_op.currentData(), self.kind()
        needs_value = op not in (*NO_VALUE, "in")
        self.txt_value.setVisible(needs_value)
        by_length = op in ("length", "max_length")
        self.txt_value.setPlaceholderText("caracteres" if by_length else _HINTS[kind])
        self.txt_value2.setPlaceholderText(_HINTS[kind])
        self.lbl_and.setVisible(op == "between")
        self.txt_value2.setVisible(op == "between")
        self.btn_list.setVisible(op == "in")
        self.chk_exact.setVisible(kind == filtros.TEXTO and op not in NO_VALUE and not by_length)
        self._show_list_count()

    def _show_list_count(self) -> None:
        try:
            n = len(filtros.split_list(self._list_text))
        except filtros.FilterError:
            n = 0
        self.btn_list.setText(f"Lista de {n} valor{'' if n == 1 else 'es'}…" if n else "Pegar lista…")

    def _on_field_changed(self) -> None:
        self._fill_operators(self.cmb_op.currentData())
        self.changed.emit()

    def _on_op_changed(self) -> None:
        self._sync_inputs()
        self.changed.emit()

    def _edit_list(self) -> None:
        text, ok = QInputDialog.getMultiLineText(
            self, "Lista de valores", "Un valor por línea (podés pegar una columna de Excel):", self._list_text
        )
        if ok:
            self.set_list(text)

    def set_list(self, text: str) -> None:
        self._list_text = text
        self._show_list_count()
        self.changed.emit()

    def condition(self) -> filtros.Condition:
        op = self.cmb_op.currentData()
        value = self._list_text if op == "in" else "" if op in NO_VALUE else self.txt_value.text()
        return filtros.Condition(
            self.cmb_field.currentText(), op, value, self.txt_value2.text() if op == "between" else "",
            self.chk_exact.isChecked() and not self.chk_exact.isHidden(),
        )


class FilterPanel(QWidget):
    """Condiciones del archivo seleccionado. `changed` avisa cualquier cambio hecho por la persona."""

    changed = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("FilterPanel")
        self._kinds: dict[str, str] = {}
        self.rows: list[ConditionRow] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.lbl_empty = QLabel("Sin filtro: se exportan todas las filas.\nAgregá una condición para elegir cuáles.")
        self.lbl_empty.setObjectName("EmptyMsg")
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

        self.w_combine = QWidget()
        self.w_combine.setObjectName("FilterCombine")
        bar = QHBoxLayout(self.w_combine)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)
        lbl = QLabel("Exportar las filas que cumplen:")
        self.cmb_mode = QComboBox()
        ignore_wheel(self.cmb_mode)
        lbl.setBuddy(self.cmb_mode)
        for text, key in (("todas las condiciones", "all"), ("alguna condición", "any"), ("una fórmula", "formula")):
            self.cmb_mode.addItem(text, key)
        self.txt_formula = QLineEdit()
        set_hint_color(self.txt_formula)
        self.txt_formula.setPlaceholderText("Ejemplo: 1 Y NO (2 O 3)")
        self.txt_formula.setToolTip("Números de condición, paréntesis y Y, O, NO. También sirven AND, OR y NOT.")
        self.txt_formula.setAccessibleName("Fórmula para combinar las condiciones")
        self.cmb_mode.setAccessibleName("Cómo se combinan las condiciones")
        bar.addWidget(lbl)
        bar.addWidget(self.cmb_mode)
        bar.addWidget(self.txt_formula, 1)
        lay.addWidget(self.w_combine)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("lbl_filter_status")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)
        self.cmb_mode.currentIndexChanged.connect(self._on_mode_changed)
        self.txt_formula.textChanged.connect(lambda _t: self.changed.emit())
        self._sync()

    def load(self, kinds: dict[str, str], rf: filtros.RowFilter) -> None:
        """Muestra el filtro de un archivo, sin emitir `changed`."""
        self.blockSignals(True)
        self._kinds = dict(kinds)
        for row in self.rows:
            row.hide()
            row.deleteLater()
        self.rows = []
        for cond in rf.conditions:
            self._append(cond)
        self.cmb_mode.setCurrentIndex(max(0, self.cmb_mode.findData(rf.mode)))
        self.txt_formula.setText(rf.formula)
        self._sync()
        self.blockSignals(False)

    def row_filter(self) -> filtros.RowFilter:
        mode = self.cmb_mode.currentData()
        return filtros.RowFilter(
            tuple(row.condition() for row in self.rows), mode, self.txt_formula.text() if mode == "formula" else ""
        )

    def add_condition(self, cond: Optional[filtros.Condition] = None) -> Optional[ConditionRow]:
        if not self._kinds:
            return None
        if cond is None:
            used = self.rows[-1].cmb_field.currentText() if self.rows else next(iter(self._kinds))
            cond = filtros.Condition(used, "")
        row = self._append(cond)
        if self.cmb_mode.currentData() == "formula" and self.txt_formula.text().strip():
            self.txt_formula.setText(f"({self.txt_formula.text().strip()}) Y {len(self.rows)}")
        self._sync()
        row.txt_value.setFocus()
        self.changed.emit()
        return row

    def clear_conditions(self) -> None:
        self.load(self._kinds, filtros.RowFilter())
        self.changed.emit()

    def set_status(self, text: str) -> None:
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))

    def _append(self, cond: filtros.Condition) -> ConditionRow:
        row = ConditionRow(self._kinds, cond)
        row.changed.connect(self.changed)
        row.removed.connect(self._remove)
        self.rows.append(row)
        self._rows_lay.insertWidget(self._rows_lay.count() - 1, row)
        return row

    def _remove(self, row: ConditionRow) -> None:
        self.rows.remove(row)
        row.hide()
        row.deleteLater()
        self._sync()
        self.changed.emit()

    def _on_mode_changed(self) -> None:
        if self.cmb_mode.currentData() == "formula" and not self.txt_formula.text().strip():
            self.txt_formula.setText(" Y ".join(str(i + 1) for i in range(len(self.rows))))
        self._sync()
        self.changed.emit()

    def _sync(self) -> None:
        for i, row in enumerate(self.rows, start=1):
            row.set_number(i)
        self.lbl_empty.setVisible(not self.rows)
        # Con una sola condición no hay nada que combinar, salvo que ya haya una fórmula escrita (NO 1).
        is_formula = self.cmb_mode.currentData() == "formula"
        self.w_combine.setVisible(len(self.rows) > 1 or (bool(self.rows) and is_formula))
        self.txt_formula.setVisible(is_formula)
