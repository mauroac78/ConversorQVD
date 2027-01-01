"""Reglas de calidad del archivo seleccionado: tabla con los resultados, editor de la elegida y filas que no cumplen."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import analisis
import calidad
import conversor_qvd as cqvd
import filas
import filtros
import piezas
from ayudas_qt import ignore_wheel, resize_to_screen, set_hint_color
from panel_filtro import ConditionEditor

PENDING = "pendiente"
_PILLS = {
    calidad.OK: ("✓ Cumple", piezas.OK), calidad.FAILED_ERROR: ("✕ Error", piezas.ERROR),
    calidad.FAILED_WARNING: ("! Aviso", piezas.CAUTION), PENDING: ("Pendiente", piezas.NEUTRAL),
}


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


class RuleEditor(ConditionEditor):
    """Una regla: la condición y qué pasa si no se cumple."""

    def __init__(self) -> None:
        super().__init__(calidad.CHECKS, "Regla", moving_today=True)
        label = QLabel("Si no se cumple")
        label.setProperty("class", "Muted")
        self.cmb_severity = QComboBox()
        ignore_wheel(self.cmb_severity)
        for key, text in calidad.SEVERITIES.items():
            self.cmb_severity.addItem(text, key)
        self.cmb_severity.setToolTip("Error: el dato no debería existir. Aviso: conviene revisarlo, pero puede ser correcto.")
        self.cmb_severity.setAccessibleName("Regla: si no se cumple")
        label.setBuddy(self.cmb_severity)
        self.extra.addWidget(label)
        self.extra.addWidget(self.cmb_severity)
        label = QLabel("Filas que no cumplen")
        label.setProperty("class", "Muted")
        self.action = piezas.Segment((("", "Dejar"), (calidad.MARK, "Marcar"), (calidad.REMOVE, "Quitar")), "Qué hacer en la salida con las filas que no cumplen")
        for key, tip in (("", "Salen igual que las demás."), (calidad.MARK, "No quita ninguna fila: agrega una columna que dice cuáles son."),
                         (calidad.REMOVE, "No van a la salida. El QVD no cambia.")):
            self.action.buttons[key].setToolTip(tip)
        self.action.chosen.connect(self._on_action)
        self._action = ""
        self.lbl_action = QLabel("")
        self.lbl_action.setProperty("class", "Muted")
        self.lbl_action.setWordWrap(True)
        for widget in (label, self.action, self.lbl_action):
            self.extra.addWidget(widget)
        self.cmb_field.currentIndexChanged.connect(lambda _i: self._show_action())
        self.cmb_severity.currentIndexChanged.connect(lambda _i: self.changed.emit())

    def load_rule(self, kinds: dict[str, str], rule: calidad.Rule) -> None:
        self.blockSignals(True)
        self.cmb_severity.setCurrentIndex(self.cmb_severity.findData(rule.severity))
        self._action = rule.action
        self.action.set(rule.action)
        self.load(kinds, filtros.Condition(rule.field, rule.check, rule.value, rule.value2, rule.exact))
        self._show_action()
        self.blockSignals(False)

    def _on_action(self, action: str) -> None:
        self._action = action
        self._show_action()
        self.changed.emit()

    def _show_action(self) -> None:
        name = self.cmb_field.currentText() or self._loaded.field
        self.lbl_action.setText(f"Se agrega la columna {name}{filas.WRONG}: verdadero en las que no cumplen." if self._action == calidad.MARK
                                else "No van a la salida." if self._action else "")
        self.lbl_action.setVisible(bool(self._action))

    def rule(self) -> calidad.Rule:
        c = self.condition()
        return calidad.Rule(c.field, c.op, c.value, c.value2, c.exact, self.cmb_severity.currentData(), self._action)


class QualityPanel(piezas.DetailPanel):
    """`changed` avisa cualquier cambio de las reglas hecho por la persona."""

    changed = pyqtSignal()
    COLUMNS = (
        ("Estado", "Resultado de la última comprobación.", False), ("Campo", "", False), ("Regla", "", False),
        ("No cumplen", "Filas que no cumplen la regla.", True), ("% del total", "De todas las filas del archivo.", True),
        ("En la salida", "Qué se hace con las filas que no cumplen.", False),
    )

    def __init__(self) -> None:
        self._kinds: dict[str, str] = {}
        self._rules: list[calidad.Rule] = []
        self._problems: list[str] = []
        self._report: Optional[calidad.Report] = None
        self.cards: dict[str, piezas.IndicatorCard] = {}
        for key, title, icon, tone, tip in (
            ("", "Reglas", "lista", "", "Muestra todas las reglas."),
            (calidad.FAILED_ERROR, "Con error", "peligro", piezas.ERROR, "Muestra solo las que no se cumplen y son un error."),
            (calidad.FAILED_WARNING, "Con aviso", "alerta", piezas.CAUTION, "Muestra solo las que no se cumplen y son un aviso."),
            (calidad.OK, "Cumplidas", "verificado", piezas.OK, "Muestra solo las que cumplen todas las filas."),
            (PENDING, "Pendientes", "pendiente", piezas.NEUTRAL, "Muestra las que falta comprobar o completar."),
        ):
            card = piezas.IndicatorCard(title, icon, tone, tip, clickable=True)
            card.clicked.connect(lambda _on, k=key: self.show_only(k))
            self.cards[key] = card
        self._shown = ""
        side = piezas.SideCard("Editar regla")
        self.editor = RuleEditor()
        side.body.addWidget(self.editor)
        self.lbl_result = QLabel("")
        self.lbl_result.setObjectName("EffectBox")
        self.lbl_result.setTextFormat(Qt.PlainText)
        self.lbl_result.setWordWrap(True)
        side.body.addWidget(self.lbl_result)
        side.add_section("Informe de calidad", "exportar")
        self.chk_examples = QCheckBox("Incluir valores de ejemplo")
        self.chk_examples.setToolTip("Agrega al informe algunos valores que no cumplen. Sin tildar, el informe no muestra datos.")
        side.body.addWidget(self.chk_examples)
        self.report_box = QVBoxLayout()
        side.body.addLayout(self.report_box)
        side.body.addStretch(1)
        table = piezas.list_table("Reglas de calidad", self.COLUMNS, stretch=2, pill=0, optional=4)
        rows = piezas.RowsView("Ver más filas…", "Filas que no cumplen la regla elegida")
        super().__init__(list(self.cards.values()), table, side, rows, "el editor de reglas")
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("Buscar campo o regla…")
        self.txt_search.setClearButtonEnabled(True)
        self.txt_search.setAccessibleName("Buscar campo o regla")
        self.txt_search.setMinimumWidth(110)
        set_hint_color(self.txt_search)
        self.txt_search.textChanged.connect(lambda _t: self._apply_filter())
        self.chk_issues = QCheckBox("Solo incidencias")
        self.chk_issues.setToolTip("Muestra solo las reglas con error o con aviso.")
        self.chk_issues.toggled.connect(self._on_issues)
        self.toolbar.addWidget(self.txt_search, 1)
        self.toolbar.addWidget(self.chk_issues)
        self.editor.changed.connect(self._on_edited)
        self.editor.removed.connect(self._remove)
        self.chosen.connect(self._show_chosen)
        self._rebuild(-1)

    # -- datos ----------------------------------------------------------------

    def load(self, kinds: dict[str, str], rules: list[calidad.Rule]) -> None:
        """Muestra las reglas de un archivo, sin emitir `changed`."""
        self.blockSignals(True)
        row = self.current()
        self._kinds, self._rules = dict(kinds), list(rules)
        self._report, self._problems = None, []
        self._rebuild(min(max(row, 0), len(self._rules) - 1))
        self.blockSignals(False)

    def rules(self) -> list[calidad.Rule]:
        return list(self._rules)

    def show_results(self, report: Optional[calidad.Report], problems: list[str]) -> None:
        """Resultado de cada regla que siga igual desde la última comprobación. `problems`: qué falta completar."""
        self._report, self._problems = report, problems
        self._refresh()

    def result(self, row: int) -> Optional[calidad.Result]:
        """Último resultado de una regla, si no cambió desde entonces."""
        if self._report is None or not 0 <= row < len(self._rules):
            return None
        return next((res for res in self._report.results if res.rule.test == self._rules[row].test), None)

    def state(self, row: int) -> str:
        res = self.result(row)
        if (self._problems[row] if row < len(self._problems) else "") or res is None or res.problem:
            return PENDING
        return res.state

    # -- cambios --------------------------------------------------------------

    def add_rule(self) -> Optional[RuleEditor]:
        """Agrega una regla, la elige y devuelve el editor."""
        if not self._kinds:
            return None
        used = self._rules[-1].field if self._rules else next(iter(self._kinds))
        self._rules.append(calidad.Rule(used, calidad.NOT_EMPTY))
        self._clear_filter()
        self._rebuild(len(self._rules) - 1)
        self.editor.cmb_field.setFocus()
        self.changed.emit()
        return self.editor

    def edit(self, row: int) -> RuleEditor:
        self.select(row)
        return self.editor

    def _on_edited(self) -> None:
        row = self.current()
        if row >= 0:
            self._rules[row] = self.editor.rule()
            self.changed.emit()  # la ventana revisa la regla y vuelve con `show_results`

    def _remove(self) -> None:
        row = self.current()
        if row >= 0:
            del self._rules[row]
            self._rebuild(min(row, len(self._rules) - 1))
            self.changed.emit()

    # -- qué reglas se ven ----------------------------------------------------

    def show_only(self, state: str) -> None:
        """Las reglas de una tarjeta ('' = todas)."""
        self._shown = state
        self.chk_issues.blockSignals(True)
        self.chk_issues.setChecked(False)
        self.chk_issues.blockSignals(False)
        self._apply_filter()

    def _on_issues(self) -> None:
        self._shown = ""
        self._apply_filter()

    def _clear_filter(self) -> None:
        for widget, reset in ((self.txt_search, self.txt_search.clear), (self.chk_issues, lambda: self.chk_issues.setChecked(False))):
            widget.blockSignals(True)
            reset()
            widget.blockSignals(False)
        self._shown = ""

    def _is_shown(self, row: int) -> bool:
        state = self.state(row)
        if self._shown and state != self._shown:
            return False
        if self.chk_issues.isChecked() and state not in (calidad.FAILED_ERROR, calidad.FAILED_WARNING):
            return False
        query = self.txt_search.text().strip().lower()
        return not query or any(query in self.table.item(row, c).text().lower() for c in (1, 2))

    def _apply_filter(self, keep: bool = False) -> None:
        """`keep`: la regla que se está editando no desaparece aunque su estado haya cambiado."""
        for key, card in self.cards.items():
            card.setChecked(key == self._shown and not (key == "" and self.chk_issues.isChecked()))
        shown = [r for r in range(len(self._rules)) if self._is_shown(r)]
        row = self.current()
        for r in range(len(self._rules)):
            self.table.setRowHidden(r, r not in shown and not (keep and r == row))
        if not keep and row not in shown:
            self.select(shown[0] if shown else -1)
        if not self._rules:
            text = (
                "Sin reglas. Agregá lo que cada campo tiene que cumplir, por ejemplo: no está vacío, no se repite o está entre "
                "dos fechas.\nSugerir propone algunas según los datos. Cada una puede marcar o quitar las filas que no cumplen."
            )
        else:
            text = "" if shown or keep and row >= 0 else "Ninguna regla coincide con lo elegido arriba."
        self.lbl_empty.setText(text)
        self.lbl_empty.setVisible(bool(text))

    # -- pantalla -------------------------------------------------------------

    def _rebuild(self, row: int) -> None:
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(len(self._rules))
        for r in range(len(self._rules)):
            for c, (_title, _tip, right) in enumerate(self.COLUMNS):
                cell = QTableWidgetItem()
                cell.setTextAlignment((Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignVCenter)
                self.table.setItem(r, c, cell)
        self.table.blockSignals(False)
        self.select(row)
        self._refresh()
        self._show_chosen()

    def _refresh(self) -> None:
        number = cqvd.format_number
        counts = dict.fromkeys(self.cards, 0)
        for r, rule in enumerate(self._rules):
            res, state = self.result(r), self.state(r)
            counts[""] += 1
            counts[state] += 1
            failed, share = "—", "—"
            if state != PENDING:
                pct = 100 * res.failed / max(1, self._report.rows)
                failed, share = number(res.failed), "< 0,01 %" if 0 < pct < 0.01 else f"{number(pct, 2)} %"
            pill, tone = _PILLS[state]
            problem = (self._problems[r] if r < len(self._problems) else "") or (res.problem if res is not None else "")
            if problem:
                pill, tone = "! Incompleta" if res is None else "? Sin comprobar", piezas.CAUTION
                if rule.field not in self._kinds:
                    pill = "! Sin campo"
            text = _capital(calidad.describe(rule, self._kinds.get(rule.field, filtros.TEXTO)))
            done = {calidad.MARK: "Se marcan", calidad.REMOVE: "Se quitan"}.get(rule.action, "Se dejan")
            for c, value in enumerate((pill, rule.field, text, failed, share, done)):
                self.table.item(r, c).setText(value)
                self.table.item(r, c).setToolTip(problem if c == 0 else value)
            self.table.item(r, 0).setData(piezas.TONE_ROLE, tone)
        for key, card in self.cards.items():
            card.set_value(number(counts[key]))
        self.chk_issues.setEnabled(bool(self._rules))
        self.table.setColumnHidden(5, not any(rule.action for rule in self._rules))  # si todas salen igual, no agrega nada
        self.table.fit()
        self._apply_filter(keep=True)
        self._show_result()

    def _show_chosen(self) -> None:
        row = self.current()
        self.editor.setVisible(row >= 0)
        self.side.lbl_title.setText("Editar regla" if row >= 0 else "Reglas")
        if row >= 0:
            self.editor.load_rule(self._kinds, self._rules[row])
        self._show_result()

    def _show_result(self) -> None:
        """Debajo del editor: el resultado de la regla elegida, en palabras."""
        row = self.current()
        res = self.result(row)
        problem = self._problems[row] if 0 <= row < len(self._problems) else ""
        self.editor.show_problem(problem)
        text = "Elegí una regla de la tabla o agregá una." if row < 0 else ""
        if res is not None and not problem:
            text = calidad.result_text(res, self._report.rows)
            repeated = [(v, n) for v, n in res.examples[:3] if n > 1]
            if repeated:
                shown = [f"«{analisis.format_value(v)}» ({cqvd.format_number(n)})" for v, n in repeated]
                text += "\nLos que más se repiten: " + "; ".join(s if len(s) <= 40 else s[:36] + "…»" for s in shown)
        self.lbl_result.setText(text)
        self.lbl_result.setVisible(bool(text))


class SuggestDialog(QDialog):
    """Reglas sugeridas, para elegir cuáles se agregan."""

    def __init__(self, parent: Optional[QWidget], name: str, rules: list[calidad.Rule], kinds: dict[str, str]) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Reglas sugeridas para {name}")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self._rules = rules
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        label = QLabel(
            "Salen de los datos que tiene hoy el archivo. Que hoy se cumplan no significa que siempre tengan que cumplirse: "
            "destildá las que no correspondan."
        )
        label.setWordWrap(True)
        lay.addWidget(label)
        self.table = QTableWidget(len(rules), 3)
        self.table.setAccessibleName("Reglas sugeridas")
        self.table.setHorizontalHeaderLabels(["Campo", "Regla", "Si no se cumple"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setTabKeyNavigation(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for r, rule in enumerate(rules):
            text = _capital(calidad.describe(rule, kinds.get(rule.field, filtros.TEXTO)))
            for c, value in enumerate((rule.field, text, calidad.SEVERITIES[rule.severity])):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                if c == 0:
                    cell.setFlags(cell.flags() | Qt.ItemIsUserCheckable)
                    cell.setCheckState(Qt.Checked)
                self.table.setItem(r, c, cell)
        self.table.itemChanged.connect(lambda _i: self._sync())
        lay.addWidget(self.table, 1)
        buttons = QDialogButtonBox()
        self.btn_all = buttons.addButton("Ninguna", QDialogButtonBox.ResetRole)
        self.btn_add: QPushButton = buttons.addButton("Agregar", QDialogButtonBox.AcceptRole)
        self.btn_add.setObjectName("PrimaryBtn")
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        self.btn_all.clicked.connect(self._toggle_all)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        resize_to_screen(self, 640, 460)
        self._sync()

    def chosen(self) -> list[calidad.Rule]:
        return [rule for r, rule in enumerate(self._rules) if self.table.item(r, 0).checkState() == Qt.Checked]

    def _toggle_all(self) -> None:
        state = Qt.Unchecked if self.chosen() else Qt.Checked
        self.table.blockSignals(True)
        for r in range(len(self._rules)):
            self.table.item(r, 0).setCheckState(state)
        self.table.blockSignals(False)
        self._sync()

    def _sync(self) -> None:
        n = len(self.chosen())
        self.btn_add.setText(f"Agregar {n} regla{'' if n == 1 else 's'}")
        self.btn_add.setEnabled(n > 0)
        self.btn_all.setText("Ninguna" if n else "Todas")
