"""Solapa Limpieza de «Preparar salida»: qué se le hace a cada campo de texto y cómo queda, antes de convertir."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import analisis
import conversor_qvd as cqvd
import iconos
import limpieza
import tema
from ayudas_qt import ElidedLabel, ignore_wheel

COLUMNS = (
    ("Campo", "Campos de texto del archivo. Los números y las fechas no hace falta limpiarlos."),
    ("Ejemplo", "Un valor original. «·» es un espacio de más; «¶», un salto de línea."),
    ("Sugerencia", "Según una muestra de los valores. No se aplica sola."),
    ("Limpiezas", "Lo que se le va a hacer."),
    ("Queda así", "El mismo valor, limpio."),
)
EXAMPLES = 8  # valores que se muestran antes y después

Samples = dict[str, tuple[list[str], bool]]


@dataclass(frozen=True)
class CleanRow:
    name: str
    ops: tuple[str, ...]
    exported: bool  # si también sale el campo original
    blocker: str = ""


def visible(text: Any, limit: int = 60) -> str:
    """Un valor en un renglón, con los espacios que sobran y los saltos a la vista."""
    if text is None:
        return "vacío"
    if not isinstance(text, str):
        return analisis.format_value(text, thousands=False)
    text = text[: limit * 3]
    text = re.sub(r"^ +| +$|  +", lambda m: "·" * len(m[0]), text.replace("\r\n", "\n"))
    text = text.replace("\n", "¶").replace("\r", "¶").replace("\t", "»").replace("\u00a0", "·")
    text = re.sub(r"[\x00-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u2060\ufeff]", "¤", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


class CleanPanel(QSplitter):
    """`edited`: operaciones nuevas de uno o varios campos. `original_toggled`: si se exporta el campo sin limpiar."""

    edited = pyqtSignal(dict)
    original_toggled = pyqtSignal(list, bool)

    def __init__(self) -> None:
        super().__init__(Qt.Horizontal)
        self.setObjectName("CleanPanel")
        self.setHandleWidth(8)
        self.setChildrenCollapsible(False)
        self._key: Any = None
        self._rows: list[CleanRow] = []
        self._samples: Optional[Samples] = None
        self._suggestions: dict[str, limpieza.Suggestion] = {}
        self._syncing = False

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setObjectName("tbl_clean")
        self.table.setAccessibleName("Campos de texto y sus limpiezas")
        self.table.setHorizontalHeaderLabels([name for name, _tip in COLUMNS])
        for c, (_name, tip) in enumerate(COLUMNS):
            head = self.table.horizontalHeaderItem(c)
            head.setToolTip(tip)
            head.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setTabKeyNavigation(False)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setMinimumWidth(200)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().moveSection(4, 2)  # el valor limpio, al lado del original
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._show_chosen)
        self.lbl_empty = QLabel("")
        self.lbl_empty.setObjectName("EmptyMsg")
        self.lbl_empty.setWordWrap(True)
        QVBoxLayout(self.table.viewport()).addWidget(self.lbl_empty, 0, Qt.AlignTop)
        self.addWidget(self.table)
        self.addWidget(self._build_card())
        self.setStretchFactor(0, 1)
        self.setSizes([630, 300])
        self.load(None, [], None)

    def _build_card(self) -> QFrame:
        card = QFrame()
        card.setProperty("class", "Card")
        card.setMinimumWidth(250)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 8, 8)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        picture = QLabel()
        picture.setPixmap(iconos.pixmap("limpieza", tema.ACTION, 20, self.devicePixelRatioF()))
        self.lbl_name = ElidedLabel("")
        self.lbl_name.setProperty("class", "CardTitle")
        head.addWidget(picture)
        head.addWidget(self.lbl_name, 1)
        lay.addLayout(head)

        page = QWidget()
        page.setObjectName("ChartPage")
        p_lay = QVBoxLayout(page)
        p_lay.setContentsMargins(0, 0, 6, 0)
        p_lay.setSpacing(6)
        self.checks: dict[str, QCheckBox] = {}
        self.combos: dict[str, QComboBox] = {}

        def combo(group: str, title: str, first: str) -> None:
            label = QLabel(title)
            box = QComboBox()
            ignore_wheel(box)
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(16)
            box.setAccessibleName(title.rstrip(":"))
            label.setBuddy(box)
            box.addItem(first, "")
            for op in limpieza.OPERATIONS:
                if op.group == group:
                    box.addItem(op.name, op.key)
                    box.setItemData(box.count() - 1, op.tip, Qt.ToolTipRole)
            box.activated.connect(lambda _i, g=group: self._choose_group(g))
            self.combos[group] = box
            p_lay.addWidget(label)
            p_lay.addWidget(box)

        combo("tipo", "Convertir a:", "Texto, como está")
        for op in limpieza.OPERATIONS:
            if not op.group:
                check = QCheckBox(op.name)
                check.setToolTip(op.tip)
                check.clicked.connect(lambda _on, key=op.key: self._toggle(key))
                self.checks[op.key] = check
                p_lay.addWidget(check)
        combo("letras", "Mayúsculas y minúsculas:", "Sin cambios")
        self.chk_original = QCheckBox("Exportar también el campo original")
        self.chk_original.setToolTip("Destildado, sale solo la columna _LIMPIO.")
        self.chk_original.clicked.connect(self._toggle_original)
        p_lay.addWidget(self.chk_original)
        self.lbl_effect = QLabel("")
        self.lbl_effect.setProperty("class", "Muted")
        self.lbl_effect.setWordWrap(True)
        p_lay.addWidget(self.lbl_effect)
        self.examples = QTableWidget(0, 2)
        self.examples.setObjectName("tbl_clean_examples")
        self.examples.setAccessibleName("Ejemplos antes y después de limpiar")
        self.examples.setHorizontalHeaderLabels(["Antes", "Después"])
        self.examples.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.examples.setSelectionMode(QAbstractItemView.NoSelection)
        self.examples.setFocusPolicy(Qt.NoFocus)
        self.examples.setWordWrap(False)
        self.examples.verticalHeader().setVisible(False)
        self.examples.verticalHeader().setDefaultSectionSize(24)
        self.examples.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.examples.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        p_lay.addWidget(self.examples)
        p_lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setObjectName("ChartScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.NoFocus)
        scroll.setWidget(page)
        self.page = page
        lay.addWidget(scroll, 1)
        return card

    # -- datos ----------------------------------------------------------------

    def load(self, key: Any, rows: list[CleanRow], samples: Optional[Samples], message: str = "") -> None:
        """Muestra los campos de un archivo. Si ya los mostraba, conserva lo elegido y solo actualiza lo que cambió."""
        same = key == self._key and [r.name for r in rows] == [r.name for r in self._rows]
        old, had_samples = {r.name: r for r in self._rows}, self._samples
        self._key, self._rows, self._samples = key, rows, samples
        if samples is not had_samples:
            self._suggestions = {name: limpieza.suggest(texts, html) for name, (texts, html) in (samples or {}).items()}
        self._syncing = True
        try:
            if not same:
                self.table.clearSelection()
                self.table.setRowCount(len(rows))
                for r in range(len(rows)):
                    for c in range(len(COLUMNS)):
                        self.table.setItem(r, c, QTableWidgetItem())
            for r, row in enumerate(rows):
                if not same or samples is not had_samples or old.get(row.name) != row:
                    self._fill_row(r, row)
            if not same or samples is not had_samples:
                self.table.resizeColumnsToContents()
                for c, (least, most) in enumerate(((80, 160), (90, 130), (90, 150), (0, None), (130, 130))):
                    if most is not None:
                        self.table.setColumnWidth(c, max(least, min(self.table.columnWidth(c) + 8, most)))
        finally:
            self._syncing = False
        self.lbl_empty.setText(message)
        self.lbl_empty.setVisible(bool(message))
        if rows and not self.table.selectedItems():
            self.table.selectRow(0)
        self._show_chosen()

    def _fill_row(self, r: int, row: CleanRow) -> None:
        texts, _html = (self._samples or {}).get(row.name, ([], False))
        cleaned = limpieza.clean_batch(texts, row.ops) if row.ops else []
        # El ejemplo es, si se puede, un valor que cambia; si no se limpia, uno que la sugerencia cambiaría.
        tried = cleaned or limpieza.clean_batch(texts, self._suggestions.get(row.name, limpieza.Suggestion()).ops)
        at = next((i for i, (a, b) in enumerate(zip(texts, tried)) if a != b and b is not None), 0)
        suggestion = self._suggestions.get(row.name, limpieza.Suggestion())
        pending = [op for op in suggestion.ops if op not in row.ops]
        values = (
            row.name,
            visible(texts[at]) if texts else "",
            limpieza.describe(pending) if pending and not row.blocker else "",
            limpieza.describe(row.ops) if row.ops else (f"({row.blocker})" if row.blocker else "—"),
            visible(cleaned[at]) if cleaned else "",
        )
        tips = (
            row.name, visible(texts[at], 400) if texts else "",
            f"{values[2]}: {'; '.join(suggestion.reasons)}." if values[2] else "",
            values[3], visible(cleaned[at], 400) if cleaned else "",
        )
        for c, (text, tip) in enumerate(zip(values, tips)):
            cell = self.table.item(r, c)
            cell.setText(text)
            cell.setToolTip(tip)
            cell.setForeground(QColor(
                tema.ACTION_DARK if c == 3 and row.ops else tema.CAUTION if c == 2 else tema.TEXT if c in (0, 4) else tema.MUTED
            ))
            font = self.table.font()
            font.setBold(c == 0 or (c == 3 and bool(row.ops)))
            cell.setFont(font)

    def filter_fields(self, query: str) -> None:
        for r, row in enumerate(self._rows):
            self.table.setRowHidden(r, query not in row.name.lower())
        self._show_chosen()  # un campo que quedó oculto deja de estar elegido

    def suggested(self) -> dict[str, tuple[str, ...]]:
        """Los campos con algo sugerido que todavía no tienen, y cómo quedarían. Lo que ya se eligió manda."""
        out = {}
        for row in self._rows:
            ops = self._suggestions.get(row.name, limpieza.Suggestion()).ops
            groups = {limpieza.BY_KEY[op].group for op in row.ops} - {""}
            extra = [op for op in ops if op not in row.ops and limpieza.BY_KEY[op].group not in groups]
            if extra and not row.blocker:
                out[row.name] = limpieza.normalize([*row.ops, *extra])
        return out

    # -- campo elegido --------------------------------------------------------

    def chosen(self) -> list[CleanRow]:
        rows = sorted({i.row() for i in self.table.selectedIndexes() if not self.table.isRowHidden(i.row())})
        return [self._rows[r] for r in rows if r < len(self._rows) and not self._rows[r].blocker]

    def _show_chosen(self) -> None:
        if self._syncing:
            return
        rows = self.chosen()
        self.page.setEnabled(bool(rows))
        self.lbl_name.setText(
            rows[0].name if len(rows) == 1 else f"{len(rows)} campos elegidos" if rows else "Limpiezas"
        )
        for key, check in self.checks.items():
            have = sum(key in row.ops for row in rows)
            check.setTristate(0 < have < len(rows))
            check.setCheckState(Qt.Unchecked if not have else Qt.Checked if have == len(rows) else Qt.PartiallyChecked)
        for group, box in self.combos.items():
            found = {next((op for op in row.ops if limpieza.BY_KEY[op].group == group), "") for row in rows} or {""}
            box.setCurrentIndex(box.findData(found.pop()) if len(found) == 1 else -1)
        exported = sum(row.exported for row in rows)
        self.chk_original.setTristate(0 < exported < len(rows))
        self.chk_original.setCheckState(
            Qt.Unchecked if not exported else Qt.Checked if exported == len(rows) else Qt.PartiallyChecked
        )
        self._show_effect(rows)

    def _show_effect(self, rows: list[CleanRow]) -> None:
        pairs, failed, changed, seen = [], 0, 0, 0
        for row in rows:
            texts, _html = (self._samples or {}).get(row.name, ([], False))
            seen += len(texts)
            for raw, cleaned in zip(texts, limpieza.clean_batch(texts, row.ops)) if row.ops else ():
                lost = limpieza.not_converted(raw, cleaned, row.ops)
                failed += lost
                changed += raw != cleaned
                if raw != cleaned:
                    pairs.append((not lost, raw, cleaned))
        # Primero lo que se pierde: es lo que hay que mirar antes de convertir.
        pairs = sorted(pairs, key=lambda p: p[0])[:EXAMPLES] if failed else pairs[:EXAMPLES]
        number = cqvd.format_number
        if not rows or not any(row.ops for row in rows):
            text = "Elegí una limpieza para ver cómo quedan los valores. El campo original no cambia." if rows else ""
        else:
            text = f"En una muestra de {number(seen)} valores distintos, cambian {number(changed)}."
            if failed:
                text += (
                    " 1 no se puede convertir y queda vacío." if failed == 1
                    else f" {number(failed)} no se pueden convertir y quedan vacíos."
                )
        self.lbl_effect.setText(text)
        self.lbl_effect.setProperty("estado", "aviso" if failed else "")
        self.lbl_effect.style().unpolish(self.lbl_effect)
        self.lbl_effect.style().polish(self.lbl_effect)
        self.examples.setVisible(bool(pairs))
        self.examples.setRowCount(len(pairs))
        for r, (_ok, raw, cleaned) in enumerate(pairs):
            for c, value in enumerate((raw, cleaned)):
                cell = QTableWidgetItem(visible(value))
                cell.setToolTip(visible(value, 400))
                if value is None:
                    cell.setForeground(QColor(tema.CAUTION if not _ok else tema.MUTED))
                self.examples.setItem(r, c, cell)
        head = self.examples.horizontalHeader().sizeHint().height()
        self.examples.setFixedHeight(head + 24 * len(pairs) + 2 * self.examples.frameWidth() + 2)

    # -- cambios --------------------------------------------------------------

    def _toggle(self, key: str) -> None:
        rows = self.chosen()
        on = not all(key in row.ops for row in rows)  # con algunos sí y otros no, primero se tildan todos
        self.edited.emit({
            row.name: limpieza.normalize([*row.ops, key]) if on else tuple(op for op in row.ops if op != key) for row in rows
        })

    def _choose_group(self, group: str) -> None:
        key = self.combos[group].currentData()
        self.edited.emit({
            row.name: limpieza.normalize(
                [op for op in row.ops if limpieza.BY_KEY[op].group != group] + ([key] if key else [])
            ) for row in self.chosen()
        })

    def _toggle_original(self) -> None:
        rows = self.chosen()
        self.original_toggled.emit([row.name for row in rows], not all(row.exported for row in rows))
