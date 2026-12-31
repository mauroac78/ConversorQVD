"""Filtro de filas de un archivo: tabla de condiciones, editor de la elegida, fórmula y primeras filas que cumplen."""

from __future__ import annotations

import re
from typing import Optional

from PyQt5.QtCore import QSignalBlocker, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QPushButton, QTableWidgetItem, QVBoxLayout, QWidget,
)

import conversor_qvd as cqvd
import filtros
import piezas
from ayudas_qt import ignore_wheel, set_hint_color
from fechas import DateLineEdit
from panel_consulta import fill_fields

NO_VALUE = ("empty", "not_empty", "unique")
_HINTS = {filtros.FECHA: "dd/mm/aaaa", filtros.NUMERO: "número", filtros.TEXTO: "texto a buscar"}


def value_text(cond: filtros.Condition) -> str:
    """El valor de una condición, en un renglón."""
    if cond.op in NO_VALUE:
        return ""
    if cond.op == "in":
        try:
            n = len(filtros.split_list(cond.value))
        except filtros.FilterError:
            n = 0
        return f"{n} valor{'' if n == 1 else 'es'}" if n else ""
    text = " ".join(cond.value.split())
    if cond.op == "between":
        text = f"{text or '…'} y {' '.join(cond.value2.split()) or '…'}"
    return text + (" (exacto)" if cond.exact and text else "")


class ConditionEditor(QWidget):
    """Campo, operador y valor de una condición, uno debajo del otro. `changed` avisa lo que cambia la persona."""

    changed = pyqtSignal()
    removed = pyqtSignal()

    def __init__(
        self, operators: dict[str, list[tuple[str, str]]] = filtros.OPERATORS, noun: str = "Condición", moving_today: bool = False,
    ) -> None:
        super().__init__()
        self.setObjectName("ChartPage")
        self._operators, self._noun = operators, noun
        self._kinds: dict[str, str] = {}
        self._loaded = filtros.Condition("", "")
        self._list_text = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.cmb_field, self.cmb_op = QComboBox(), QComboBox()
        ignore_wheel(self.cmb_field, self.cmb_op)
        for combo in (self.cmb_field, self.cmb_op):
            combo.setMinimumContentsLength(12)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.txt_value = DateLineEdit(moving_today)
        self.txt_value2 = DateLineEdit(moving_today, start=lambda: self.txt_value.text())  # «Hasta» se abre en «Desde»
        for edit in (self.txt_value, self.txt_value2):
            set_hint_color(edit)
        self.btn_list = QPushButton("Pegar lista…")
        self.btn_list.setToolTip("Pegá los valores, uno por línea. Sirve copiar una columna de Excel.")
        self.chk_exact = QCheckBox("Coincidencia exacta")
        self.chk_exact.setToolTip("Distingue mayúsculas y acentos. Sin tildar, «finalizado» también encuentra «FINALIZADO».")
        self.lbl_value, self.lbl_and = QLabel("Valor"), QLabel("Hasta")
        for label, widget in (
            (QLabel("Campo"), self.cmb_field), (QLabel("Regla" if noun == "Regla" else "Operador"), self.cmb_op),
            (self.lbl_value, self.txt_value), (self.lbl_and, self.txt_value2),
        ):
            label.setProperty("class", "Muted")
            label.setBuddy(widget)
            lay.addWidget(label)
            lay.addWidget(widget)
        lay.addWidget(self.btn_list)
        lay.addWidget(self.chk_exact)
        self.lbl_problem = QLabel("")
        self.lbl_problem.setObjectName("EditorProblem")
        self.lbl_problem.setWordWrap(True)
        lay.addWidget(self.lbl_problem)
        self.extra = QVBoxLayout()
        self.extra.setSpacing(4)
        lay.addLayout(self.extra)
        self.btn_remove = QPushButton(f"Quitar esta {noun.lower()}")
        self.btn_remove.setObjectName("DangerBtn")
        lay.addWidget(self.btn_remove)
        for widget, name in (
            (self.cmb_field, "campo"), (self.cmb_op, "operador"), (self.txt_value, "valor"), (self.txt_value2, "segundo valor"),
            (self.btn_list, "lista de valores"), (self.chk_exact, "coincidencia exacta"),
        ):
            widget.setAccessibleName(f"{noun}: {name}")
        self.cmb_field.currentIndexChanged.connect(self._on_field_changed)
        self.cmb_op.currentIndexChanged.connect(self._on_op_changed)
        for signal in (self.txt_value.textChanged, self.txt_value2.textChanged, self.chk_exact.toggled):
            signal.connect(lambda *_a: self.changed.emit())
        self.btn_list.clicked.connect(self._edit_list)
        self.btn_remove.clicked.connect(lambda: self.removed.emit())

    def load(self, kinds: dict[str, str], cond: filtros.Condition) -> None:
        """Muestra una condición, sin emitir `changed`. Un campo que no está en el archivo queda sin elegir."""
        self.blockSignals(True)
        self._loaded = cond
        self._list_text = cond.value if cond.op == "in" else ""
        self.cmb_field.blockSignals(True)
        if kinds != self._kinds:
            self._kinds = dict(kinds)
            fill_fields(self.cmb_field, kinds.items())
        self.cmb_field.setCurrentIndex(self.cmb_field.findText(cond.field, Qt.MatchExactly | Qt.MatchCaseSensitive))
        self.cmb_field.blockSignals(False)
        self.txt_value.setText("" if cond.op == "in" else cond.value)
        self.txt_value2.setText(cond.value2)
        self.chk_exact.setChecked(cond.exact)
        self._fill_operators(cond.op)
        self.lbl_problem.hide()
        self.blockSignals(False)

    def kind(self) -> str:
        return self._kinds.get(self.cmb_field.currentText(), filtros.TEXTO)

    def _fill_operators(self, op: str = "", keep: bool = True) -> None:
        """`keep`: si el operador no corresponde al tipo del campo, queda sin elegir en lugar de pasar a otro."""
        self.cmb_op.blockSignals(True)
        self.cmb_op.clear()
        for key, label in self._operators[self.kind()]:
            self.cmb_op.addItem(label, key)
        found = self.cmb_op.findData(op)
        self.cmb_op.setCurrentIndex(found if found >= 0 or (op and keep) else 0)
        self.cmb_op.blockSignals(False)
        self._sync_inputs()

    def _sync_inputs(self) -> None:
        op, kind = self.cmb_op.currentData(), self.kind()
        by_length = op in ("length", "max_length")
        needs_value = op not in (*NO_VALUE, "in")
        self.lbl_value.setVisible(op not in NO_VALUE)
        self.lbl_value.setText("Desde" if op == "between" else "Valores" if op == "in" else "Valor")
        self.txt_value.setVisible(needs_value)
        self.txt_value.setPlaceholderText("caracteres" if by_length else _HINTS[kind])
        self.txt_value2.setPlaceholderText(_HINTS[kind])
        for edit in (self.txt_value, self.txt_value2):
            edit.use_calendar(kind == filtros.FECHA and not by_length)
        self.lbl_and.setVisible(op == "between")
        self.txt_value2.setVisible(op == "between")
        self.btn_list.setVisible(op == "in")
        self.chk_exact.setVisible(kind == filtros.TEXTO and op not in NO_VALUE and not by_length)
        self._show_list_count()

    def _show_list_count(self) -> None:
        text = value_text(filtros.Condition("", "in", self._list_text))
        self.btn_list.setText(f"Lista de {text}…" if text else "Pegar lista…")

    def _on_field_changed(self) -> None:
        self._fill_operators(self.cmb_op.currentData(), keep=False)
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

    def show_problem(self, text: str) -> None:
        self.lbl_problem.setText(text)
        self.lbl_problem.setVisible(bool(text))

    def focus_value(self) -> None:
        (self.txt_value if not self.txt_value.isHidden() else self.cmb_field).setFocus()

    def condition(self) -> filtros.Condition:
        op = self.cmb_op.currentData() or self._loaded.op
        value = self._list_text if op == "in" else "" if op in NO_VALUE else self.txt_value.text()
        return filtros.Condition(
            self.cmb_field.currentText() or self._loaded.field, op, value, self.txt_value2.text() if op == "between" else "",
            self.chk_exact.isChecked() and not self.chk_exact.isHidden(),
        )


class FilterPanel(piezas.DetailPanel):
    """Condiciones del archivo seleccionado. `changed` avisa cualquier cambio hecho por la persona."""

    changed = pyqtSignal()
    COLUMNS = (
        ("N.º", "Número de la condición en la fórmula.", False), ("Campo", "", False), ("Operador", "", False),
        ("Valor", "", False), ("Cumplen", "Filas que cumplen esta condición por sí sola.", True),
        ("Estado", "Si la condición está completa.", False),
    )

    def __init__(self) -> None:
        self._kinds: dict[str, str] = {}
        self._conditions: list[filtros.Condition] = []
        self._each: list[int] = []
        self._matched: Optional[int] = None
        self._low = False
        self.card_total = piezas.IndicatorCard("Filas originales", "filas", piezas.NEUTRAL, "Filas del archivo, sin filtrar.")
        self.card_in = piezas.IndicatorCard("Cumplen el filtro", "verificado", piezas.OK, "Filas que se van a exportar.")
        self.card_out = piezas.IndicatorCard("Quedan fuera", "fuera", piezas.CAUTION, "Filas que no se exportan.")
        self.card_share = piezas.IndicatorCard("Porcentaje incluido", "porcentaje", piezas.INFO, "De cada 100 filas, cuántas se exportan.")
        side = piezas.SideCard("Editar condición")
        self.editor = ConditionEditor()
        side.body.addWidget(self.editor)
        self.lbl_effect = QLabel("")
        self.lbl_effect.setObjectName("EffectBox")
        self.lbl_effect.setWordWrap(True)
        side.body.addWidget(self.lbl_effect)
        side.add_section("Alcance del filtro", "filtro")
        self._scope: dict[str, QLabel] = {}
        for key, text, tip in (
            ("files", "Archivos procesados", "Se exportan solo las filas que cumplen."),
            ("query", "Consulta", "Depende de lo elegido en Consultar: «Con filtros de filas» u «Originales completos»."),
            ("originals", "Archivos originales", "Los marcados en la lista, siempre con todas las filas."),
        ):
            row, name, value = QHBoxLayout(), QLabel(text), QLabel("")
            value.setObjectName("ScopeValue")
            for label in (name, value):
                label.setToolTip(tip)
            row.addWidget(name, 1)
            row.addWidget(value)
            side.body.addLayout(row)
            self._scope[key] = value
        side.body.addStretch(1)
        rows = piezas.RowsView("Ver salida preparada", "Primeras filas que cumplen el filtro")
        rows.lbl_title.setText("Filas incluidas")
        rows.button.setToolTip("Muestra estas filas con los campos y las limpiezas elegidos.")
        table = piezas.list_table("Condiciones del filtro", self.COLUMNS, stretch=3, pill=5, optional=4)
        super().__init__([self.card_total, self.card_in, self.card_out, self.card_share], table, side, rows, "el editor de condiciones")
        self.lbl_empty.setText("Sin filtro: se exportan todas las filas.\nAgregá una condición para elegir cuáles.")

        self.w_combine = QWidget()
        self.w_combine.setObjectName("FilterCombine")
        bar = QHBoxLayout(self.w_combine)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)
        lbl = QLabel("Combinar:")
        self.cmb_mode = QComboBox()
        ignore_wheel(self.cmb_mode)
        lbl.setBuddy(self.cmb_mode)
        for text, key in (("Todas (Y)", "all"), ("Alguna (O)", "any"), ("Fórmula", "formula")):
            self.cmb_mode.addItem(text, key)
        self.txt_formula = QLineEdit()
        set_hint_color(self.txt_formula)
        self.txt_formula.setPlaceholderText("Ejemplo: 1 Y NO (2 O 3)")
        self.txt_formula.setToolTip("Números de condición, paréntesis y Y, O, NO. También sirven AND, OR y NOT.")
        self.txt_formula.setAccessibleName("Fórmula para combinar las condiciones")
        self.cmb_mode.setAccessibleName("Cómo se combinan las condiciones")
        self.lbl_formula = QLabel("")
        self.lbl_formula.setObjectName("FormulaState")
        bar.addWidget(lbl)
        bar.addWidget(self.cmb_mode)
        bar.addWidget(self.txt_formula, 100)
        bar.addWidget(self.lbl_formula)
        bar.addStretch(1)  # sin fórmula, la lista conserva su ancho
        self.lbl_explain = QLabel("")
        self.lbl_explain.setObjectName("ExplainBox")
        self.lbl_explain.setTextFormat(Qt.PlainText)
        self.lbl_explain.setWordWrap(True)
        self.top_lay.insertWidget(1, self.w_combine)
        self.top_lay.insertWidget(2, self.lbl_explain)
        self.cmb_mode.currentIndexChanged.connect(self._on_mode_changed)
        self.txt_formula.textChanged.connect(lambda _t: self._edited())
        self.editor.changed.connect(self._on_edited)
        self.editor.removed.connect(self._remove)
        self.chosen.connect(self._show_chosen)
        self.set_scope(True)
        self._rebuild(-1)

    # -- datos ----------------------------------------------------------------

    def load(self, kinds: dict[str, str], rf: filtros.RowFilter) -> None:
        """Muestra el filtro de un archivo, sin emitir `changed`."""
        # Tampoco avisan los controles de adentro: la tabla todavía tiene las condiciones del archivo anterior.
        quiet = [QSignalBlocker(w) for w in (self, self.cmb_mode, self.txt_formula)]
        row = self.current()
        self._kinds, self._conditions = dict(kinds), list(rf.conditions)
        self._each, self._matched = [], None
        self.cmb_mode.setCurrentIndex(max(0, self.cmb_mode.findData(rf.mode)))
        self.txt_formula.setText(rf.formula)
        self._rebuild(min(max(row, 0), len(self._conditions) - 1))
        for blocker in quiet:
            blocker.unblock()

    def row_filter(self) -> filtros.RowFilter:
        mode = self.cmb_mode.currentData()
        return filtros.RowFilter(tuple(self._conditions), mode, self.txt_formula.text() if mode == "formula" else "")

    def show_counts(self, total: int, matched: Optional[int], each: list[int]) -> None:
        """Filas del archivo, cuántas cumplen (None: sin contar) y cuántas cumplen cada condición."""
        number = cqvd.format_number
        if not self._conditions:
            matched = total
        self._matched, self._each = matched, each if len(each) == len(self._conditions) else []
        self.card_total.set_value(number(total))
        self.card_in.set_value("—" if matched is None else number(matched))
        self.card_out.set_value("—" if matched is None else number(total - matched))
        share = "—"
        if matched is not None:
            pct = 100 * matched / max(1, total)
            share = "< 0,01 %" if 0 < pct < 0.01 else f"{number(pct, 0 if pct in (0, 100) else 2)} %"
        self.card_share.set_value(share)
        for r in range(len(self._conditions)):
            self._fill_row(r)
        self.table.fit()
        self._show_effect()

    def set_scope(self, query: bool) -> None:
        """A qué se aplica el filtro. `query`: si las consultas usan los filtros."""
        for key, applies in (("files", True), ("query", query), ("originals", False)):
            self._scope[key].setText("Se aplica" if applies else "Sin filtro")
            piezas.set_state(self._scope[key], "aplica", "si" if applies else "")

    # -- cambios --------------------------------------------------------------

    def add_condition(self, cond: Optional[filtros.Condition] = None) -> Optional[ConditionEditor]:
        """Agrega una condición, la elige y devuelve el editor."""
        if not self._kinds:
            return None
        if cond is None:
            used = self._conditions[-1].field if self._conditions else ""
            field = used if used in self._kinds else next(iter(self._kinds))
            cond = filtros.Condition(field, filtros.OPERATORS[self._kinds[field]][0][0])
        self._conditions.append(cond)
        self._each, self._matched = [], None  # los recuentos eran del filtro anterior
        if self.cmb_mode.currentData() == "formula" and self.txt_formula.text().strip():
            self.txt_formula.blockSignals(True)
            self.txt_formula.setText(f"({self.txt_formula.text().strip()}) Y {len(self._conditions)}")
            self.txt_formula.blockSignals(False)
        self._rebuild(len(self._conditions) - 1)
        self.editor.focus_value()
        self.changed.emit()
        return self.editor

    def edit(self, row: int) -> ConditionEditor:
        self.select(row)
        return self.editor

    def clear_conditions(self) -> None:
        self.load(self._kinds, filtros.RowFilter())
        self.changed.emit()

    def _on_edited(self) -> None:
        row = self.current()
        if row >= 0:
            self._conditions[row] = self.editor.condition()
            self._edited()

    def _edited(self) -> None:
        self._each, self._matched = [], None
        for r in range(len(self._conditions)):
            self._fill_row(r)
        self._sync()
        self.changed.emit()

    def _remove(self) -> None:
        row = self.current()
        if row < 0:
            return
        del self._conditions[row]
        if self.txt_formula.text().strip():
            # Las que siguen cambian de número. La que se quitó queda como «?»: hay que decidir qué va en su lugar.
            def renumber(m: "re.Match[str]") -> str:
                n = int(m[0]) if len(m[0]) < 7 else 0
                return "?" if n == row + 1 else str(n - 1) if n > row + 1 else m[0]

            self.txt_formula.blockSignals(True)
            self.txt_formula.setText(re.sub(r"\d+", renumber, self.txt_formula.text()) if self._conditions else "")
            self.txt_formula.blockSignals(False)
        self._each, self._matched = [], None
        self._rebuild(min(row, len(self._conditions) - 1))
        self.changed.emit()

    def _on_mode_changed(self) -> None:
        if self.cmb_mode.currentData() == "formula" and not self.txt_formula.text().strip():
            self.txt_formula.blockSignals(True)
            self.txt_formula.setText(" Y ".join(str(i + 1) for i in range(len(self._conditions))))
            self.txt_formula.blockSignals(False)
        self._edited()

    # -- pantalla -------------------------------------------------------------

    def set_low(self, low: bool) -> None:
        self._low = low
        self.lbl_explain.setVisible(bool(self.lbl_explain.text()) and not low)

    def _rebuild(self, row: int) -> None:
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(len(self._conditions))
        for r in range(len(self._conditions)):
            for c, (_title, _tip, right) in enumerate(self.COLUMNS):
                cell = QTableWidgetItem()
                cell.setTextAlignment((Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignVCenter)
                self.table.setItem(r, c, cell)
            self._fill_row(r)
        self.table.blockSignals(False)
        self.select(row)
        self._show_chosen()
        self._sync()

    def _fill_row(self, r: int) -> None:
        cond = self._conditions[r]
        labels = {op: text for ops in filtros.OPERATORS.values() for op, text in ops}
        labels.update(filtros.OPERATORS[self._kinds.get(cond.field, filtros.TEXTO)])
        problem = filtros.condition_problem(cond, self._kinds)
        count = cqvd.format_number(self._each[r]) if self._each else "—"
        texts = (str(r + 1), cond.field, labels.get(cond.op, "—"), value_text(cond), count, "! Incompleta" if problem else "✓ Aplicada")
        for c, text in enumerate(texts):
            cell = self.table.item(r, c)
            cell.setText(text)
            cell.setToolTip(problem if c == 5 else text)
        self.table.item(r, 5).setData(piezas.TONE_ROLE, piezas.CAUTION if problem else piezas.OK)

    def _show_chosen(self) -> None:
        row = self.current()
        self.editor.setVisible(row >= 0)
        self.side.lbl_title.setText(f"Editar condición {row + 1}" if row >= 0 else "Condiciones")
        if row >= 0:
            self.editor.load(self._kinds, self._conditions[row])
        self._show_effect()

    def _show_effect(self) -> None:
        """Debajo del editor: cuántas filas cumplen la condición elegida y cuántas el filtro completo."""
        row, number = self.current(), cqvd.format_number
        if row < 0:
            text = "Agregá una condición para elegir qué filas se exportan."
        elif self._each and self._matched is not None:
            n = self._each[row]
            text = f"{number(n)} {'fila cumple' if n == 1 else 'filas cumplen'} esta condición."
            if len(self._each) > 1:
                text += f"\n{number(self._matched)} {'cumple' if self._matched == 1 else 'cumplen'} el filtro completo."
        else:
            text = ""
        self.lbl_effect.setText(text)
        self.lbl_effect.setVisible(bool(text))
        if row >= 0:
            self.editor.show_problem(filtros.condition_problem(self._conditions[row], self._kinds))

    def _sync(self) -> None:
        self.lbl_empty.setVisible(not self._conditions)
        # Con una sola condición no hay nada que combinar, salvo que ya haya una fórmula escrita (NO 1).
        is_formula = self.cmb_mode.currentData() == "formula"
        self.w_combine.setVisible(len(self._conditions) > 1 or (bool(self._conditions) and is_formula))
        self.txt_formula.setVisible(is_formula)
        self.lbl_formula.setVisible(is_formula)
        problem, text = "", ""
        if self._conditions:
            try:
                text = filtros.explain(self.row_filter(), self._kinds)
            except filtros.FilterError as exc:
                problem = str(exc)
            if any(filtros.condition_problem(c, self._kinds) for c in self._conditions):
                text = ""  # con una condición a medio escribir, la oración no dice nada útil
        self.lbl_formula.setText("✕ Revisar" if problem else "✓ Válida")
        self.lbl_formula.setToolTip(problem)
        piezas.set_state(self.lbl_formula, "tono", piezas.ERROR if problem else piezas.OK)
        self.lbl_explain.setText(text if len(text) <= 300 else text[:299] + "…")
        self.lbl_explain.setToolTip(text if len(text) > 300 else "")
        self.lbl_explain.setVisible(bool(text) and not self._low)
        self.table.fit()
