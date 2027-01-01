"""Ventana «Revisar sugerencias» de Limpieza: una decisión por campo, con el resultado a la vista antes de aceptarla.

Cada decisión se guarda al aceptarla y solo cambia ese campo. Lo que se pospone queda como estaba.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from PyQt5.QtCore import QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSizePolicy, QStyle,
    QStyledItemDelegate, QVBoxLayout, QWidget,
)

import conversor_qvd as cqvd
import limpieza
import piezas
import tema
from ayudas_qt import font, resize_to_screen, set_hint_color
from seccion_limpieza import ActionPicker, CleanPanel, CleanRow, alone_text, brief, dress_examples, fill_examples, shown, visible

ROW_ROLE = Qt.UserRole
DONE, LATER = "Aceptado", "Pospuesto"


@dataclass(frozen=True)
class Option:
    """Una respuesta posible: qué operaciones deja en el campo, o si la columna se deja de exportar."""

    title: str
    ops: Optional[tuple[str, ...]] = None  # None: no exportar la columna
    keeps: bool = False  # deja el campo como está: la sugerencia no vuelve a aparecer


class FieldDelegate(QStyledItemDelegate):
    """Dos renglones, campo y acción, con la etiqueta a la derecha. Los títulos de grupo van en uno."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(100, 48 if index.data(ROW_ROLE) else 30)

    def paint(self, painter: QPainter, option, index) -> None:
        area = QRectF(option.rect).adjusted(2, 2, -2, -2)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if not index.data(ROW_ROLE):
            painter.setPen(QColor(tema.MUTED))
            painter.setFont(font(75, tema.PT_SMALL))
            painter.drawText(area.adjusted(6, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, index.data(Qt.DisplayRole))
            painter.restore()
            return
        chosen = bool(option.state & QStyle.State_Selected)
        if chosen or option.state & QStyle.State_MouseOver:
            painter.setPen(QColor(tema.SELECTED_EDGE if chosen else tema.BORDER))
            painter.setBrush(QColor(tema.SELECTED if chosen else tema.HOVER))
            painter.drawRoundedRect(area, 6, 6)
        title, detail, pill, tone = index.data(Qt.UserRole + 1)
        small = font(75, tema.PT_SMALL)
        painter.setFont(small)
        width = max(74, painter.fontMetrics().horizontalAdvance(pill) + 18)
        box = QRectF(area.right() - width - 6, area.center().y() - 10, width, 20)
        back, ink = piezas.TONES[tone]
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(back))
        painter.drawRoundedRect(box, 5, 5)
        painter.setPen(QColor(ink))
        painter.drawText(box, Qt.AlignCenter, pill)
        half = area.height() / 2
        room = QRectF(area.x() + 8, area.y() + 2, box.x() - area.x() - 16, half - 2)
        for text, face, color, line in (
            (title, font(75), tema.SELECTED_TEXT if chosen else tema.TEXT, room),
            (detail, font(), tema.MUTED, room.translated(0, half - 3)),
        ):
            painter.setFont(face)
            painter.setPen(QColor(color))
            painter.drawText(line, Qt.AlignLeft | Qt.AlignVCenter, painter.fontMetrics().elidedText(text, Qt.ElideRight, int(line.width())))
        painter.restore()


class OptionCard(QPushButton):
    def __init__(self, title: str, detail: str) -> None:
        super().__init__()
        self.setObjectName("OptionCard")
        self.setCheckable(True)
        self.setAccessibleName(f"{title}: {detail}")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(3)
        name, more = QLabel(title), QLabel(detail)
        name.setObjectName("StepTitle")
        more.setProperty("class", "Muted")
        more.setTextFormat(Qt.PlainText)
        for label in (name, more):
            label.setWordWrap(True)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            lay.addWidget(label)
        self.setMinimumHeight(62)


class ReviewDialog(QDialog):
    """Trabaja sobre el panel de Limpieza: usa sus muestras y le pide los cambios por las mismas señales."""

    def __init__(self, panel: CleanPanel, title: str, start: str = "") -> None:
        super().__init__(panel)
        self.setWindowTitle(f"Revisar sugerencias · {title}")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.panel = panel
        self.decided: dict[str, str] = {}
        self._extra: dict[str, tuple[str, ...]] = {}  # acciones sumadas acá, antes de aceptar
        self._picked: dict[str, int] = {}  # respuesta elegida en cada campo
        self._exported: dict[str, bool] = {}
        self._name = ""
        self._options: list[Option] = []
        # Los grupos se arman una vez: un campo no cambia de lugar al decidirlo.
        self._groups: list[tuple[str, list[str]]] = []
        review, ready, same = [], [], []
        for row in panel.rows():
            if row.blocker:
                continue
            asks = panel.pending(row) or panel.alone(row)
            if panel.doubt(row) or panel.outcome(row, (*row.ops,) if not asks else self._suggested(row)).lost:
                review.append(row.name)
            else:
                (ready if asks else same).append(row.name)
        self._groups = [("Para revisar", review), ("Sin avisos", ready), ("Sin sugerencias", same)]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        head, _label = piezas.card_title("Revisar sugerencias", "detectar", self.devicePixelRatioF())
        self.lbl_progress = QLabel("")
        self.lbl_progress.setProperty("class", "Muted")
        head.addWidget(self.lbl_progress)
        self.btn_rest = QPushButton("")
        self.btn_rest.setObjectName("AccentBtn")
        self.btn_rest.setToolTip("Acepta de una vez lo sugerido en los campos sin avisos. Los dudosos quedan para decidir uno por uno.")
        self.btn_rest.clicked.connect(self._accept_rest)
        head.addSpacing(10)
        self.btn_rest.setMinimumWidth(190)
        head.addWidget(self.btn_rest)
        lay.addLayout(head)
        body = QHBoxLayout()
        body.setSpacing(10)
        body.addWidget(self._build_list(), 2)
        body.addWidget(self._build_question(), 5)
        lay.addLayout(body, 1)
        self.setMinimumSize(720, 420)
        resize_to_screen(self, 1080, 680)
        panel.values_changed.connect(self._show)
        self._fill_list()
        everyone = [n for _t, names in self._groups for n in names]
        self._go(start if start in review + ready else next((n for n in everyone if n in review + ready), everyone[0] if everyone else ""))

    def _build_list(self) -> QWidget:
        card = QFrame()
        card.setProperty("class", "Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 10, 10, 10)
        self.txt_find = QLineEdit()
        self.txt_find.setPlaceholderText("Buscar un campo o una acción…")
        self.txt_find.setClearButtonEnabled(True)
        set_hint_color(self.txt_find)
        self.txt_find.textChanged.connect(lambda _t: self._filter())
        self.list = QListWidget()
        self.list.setObjectName("ReviewList")
        self.list.setAccessibleName("Campos para revisar")
        self.list.setItemDelegate(FieldDelegate(self.list))
        self.list.setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(lambda item, _old: item is not None and item.data(ROW_ROLE) and self._go(item.data(ROW_ROLE)))
        note = QLabel("Cada decisión se guarda al aceptarla.")
        note.setProperty("class", "Muted")
        note.setWordWrap(True)
        lay.addWidget(self.txt_find)
        lay.addWidget(self.list, 1)
        lay.addWidget(note)
        return card

    def _build_question(self) -> QWidget:
        card = QFrame()
        card.setProperty("class", "Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        head, self.lbl_question = piezas.card_title("", "ajustes", self.devicePixelRatioF())
        self.lbl_field = QLabel("")
        self.lbl_field.setObjectName("OriginBadge")
        self.lbl_field.setTextFormat(Qt.PlainText)
        head.addWidget(self.lbl_field)
        lay.addLayout(head)
        self.lbl_why = QLabel("")
        self.lbl_why.setProperty("class", "Muted")
        self.lbl_why.setTextFormat(Qt.PlainText)
        self.lbl_why.setWordWrap(True)
        lay.addWidget(self.lbl_why)
        self.cards_lay = QHBoxLayout()
        self.cards_lay.setSpacing(8)
        lay.addLayout(self.cards_lay)
        self.group: Optional[QButtonGroup] = None
        self.cards: list[OptionCard] = []
        self.banner = QLabel("")
        self.banner.setObjectName("WarnBox")
        self.banner.setTextFormat(Qt.PlainText)
        self.banner.setWordWrap(True)
        lay.addWidget(self.banner)
        self._view = piezas.RowsView("", "Valores antes y después")
        self.table = self._view.table
        dress_examples(self.table)
        lay.addWidget(self.table, 1)
        export = QHBoxLayout()
        self.lbl_export = QLabel("Al exportar")
        self.lbl_export.setProperty("class", "FieldTitle")
        self.original = piezas.Segment(((True, "Original y copia"), (False, "Solo copia")), "Al exportar")
        self.original.chosen.connect(self._on_original)
        self.lbl_columns = QLabel("")
        self.lbl_columns.setProperty("class", "Muted")
        self.lbl_columns.setTextFormat(Qt.PlainText)
        self.lbl_columns.setWordWrap(True)
        export.addWidget(self.lbl_export)
        export.addWidget(self.lbl_columns, 1)
        export.addWidget(self.original)
        lay.addLayout(export)
        buttons = QHBoxLayout()
        self.btn_add = QPushButton("+ Agregar acción…")
        self.btn_add.setToolTip("Suma otra acción a esta decisión.")
        self.btn_add.clicked.connect(self._open_picker)
        self.picker = ActionPicker(self)
        self.picker.picked.connect(self._add)
        self.btn_later = QPushButton("Posponer")
        self.btn_later.setToolTip("El campo queda como estaba y se pasa al siguiente.")
        self.btn_later.clicked.connect(self._postpone)
        self.btn_accept = QPushButton("Aceptar y seguir")
        self.btn_accept.setObjectName("PrimaryBtn")
        self.btn_accept.setDefault(True)
        self.btn_accept.clicked.connect(self._accept)
        buttons.addWidget(self.btn_add)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_later)
        buttons.addWidget(self.btn_accept)
        lay.addLayout(buttons)
        return card

    # -- lista ----------------------------------------------------------------

    def _row(self, name: str) -> CleanRow:
        return self.panel.rows()[self.panel.row_of(name)]

    def _suggested(self, row: CleanRow) -> tuple[str, ...]:
        return limpieza.normalize([*row.ops, *self.panel.pending(row)])

    def _describe(self, name: str) -> tuple[str, str, str, str]:
        row = self._row(name)
        state = self.decided.get(name, "")
        if state == DONE:
            return name, brief(row.ops) or ("Sin cambios" if row.exported else "No se exporta"), DONE, piezas.OK
        pill, tone, _tip = self.panel.state(row)
        extra = self.panel.pending(row)
        if self.panel.alone(row):
            does = "No exportar la columna"
        elif self.panel.doubt(row):
            does = "Elegir cómo leer los números"
        else:
            does = brief(self._suggested(row)) or "Sin cambios"
        if extra and not self.panel.doubt(row):
            lost = self.panel.outcome(row, self._suggested(row)).lost
            if lost:
                pill, tone = f"{cqvd.format_number(lost)} aviso{'' if lost == 1 else 's'}", piezas.CAUTION
        return name, does, state or pill, piezas.NEUTRAL if state else tone

    def _fill_list(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for title, names in self._groups:
            if not names:
                continue
            head = QListWidgetItem(title)
            head.setFlags(Qt.NoItemFlags)
            self.list.addItem(head)
            for name in names:
                item = QListWidgetItem()
                item.setData(ROW_ROLE, name)
                self.list.addItem(item)
        self.list.blockSignals(False)
        self._sync_list()

    def _sync_list(self) -> None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.data(ROW_ROLE):
                texts = self._describe(item.data(ROW_ROLE))
                item.setData(ROW_ROLE + 1, texts)
                item.setData(Qt.AccessibleTextRole, ". ".join(texts[:3]))
                item.setToolTip(f"{texts[0]}\n{texts[1]}")
        asked = [n for _t, names in self._groups[:2] for n in names]
        done = sum(self.decided.get(n) == DONE for n in asked)
        self.lbl_progress.setText(
            f"{done} de {len(asked)} {'aceptado' if len(asked) == 1 else 'aceptados'}" if asked else "No hay sugerencias pendientes")
        rest = self._rest()
        self.btn_rest.setText(f"Aceptar {'el que no tiene' if len(rest) == 1 else f'los {len(rest)} sin'} avisos")
        self.btn_rest.setVisible(bool(rest))
        self._filter()

    def _filter(self) -> None:
        wanted, head, any_shown = self.txt_find.text().casefold().split(), None, False
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not item.data(ROW_ROLE):
                if head is not None:
                    head.setHidden(not any_shown)
                head, any_shown = item, False
                continue
            words = " ".join(item.data(ROW_ROLE + 1)[:3]).casefold()
            item.setHidden(not all(w in words for w in wanted))
            any_shown = any_shown or not item.isHidden()
        if head is not None:
            head.setHidden(not any_shown)

    def _rest(self) -> list[str]:
        """Los que tienen algo sugerido, sin avisos, y todavía no se decidieron."""
        return [n for n in self._groups[1][1] if not self.decided.get(n)]

    # -- decisión -------------------------------------------------------------

    def _go(self, name: str) -> None:
        self._name = name
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            if self.list.item(i).data(ROW_ROLE) == name and name:
                self.list.setCurrentRow(i)
        self.list.blockSignals(False)
        self._show()

    def _build_options(self, row: CleanRow) -> tuple[str, str, list[Option], int]:
        """La pregunta, por qué se hace, las respuestas y la que viene elegida (-1: ninguna)."""
        panel, extra = self.panel, self._extra.get(row.name, ())
        sample = panel.sample(row.name)
        reasons = "; ".join(panel.suggestion(row.name).reasons)
        base = self._suggested(row)
        for op in extra:
            base = panel.applicable(row, op, base) or base
        kept = tuple(op for op in base if limpieza.BY_KEY[limpieza.base(op)].group != "tipo")
        if limpieza.problem(kept, sample.kind):
            kept = tuple(op for op in kept if "texto" in limpieza.BY_KEY[limpieza.base(op)].kinds)
        if panel.alone(row) and not extra:
            why = alone_text(sample) if sample.alone != "única" else (
                f"Todas las filas con dato valen «{visible(next(v for v in sample.values if v is not None), 40)}».")
            return "¿Exportar esta columna?", why, [Option("No exportarla"), Option("Exportarla igual", row.ops, True)], 0
        style = next((op for op in base if op.startswith("numero_")), "")
        if style or panel.doubt(row):
            why = panel.doubt(row) or "Elegí cómo leer los números y compará el resultado antes de aceptar."
            styles = [("Coma decimal", "numero_coma"), ("Punto decimal", "numero_punto")]
            if style == "numero_mixto":
                styles.append(("Coma o punto, según cada valor", "numero_mixto"))
            options = [Option(title, panel.applicable(row, op, base) or base) for title, op in styles]
            return "¿Cómo leer los números?", why, [*options, Option("Dejar como texto", kept, True)], (
                -1 if not style else limpieza.NUMBERS.index(style))
        if base == row.ops and row.ops:
            return "¿Dejar estas acciones?", "Ya están elegidas para este campo.", [
                Option(brief(row.ops), row.ops), Option("Quitar la limpieza", (), True)], 0
        if base == row.ops:
            return "Sin sugerencias", "Este campo no necesita cambios. Si querés, agregale una acción.", [Option("Dejar como está", row.ops, True)], 0
        why = f"{reasons[:1].upper()}{reasons[1:]}." if reasons else "Compará el resultado antes de aceptar."
        if "fecha" in base and "fecha" not in row.ops:
            return "¿Convertir a fecha?", why, [Option("Convertir a fecha", base), Option("Dejar como texto", kept, True)], 0
        return "¿Aplicar estas acciones?", why, [Option(brief(base), base), Option("Dejar como está", row.ops, True)], 0

    def _preview(self, row: CleanRow, option: Option) -> str:
        if option.ops is None:
            return "La columna no sale"
        result = self.panel.outcome(row, option.ops)
        typed = limpieza.kind_of(result.kind) != limpieza.kind_of(self.panel.sample(row.name).kind)
        if self.panel.suggestion(row.name).doubt and typed:
            raw = self.panel.suggestion(row.name).doubt
        else:
            # El mismo valor en todas las respuestas, para poder compararlas.
            first = self.panel.outcome(row, self._options[0].ops or ()) if self._options and self._options[0].ops else result
            raw = next((raw for raw, _new, state in first.rows if state not in ("Revisar", "Igual")), None)
            if raw is None:
                return "Sin cambios" if not option.ops else limpieza.describe(option.ops)
        new = next((new for value, new, _s in result.rows if value == raw), None)
        if new == raw:
            return "Sin conversión" if option.title == "Dejar como texto" else "Sin cambios"
        return f"{visible(raw, 24)} → {'vacío' if new is None else shown(new, result.decimals)[:28]}"

    def _show(self) -> None:
        CleanPanel._empty(self.cards_lay)
        self.cards = []
        ready = bool(self._name)
        for widget in (self.btn_accept, self.btn_later, self.btn_add):
            widget.setEnabled(ready)
        if not ready:
            self.lbl_question.setText("No hay campos para revisar")
            self.banner.hide()
            return
        row = self._row(self._name)
        question, why, self._options, start = self._build_options(row)
        if self.decided.get(self._name) == DONE:
            question, why = "Decisión guardada", "Podés cambiarla y volver a aceptar."
        self.lbl_question.setText(question)
        self.lbl_field.setText(row.name)
        self.lbl_why.setText(why)
        self.group = QButtonGroup(self)
        for i, option in enumerate(self._options):
            card = OptionCard(option.title, self._preview(row, option))
            self.group.addButton(card, i)
            self.cards_lay.addWidget(card, 1)
            self.cards.append(card)
        at = self._picked.get(self._name, start)
        if 0 <= at < len(self.cards):
            self.cards[at].setChecked(True)
        self.group.idClicked.connect(self._choose)
        self._show_result()

    def _choose(self, index: int) -> None:
        self._picked[self._name] = index
        self._show_result()

    def _option(self) -> Optional[Option]:
        at = self.group.checkedId() if self.group is not None else -1
        return self._options[at] if 0 <= at < len(self._options) else None

    def _show_result(self) -> None:
        row, option = self._row(self._name), self._option()
        ops = option.ops if option is not None and option.ops is not None else row.ops
        result = self.panel.outcome(row, ops)
        text = self.panel.warning(row, result)
        if option is None:
            text = "Elegí una de las respuestas para ver el resultado."
        self.banner.setText(text)
        self.banner.setVisible(bool(text))
        fill_examples(self.table, row.title, self.panel.sample(row.name).kind, result)
        exported = self._exported.get(row.name, row.exported)
        gone = option is not None and option.ops is None
        for widget in (self.lbl_export, self.original):
            widget.setVisible(bool(ops) and not gone)
        self.original.set(exported)
        names = [f"{row.title} ({limpieza._KIND_NAMES[limpieza.kind_of(self.panel.sample(row.name).kind)]})"] if exported and not gone else []
        if ops and not gone:
            names.append(f"{row.title}{limpieza.SUFFIX} ({limpieza._KIND_NAMES[limpieza.kind_of(result.kind)]})")
        self.lbl_columns.setText(f"Se genera{'n' if len(names) > 1 else ''} {' y '.join(names)}." if names else "La columna no se exporta.")
        self.btn_accept.setEnabled(option is not None and not result.waiting)
        self.btn_accept.setText("Aceptar y seguir" if self._next() else "Aceptar y terminar")

    def _on_original(self, on: bool) -> None:
        self._exported[self._name] = on
        self._show_result()

    def _open_picker(self) -> None:
        row, option = self._row(self._name), self._option()
        self.picker.open(self.btn_add, (), self.panel.choices([row], option.ops if option is not None and option.ops else self._suggested(row), False))

    def _add(self, op: str) -> None:
        row, option = self._row(self._name), self._option()
        if op == "completar":
            op = self.panel.ask_value([row], option.ops if option is not None and option.ops else self._suggested(row))
        if op:
            group = limpieza.BY_KEY[limpieza.base(op)].group
            kept = [o for o in self._extra.get(row.name, ()) if not group or limpieza.BY_KEY[limpieza.base(o)].group != group]
            self._extra[row.name] = (*kept, op)
            if group == "tipo" or self._picked.get(row.name, 0) == len(self._options) - 1:
                self._picked.pop(row.name, None)
            self._show()

    def _next(self) -> str:
        """El campo siguiente que falta decidir."""
        order = [n for _t, names in self._groups[:2] for n in names]
        at = order.index(self._name) + 1 if self._name in order else 0
        return next((n for n in order[at:] + order[:at] if n != self._name and not self.decided.get(n)), "")

    def _save(self, name: str, option: Option) -> None:
        row = self._row(name)
        if option.keeps:
            self.panel.dismiss(name)
        if option.ops is None:
            self.panel.original_toggled.emit([name], False)
        else:
            if option.ops != row.ops:
                self.panel.edited.emit({name: option.ops})
            exported = self._exported.get(name, row.exported)
            if option.ops and exported != row.exported:
                self.panel.original_toggled.emit([name], exported)
        self._extra.pop(name, None)
        self.decided[name] = DONE

    def _accept(self) -> None:
        option = self._option()
        if option is not None:
            self._save(self._name, option)
            self._advance()

    def _postpone(self) -> None:
        self.decided.setdefault(self._name, LATER)
        self._advance()

    def _advance(self) -> None:
        self._sync_list()
        following = self._next()
        if following:
            self._go(following)
        else:
            self.accept()

    def _accept_rest(self) -> None:
        for name in self._rest():
            row = self._row(name)
            _question, _why, options, start = self._build_options(row)
            self._save(name, options[max(start, 0)])
        self._sync_list()
        self._go(self._next() or self._name)
