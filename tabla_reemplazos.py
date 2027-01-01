"""Ventana «Reemplazar valores»: una tabla con lo que dice un campo y lo que debe decir."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

import conversor_qvd as cqvd
import escritores
import limpieza
import tema
from ayudas_qt import ignore_wheel, resize_to_screen, set_hint_color

SAYS, ROWS, SHOULD, LIKE = range(4)
EMPTY = "(vacío)"  # lo que se escribe para dejar un valor sin dato


class TableDialog(QDialog):
    """`op`: la tabla ya elegida, o ''. Los valores llegan después, con `show_values`."""

    def __init__(self, parent: Optional[QWidget], field: str, op: str, folder: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Reemplazar valores · {field}")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self._field, self._folder = field, folder
        self._table, rest = limpieza.replacements(op) if op else ({}, None)
        self._found: dict[str, int] = {}
        self._similar: dict[str, str] = {}
        self._filling = False
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        intro = QLabel(f"Escribí en «Debe decir» el valor correcto. Lo que dejes en blanco no cambia; para dejarlo sin dato, escribí {EMPTY}.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        bar = QHBoxLayout()
        self.txt_find = QLineEdit()
        self.txt_find.setPlaceholderText("Buscar un valor…")
        self.txt_find.setAccessibleName("Buscar un valor")
        self.txt_find.setClearButtonEnabled(True)
        set_hint_color(self.txt_find)
        self.txt_find.textChanged.connect(lambda _t: self._filter())
        self.btn_similar = QPushButton("")
        self.btn_similar.setObjectName("AccentBtn")
        self.btn_similar.setToolTip("Son los que solo se distinguen por mayúsculas, tildes, espacios o signos. Revisalos: pueden ser valores distintos.")
        self.btn_similar.clicked.connect(self._accept_similar)
        bar.addWidget(self.txt_find, 1)
        bar.addWidget(self.btn_similar)
        lay.addLayout(bar)
        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName("Tabla de reemplazos")
        self.table.setHorizontalHeaderLabels(["Dice", "Filas", "Debe decir", "Parecido a"])
        self.table.horizontalHeaderItem(LIKE).setToolTip("Una sugerencia: no se aplica hasta que la aceptes. Doble clic la copia en «Debe decir».")
        self.table.horizontalHeaderItem(ROWS).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.AnyKeyPressed | QAbstractItemView.EditKeyPressed
                                   | QAbstractItemView.SelectedClicked)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.Stretch)
        head.setSectionResizeMode(ROWS, QHeaderView.Fixed)
        self.table.setColumnWidth(ROWS, 90)
        self.table.itemChanged.connect(self._on_edited)
        self.table.cellDoubleClicked.connect(self._take_similar)
        lay.addWidget(self.table, 1)
        self.lbl_info = QLabel("Leyendo los valores del campo…")
        self.lbl_info.setProperty("class", "Muted")
        self.lbl_info.setWordWrap(True)
        lay.addWidget(self.lbl_info)
        others = QHBoxLayout()
        label = QLabel("Los demás valores:")
        self.cmb_rest = QComboBox()
        ignore_wheel(self.cmb_rest)
        label.setBuddy(self.cmb_rest)
        for text, key in (("quedan como están", None), ("quedan vacíos", ""), ("se cambian por…", "otro")):
            self.cmb_rest.addItem(text, key)
        self.txt_rest = QLineEdit(rest or "Otros")
        self.txt_rest.setAccessibleName("Con qué cambiar los demás valores")
        self.cmb_rest.setCurrentIndex(0 if rest is None else 2 if rest else 1)
        self.cmb_rest.currentIndexChanged.connect(lambda _i: self._sync())
        self.txt_rest.textChanged.connect(lambda _t: self._sync())
        others.addWidget(label)
        others.addWidget(self.cmb_rest)
        others.addWidget(self.txt_rest, 1)
        others.addStretch(1)
        lay.addLayout(others)
        buttons = QHBoxLayout()
        self.btn_load, self.btn_save = QPushButton("Cargar tabla…"), QPushButton("Guardar tabla…")
        self.btn_load.setToolTip("Un CSV con dos columnas: lo que dice y lo que debe decir. Se suma a lo que ya está.")
        self.btn_save.setToolTip("Guarda la tabla en un CSV, para usarla en otro archivo.")
        self.btn_load.clicked.connect(self._load)
        self.btn_save.clicked.connect(self._save)
        cancel, self.btn_ok = QPushButton("Cancelar"), QPushButton("Aplicar")
        self.btn_ok.setObjectName("PrimaryBtn")
        cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self.accept)
        for button in (self.btn_load, self.btn_save, cancel, self.btn_ok):
            button.setAutoDefault(False)
        buttons.addWidget(self.btn_load)
        buttons.addWidget(self.btn_save)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.btn_ok)
        lay.addLayout(buttons)
        resize_to_screen(self, 760, 560)
        self._fill()

    # -- valores --------------------------------------------------------------

    def show_values(self, found: list[tuple[str, int]], distinct: int) -> None:
        """Los valores más frecuentes del campo, con cuántas filas tiene cada uno, y cuántos hay en total."""
        number = cqvd.format_number
        self._found = dict(found)
        self._similar = limpieza.similar(self._found)
        self._fill()
        self.lbl_info.setText(
            f"{number(distinct)} {'valor distinto' if distinct == 1 else 'valores distintos'}, de más a menos frecuente." if len(found) == distinct
            else f"Se ven los {number(len(found))} más frecuentes, de {number(distinct)} valores distintos. Los demás se pueden cambiar cargando una tabla.")

    def show_error(self, text: str) -> None:
        self.lbl_info.setText(f"No se pudieron leer los valores: {text}")

    def _fill(self) -> None:
        self._filling = True
        names = [*self._found, *(v for v in self._table if v not in self._found)]
        self.table.setRowCount(len(names))
        for r, name in enumerate(names):
            count = self._found.get(name)
            texts = (name, cqvd.format_number(count) if count is not None else "—", self._shown(name), self._similar.get(name, ""))
            for c, text in enumerate(texts):
                cell = QTableWidgetItem(text)
                if c != SHOULD:
                    cell.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
                if c == ROWS:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == LIKE:
                    cell.setForeground(QColor(tema.MUTED))
                if c in (SAYS, LIKE):
                    cell.setToolTip(text)
                self.table.setItem(r, c, cell)
        self._filling = False
        self._filter()
        self._sync()

    def _shown(self, name: str) -> str:
        return (self._table[name] or EMPTY) if name in self._table else ""

    def _filter(self) -> None:
        wanted = self.txt_find.text().casefold()
        for r in range(self.table.rowCount()):
            self.table.setRowHidden(r, bool(wanted) and not any(wanted in self.table.item(r, c).text().casefold() for c in (SAYS, SHOULD)))

    def _put(self, name: str, text: str) -> None:
        if not text or text == name:
            self._table.pop(name, None)
        else:
            self._table[name] = "" if text.strip().casefold() == EMPTY else text

    def _on_edited(self, cell: QTableWidgetItem) -> None:
        if not self._filling and cell.column() == SHOULD:
            self._put(self.table.item(cell.row(), SAYS).text(), cell.text())
            self._sync()

    def _take_similar(self, row: int, column: int) -> None:
        if column == LIKE and self.table.item(row, LIKE).text():
            self.table.item(row, SHOULD).setText(self.table.item(row, LIKE).text())

    def _pending(self) -> dict[str, str]:
        return {v: best for v, best in self._similar.items() if v not in self._table}

    def _accept_similar(self) -> None:
        self._table.update(self._pending())
        self._fill()

    def _sync(self) -> None:
        n = len(self._pending())
        self.btn_similar.setText(f"Aceptar {'el parecido' if n == 1 else f'los {n} parecidos'}")
        self.btn_similar.setVisible(bool(n))
        self.txt_rest.setVisible(self.cmb_rest.currentData() == "otro")
        self.btn_save.setEnabled(bool(self._table))
        self.btn_ok.setEnabled(bool(self.operation()))

    def operation(self) -> str:
        """La operación para el campo, o '' si no hay nada para cambiar."""
        rest: Any = self.cmb_rest.currentData()
        if rest == "otro":
            rest = self.txt_rest.text()
            if not rest.strip():
                return ""
        return limpieza.replacing(self._table, rest) if self._table or rest is not None else ""

    # -- archivos -------------------------------------------------------------

    def _load(self) -> None:
        path, _kind = QFileDialog.getOpenFileName(self, "Cargar tabla de reemplazos", self._folder, "CSV (*.csv);;Todos los archivos (*)")
        if path:
            self.load_file(Path(path))

    def load_file(self, path: Path) -> None:
        try:
            table = limpieza.read_table(path)
        except ValueError as exc:
            QMessageBox.warning(self, "Cargar tabla", str(exc))
            return
        for name, text in table.items():
            self._put(name, text or EMPTY)
        self._fill()
        used = sum(name in self._found for name in table)
        self.lbl_info.setText(f"{path.name}: {cqvd.format_number(len(table))} reemplazos, {cqvd.format_number(used)} de valores que están a la vista.")

    def _save(self) -> None:
        path, _kind = QFileDialog.getSaveFileName(self, "Guardar tabla de reemplazos", str(Path(self._folder) / f"{self._field}_reemplazos.csv"), "CSV (*.csv)")
        if path:
            self.save_file(Path(path))

    def save_file(self, path: Path) -> None:
        try:
            with escritores.saving(path, newline="") as fp:
                fp.write("\ufeff")  # para que Excel muestre bien las tildes
                writer = csv.writer(fp, delimiter=";", lineterminator="\r\n")
                writer.writerow(limpieza.TABLE_HEAD)
                writer.writerows(self._table.items())
        except OSError as exc:
            QMessageBox.warning(self, "Guardar tabla", cqvd.describe_error(exc))
