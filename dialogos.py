"""Ventana para cambiar cómo sale un campo: su nombre y, si guarda número y texto, cuál se exporta."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

import conversor_qvd as cqvd

DUAL_LABELS = {
    "texto": "El texto, como se ve en QlikView",
    "numero": "El número",
    "ambos": f"Los dos: el texto y otra columna terminada en {cqvd.NUMBER_SUFFIX}",
}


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
        self.txt_name.setAccessibleName("Nombre en la salida")
        lbl_name.setBuddy(self.txt_name)
        lay.addWidget(lbl_name)
        lay.addWidget(self.txt_name)

        self.cmb_dual: Optional[QComboBox] = None
        if dual is not None:
            lbl_dual = QLabel("Este campo guarda, en cada valor, un número y un texto. Exportar:")
            lbl_dual.setWordWrap(True)
            self.cmb_dual = QComboBox()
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
