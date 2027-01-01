"""Limpieza, parte «Filas»: quitar de la salida, o marcar, las filas repetidas y las que tienen valores atípicos.

Arriba, qué se encontró; abajo, las filas de lo elegido, con cuáles quedan; a la derecha, las reglas. Buscar no quita nada.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QCheckBox, QComboBox, QDialog, QLabel, QPushButton, QTableWidgetItem

import analisis
import conversor_qvd as cqvd
import filas
import filtros
import piezas
from ayudas_qt import ElidedButton, ignore_wheel
from panel_comparar import FieldsDialog

MARK = "marcar"  # en lugar de quitar las filas, una columna dice cuáles son
EXAMPLES = 100  # grupos de repetidas que se listan


def _and(names: tuple[str, ...], limit: int = 3) -> str:
    return " + ".join(names) if len(names) <= limit else f"{' + '.join(names[:limit])} y {len(names) - limit} más"


class RowsPanel(piezas.DetailPanel):
    """`changed`: otra regla. `search_requested`, `save_requested` y `output_requested`, lo que pidió la persona."""

    COLUMNS = (
        ("Motivo", "Por qué se pueden quitar.", False),
        ("Qué se encontró", "El valor que se repite, o entre qué valores se espera que esté el campo.", False),
        ("Filas", "Cuántas filas son.", True),
        ("Sobran", "Cuántas se quitarían.", True),
        ("En la salida", "Qué pasa con las reglas de la derecha.", False),
    )
    changed = pyqtSignal()
    search_requested = pyqtSignal()
    save_requested = pyqtSignal()
    output_requested = pyqtSignal()

    def __init__(self) -> None:
        self._kinds: dict[str, str] = {}
        self._drop = filas.RowDrop()
        self._use_clean = False
        self._numeric: list[str] = []  # campos en los que se pueden buscar atípicos
        self._ranked: list[str] = []  # campos que pueden decidir con cuál quedarse
        self._found: Optional[filas.Findings] = None
        self._lines: list[tuple[str, Any]] = []  # qué hay en cada renglón de la tabla
        self._syncing = self._busy = False
        self.card_in = piezas.IndicatorCard("Cumplen el filtro", "filas", "", "Filas del archivo que pasan el filtro. Sin filtro, todas.")
        self.card_odd = piezas.IndicatorCard("Con atípicos", "alerta", piezas.CAUTION, "Filas con un valor muy alejado del resto en los campos elegidos.")
        self.card_extra = piezas.IndicatorCard("Repetidas de más", "fuera", piezas.ERROR, "Las que sobran si se deja una sola fila de cada grupo.")
        self.card_left = piezas.IndicatorCard("Quedan en la salida", "verificado", piezas.OK, "Filas que se van a exportar con las reglas elegidas.")
        rows = piezas.RowsView("", "Filas de lo elegido")
        rows.button.hide()
        rows.lbl_title.setText("Filas")
        table = piezas.list_table("Filas repetidas y valores atípicos", self.COLUMNS, stretch=1, pill=4, optional=0)
        super().__init__([self.card_in, self.card_odd, self.card_extra, self.card_left], table, self._build_side(), rows, "las reglas")
        self.btn_output.clicked.connect(self.output_requested)
        self.btn_save.clicked.connect(self.save_requested)
        self.btn_search.clicked.connect(self.search_requested)
        self.load({}, filas.RowDrop(), False, {})

    def _build_side(self) -> piezas.SideCard:
        side = piezas.SideCard("Filas repetidas", "filas")
        lay = side.body

        def title(text: str) -> QLabel:
            label = QLabel(text)
            label.setProperty("class", "FieldTitle")
            lay.addWidget(label)
            return label

        title("Son repetidas si coinciden en")
        self.whole = piezas.Segment(((True, "Toda la fila"), (False, "Algunos campos")), "Qué tiene que coincidir")
        self.whole.chosen.connect(self._on_whole)
        lay.addWidget(self.whole)
        self.btn_keys = ElidedButton("Elegí los campos que identifican a cada fila. Las filas sin ningún dato en esos campos no se toman como repetidas.")
        self.btn_keys.setObjectName("AccentBtn")
        self.btn_keys.clicked.connect(self._pick_keys)
        lay.addWidget(self.btn_keys)
        self.repeated = piezas.Segment(((False, "Dejar todas"), (MARK, "Marcar"), (True, "Dejar una")), "Qué hacer con las repetidas")
        self.repeated.buttons[MARK].setToolTip(f"No quita ninguna fila: agrega la columna {filas.REPEATED}, verdadera en las que sobran y falsa en las demás.")
        self.repeated.chosen.connect(lambda how: self._change(duplicates=how is True, mark_duplicates=how == MARK))
        title("En la salida")
        lay.addWidget(self.repeated)
        self.lbl_keep = title("Cuál queda")
        self.cmb_keep = QComboBox()
        self.cmb_keep.setAccessibleName("Con cuál de las repetidas quedarse")
        for text, key in (("La primera del archivo", filas.FIRST), ("La última del archivo", filas.LAST), ("La de mayor valor en…", filas.GREATEST)):
            self.cmb_keep.addItem(text, key)
        self.cmb_by = QComboBox()
        self.cmb_by.setAccessibleName("Campo que decide cuál queda")
        self.cmb_by.setToolTip("Un campo con números o fechas: por ejemplo, la fecha más reciente. Si empatan, queda la primera.")
        for combo in (self.cmb_keep, self.cmb_by):
            ignore_wheel(combo)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)
            combo.activated.connect(lambda _i: self._on_keep())
            lay.addWidget(combo)
        self.lbl_keep_note = QLabel("")
        self.lbl_keep_note.setObjectName("WarnBox")
        self.lbl_keep_note.setWordWrap(True)
        lay.addWidget(self.lbl_keep_note)
        side.add_section("Valores atípicos", "alerta")
        self.btn_outliers = ElidedButton("Campos numéricos en los que buscar valores que se alejan del resto: más de 1,5 veces el rango entre cuartiles.")
        self.btn_outliers.setObjectName("AccentBtn")
        self.btn_outliers.clicked.connect(self._pick_outliers)
        lay.addWidget(self.btn_outliers)
        self.odd = piezas.Segment(((False, "Dejar"), (MARK, "Marcar"), (True, "Quitar")), "Qué hacer con las filas que tienen valores atípicos")
        self.odd.buttons[MARK].setToolTip(f"No quita ninguna fila: agrega la columna {filas.OUTLIER}, verdadera en las que tienen un valor atípico.")
        self.odd.chosen.connect(lambda how: self._change(drop_outliers=how is True, mark_outliers=how == MARK))
        lay.addWidget(self.odd)
        self.lbl_no_numbers = QLabel("Ningún campo es numérico. Si hay importes escritos como texto, convertilos a número en Valores.")
        self.lbl_no_numbers.setProperty("class", "Muted")
        self.lbl_no_numbers.setWordWrap(True)
        lay.addWidget(self.lbl_no_numbers)
        self.chk_clean = QCheckBox("Usar los valores limpios")
        self.chk_clean.setToolTip("Compara los valores como quedan después de las limpiezas: si se quitan los espacios, «Ana» y «Ana » son la "
                                  "misma. Sin tildar, se comparan los originales.")
        self.chk_clean.clicked.connect(lambda _on: self._change())
        lay.addSpacing(6)
        lay.addWidget(self.chk_clean)
        self.lbl_marks = QLabel("")
        self.lbl_marks.setProperty("class", "Muted")
        self.lbl_marks.setWordWrap(True)
        lay.addWidget(self.lbl_marks)
        self.lbl_note = QLabel("")
        self.lbl_note.setProperty("class", "Muted")
        self.lbl_note.setWordWrap(True)
        lay.addWidget(self.lbl_note)
        lay.addStretch(1)
        self.btn_output = QPushButton("Ver salida preparada")
        self.btn_output.setObjectName("PrimaryBtn")
        self.btn_save = QPushButton("Guardar las quitadas aparte…")
        self.btn_save.setToolTip("Guarda en otro archivo las filas que no van a la salida, para revisarlas.")
        side.layout().addWidget(self.btn_output)
        side.layout().addWidget(self.btn_save)
        side.setMinimumWidth(290)
        self.btn_search = QPushButton("Buscar")
        self.btn_search.setObjectName("PrimaryBtn")
        self.btn_search.setToolTip("Recorre todas las filas y muestra las repetidas y los atípicos, sin quitar nada que no hayas elegido.")
        return side

    # -- datos ----------------------------------------------------------------

    def load(self, kinds: dict[str, str], drop: filas.RowDrop, use_clean: bool, cleaned: dict[str, str]) -> None:
        """Muestra las reglas de un archivo. `kinds`: clase de cada campo; `cleaned`: la de los que tienen una limpieza."""
        self._kinds, self._drop, self._use_clean = dict(kinds), drop, use_clean
        final = {**kinds, **cleaned} if use_clean else kinds
        self._numeric = [n for n, kind in final.items() if kind == filtros.NUMERO]
        self._ranked = [n for n, kind in final.items() if kind in (filtros.NUMERO, filtros.FECHA)]
        self._syncing = True
        try:
            self.chk_clean.setChecked(use_clean)
            self.chk_clean.setVisible(bool(cleaned) or use_clean)
            self.whole.set(not drop.keys)
            self.btn_keys.setVisible(bool(drop.keys))
            self.btn_keys.set_text(_and(drop.keys), drop.keys)
            self.repeated.set(MARK if drop.mark_duplicates else drop.duplicates)
            self.cmb_keep.setCurrentIndex(max(0, self.cmb_keep.findData(drop.keep)))
            names = self._ranked if drop.by in self._ranked or not drop.by else [*self._ranked, drop.by]
            if [self.cmb_by.itemText(i) for i in range(self.cmb_by.count())] != names:
                self.cmb_by.clear()
                self.cmb_by.addItems(names)
            self.cmb_by.setCurrentIndex(self.cmb_by.findText(drop.by) if drop.by else -1)
            for widget in (self.lbl_keep, self.cmb_keep):
                widget.setVisible(drop.duplicates or drop.mark_duplicates)
            self.cmb_by.setVisible(self._by_greatest())
            self.cmb_by.setEnabled(bool(names))
            note = self.keep_problem() or self._keep_tie()
            self.lbl_keep_note.setText(note)
            self.lbl_keep_note.setVisible(bool(note))
            self.btn_outliers.set_text(_and(drop.outliers) or "Elegir campos…", drop.outliers)
            self.odd.set(MARK if drop.mark_outliers else drop.drop_outliers)
            self.odd.setVisible(bool(drop.outliers))
            self.lbl_no_numbers.setVisible(bool(kinds) and not self._numeric and not drop.outliers)
            self.lbl_marks.setText("Se agrega" + ("n las columnas " if len(drop.marks) > 1 else " la columna ") + ", ".join(drop.marks)
                                   + ", con verdadero o falso. No se quita ninguna fila por eso.")
            self.lbl_marks.setVisible(bool(drop.marks))
        finally:
            self._syncing = False
        self._sync_buttons()

    def rules(self) -> tuple[filas.RowDrop, bool]:
        return self._drop, self.chk_clean.isChecked()

    def _by_greatest(self) -> bool:
        return (self._drop.duplicates or self._drop.mark_duplicates) and self._drop.keep == filas.GREATEST

    def keep_problem(self) -> str:
        """Por qué no hay ningún campo que pueda decidir cuál queda ('' si hay, o si no hace falta)."""
        if not self._kinds or not self._by_greatest() or self._drop.by or self._ranked:
            return ""
        return ("Ningún campo es numérico ni fecha, así que no se puede saber cuál es el mayor. Elegí la primera o la última, o convertí "
                "un campo en Valores y tildá «Usar los valores limpios».")

    def _keep_tie(self) -> str:
        """Aviso si el campo que decide también tiene que coincidir: las repetidas empatan siempre."""
        by = self._drop.by
        if not self._by_greatest() or not by or self._drop.keys and by not in self._drop.keys:
            return ""
        # Sin el nombre del campo, que está justo arriba: uno largo no se puede cortar y ensancharía el panel.
        return ("Este campo también tiene que coincidir, así que las repetidas siempre empatan y queda la primera del archivo. "
                + ("Para que decida, sacalo de los campos que coinciden." if self._drop.keys else "Para que decida, elegí «Algunos campos» y no lo incluyas."))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        ready = bool(self._kinds) and not self._busy
        self.side.scroll.widget().setEnabled(ready)
        self.btn_search.setEnabled(ready)
        self.btn_outliers.setEnabled(ready and bool(self._numeric or self._drop.outliers))
        self.btn_output.setEnabled(ready)
        removed = self._found is not None and self._drop.only_removes is not None and self._found.filtered - self._found.kept or 0
        self.btn_save.setText(f"Guardar {'la fila quitada' if removed == 1 else f'las {cqvd.format_number(removed)} quitadas'} aparte…" if removed
                              else "Guardar las quitadas aparte…")
        self.btn_save.setEnabled(ready and bool(removed))

    # -- cambios --------------------------------------------------------------

    def _change(self, **values: Any) -> None:
        if self._syncing:
            return
        self._drop = replace(self._drop, **values)
        self.changed.emit()

    def _on_whole(self, whole: bool) -> None:
        if whole:
            self._change(keys=())
        elif not self._pick_keys():
            self.whole.set(not self._drop.keys)

    def _pick_keys(self) -> bool:
        dialog = FieldsDialog(self, "Campos que se repiten", "Las filas que tienen lo mismo en todos estos campos se toman como repetidas.",
                              list(self._kinds), list(self._drop.keys))
        return self._ask_fields(dialog, "keys")

    def _pick_outliers(self) -> bool:
        dialog = FieldsDialog(self, "Campos con valores atípicos", "Se buscan los valores que se alejan mucho del resto en cada uno de estos campos. "
                              "No sirve para códigos ni números de documento.", self._numeric, list(self._drop.outliers), empty=True)
        return self._ask_fields(dialog, "outliers")

    def _ask_fields(self, dialog: FieldsDialog, what: str) -> bool:
        done = dialog.exec_() == QDialog.Accepted
        if done:
            self._change(**{what: tuple(dialog.chosen())}, **({"drop_outliers": False, "mark_outliers": False} if what == "outliers" and not dialog.chosen() else {}))
        dialog.deleteLater()
        return done

    def _on_keep(self) -> None:
        keep = self.cmb_keep.currentData()
        by = self.cmb_by.currentText() if keep == filas.GREATEST else self._drop.by
        if keep == filas.GREATEST and not by and self._ranked:
            dates = [n for n in self._ranked if self._kinds.get(n) == filtros.FECHA]
            by = (dates or self._ranked)[0]
        self._change(keep=keep, by=by)

    # -- resultado ------------------------------------------------------------

    def show_found(self, found: Optional[filas.Findings], status: str = "", state: str = "") -> None:
        """Lo encontrado con las reglas de ahora; None si falta buscar."""
        same, row = found is self._found and found is not None, self.current()
        self._found = found
        number = cqvd.format_number
        looked = found is not None
        self.card_in.set_value(number(found.filtered) if looked else "—")
        self.card_odd.set_value(number(found.outlier_rows) if looked and self._drop.outliers else "—")
        self.card_extra.set_value(number(found.extra) if looked else "—")
        self.card_left.set_value(number(found.kept) if looked else "—")
        self._lines = []
        if looked:
            self._lines += [("atipico", name) for name in found.outliers]
            self._lines += [("grupo", example) for example in found.examples]
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._lines))
        for r, line in enumerate(self._lines):
            self._fill_line(r, *line)
        self.table.blockSignals(False)
        self.table.fit()
        self.lbl_empty.setVisible(not self._lines)
        self.lbl_empty.setText("No hay filas repetidas." if looked else "Apretá Buscar para ver si hay filas repetidas. No se quita nada hasta que lo elijas.")
        note = ""
        if looked and found.different:
            n, shown = found.different, len(found.examples)
            note = (f"En {number(n)} de los {number(shown)} grupos que se ven, las filas repetidas tienen otro dato distinto: mirá cuál conviene que quede."
                    if shown > 1 else "Las filas repetidas tienen otro dato distinto: mirá cuál conviene que quede.")
        if looked and found.rejected:
            note = " ".join(filter(None, [f"Las reglas de Calidad ya dejan afuera {number(found.rejected)} fila{'' if found.rejected == 1 else 's'}.", note]))
        self.lbl_note.setText(note)
        self.lbl_note.setVisible(bool(note))
        if looked and not status and found.groups > len(found.examples):
            status = f"Se listan los primeros {number(len(found.examples))} de {number(found.groups)} grupos de filas repetidas."
        self.set_status(status, state)
        self._sync_buttons()
        self.select(row if same and row >= 0 else 0 if self._lines else -1)

    def _fill_line(self, r: int, kind: str, data: Any) -> None:
        number, found = cqvd.format_number, self._found
        if kind == "atipico":
            limits = found.limits.get(data)
            what = f"{data}: se espera entre {' y '.join(analisis.format_value(float(x)) for x in limits)}" if limits else (
                f"{data}: no se puede decidir, la mitad de las filas vale lo mismo")
            count = rest = found.outliers[data]
            reason, goes, marked = "Atípico", self._drop.drop_outliers, self._drop.mark_outliers
        else:
            keys = self._drop.keys
            values = [analisis.format_value(v, thousands=False).strip() or "vacío" for v in data.values]
            what = " · ".join(f"{k}: {v}" for k, v in zip(keys, values)) if len(keys) > 1 else values[0] if keys else " · ".join(values)
            count, rest, reason, goes, marked = data.size, data.size - 1, "Repetida", self._drop.duplicates, self._drop.mark_duplicates
        state = ("Se quitan" if goes else "Se marcan" if marked else "Se dejan") if rest else "Sin casos"
        for c, text in enumerate((reason, what, number(count), number(rest), state)):
            cell = QTableWidgetItem(text)
            cell.setTextAlignment((Qt.AlignRight if self.COLUMNS[c][2] else Qt.AlignLeft) | Qt.AlignVCenter)
            cell.setToolTip(text)
            self.table.setItem(r, c, cell)
        self.table.item(r, 4).setData(piezas.TONE_ROLE, piezas.ERROR if goes and rest else piezas.CAUTION if marked and rest else piezas.NEUTRAL)

    def shown_rows(self) -> tuple[list[int], list[str], list[str]]:
        """Filas para mostrar abajo: sus números, qué pasa con cada una y los campos que interesan."""
        row = self.current()
        if self._found is None or not 0 <= row < len(self._lines):
            return [], [], []
        kind, data = self._lines[row]
        if kind == "atipico":
            numbers = self._found.outlier_examples.get(data, [])
            return numbers, ["Se quita" if self._drop.drop_outliers else "Se marca" if self._drop.mark_outliers else "Se deja"] * len(numbers), [data]
        states = ["Queda" if n == data.kept else "Se quita" if self._drop.duplicates else "Se marca" if self._drop.mark_duplicates else "Repetida" for n in data.rows]
        by = [self._drop.by] if (self._drop.duplicates or self._drop.mark_duplicates) and self._drop.keep == filas.GREATEST else []
        return data.rows, states, [*self._drop.keys, *by]
