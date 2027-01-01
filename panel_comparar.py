"""Comparar dos versiones de un archivo: qué filas son nuevas, cuáles se eliminaron y qué valores cambiaron."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt5.QtCore import QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QAbstractItemView, QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QRadioButton, QSplitter, QStyle,
    QStyleOptionComboBox, QStylePainter, QVBoxLayout, QWidget,
)

import comparador
import consultas
import conversor_qvd as cqvd
import piezas
import tema
from ayudas_qt import font, ignore_wheel, resize_to_screen, set_hint_color
from comparador import CHANGED, EQUAL, NEW, REMOVED
from panel_consulta import QueryWorker

NEED_TWO = "Agregá a la lista las dos versiones del archivo para compararlas: por ejemplo, la del mes pasado y la de este mes."


class CompareWorker(QueryWorker):
    """Compara o exporta las diferencias en segundo plano."""


class FieldsDialog(QDialog):
    """Elegir campos de una lista, con buscador."""

    def __init__(self, parent: Optional[QWidget], title: str, text: str, names: list[str], checked: list[str], likely: list[str] = (),
                 empty: bool = False) -> None:
        """`empty`: si se puede aceptar sin elegir ninguno."""
        super().__init__(parent)
        self._empty = empty
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        label = QLabel(text)
        label.setWordWrap(True)
        lay.addWidget(label)
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("Buscar campo…")
        self.txt_search.setAccessibleName("Buscar campo")
        self.txt_search.setClearButtonEnabled(True)
        set_hint_color(self.txt_search)
        lay.addWidget(self.txt_search)
        self.list = QListWidget()
        self.list.setAccessibleName(title)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        for name in names:
            item = QListWidgetItem(f"{name}  ·  no se repite" if name in likely else name)
            item.setData(Qt.UserRole, name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if name in checked else Qt.Unchecked)
            self.list.addItem(item)
        lay.addWidget(self.list, 1)
        buttons = QDialogButtonBox()
        self.btn_all = buttons.addButton("Ninguno", QDialogButtonBox.ResetRole)
        self.btn_ok = buttons.addButton("Aceptar", QDialogButtonBox.AcceptRole)
        self.btn_ok.setObjectName("PrimaryBtn")
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.btn_all.clicked.connect(self._toggle_all)
        self.list.itemChanged.connect(lambda _i: self._sync())
        self.txt_search.textChanged.connect(self._search)
        resize_to_screen(self, 420, 480)
        self._sync()

    def _items(self) -> list[QListWidgetItem]:
        return [self.list.item(i) for i in range(self.list.count())]

    def chosen(self) -> list[str]:
        return [i.data(Qt.UserRole) for i in self._items() if i.checkState() == Qt.Checked]

    def _toggle_all(self) -> None:
        state = Qt.Unchecked if self.chosen() else Qt.Checked
        for item in self._items():
            item.setCheckState(state)

    def _sync(self) -> None:
        self.btn_ok.setEnabled(self._empty or bool(self.chosen()))
        self.btn_all.setText("Ninguno" if self.chosen() else "Todos")

    def _search(self, text: str) -> None:
        for item in self._items():
            item.setHidden(text.casefold() not in item.data(Qt.UserRole).casefold())


class ExportDialog(QDialog):
    """Cómo guardar las diferencias."""

    def __init__(self, parent: Optional[QWidget]) -> None:
        super().__init__(parent)
        self.setWindowTitle("Exportar diferencias")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        self.rb_list = QRadioButton("Un renglón por cada valor que cambió")
        self.rb_rows = QRadioButton("Un renglón por fila, con cada campo antes y después")
        self.rb_list.setChecked(True)
        for button, text in (
            (self.rb_list, "Como se ve en la pantalla: clave, campo, antes y después. De las filas nuevas y eliminadas va solo la clave."),
            (self.rb_rows, "Más ancho, pero con todos los datos: también los de las filas nuevas y eliminadas."),
        ):
            hint = QLabel(text)
            hint.setProperty("class", "Muted")
            hint.setWordWrap(True)
            hint.setIndent(24)
            button.setAccessibleDescription(text)
            lay.addWidget(button)
            lay.addWidget(hint)
        buttons = QDialogButtonBox()
        ok = buttons.addButton("Elegir dónde guardar…", QDialogButtonBox.AcceptRole)
        ok.setObjectName("PrimaryBtn")
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addSpacing(6)
        lay.addWidget(buttons)
        self.setMinimumWidth(460)


class FileCombo(QComboBox):
    """Lista de archivos. Un nombre que no entra termina en «…»: cortado, la cantidad de filas parecería otra."""

    def paintEvent(self, _event) -> None:
        painter, option = QStylePainter(self), QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.CC_ComboBox, option)
        room = self.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, self).width() - 4
        option.currentText = option.fontMetrics.elidedText(option.currentText, Qt.ElideRight, room)
        painter.drawControl(QStyle.CE_ComboBoxLabel, option)


class FieldBar(QPushButton):
    """Un campo y cuántas filas cambiaron, con una barra proporcional. Elegido, deja solo sus cambios."""

    def __init__(self, name: str, count: int, share: float) -> None:
        super().__init__()
        self.name, self._share = name, share
        rows = "fila" if count == 1 else "filas"
        self._right = f"{cqvd.format_number(count)} {rows}"
        self.setObjectName("FieldBar")
        self.setCheckable(True)
        self.setMinimumHeight(40)
        self.setToolTip(f"Muestra solo los cambios de {name}. Otro clic muestra todos.")
        self.setAccessibleName(f"{name}: {self._right} con cambios")

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        box = self.rect().adjusted(8, 5, -8, -12)
        painter.setPen(QColor(tema.TEXT if self.isEnabled() else tema.DISABLED_TEXT))
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(self._right)
        painter.drawText(box, Qt.AlignRight | Qt.AlignVCenter, self._right)
        painter.drawText(box.adjusted(0, 0, -width - 8, 0), Qt.AlignLeft | Qt.AlignVCenter,
                         metrics.elidedText(self.name, Qt.ElideRight, max(20, box.width() - width - 8)))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(tema.ACTION if self.isEnabled() else tema.DISABLED_TEXT))
        painter.drawRoundedRect(QRectF(8, self.height() - 10, max(4.0, (self.width() - 16) * self._share), 5), 2, 2)


class ComparePanel(QWidget):
    """`compare_requested` y `export_requested` avisan lo que pidió la persona."""

    compare_requested = pyqtSignal()
    export_requested = pyqtSignal()
    LOWEST = 300

    def __init__(self, fill: Callable[[Any, list[tuple[str, list[Any]]]], None]) -> None:
        """`fill(tabla, columnas)` muestra los datos con el formato del resto de la aplicación."""
        super().__init__()
        self.setObjectName("FilterPanel")
        self._fill = fill
        self._tables: list[consultas.Table] = []
        self._shape: Optional[comparador.Structure] = None
        self._key: list[str] = []
        self._skipped: set[str] = set()  # campos que no se comparan
        self._picked = False  # la persona ya eligió las versiones
        self._busy = False
        self.result: Optional[comparador.Comparison] = None
        self._compared: tuple = ()  # lo elegido al comparar
        self._message = ("", "")
        self._shown, self._field = CHANGED, ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        self.cmb_old, self.cmb_new = FileCombo(), FileCombo()
        self.btn_key, self.btn_fields = QPushButton(), QPushButton()
        self.btn_compare = QPushButton("Comparar")
        self.btn_compare.setObjectName("PrimaryBtn")
        for column, (text, widget, tip) in enumerate((
            ("Versión anterior", self.cmb_old, "El archivo como estaba antes."),
            ("Versión nueva", self.cmb_new, "El archivo como está ahora."),
            ("Clave", self.btn_key, "El campo, o los campos, que identifican a cada fila: por ejemplo, el número de una venta."),
            ("Qué comparar", self.btn_fields, "Destildá los campos que no te interesa comparar, como la fecha de proceso."),
        )):
            label = QLabel(text)
            label.setProperty("class", "Muted")
            label.setBuddy(widget)
            widget.setToolTip(tip)
            widget.setAccessibleName(text)
            grid.addWidget(label, 0, column)
            grid.addWidget(widget, 1, column)
            grid.setColumnStretch(column, 9 if column < 2 else 5 if column == 2 else 4)
        for combo in (self.cmb_old, self.cmb_new):
            ignore_wheel(combo)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(12)
            combo.activated.connect(lambda _i: self._on_versions())
        for button in (self.btn_key, self.btn_fields):
            button.setObjectName("AccentBtn")
            button.setMinimumWidth(96)
        self.btn_key.clicked.connect(self._pick_key)
        self.btn_fields.clicked.connect(self._pick_fields)
        self.btn_compare.clicked.connect(self.compare_requested)
        grid.addWidget(self.btn_compare, 1, 4)
        lay.addLayout(grid)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("lbl_filter_status")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)

        self.cards_box = QWidget()
        self.cards_box.setObjectName("FilterPanel")
        row = QHBoxLayout(self.cards_box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.cards: dict[str, piezas.IndicatorCard] = {}
        for key, title, icon, tone, tip in (
            (NEW, "Nuevas", "archivo_nuevo", piezas.OK, "Filas que están solo en la versión nueva."),
            (REMOVED, "Eliminadas", "fuera", piezas.ERROR, "Filas que están solo en la versión anterior."),
            (CHANGED, "Cambiadas", "convertir", piezas.CAUTION, "Filas que están en las dos versiones, con algún valor distinto."),
            (EQUAL, "Iguales", "verificado", piezas.NEUTRAL, "Filas que están en las dos versiones, sin ningún cambio."),
        ):
            card = piezas.IndicatorCard(title, icon, tone, tip, clickable=key != EQUAL)
            card.clicked.connect(lambda _on, k=key: self.show_only(k))
            self.cards[key] = card
            row.addWidget(card, 1)
        lay.addWidget(self.cards_box)

        self.rows_view = piezas.RowsView("", "Diferencias")
        self.rows_view.button.hide()
        self.rows_view.table.horizontalHeader().setMinimumSectionSize(84)
        self.side = piezas.SideCard("Campos que cambiaron", "grafico")
        self.bars_box = QVBoxLayout()
        self.bars_box.setSpacing(2)
        self.bars = QButtonGroup(self)
        self.bars.setExclusive(False)
        self.lbl_bars = QLabel("")
        self.lbl_bars.setProperty("class", "Muted")
        self.lbl_bars.setWordWrap(True)
        self.side.body.addLayout(self.bars_box)
        self.side.body.addWidget(self.lbl_bars)
        self.side.add_section("Estructura", "lista")
        self.lbl_structure = QLabel("")
        self.lbl_structure.setTextFormat(Qt.PlainText)
        self.lbl_structure.setWordWrap(True)
        self.side.body.addWidget(self.lbl_structure)
        self.side.body.addStretch(1)
        self.btn_export = QPushButton("Exportar diferencias…")
        self.btn_export.setObjectName("AccentBtn")
        self.btn_export.setToolTip("Guarda todas las diferencias, no solo las que se ven.")
        self.btn_export.clicked.connect(self.export_requested)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 6, 0)
        foot.addWidget(self.btn_export)
        self.side.layout().addLayout(foot)
        self.split = QSplitter(Qt.Horizontal)
        self.split.setObjectName("FilterPanel")
        self.split.setHandleWidth(4)
        self.split.setChildrenCollapsible(False)
        self.pane = piezas.SidePane(self.side, "el resumen de campos")
        self.split.addWidget(self.rows_view)
        self.split.addWidget(self.pane)
        self.split.setStretchFactor(0, 1)
        self.split.setSizes([560, 254])
        lay.addWidget(self.split, 1)
        self.setMinimumSize(320, 120)
        self._refresh()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.cards_box.setVisible(self.height() >= self.LOWEST)

    # -- qué se compara -------------------------------------------------------

    def load(self, tables: list[consultas.Table], current: Optional[Path]) -> None:
        """Las tablas de la lista. Mientras la persona no elija, propone el archivo `current` y el que más se le parece."""
        paths = [t.path for t in tables]
        fresh = [t.header for t in tables] != [t.header for t in self._tables]
        old, new = self._versions()
        self._tables = tables
        if fresh and self.result is not None and {self.result.old, self.result.new} & {
            p for p in (self.result.old, self.result.new) if p not in paths
        }:
            self.result = None  # se quitó uno de los dos de la lista
        keep = self._picked and old in paths and new in paths
        if not keep and not (self.result is not None and self.result.new == current) and len(tables) > 1:
            self._picked = False
            at = paths.index(current) if current in paths else len(paths) - 1
            others = [i for i in range(len(paths)) if i != at]
            best = max(others, key=lambda i: (comparador.likeness(tables[i], tables[at]), -i))
            # El más viejo, primero: es la versión anterior.
            first, second = sorted((best, at), key=lambda i: (_modified(paths[i]), i))
            old, new = paths[first], paths[second]
        for combo, chosen in ((self.cmb_old, old), (self.cmb_new, new)):
            combo.blockSignals(True)
            combo.clear()
            repeated = [p.name.casefold() for p in paths]
            for t in tables:
                name = t.path.name if repeated.count(t.path.name.casefold()) == 1 else f"{t.path.name} ({t.path.parent.name})"
                combo.addItem(f"{name} · {cqvd.format_number(t.rows)} filas", t.path)
                combo.setItemData(combo.count() - 1, str(t.path), Qt.ToolTipRole)
            combo.setCurrentIndex(paths.index(chosen) if chosen in paths else -1)
            combo.blockSignals(False)
        if fresh or (old, new) != getattr(self, "_shaped", None):
            self._shape_up()
        self._refresh()

    def _versions(self) -> tuple[Optional[Path], Optional[Path]]:
        return self.cmb_old.currentData(), self.cmb_new.currentData()

    def _table(self, path: Optional[Path]) -> Optional[consultas.Table]:
        return next((t for t in self._tables if t.path == path), None)

    def _shape_up(self) -> None:
        """Campos en común de las dos versiones elegidas. La clave se conserva si sirve; si no, se propone una."""
        self._shaped = self._versions()
        old, new = map(self._table, self._shaped)
        self._shape = comparador.structure(old, new) if old is not None and new is not None and old is not new else None
        names = self._shape.names if self._shape is not None else []
        if not self._key or not set(self._key) <= set(names):
            self._key = self._shape.keys[:1] if self._shape is not None else []
        self._skipped &= set(names)

    def _on_versions(self) -> None:
        self._picked = True
        self._shape_up()
        self._refresh()

    def set_choice(self, old: Path, new: Path, key: list[str]) -> None:
        for combo, path in ((self.cmb_old, old), (self.cmb_new, new)):
            combo.setCurrentIndex(next(i for i in range(combo.count()) if combo.itemData(i) == path))
        self._on_versions()
        self._key = list(key)
        self._refresh()

    def choice(self) -> tuple[Optional[Path], Optional[Path], list[str], list[str]]:
        """Versión anterior, nueva, campos de la clave y campos que se comparan."""
        names = self._shape.names if self._shape is not None else []
        return (*self._versions(), list(self._key), [n for n in names if n not in self._key and n not in self._skipped])

    def _pick_key(self) -> None:
        dialog = FieldsDialog(self, "Elegir la clave", "Tildá el campo que identifica a cada fila. Si uno solo no alcanza, tildá varios: "
                              "juntos no se tienen que repetir.", self._shape.names, self._key, self._shape.keys)
        if dialog.exec_() == QDialog.Accepted:
            self._key = dialog.chosen()
            self._refresh()

    def _pick_fields(self) -> None:
        names = [n for n in self._shape.names if n not in self._key]
        dialog = FieldsDialog(self, "Campos a comparar", "Un cambio en un campo sin tildar no cuenta.", names,
                              [n for n in names if n not in self._skipped])
        if dialog.exec_() == QDialog.Accepted:
            self._skipped = set(names) - set(dialog.chosen())
            self._refresh()

    def problem(self) -> str:
        """Por qué no se puede comparar, o ""."""
        old, new, key, fields = self.choice()
        if len(self._tables) < 2:
            return NEED_TWO
        if old is None or new is None:
            return "Elegí las dos versiones."
        if old == new:
            return "Elegí dos archivos distintos."
        if not self._shape.names:
            return "Estos archivos no tienen ningún campo con el mismo nombre."
        return "" if key else "Elegí la clave: el campo que identifica a cada fila, como un número de venta."

    # -- resultado ------------------------------------------------------------

    def show_result(self, result: comparador.Comparison) -> None:
        self.result, self._compared, self._message = result, self.choice(), ("", "")
        counts = result.counts
        self._shown = next((k for k in (CHANGED, NEW, REMOVED) if counts[k]), CHANGED)
        self._field = ""
        self._refresh()

    def show_failure(self, text: str) -> None:
        """No se pudo comparar: el resultado anterior era de otra clave o de otros archivos y confundiría."""
        self.result = None
        self._refresh()
        self.show_message(text, "error")

    def show_message(self, text: str, state: str = "") -> None:
        """Cómo terminó el último pedido; se borra al cambiar lo elegido."""
        self._message = (text, state)
        self._message_for = self.choice()
        self._show_status()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync()

    def show_only(self, state: str, name: str = "") -> None:
        self._shown, self._field = state, name
        self._show_rows()

    def _on_bar(self, bar: FieldBar) -> None:
        self.show_only(CHANGED, bar.name if bar.isChecked() else "")

    def is_current(self) -> bool:
        """Si el resultado corresponde a lo que está elegido."""
        return self.result is not None and self._compared == self.choice()

    def _sync(self) -> None:
        ready, free = self._shape is not None and bool(self._shape.names), not self._busy
        for widget in (self.cmb_old, self.cmb_new):
            widget.setEnabled(free and len(self._tables) > 1)
        self.btn_key.setEnabled(free and ready)
        self.btn_fields.setEnabled(free and ready)
        self.btn_compare.setEnabled(free and not self.problem())
        differs = self.result is not None and any(self.result.counts[k] for k in (CHANGED, NEW, REMOVED))
        self.btn_export.setEnabled(free and differs and self.is_current())

    def _show_status(self) -> None:
        text, state = self._message
        if text and self._message_for != self.choice():
            text = ""
        if not text:
            problem, res = self.problem(), self.result
            if problem:
                text = problem if len(self._tables) > 1 else ""
            elif res is not None and not self.is_current():
                text, state = "Cambió lo elegido: apretá Comparar para ver el resultado actual.", "aviso"
            elif res is not None:
                text, state = f"Se compararon todas las filas en {cqvd._format_duration(res.seconds)}.", "aviso" if res.notices else "ok"
                text = "\n".join([text, *res.notices])
            elif set(self._key) & set(self._shape.keys):
                text, state = f"{self._key[0]} no parece repetirse en ninguna de las dos versiones: sirve como clave.", "ok"
            else:
                text, state = "Al comparar se comprueba que la clave no se repita.", ""
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))
        piezas.set_state(self.lbl_status, "estado", state)

    def _refresh(self) -> None:
        key = " + ".join(self._key)
        self.btn_key.setText((key if len(key) <= 24 else f"{key[:23]}…") if key else "Elegir…")
        self.btn_key.setToolTip(f"Clave: {key}\nEl campo, o los campos, que identifican a cada fila.")
        total = len([n for n in self._shape.names if n not in self._key]) if self._shape is not None else 0
        count = len(self.choice()[3])
        self.btn_fields.setText(f"{count} de {total} campos…" if count != total else f"{total} campos…" if total != 1 else "1 campo…")
        res = self.result
        for state, card in self.cards.items():
            card.set_value("—" if res is None else cqvd.format_number(res.counts[state]))
            card.setEnabled(res is not None)
        for bar in self.bars.buttons():
            self.bars.removeButton(bar)
            self.bars_box.removeWidget(bar)
            bar.hide()  # sin esto, o sin padre, Qt puede mostrarla un instante como ventana suelta
            bar.deleteLater()
        found = res.by_field() if res is not None else []
        for name, count in found:
            bar = FieldBar(name, count, count / found[0][1])
            bar.clicked.connect(lambda _on, b=bar: self._on_bar(b))
            self.bars.addButton(bar)
            self.bars_box.addWidget(bar)
        self.lbl_bars.setText("Un clic en un campo deja solo sus cambios." if found else "Todavía no se comparó." if res is None else "Ningún valor cambió.")
        self._show_structure()
        self._show_rows()
        self._show_status()
        self._sync()

    def _show_structure(self) -> None:
        parts = []
        if self._shape is not None:
            for names, where in ((self._shape.only_new, "nueva"), (self._shape.only_old, "anterior")):
                if names:
                    parts.append(f"Solo en la versión {where}: {', '.join(names)}.")
            if self.result is not None and self.result.retyped:
                parts.append(f"Cambió el tipo de {', '.join(self.result.retyped)}.")
            parts = parts or ["Las dos versiones tienen los mismos campos."]
        self.lbl_structure.setText("\n".join(parts) or "—")

    def _show_rows(self) -> None:
        res, view = self.result, self.rows_view
        if res is None:
            self._shown, self._field = CHANGED, ""
        for state, card in self.cards.items():
            card.setChecked(res is not None and state == self._shown)
        for bar in self.bars.buttons():
            bar.setChecked(bar.name == self._field)
        view.lbl_title.setText({CHANGED: "Valores que cambiaron", NEW: "Filas nuevas", REMOVED: "Filas eliminadas"}[self._shown]
                               + (f": {self._field}" if self._field else ""))
        if res is None:
            view.show_message(NEED_TWO if len(self._tables) < 2 else "Elegí las versiones y la clave, y apretá Comparar.")
            return
        keys = [p.name for p in res.key]
        if self._shown == CHANGED:
            rows, names = res.changes(self._field), [*keys, "Campo", "Antes", "Después"]
            total = int(res.marks.sum()) if not self._field else dict(res.by_field())[self._field]
        else:
            rows, names, total = res.rows(self._shown), [p.name for p in res.columns], res.counts[self._shown]
        if not rows:
            view.show_message({CHANGED: "Ningún valor cambió en las filas que están en las dos versiones.",
                               NEW: "No hay filas nuevas.", REMOVED: "No se eliminó ninguna fila."}[self._shown])
            return
        view.show_message("")
        view.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        columns = list(map(list, zip(*rows)))
        self._fill(view.table, list(zip(names, columns)))
        view.table.show_types(list(map(_type_of, columns)), columns, "Ordena solo lo que se ve.")
        if self._shown == CHANGED:
            self._paint_changes(rows, len(keys) + 1)
        shown, every = cqvd.format_number(len(rows)), cqvd.format_number(total)
        view.lbl_count.setText(f"Primeros {shown} de {every}" if self._shown == CHANGED and total > len(rows) else
                               f"Primeras {shown} de {every}" if total > len(rows) else every)


    def _paint_changes(self, rows: list[tuple], first: int) -> None:
        """Antes, tachado en rojo; después, en verde. Los dos valores con los mismos decimales, para leerlos de un vistazo."""
        table = self.rows_view.table
        struck = font()
        struck.setStrikeOut(True)
        places: dict[str, int] = {}  # por campo, para que la columna quede pareja
        for values in rows:
            name = values[first - 1]
            places[name] = max(places.get(name, 0), *(_decimals(v) for v in values[first:first + 2]))
        for r, values in enumerate(rows):
            pair, decimals = values[first:first + 2], places[values[first - 1]]
            numbers = [v for v in pair if isinstance(v, (int, float))]
            for c, (value, back, fore) in enumerate(zip(pair, (tema.CRITICAL_SOFT, tema.POSITIVE), (tema.CRITICAL, tema.ACTION_DARK)), first):
                cell = table.item(r, c)
                cell.setTextAlignment((Qt.AlignRight if numbers else Qt.AlignLeft) | Qt.AlignVCenter)
                if value is None:
                    cell.setText("Vacío")
                    continue
                if 0 < decimals <= 6 and value in numbers:
                    cell.setText(f"{value:.{decimals}f}".replace(".", ","))
                cell.setBackground(QColor(back))
                cell.setForeground(QColor(fore))
                if c == first:
                    cell.setFont(struck)
        for c in (first, first + 1):
            table.horizontalHeaderItem(c).setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            table.horizontalHeader().setSectionResizeMode(c, QHeaderView.Stretch)  # se reparten lo que sobra


def _type_of(values: list[Any]) -> str:
    """Tipo de una columna por sus valores; «Antes» y «Después» pueden tener de todo."""
    found = {type(v) for v in values if v is not None}
    if found and found <= {int, float}:
        return "double" if float in found else "int64"
    return {datetime.date: "date32[day]", datetime.datetime: "timestamp[us]"}.get(found.pop(), "string") if len(found) == 1 else "string"


def _decimals(value: Any) -> int:
    text = repr(value) if isinstance(value, float) else ""
    return 0 if "e" in text or "." not in text or text.endswith(".0") else len(text.split(".")[1])


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0
