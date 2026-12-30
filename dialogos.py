"""Cómo sale un campo: su nombre, editable en la tabla, y la ventana que además elige entre número y texto."""

from __future__ import annotations

from typing import Callable, Optional

from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyledItemDelegate,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

import conversor_qvd as cqvd
from ayudas_qt import ignore_wheel, set_hint_color

DUAL_LABELS = {
    "texto": "El texto, como se ve en QlikView",
    "numero": "El número",
    "ambos": f"Los dos: el texto y otra columna terminada en {cqvd.NUMBER_SUFFIX}",
}


class NameDelegate(QStyledItemDelegate):
    """Edita el nombre de salida de un campo en su celda.

    `check(fila, nombre)` devuelve qué está mal ('' si se puede). Mientras haya un error, Entrar no cierra la edición;
    si se sale de la celda de otra forma, queda el nombre anterior. `save(fila, nombre)` guarda el nombre.
    """

    def __init__(self, parent: QWidget, check: Callable[[int, str], str], save: Callable[[int, str], None]) -> None:
        super().__init__(parent)
        self._check, self._save = check, save

    def createEditor(self, parent, _option, index) -> QLineEdit:
        editor = QLineEdit(parent)
        editor.setAccessibleName("Nombre en la salida")
        editor.setPlaceholderText("Nombre original")
        set_hint_color(editor)
        editor.textChanged.connect(lambda text, row=index.row(): self._validate(editor, row, text))
        return editor

    def _validate(self, editor: QLineEdit, row: int, text: str) -> None:
        problem = self._check(row, text)
        editor.setProperty("invalido", bool(problem))
        editor.setAccessibleDescription(problem)
        editor.style().unpolish(editor)
        editor.style().polish(editor)
        QToolTip.showText(editor.mapToGlobal(QPoint(0, editor.height())) if problem else QPoint(), problem, editor)

    def eventFilter(self, editor, event) -> bool:
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Backtab):
            problem = editor.accessibleDescription()
            if problem:
                QToolTip.showText(editor.mapToGlobal(QPoint(0, editor.height())), problem, editor)
                return True
        return super().eventFilter(editor, event)

    def setEditorData(self, editor, index) -> None:
        editor.setText(index.data())

    def setModelData(self, editor, _model, index) -> None:
        if not self._check(index.row(), editor.text()):
            self._save(index.row(), editor.text())


class FieldDialog(QDialog):
    """`check` recibe el nombre y el modo elegidos, y devuelve qué está mal ('' si se puede)."""

    def __init__(self, parent: Optional[QWidget], field: str, new_name: str, dual: Optional[str], check) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Campo {field}")
        self.setMinimumWidth(460)
        self._field, self._check = field, check
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 14)
        lay.setSpacing(8)

        lbl_name = QLabel("Nombre en la salida:")
        self.txt_name = QLineEdit(new_name)
        self.txt_name.setPlaceholderText(field)
        set_hint_color(self.txt_name)
        self.txt_name.setAccessibleName("Nombre en la salida")
        lbl_name.setBuddy(self.txt_name)
        lay.addWidget(lbl_name)
        lay.addWidget(self.txt_name)

        self.cmb_dual: Optional[QComboBox] = None
        if dual is not None:
            lbl_dual = QLabel("Este campo guarda, en cada valor, un número y un texto. Exportar:")
            lbl_dual.setWordWrap(True)
            self.cmb_dual = QComboBox()
            ignore_wheel(self.cmb_dual)
            self.cmb_dual.setAccessibleName("Qué exportar: número, texto o ambos")
            lbl_dual.setBuddy(self.cmb_dual)
            for mode in cqvd.DUAL_MODES:
                self.cmb_dual.addItem(DUAL_LABELS[mode], mode)
            self.cmb_dual.setCurrentIndex(cqvd.DUAL_MODES.index(dual))
            self.cmb_dual.currentIndexChanged.connect(self._validate)
            lay.addSpacing(6)
            lay.addWidget(lbl_dual)
            lay.addWidget(self.cmb_dual)

        self.lbl_error = QLabel("")
        self.lbl_error.setObjectName("FieldError")
        self.lbl_error.setTextFormat(Qt.PlainText)
        self.lbl_error.setWordWrap(True)
        lay.addWidget(self.lbl_error)
        buttons = QHBoxLayout()
        btn_reset = QPushButton("Restablecer")
        btn_reset.setObjectName("GhostBtn")
        btn_reset.setToolTip("Vuelve al nombre original y al texto.")
        btn_reset.clicked.connect(self._reset)
        btn_cancel = QPushButton("Cancelar")
        btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("Aceptar")
        self.btn_ok.setObjectName("AccentBtn")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        for b in (btn_reset, btn_cancel):
            b.setAutoDefault(False)
        buttons.addWidget(btn_reset)
        buttons.addStretch(1)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(self.btn_ok)
        lay.addLayout(buttons)
        self.txt_name.textChanged.connect(self._validate)
        self.txt_name.selectAll()
        self._validate()

    def name(self) -> str:
        return self.txt_name.text().strip() or self._field

    def dual(self) -> str:
        return self.cmb_dual.currentData() if self.cmb_dual is not None else "texto"

    def _reset(self) -> None:
        self.txt_name.setText(self._field)
        if self.cmb_dual is not None:
            self.cmb_dual.setCurrentIndex(0)

    def _validate(self) -> None:
        problem = self._check(self.name(), self.dual())
        self.lbl_error.setText(problem)
        self.btn_ok.setEnabled(not problem)
