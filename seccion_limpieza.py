"""Solapa Limpieza de «Preparar salida»: qué se le hace a cada campo y cómo queda, antes de convertir.

Arriba, una fila por campo; abajo, los valores antes y después; a la derecha, las acciones del campo elegido en el orden en
que se aplican. Las sugerencias se deciden en `revision_limpieza.py`.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable, Optional

from PyQt5.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap, QTextCharFormat, QTextLayout, QTextOption
from PyQt5.QtWidgets import (
    QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

import analisis
import conversor_qvd as cqvd
import iconos
import limpieza
import piezas
import tema
from ayudas_qt import ElidedLabel, font, ignore_wheel, set_hint_color

NAME, ORIGINAL, LOOKS, DOES, STATE = range(5)
COLUMNS = (
    ("Campo", "Todos los campos del archivo.", False),
    ("Ejemplo original", "Un valor del campo. «·» es un espacio de más; «¶», un salto de línea.", False),
    ("Queda así", "El mismo valor después de las acciones, o de las sugeridas si todavía no hay ninguna.", True),
    ("Acciones", "Lo que se le hace al campo. En gris, lo sugerido: no se aplica solo.", False),
    ("Revisión", "Si el campo está listo, si tiene algo sugerido o si hay algo para revisar.", False),
)
CONTEXT = 14  # caracteres que se ven antes de lo que cambió
_LONGEST = 4000  # de un texto larguísimo se compara el comienzo
MOST_ROWS = 400  # valores que se listan antes y después

ALL, CHANGES, REVIEW = "", "cambios", "avisos"  # qué campos se ven
KINDS = {"texto": "Texto", "numero": "Número", "fecha": "Fecha", "logico": "Booleano"}
# Cómo quedó cada valor.
LOST, FILLED, EMPTIED, CONVERTED, CHANGED, SAME = "Revisar", "Completado", "Queda vacío", "Convertido", "Cambia", "Igual"
_TONES = {LOST: piezas.CAUTION, FILLED: piezas.INFO, EMPTIED: piezas.NEUTRAL, CONVERTED: piezas.OK, CHANGED: piezas.OK, SAME: piezas.NEUTRAL}
_RANK = {LOST: 0, CONVERTED: 1, CHANGED: 1, FILLED: 2, EMPTIED: 3, SAME: 4}

# Título y detalle de cada acción.
ACTIONS = {
    "mayusculas": ("Pasar a mayúsculas", ""), "minusculas": ("Pasar a minúsculas", ""), "titulo": ("Pasar a Cada Palabra", ""),
    "numero_coma": ("Convertir a número", "Coma decimal · 1.234,56"), "numero_punto": ("Convertir a número", "Punto decimal · 1,234.56"),
    "numero_mixto": ("Convertir a número", "Coma o punto decimal, según cada valor"),
    "logico": ("Convertir a verdadero o falso", "Sí/no, S/N, true/false, 1/0"), "texto": ("Convertir a texto", "Coma decimal y día/mes/año"),
    "solo_cuit": ("Vaciar lo que no es un CUIT", "Mal escrito o con el verificador equivocado"),
    "solo_email": ("Vaciar los e-mail mal escritos", "Sin @, con espacios o sin terminación"),
    "fecha": ("Convertir a fecha", "Día/mes/año o año-mes-día"),
    limpieza.PREVIOUS: ("Completar los vacíos", "Con el valor de la fila anterior"),
}
# Las acciones por categoría, en el orden en que se ofrecen, con su ícono: un dibujo o, si dice más, un texto corto.
CATEGORIES: tuple[tuple[str, str, dict[str, str]], ...] = (
    ("caracteres", "Espacios y caracteres", {
        "extremos": "accion_extremos", "repetidos": "accion_repetidos", "saltos": "accion_saltos", "invisibles": "accion_invisibles",
        "html": "accion_html", "digitos": "«123»"}),
    ("letras", "Mayúsculas y tildes", {"mayusculas": "«AA»", "minusculas": "«aa»", "titulo": "«Aa»", "tildes": "«á»"}),
    ("reemplazar", "Reemplazar", {"reemplazar": "accion_reemplazar"}),
    ("tipo", "Convertir el tipo", {"numero_coma": "«1,5»", "numero_punto": "«1.5»", "numero_mixto": "«,.»", "fecha": "calendario",
                                          "logico": "«S/N»", "texto": "«Abc»", "sin_hora": "accion_sin_hora"}),
    ("numeros", "Números", {
        "redondear_0": "«1»", "redondear_2": "«,00»", "atipicos_vacios": "accion_atipicos", "atipicos_limite": "accion_limite"}),
    ("vacios", "Vacíos", {
        "vacios": "accion_vaciar", "solo_cuit": "«CUIT»", "solo_email": "«@»", limpieza.PREVIOUS: "accion_anterior", "completar": "accion_completar", "completar_media": "accion_promedio",
        "completar_mediana": "accion_mediana", "completar_moda": "accion_frecuente"}),
)
_ICONS = {op: (category, icon) for category, _title, ops in CATEGORIES for op, icon in ops.items()}
_BRIEF = {
    "html": "HTML", "invisibles": "invisibles", "saltos": "renglones", "extremos": "espacios", "repetidos": "espacios", "vacios": "vacíos",
    "mayusculas": "mayúsculas", "minusculas": "minúsculas", "titulo": "Cada Palabra", "tildes": "tildes", "digitos": "solo dígitos", "solo_cuit": "solo CUIT", "solo_email": "solo e-mail",
    "numero_coma": "a número", "numero_punto": "a número", "numero_mixto": "a número", "logico": "a verdadero o falso", "texto": "a texto", "fecha": "a fecha", "sin_hora": "sin hora", "atipicos_vacios": "atípicos",
    "atipicos_limite": "atípicos", "redondear_0": "redondeo", "redondear_2": "redondeo", "completar_media": "completar con promedio",
    "completar_mediana": "completar con mediana", "completar_moda": "completar con el más frecuente", "completar": "completar", limpieza.PREVIOUS: "completar con el anterior", "reemplazar": "reemplazos",
}
# Otras palabras con las que se busca cada acción.
_WORDS = {
    "html": "sacar tags etiquetas", "invisibles": "raros caracteres", "saltos": "renglones enter lineas", "extremos": "trim espacios bordes",
    "repetidos": "dobles espacios", "vacios": "null nulos na sd sin datos", "digitos": "cuit telefono guiones numeros", "solo_cuit": "cuil invalido verificador documento",
    "solo_email": "correo mail arroba invalido direccion",
    "numero_coma": "pesos importe moneda dolares decimal", "numero_punto": "pesos importe moneda dolares decimal", "fecha": "dia",
    "numero_mixto": "pesos importe moneda ambos separadores", "logico": "si no bool tilde", "texto": "string codigo letras",
    "tildes": "acentos", "sin_hora": "fecha", "atipicos_vacios": "outliers extremos raros", "atipicos_limite": "outliers extremos raros",
    "redondear_0": "decimales", "redondear_2": "decimales centavos", "completar_media": "nulos media average imputar",
    "completar_mediana": "nulos imputar", "completar_moda": "nulos moda imputar", "completar": "nulos cero reemplazar imputar",
    limpieza.PREVIOUS: "nulos arriba arrastrar rellenar ffill repetir", "reemplazar": "tabla cambiar corregir unificar equivalencias homologar normalizar",
}
TYPE_OPS = {"texto": "texto", "numero": "numero_coma", "fecha": "fecha", "logico": "logico"}
PREVIOUS_TEXT = "El de la fila anterior"  # en los ejemplos: la muestra no sabe cuál es

Samples = dict[str, "analisis.Sample"]


@dataclass(frozen=True)
class CleanRow:
    name: str
    ops: tuple[str, ...]
    exported: bool  # si también sale el campo original
    blocker: str = ""
    output: str = ""  # nombre del campo en la salida, si se cambió
    distinct: int = 0  # valores distintos del campo; la muestra puede tener menos

    @property
    def title(self) -> str:
        return self.output or self.name


@dataclass(frozen=True)
class Outcome:
    """Lo que unas acciones le hacen a la muestra de un campo."""

    rows: tuple[tuple[Any, Any, str], ...] = ()  # (antes, después, cómo quedó); primero lo que hay que revisar
    kind: str = "string"  # tipo de Arrow del resultado
    lost: int = 0
    filled: int = 0
    changed: int = 0  # sin contar los perdidos ni los completados
    decimals: int = 0
    waiting: bool = False  # falta calcular el promedio, la moda o los límites


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c))


def alone_text(sample: "analisis.Sample") -> str:
    """Por qué conviene no exportar una columna."""
    if sample.alone == "vacía":
        return "La columna no tiene datos."
    if sample.alone == "casi":
        share = cqvd.format_number(min(99.9, int(sample.empty * 1000) / 10), 1)
        return f"Casi vacía: el {share} % de las filas {'miradas ' if sample.partial else ''}no tiene dato."
    return "Toda la columna tiene el mismo valor o está vacía."


def action_title(op: str) -> tuple[str, str]:
    key = limpieza.base(op)
    title, detail = ACTIONS.get(key, (limpieza.BY_KEY[key].name, ""))
    if op.startswith("completar="):
        title, detail = "Completar los vacíos", f"Con «{op.split('=', 1)[1]}»"
    elif op.startswith("reemplazar="):
        text = limpieza.describe((op,))
        detail = text[:1].upper() + text[1:]
    return title, detail


def brief(ops: Iterable[str]) -> str:
    """Las acciones en pocas palabras: «Espacios, vacíos y a número»."""
    words = list(dict.fromkeys(
        f"completar con {op.split('=', 1)[1]}" if op.startswith("completar=") else _BRIEF[limpieza.base(op)] for op in ops
    ))
    if words and words[0] == "HTML":
        words[0] = "quitar HTML"
    text = " y ".join(filter(None, (", ".join(words[:-1]), words[-1]))) if words else ""
    return text[:1].upper() + text[1:]


def _marked(text: Any) -> str:
    """Un valor en un renglón, con los espacios que sobran y los saltos a la vista: un símbolo por carácter."""
    if text is None:
        return "vacío"
    if not isinstance(text, str):
        return analisis.format_value(text, thousands=False)
    text = re.sub(r"^ +| +$|  +", lambda m: "·" * len(m[0]), text[:_LONGEST].replace("\r\n", "\n"))
    text = re.sub(r"[\n\r\u2028\u2029]", "¶", text).replace("\t", "»")
    text = re.sub(r"[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]", "·", text)
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]", "¤", text)


def visible(text: Any, limit: int = 60) -> str:
    """Un valor en un renglón, recortado."""
    text = _marked(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def compared(before: Any, after: Any, limit: int = 0) -> tuple[tuple[str, int, int], tuple[str, int, int]]:
    """Los dos textos recortados cerca de lo que cambió, y dónde empieza y termina el cambio en cada uno.

    Los dos se recortan en el mismo lugar: así el cambio queda a la vista aunque esté al final de un texto largo.
    """
    a, b = _marked(before), _marked(after)
    if not isinstance(after, str):
        return (a[:limit] if limit else a, 0, 0), (b, 0, 0)
    start = len(os.path.commonprefix([a, b]))
    end = len(os.path.commonprefix([a[start:][::-1], b[start:][::-1]]))
    cut = start - CONTEXT if start > CONTEXT + 6 and max(len(a), len(b)) > (limit or 60) else 0

    def piece(text: str) -> tuple[str, int, int]:
        shown = ("…" if cut else "") + text[cut:]
        first, last = start - cut + bool(cut), len(shown) - end
        if limit and len(shown) > limit:
            shown = shown[: limit - 1] + "…"
        return shown, min(first, len(shown)), min(last, len(shown))

    return piece(a), piece(b)


class ChangeDelegate(QStyledItemDelegate):
    """Dibuja un valor con fondo en la parte que cambió. En `Qt.UserRole`: (desde, hasta)."""

    def paint(self, painter: QPainter, option, index) -> None:
        span = index.data(Qt.UserRole)
        if not span or span[0] >= span[1]:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        area = option.rect.adjusted(6, 0, -4, 0)
        layout = QTextLayout(text, opt.font)
        wrap = QTextOption()
        wrap.setWrapMode(QTextOption.NoWrap)
        layout.setTextOption(wrap)
        mark = QTextLayout.FormatRange()
        mark.start, mark.length = span[0], span[1] - span[0]
        style = QTextCharFormat()
        style.setBackground(QColor(tema.CAUTION_SOFT if index.column() == 0 else tema.POSITIVE))
        style.setForeground(QColor(tema.CAUTION if index.column() == 0 else tema.POSITIVE_TEXT))
        mark.format = style
        layout.setFormats([mark])
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(100_000)
        layout.endLayout()
        painter.save()
        painter.setClipRect(area)
        painter.setPen(QColor(tema.TEXT))
        layout.draw(painter, QPointF(area.x(), area.y() + (area.height() - line.height()) / 2))
        painter.restore()


def shown(value: Any, decimals: int = 0) -> str:
    """Un valor en un renglón. Los números llevan al menos esa cantidad de decimales, hasta 4; si tienen más, se ven todos."""
    if isinstance(value, float) and value == value and abs(value) < 1e15:
        text = format(Decimal(repr(value)), f",.{max(min(decimals, 4), _decimals(value))}f")
        return text.translate(str.maketrans(",.", ".,"))
    return _marked(value)


def _decimals(value: Any) -> int:
    if not isinstance(value, float) or value != value or abs(value) >= 1e15:
        return 0
    exact = Decimal(repr(value)).normalize()
    places = max(0, -exact.as_tuple().exponent)
    # Con más de 15 es el resto de una cuenta, como 0,30000000000000004: alcanza con las primeras cuatro cifras.
    return places if places <= 15 else max(4, 3 - exact.adjusted())


def is_right(kind: str) -> bool:
    return limpieza.kind_of(kind) in ("numero", "fecha")


def fill_examples(table: QTableWidget, name: str, source: str, outcome: Outcome, only_lost: bool = False) -> None:
    """Los valores antes y después, y cómo quedó cada uno."""
    rows = [r for r in outcome.rows if not only_lost or r[2] == LOST][:MOST_ROWS]
    table.setColumnCount(3)
    table.setHorizontalHeaderLabels([name, f"{name}{limpieza.SUFFIX}" if name != "Antes" else "Después", "Estado"])
    table.setRowCount(len(rows))
    sides = (Qt.AlignRight if is_right(source) else Qt.AlignLeft, Qt.AlignRight if is_right(outcome.kind) else Qt.AlignLeft, Qt.AlignLeft)
    for c, side in enumerate(sides):
        table.horizontalHeaderItem(c).setTextAlignment(side | Qt.AlignVCenter)
    raw_decimals = max((_decimals(raw) for raw, _new, _state in rows), default=0)
    for r, (raw, new, state) in enumerate(rows):
        left, right = compared(raw, new) if isinstance(raw, str) and isinstance(new, str) else (
            (shown(raw, raw_decimals), 0, 0), (shown(new, outcome.decimals), 0, 0))
        for c, (text, first, last) in enumerate((left, right)):
            value = (raw, new)[c]
            cell = QTableWidgetItem("Vacío" if value is None else text)
            cell.setData(Qt.UserRole, (first, last))
            cell.setTextAlignment(sides[c] | Qt.AlignVCenter)
            cell.setToolTip(visible(value, 600))
            if value is None:
                cell.setForeground(QColor(tema.CAUTION if state == LOST else tema.MUTED))
            table.setItem(r, c, cell)
        cell = QTableWidgetItem(state)
        cell.setData(piezas.TONE_ROLE, _TONES[state])
        table.setItem(r, 2, cell)
    head = table.horizontalHeader()
    head.setSectionResizeMode(QHeaderView.Stretch)
    head.setSectionResizeMode(2, QHeaderView.Fixed)
    table.setColumnWidth(2, 128)


def dress_examples(table: QTableWidget) -> None:
    table.setObjectName("tbl_clean_examples")
    table.setItemDelegate(ChangeDelegate(table))
    table.setItemDelegateForColumn(2, piezas.PillDelegate(table))


class NameDelegate(QStyledItemDelegate):
    """Una raya al costado de la fila elegida."""

    def paint(self, painter: QPainter, option, index) -> None:
        super().paint(painter, option, index)
        if option.state & QStyle.State_Selected:
            painter.fillRect(QRectF(option.rect.x(), option.rect.y() + 1, 3, option.rect.height() - 2), QColor(tema.ACTION))


def paint_badge(painter: QPainter, area: QRectF, op: str, ratio: float = 1.0) -> None:
    """El ícono de una acción, sobre el color de su categoría."""
    category, picture = _ICONS[limpieza.base(op)]
    back, ink = tema.ACTION_COLORS[category]
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(back))
    painter.drawRoundedRect(area, 6, 6)
    if picture.startswith("«"):
        face = font(QFont.DemiBold)
        face.setPixelSize(round(area.height() * (0.46 if len(picture) < 5 else 0.38)))
        painter.setFont(face)
        painter.setPen(QColor(ink))
        painter.drawText(area, Qt.AlignCenter, picture[1:-1])
    else:
        side = round(area.height() * 0.62)
        spot = QPointF(area.center().x() - side / 2, area.center().y() - side / 2)
        painter.drawPixmap(spot, iconos.pixmap(picture, ink, side, ratio))
    painter.restore()


def badge(op: str, size: int, ratio: float) -> QPixmap:
    out = QPixmap(round(size * ratio), round(size * ratio))
    out.setDevicePixelRatio(ratio)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    paint_badge(painter, QRectF(0, 0, size, size), op, ratio)
    painter.end()
    return out


class ActionDelegate(QStyledItemDelegate):
    """Una acción con su ícono, su nombre y qué hace. Los títulos de las categorías van con el color de sus acciones."""

    BADGE, PAD = 30, 7

    def _detail(self, index) -> str:
        return index.data(Qt.UserRole + 1) or ""

    def sizeHint(self, option, index) -> QSize:
        if not index.data(Qt.UserRole):
            return QSize(100, 30)
        width = option.widget.viewport().width() - self.BADGE - 3 * self.PAD - 4
        room = QFontMetrics(font(points=tema.PT_SMALL)).boundingRect(QRect(0, 0, max(80, width), 200), Qt.TextWordWrap, self._detail(index)).height()
        return QSize(100, max(self.BADGE, QFontMetrics(font(QFont.DemiBold)).height() + room + 1) + 2 * self.PAD)

    def paint(self, painter: QPainter, option, index) -> None:
        area, op = QRectF(option.rect), index.data(Qt.UserRole)
        painter.save()
        if not op:
            painter.setPen(QColor(tema.ACTION_COLORS.get(index.data(Qt.UserRole + 2), ("", tema.MUTED))[1]))
            painter.setFont(font(QFont.Bold, tema.PT_SMALL))
            painter.drawText(area.adjusted(self.PAD, 8, 0, -2), Qt.AlignLeft | Qt.AlignVCenter, index.data(Qt.DisplayRole))
            painter.restore()
            return
        chosen = bool(option.state & QStyle.State_Selected)
        if chosen or option.state & QStyle.State_MouseOver:
            painter.fillRect(area, QColor(tema.SELECTED if chosen else tema.HOVER))
        if chosen:
            painter.fillRect(QRectF(area.x(), area.y(), 3, area.height()), QColor(tema.ACTION))
        painter.restore()
        paint_badge(painter, QRectF(area.x() + self.PAD + 2, area.y() + self.PAD, self.BADGE, self.BADGE), op, painter.device().devicePixelRatioF())
        painter.save()
        text = area.adjusted(self.BADGE + 2 * self.PAD + 4, self.PAD - 1, -self.PAD, 0)
        bold = font(QFont.DemiBold)
        painter.setFont(bold)
        painter.setPen(QColor(tema.SELECTED_TEXT if chosen else tema.TEXT))
        height = QFontMetrics(bold).height()
        painter.drawText(QRectF(text.x(), text.y(), text.width(), height), Qt.AlignLeft | Qt.AlignVCenter, index.data(Qt.DisplayRole))
        painter.setFont(font(points=tema.PT_SMALL))
        painter.setPen(QColor(tema.MUTED))
        painter.drawText(text.adjusted(0, height, 0, 0), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self._detail(index))
        painter.restore()


class ActionPicker(QFrame):
    """Buscador de acciones: primero las sugeridas y después las demás que sirven para el campo, por categoría."""

    picked = pyqtSignal(str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("CalendarPopup")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.txt_find = QLineEdit()
        self.txt_find.setPlaceholderText("Buscar: pesos, espacios, promedio…")
        self.txt_find.setAccessibleName("Buscar una acción")
        set_hint_color(self.txt_find)
        self.list = QListWidget()
        self.list.setObjectName("FieldList")
        self.list.setAccessibleName("Acciones")
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setMouseTracking(True)
        self.list.setItemDelegate(ActionDelegate(self.list))
        lay.addWidget(self.txt_find)
        lay.addWidget(self.list)
        self.txt_find.textChanged.connect(self._filter)
        self.txt_find.returnPressed.connect(self._accept)
        self.txt_find.installEventFilter(self)
        self.list.itemClicked.connect(lambda _i: self._accept())
        self.list.itemActivated.connect(lambda _i: self._accept())

    def open(self, below: QWidget, suggested: Iterable[str], others: Iterable[str]) -> None:
        self.list.clear()
        self.txt_find.clear()
        others = set(others)
        for category, title, ops in (("", "Sugeridas", list(suggested)),
                                     *((key, title, [op for op in ops if op in others]) for key, title, ops in CATEGORIES)):
            if not ops:
                continue
            head = QListWidgetItem(title)
            head.setFlags(Qt.NoItemFlags)
            head.setData(Qt.UserRole + 2, category)
            self.list.addItem(head)
            for op in ops:
                known = limpieza.BY_KEY[op]
                numeric = op.startswith("numero_")
                item = QListWidgetItem(known.name)
                item.setData(Qt.UserRole, op)
                item.setData(Qt.UserRole + 1, known.tip)
                item.setData(Qt.AccessibleTextRole, f"{known.name}. {known.tip}" + (" Convertir a número." if numeric else ""))
                item.setToolTip(known.tip)
                self.list.addItem(item)
        width = max(350, below.width())
        self.setFixedSize(width, 440)
        self._filter("")
        spot = below.mapToGlobal(QPoint(below.width() - width, below.height() + 2))
        area = below.screen().availableGeometry() if hasattr(below, "screen") else below.window().windowHandle().screen().availableGeometry()
        self.move(max(area.left(), spot.x()), max(area.top(), min(spot.y(), area.bottom() - self.height())))
        self.show()
        self.txt_find.setFocus()

    def _filter(self, text: str) -> None:
        wanted, category, head, seen = _plain(text).split(), "", None, False
        for i in range(self.list.count()):
            item = self.list.item(i)
            op = item.data(Qt.UserRole)
            if not op:
                if head is not None:
                    head.setHidden(not seen)
                category, head, seen = item.text(), item, False
                continue
            words = _plain(f"{item.text()} {item.data(Qt.UserRole + 1)} {category} {_WORDS.get(op, '')}")
            item.setHidden(not all(w in words for w in wanted))
            seen = seen or not item.isHidden()
        if head is not None:
            head.setHidden(not seen)
        self._move(0)

    def _move(self, step: int) -> None:
        rows = [i for i in range(self.list.count()) if not self.list.item(i).isHidden() and self.list.item(i).data(Qt.UserRole)]
        if not rows:
            self.list.setCurrentRow(-1)
            return
        now = self.list.currentRow()
        at = rows.index(now) + step if now in rows and step else 0
        self.list.setCurrentRow(rows[max(0, min(at, len(rows) - 1))])

    def eventFilter(self, widget, event) -> bool:
        if event.type() == event.KeyPress and event.key() in (Qt.Key_Down, Qt.Key_Up):
            self._move(1 if event.key() == Qt.Key_Down else -1)
            return True
        return False

    def _accept(self) -> None:
        item = self.list.currentItem()
        op = item.data(Qt.UserRole) if item is not None and not item.isHidden() else None
        if op:
            self.hide()
            self.picked.emit(op)


class CleanPanel(piezas.DetailPanel):
    """`edited`: operaciones nuevas de uno o varios campos. `original_toggled`: si se exporta el campo sin limpiar.

    `values_wanted`: hace falta calcular, sobre todas las filas, el promedio, la moda o los límites de un campo.
    """

    edited = pyqtSignal(dict)
    original_toggled = pyqtSignal(list, bool)
    dismissed = pyqtSignal()  # cambió cuántas sugerencias quedan
    values_wanted = pyqtSignal(str, tuple)
    output_requested = pyqtSignal()
    values_changed = pyqtSignal()
    table_wanted = pyqtSignal(str)  # campo del que se quiere editar la tabla de reemplazos

    def __init__(self) -> None:
        self._key: Any = None
        self._rows: list[CleanRow] = []
        self._samples: Optional[Samples] = None
        self._suggestions: dict[str, limpieza.Suggestion] = {}
        self._outcomes: dict[tuple[str, tuple[str, ...]], Outcome] = {}
        self._values: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {}  # lo ya calculado
        self._dismissed: dict[Any, set[str]] = {}  # por archivo, los campos en los que se decidió no seguir la sugerencia
        self._query = self._shown = ""
        self._syncing = self._low = self._narrow = self._only_lost = False
        self._message = ""

        self.scope = piezas.Segment(((ALL, "Todos"), (CHANGES, "Con cambios"), (REVIEW, "Con avisos")), "Qué campos se ven")
        for key, tip in (
            (ALL, "Todos los campos del archivo."),
            (CHANGES, "Los campos a los que les agregaste alguna acción."),
            (REVIEW, "Los campos con valores que no se pueden convertir, o con números que se leen de dos maneras. Según una muestra."),
        ):
            self.scope.buttons[key].setToolTip(tip)
        self.scope.chosen.connect(self.show_only)
        table = piezas.list_table("Campos y sus acciones", COLUMNS, stretch=DOES, pill=STATE, optional=ORIGINAL)
        table.setObjectName("tbl_clean")
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.setItemDelegateForColumn(NAME, NameDelegate(table))
        table.share_width((ORIGINAL, LOOKS, DOES))
        rows = piezas.RowsView("Ver solo los avisos", "Valores antes y después")
        rows.lbl_title.setText("Antes y después")
        self.examples = rows.table
        dress_examples(self.examples)
        self.banner = QLabel("")
        self.banner.setObjectName("WarnBox")
        self.banner.setTextFormat(Qt.PlainText)
        self.banner.setWordWrap(True)
        rows.layout().insertWidget(1, self.banner)
        self.lbl_tally = QLabel("")
        self.lbl_tally.setProperty("class", "Muted")
        rows.layout().addWidget(self.lbl_tally)
        self.btn_only = rows.button
        self.btn_only.clicked.connect(self._toggle_only)
        super().__init__([], table, self._build_side(), rows, "las acciones")
        self.picker = ActionPicker(self)
        self.picker.picked.connect(self.add_action)
        self.btn_output.clicked.connect(lambda: self.output_requested.emit())
        self.side.setMinimumWidth(290)
        self.split.setSizes([700, 324])
        table.itemSelectionChanged.connect(self._show_chosen)
        self.load(None, [], None)

    def _build_side(self) -> piezas.SideCard:
        side = piezas.SideCard("Limpieza", "limpieza")
        self.lbl_name = side.lbl_title
        self.lbl_kind = piezas.type_pill()
        side.head.addWidget(self.lbl_kind)
        self.page = side.scroll.widget()
        self.lbl_hint = QLabel("")
        self.lbl_hint.setProperty("class", "Muted")
        self.lbl_hint.setTextFormat(Qt.PlainText)
        self.lbl_hint.setWordWrap(True)
        side.body.addWidget(self.lbl_hint)
        self.btn_apply = QPushButton("Aplicar la sugerencia")
        self.btn_apply.setObjectName("AccentBtn")
        self.btn_apply.setToolTip("Suma lo sugerido a los campos elegidos. Lo que ya elegiste no cambia.")
        self.btn_apply.clicked.connect(self._apply_suggested)
        side.body.addWidget(self.btn_apply)
        self.btn_dismiss = QPushButton("Descartar la sugerencia")
        self.btn_dismiss.setToolTip("Deja de sugerirlo para estos campos. La acción se puede agregar igual, cuando quieras.")
        self.btn_dismiss.clicked.connect(lambda: self._dismiss_all(self.chosen_rows()))
        side.body.addWidget(self.btn_dismiss)
        self.steps = QVBoxLayout()
        self.steps.setSpacing(6)
        side.body.addLayout(self.steps)
        self.step_cards: dict[str, QFrame] = {}
        self.btn_add = QPushButton("+ Agregar acción…")
        self.btn_add.setObjectName("AccentBtn")
        self.btn_add.setToolTip("Busca entre las acciones que sirven para este tipo de campo.")
        self.btn_add.clicked.connect(self._open_picker)
        side.body.addWidget(self.btn_add)
        title = QLabel("Tipo de dato")
        title.setProperty("class", "FieldTitle")
        self.cmb_type = QComboBox()
        self.cmb_type.setAccessibleName("Tipo de dato de la copia limpia")
        self.cmb_type.setToolTip("Convierte el campo a otro tipo en la copia limpia. Lo que no se puede convertir queda vacío y se avisa.")
        ignore_wheel(self.cmb_type)
        self.cmb_type.activated.connect(lambda _i: self._convert(self.cmb_type.currentData()))
        side.body.addWidget(title)
        side.body.addWidget(self.cmb_type)
        self.lbl_format = QLabel("Formato del número")
        self.lbl_format.setProperty("class", "FieldTitle")
        self.format = piezas.Segment((("numero_coma", "1.234,56"), ("numero_punto", "1,234.56"), ("numero_mixto", "Ambos")), "Formato del número")
        for key, tip in (("numero_coma", "La coma separa los decimales."), ("numero_punto", "El punto separa los decimales."),
                         ("numero_mixto", "Hay valores de las dos maneras: cada uno se lee con su separador.")):
            self.format.buttons[key].setToolTip(tip)
        self.format.chosen.connect(self.add_action)
        self.lbl_coins = QLabel("Se quitan los símbolos de moneda.")
        self.lbl_coins.setProperty("class", "Muted")
        self.lbl_coins.setWordWrap(True)
        for widget in (self.lbl_format, self.format, self.lbl_coins):
            side.body.addWidget(widget)
        side.add_section("Columnas de salida", "exportar")
        self.original = piezas.Segment(((True, "Original y copia"), (False, "Solo copia")), "Columnas de salida")
        self.original.chosen.connect(lambda on: self.original_toggled.emit([row.name for row in self.chosen_rows()], on))
        side.body.addWidget(self.original)
        self.columns_box = QVBoxLayout()
        self.columns_box.setSpacing(4)
        side.body.addLayout(self.columns_box)
        side.body.addStretch(1)
        self.btn_output = QPushButton("Ver salida preparada")
        self.btn_output.setObjectName("PrimaryBtn")
        self.btn_output.setToolTip("Muestra las primeras filas tal como van a quedar.")
        self.btn_reset = QPushButton("Quitar limpieza de este campo")
        self.btn_reset.setToolTip("El campo vuelve a salir como está.")
        self.btn_reset.clicked.connect(self._reset_chosen)
        side.layout().addWidget(self.btn_output)
        side.layout().addWidget(self.btn_reset)
        return side

    # -- datos ----------------------------------------------------------------

    def load(
        self, key: Any, rows: list[CleanRow], samples: Optional[Samples], message: str = "",
        values: Optional[dict[tuple[str, tuple[str, ...]], tuple[str, ...]]] = None,
    ) -> None:
        """Muestra los campos de un archivo. Si ya los mostraba, conserva lo elegido y solo actualiza lo que cambió.

        `values`: las limpiezas de esos campos que ya se calcularon sobre todas las filas.
        """
        same = key == self._key and [r.name for r in rows] == [r.name for r in self._rows]
        old, had_samples = {r.name: r for r in self._rows}, self._samples
        self._key, self._rows, self._samples = key, rows, samples
        if samples is not had_samples:
            self._outcomes.clear()
            self._values.clear()
            self._suggestions = {
                name: limpieza.suggest(s.values, s.html) for name, s in (samples or {}).items() if limpieza.kind_of(s.kind) == "texto"
            }
        self._values.update(values or {})
        self._syncing = True
        try:
            if not same:
                self._shown = ALL
                self.table.clearSelection()
                self.table.setRowCount(len(rows))
                for r in range(len(rows)):
                    for c in range(len(COLUMNS)):
                        self.table.setItem(r, c, QTableWidgetItem())
            for r, row in enumerate(rows):
                if not same or samples is not had_samples or old.get(row.name) != row:
                    self._fill_row(r, row)
            self.table.fit()
        finally:
            self._syncing = False
        self._message = message
        self._refresh(keep=same)

    def _refresh(self, keep: bool = True) -> None:
        self._name_scope()
        self._apply_filter(keep)
        if self._rows and not self.table.selectedItems():
            self.select(self._first_visible())
        self._show_chosen()

    def _name_scope(self) -> None:
        """Los títulos de «Todos / Con cambios / Con avisos». En una ventana angosta van cortos y sin la cantidad."""
        for key, title, short in ((ALL, "Todos", "Todos"), (CHANGES, "Con cambios", "Cambios"), (REVIEW, "Con avisos", "Avisos")):
            count = cqvd.format_number(sum(self._fits(row, key) for row in self._rows))
            self.scope.set_text(key, short if self._narrow else f"{title} ({count})" if self._rows else title)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._narrow != (self.width() < 700):
            self._narrow = not self._narrow
            self._name_scope()

    def set_values(self, key: Any, name: str, ops: tuple[str, ...], resolved: tuple[str, ...]) -> None:
        """Llegó lo que se había pedido con `values_wanted`."""
        if key != self._key:
            return
        self._values[name, ops] = resolved
        self._outcomes.pop((name, ops), None)
        r = self.row_of(name)
        if r >= 0:
            self._fill_row(r, self._rows[r])
        self._refresh()
        self.values_changed.emit()

    def set_low(self, low: bool) -> None:
        if low != self._low:
            self._low = low
            self.btn_output.setVisible(not low)
            self.lbl_tally.setVisible(not low)
            self.banner.setVisible(not low and bool(self.banner.text()))
            self.split.setSizes([10000, self.side.minimumWidth() + 14] if low else [700, 324])

    def row_of(self, name: str) -> int:
        """Fila de la tabla en la que está un campo, o -1."""
        return next((r for r, row in enumerate(self._rows) if row.name == name), -1)

    def _first_visible(self) -> int:
        return next((r for r in range(len(self._rows)) if not self.table.isRowHidden(r)), -1)

    def sample(self, name: str) -> "analisis.Sample":
        return (self._samples or {}).get(name) or analisis.Sample([])

    def outcome(self, row: CleanRow, ops: tuple[str, ...]) -> Outcome:
        """Qué le hacen `ops` a la muestra del campo. Se guarda: la muestra puede tener textos largos."""
        key = (row.name, ops)
        if key not in self._outcomes:
            sample = self.sample(row.name)
            if limpieza.problem(ops, sample.kind):  # vienen de otro archivo, donde el campo es de otro tipo
                ops = ()
            waiting = bool(limpieza.CALCULATED & set(ops)) and key not in self._values
            final = self._values.get(key) or limpieza.resolve([op for op in ops if op not in limpieza.CALCULATED], sample.kind)
            if waiting:
                self.values_wanted.emit(row.name, ops)
            rows = []
            for raw, new in zip(sample.values, limpieza.clean_batch(sample.values, final) if ops else sample.values):
                if limpieza.PREVIOUS in ops and (new is None or isinstance(new, str) and not new.strip()):
                    rows.append((raw, PREVIOUS_TEXT, LOST if limpieza.not_converted(raw, None, final) else FILLED))
                    continue
                empty = raw is None or isinstance(raw, str) and not raw.strip()
                if limpieza.not_converted(raw, new, final):
                    state = LOST
                elif empty and new is not None and new != raw:
                    state = FILLED
                elif new is None:
                    state = SAME if raw is None else EMPTIED
                elif isinstance(raw, str) != isinstance(new, str) or isinstance(new, bool) and not isinstance(raw, bool):
                    state = CONVERTED
                else:
                    state = SAME if new == raw else CHANGED
                rows.append((raw, new, state))
            rows.sort(key=lambda r: _RANK[r[2]])
            states = [state for _raw, _new, state in rows]
            self._outcomes[key] = Outcome(
                tuple(rows), limpieza.result_type(final, sample.kind), states.count(LOST), states.count(FILLED),
                sum(s in (CONVERTED, CHANGED, EMPTIED) for s in states), max((_decimals(new) for _r, new, _s in rows), default=0), waiting,
            )
        return self._outcomes[key]

    # -- sugerencias ----------------------------------------------------------

    def dismiss(self, name: str, on: bool = True) -> None:
        """La persona decidió no seguir la sugerencia de ese campo."""
        names = self._dismissed.setdefault(self._key, set())
        (names.add if on else names.discard)(name)
        r = self.row_of(name)
        if r >= 0:
            self._fill_row(r, self._rows[r])
        self._refresh()

    def _ignored(self, row: CleanRow) -> bool:
        return bool(row.blocker) or row.name in self._dismissed.get(self._key, ())

    def suggestion(self, name: str) -> limpieza.Suggestion:
        return self._suggestions.get(name, limpieza.Suggestion())

    def pending(self, row: CleanRow) -> tuple[str, ...]:
        """Lo sugerido que falta aplicar. Lo que ya se eligió manda."""
        if self._ignored(row) or self.alone(row):
            return ()
        groups = {limpieza.BY_KEY[limpieza.base(op)].group for op in row.ops} - {""}
        return tuple(op for op in self.suggestion(row.name).ops if op not in row.ops and limpieza.BY_KEY[op].group not in groups)

    def alone(self, row: CleanRow) -> str:
        """«vacía», «casi» o «única» si conviene no exportar la columna: no dice nada de una fila a otra."""
        return "" if self._ignored(row) or not row.exported or row.ops else self.sample(row.name).alone

    def doubt(self, row: CleanRow) -> str:
        """Si los números de un campo se pueden leer de dos maneras y falta elegir, las dos lecturas."""
        suggestion = self.suggestion(row.name)
        if self._ignored(row) or not suggestion.doubt or limpieza.result_type(row.ops) != "string":
            return ""
        comma, dot = (visible(n) for n in suggestion.readings)
        return f"«{visible(suggestion.doubt)}» es {comma} con coma decimal, o {dot} con punto decimal."

    def with_suggestion(self, rows: Iterable[CleanRow]) -> dict[str, tuple[str, ...]]:
        return {row.name: limpieza.normalize([*row.ops, *extra]) for row in rows if (extra := self.pending(row))}

    def to_review(self) -> list[CleanRow]:
        """Los campos en los que hay algo sugerido o para decidir."""
        return [row for row in self._rows if self.pending(row) or self.doubt(row) or self.alone(row)]

    def rows(self) -> list[CleanRow]:
        return list(self._rows)

    # -- tabla ----------------------------------------------------------------

    def state(self, row: CleanRow) -> tuple[str, str, str]:
        """La etiqueta de un campo: texto, tono y explicación."""
        done = self.outcome(row, row.ops)
        if row.blocker:
            return "No se puede", piezas.NEUTRAL, row.blocker
        if wrong := limpieza.problem(row.ops, self.sample(row.name).kind):
            return "No sirve", piezas.CAUTION, f"{wrong}. No se va a limpiar."
        if done.waiting:
            return "Calculando…", piezas.NEUTRAL, "Se están leyendo todas las filas del campo."
        if done.lost:
            what = "valor de la muestra no se puede" if done.lost == 1 else "valores de la muestra no se pueden"
            return cqvd.format_number(done.lost) + (" aviso" if done.lost == 1 else " avisos"), piezas.CAUTION, f"{done.lost} {what} convertir."
        if self.doubt(row):
            return "Elegir", piezas.CAUTION, self.doubt(row)
        if row.ops:
            return "Listo", piezas.OK, "Se genera la columna _LIMPIO."
        if self.pending(row) or self.alone(row):
            why = "; ".join(self.suggestion(row.name).reasons) or alone_text(self.sample(row.name)).rstrip(".")
            return "Sugerido", piezas.INFO, f"{why[:1].upper()}{why[1:]}."
        return ("Original", piezas.NEUTRAL, "Sale como está.") if row.exported else ("No sale", piezas.NEUTRAL, "No se exporta.")

    def _fill_row(self, r: int, row: CleanRow) -> None:
        pill, tone, tip = self.state(row)
        extra, alone = self.pending(row), self.alone(row)
        if row.ops:
            does = brief(row.ops)
        elif alone:
            does = "Se sugiere: no exportar"
        elif self.doubt(row):
            does = "Elegir el decimal"
        else:
            does = f"Se sugiere: {brief(extra).lower()}" if extra else ("Sin cambios" if row.exported else "No se exporta")
        result = self.outcome(row, row.ops or extra)
        rows = [x for x in result.rows if x[2] != LOST] or result.rows
        raw, new, _state = rows[0] if rows else (None, None, SAME)
        left = right = "Vacío"
        if isinstance(raw, str) and isinstance(new, str):
            left, right = (part[0] for part in compared(raw, new, 40))
        else:
            left = left if raw is None else shown(raw, _decimals(raw))
            right = right if new is None else shown(new, result.decimals)
        if not row.ops:  # una sugerencia todavía no cambia nada
            new, right = raw, left
        full = limpieza.describe(row.ops or extra)
        for c, (text, note, color) in enumerate((
            (row.name, row.name, tema.TEXT), (left, visible(raw, 400), tema.TEXT), (right, visible(new, 400), tema.TEXT if row.ops else tema.MUTED),
            (does, "\n".join(filter(None, (full, tip))), tema.TEXT if row.ops else tema.MUTED), (pill, tip, ""),
        )):
            cell = self.table.item(r, c)
            cell.setText(text)
            cell.setToolTip(note)
            if color:
                cell.setForeground(QColor(color))
        self.table.item(r, LOOKS).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.item(r, STATE).setData(piezas.TONE_ROLE, tone)
        bold = self.table.font()
        bold.setBold(True)
        self.table.item(r, NAME).setFont(bold)

    # -- qué campos se ven ----------------------------------------------------

    def filter_fields(self, query: str) -> None:
        same, self._query = query == self._query, query
        self._apply_filter(keep=same)
        self._show_chosen()  # un campo que quedó oculto deja de estar elegido

    def show_only(self, key: str) -> None:
        """Todos los campos, los que tienen acciones o los que hay que revisar."""
        self._shown = key
        self._apply_filter()
        if not self.chosen_rows():
            self.select(self._first_visible())
        self._show_chosen()

    def _fits(self, row: CleanRow, key: str) -> bool:
        return not key or (bool(row.ops) if key == CHANGES else bool(self.doubt(row) or self.outcome(row, row.ops).lost))

    def _apply_filter(self, keep: bool = False) -> None:
        """`keep`: el campo que se está editando no desaparece aunque ya no corresponda al filtro."""
        chosen = {i.row() for i in self.table.selectedIndexes()}
        found = 0
        for r, row in enumerate(self._rows):
            hidden = self._query not in row.name.lower() or not (self._fits(row, self._shown) or keep and r in chosen)
            found += not hidden
            self.table.setRowHidden(r, hidden)
        self.scope.set(self._shown)
        self.scope.setEnabled(bool(self._rows))
        text = self._message
        if not text and self._rows and not found:
            text = "Ningún campo tiene ese nombre." if self._query else {
                CHANGES: "Todavía no elegiste ninguna acción.", REVIEW: "Ningún campo tiene avisos: no hay nada para corregir.",
            }.get(self._shown, "")
            if self._query and self._shown:
                text = "Ningún campo de este grupo tiene ese nombre."
        self.lbl_empty.setText(text)
        self.lbl_empty.setVisible(bool(text))

    # -- campo elegido --------------------------------------------------------

    def _picked(self) -> list[CleanRow]:
        rows = sorted({i.row() for i in self.table.selectedIndexes() if not self.table.isRowHidden(i.row())})
        return [self._rows[r] for r in rows if r < len(self._rows)]

    def chosen_rows(self) -> list[CleanRow]:
        """Los campos elegidos que se pueden limpiar."""
        return [row for row in self._picked() if not row.blocker]

    def _show_chosen(self) -> None:
        if self._syncing:
            return
        picked, rows = self._picked(), self.chosen_rows()
        one = rows[0] if len(rows) == 1 else None
        self.page.setEnabled(bool(rows))
        self.lbl_name.setText(picked[0].name if len(picked) == 1 else f"{len(picked)} campos elegidos" if picked else "Limpieza")
        kinds = {limpieza.kind_of(self.sample(row.name).kind) for row in picked}
        piezas.set_type(self.lbl_kind, kinds.pop() if len(kinds) == 1 else "")
        self._show_steps(rows)
        pending = self.with_suggestion(rows)
        hint = ""
        if len(picked) == 1 and picked[0].blocker:
            hint = f"No se puede limpiar: {picked[0].blocker}."
        elif one and self.alone(one):
            hint = alone_text(self.sample(one.name))
            hint += " Conviene no exportarla."
        elif one and pending:
            hint = f"Todavía no se aplica. Se sugiere: {limpieza.describe(self.pending(one))}."
        elif rows and not any(row.ops for row in rows):
            hint = "Sin acciones: sale como está."
        elif rows:
            hint = "Acciones aplicadas, en este orden:"
        self.lbl_hint.setText(hint)
        self.lbl_hint.setVisible(bool(hint))
        alone = any(self.alone(row) for row in rows)
        self.btn_apply.setText("No exportar la columna" if one and alone else "Aplicar la sugerencia" if one else "Aplicar las sugerencias")
        self.btn_apply.setVisible(bool(pending) or alone)
        self.btn_dismiss.setText("Descartar la sugerencia" if one else "Descartar las sugerencias")
        self.btn_dismiss.setVisible(bool(pending) or alone)
        # El formato se elige si ya se convierte a número o si hay que decidir cómo leerlo.
        styles = {next((op for op in row.ops if op.startswith("numero_")), "") for row in rows}
        self._show_types(rows)
        numeric = bool(rows) and ("" not in styles or any(self.doubt(row) for row in rows))
        for widget in (self.lbl_format, self.format, self.lbl_coins):
            widget.setVisible(numeric)
        self.format.set(styles.pop() if len(styles) == 1 else None)
        exported = {row.exported for row in rows}
        cleaned = any(row.ops for row in rows)
        self.original.set_text(True, "Original y copia" if cleaned else "Exportar")
        self.original.set_text(False, "Solo copia" if cleaned else "No exportar")
        self.original.set(exported.pop() if len(exported) == 1 else None)
        self.btn_reset.setEnabled(cleaned)
        self.btn_reset.setText("Quitar limpieza de este campo" if len(rows) < 2 else f"Quitar limpieza de {len(rows)} campos")
        self.btn_output.setEnabled(bool(self._rows))
        self._show_columns(rows)
        self._only_lost = False
        self._show_examples(rows)

    def _show_types(self, rows: list[CleanRow]) -> None:
        """A qué tipos se pueden pasar los campos elegidos, y cuál tienen ahora."""
        own = {limpieza.kind_of(self.sample(row.name).kind) for row in rows}
        now = {limpieza.kind_of(self._final_kind(row)) for row in rows}
        fits = {kind: any(self.applicable(row, op) for row in rows) for kind, op in TYPE_OPS.items()}
        self.cmb_type.clear()
        for kind, name in KINDS.items():
            if kind in own or fits[kind]:
                self.cmb_type.addItem(f"{name} (como está)" if own == {kind} else name, kind)
        self.cmb_type.setCurrentIndex(self.cmb_type.findData(next(iter(now))) if len(now) == 1 else -1)
        self.cmb_type.setEnabled(self.cmb_type.count() > 1)

    def _convert(self, kind: str) -> None:
        """Pasa los campos elegidos a otro tipo, o los deja en el suyo."""
        changes = {}
        for row in self.chosen_rows():
            if kind == limpieza.kind_of(self._final_kind(row)):
                continue
            own = limpieza.kind_of(self.sample(row.name).kind)
            left = tuple(op for op in row.ops if limpieza.BY_KEY[limpieza.base(op)].group != "tipo")
            if kind != own:
                ops = self.applicable(row, self._number_style(row) if kind == "numero" else TYPE_OPS[kind])
            else:  # lo que era para el tipo anterior deja de servir
                ops = tuple(op for op in left if not limpieza.problem((op,), self.sample(row.name).kind))
            if ops is not None and ops != row.ops:
                changes[row.name] = ops
        if changes:
            self.edited.emit(changes)
        else:
            self._show_types(self.chosen_rows())

    def _number_style(self, row: CleanRow) -> str:
        """Con qué separador se leen más valores. Si empatan, con coma."""
        values = [v for v in self.sample(row.name).values if isinstance(v, str)]
        return max(limpieza.NUMBERS, key=lambda style: sum(limpieza.to_number(v, style) is not None for v in values))

    @staticmethod
    def _empty(layout) -> None:
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _show_steps(self, rows: list[CleanRow]) -> None:
        """Una tarjeta por acción. Con varios campos, dice en cuántos está."""
        self._empty(self.steps)
        self.step_cards = {}
        every = sorted({op for row in rows for op in row.ops}, key=limpieza.position)
        for n, op in enumerate(every, 1):
            title, detail = action_title(op)
            have = sum(op in row.ops for row in rows)
            if have < len(rows):
                detail = " · ".join(filter(None, (detail, f"en {have} de {len(rows)} campos")))
            card = QFrame()
            card.setObjectName("StepCard")
            card.setToolTip(limpieza.BY_KEY[limpieza.base(op)].tip)
            lay = QHBoxLayout(card)
            lay.setContentsMargins(8, 6, 4, 6)
            lay.setSpacing(8)
            number = QLabel(str(n))
            number.setObjectName("StepNumber")
            number.setAlignment(Qt.AlignCenter)
            picture = QLabel()
            picture.setPixmap(badge(op, 26, self.devicePixelRatioF()))
            texts = QVBoxLayout()
            texts.setSpacing(1)
            name = QLabel(title)
            name.setObjectName("StepTitle")
            name.setWordWrap(True)
            texts.addWidget(name)
            if detail:
                more = QLabel(detail)
                more.setProperty("class", "Muted")
                more.setTextFormat(Qt.PlainText)
                more.setWordWrap(True)
                texts.addWidget(more)
            remove = QToolButton()
            remove.setObjectName("StepRemove")
            remove.setText("✕")
            remove.setToolTip(f"Quitar «{title}»")
            remove.setAccessibleName(f"Quitar «{title}»")
            remove.clicked.connect(lambda _on, o=op: self.remove_action(o))
            lay.addWidget(number, 0, Qt.AlignTop)
            lay.addWidget(picture, 0, Qt.AlignTop)
            lay.addLayout(texts, 1)
            if op.startswith("reemplazar=") and len(rows) == 1:
                edit = QToolButton()
                edit.setObjectName("StepEdit")
                edit.setText("Editar")
                edit.setToolTip("Abre la tabla de reemplazos.")
                edit.clicked.connect(lambda _on, name=rows[0].name: self.table_wanted.emit(name))
                lay.addWidget(edit, 0, Qt.AlignTop)
                card.edit = edit
            lay.addWidget(remove, 0, Qt.AlignTop)
            card.remove = remove
            self.steps.addWidget(card)
            self.step_cards[op] = card

    def _show_columns(self, rows: list[CleanRow]) -> None:
        self._empty(self.columns_box)
        columns = [c for row in rows[:4] for c in self.columns(row)]
        for name, kind in columns:
            line = QWidget()
            line.setObjectName("FilterPanel")
            lay = QHBoxLayout(line)
            lay.setContentsMargins(0, 0, 0, 0)
            label = ElidedLabel(name)
            label.setObjectName("ColumnName")
            pill = piezas.type_pill()
            lay.addWidget(label, 1)
            lay.addWidget(pill)
            piezas.set_type(pill, kind)  # ya adentro: mostrar una etiqueta suelta abre una ventana
            self.columns_box.addWidget(line)
        more = sum(len(self.columns(row)) for row in rows[4:])
        if more or not columns and rows:
            note = QLabel(f"y {more} más" if columns else f"{more} columnas" if more else "No sale ninguna columna.")
            note.setProperty("class", "Muted")
            self.columns_box.addWidget(note)

    def columns(self, row: CleanRow) -> list[tuple[str, str]]:
        """Las columnas que genera un campo, con su clase de dato."""
        out = [(row.title, limpieza.kind_of(self.sample(row.name).kind))] if row.exported else []
        if row.ops:
            out.append((f"{row.title}{limpieza.SUFFIX}", limpieza.kind_of(self.outcome(row, row.ops).kind)))
        return out

    def warning(self, row: CleanRow, result: Outcome) -> str:
        """El aviso que va arriba de los ejemplos."""
        if not result.lost:
            return ""
        value = visible(next(raw for raw, _new, state in result.rows if state == LOST), 40)
        filled = any(state == LOST and new is not None for _raw, new, state in result.rows)
        fate = "se va a completar" if filled else "quedará vacío"
        text = f"«{value}» no se puede convertir: {fate} en {row.title}{limpieza.SUFFIX}." if result.lost == 1 else (
            f"{cqvd.format_number(result.lost)} valores no se pueden convertir, como «{value}»: "
            f"{'se van a completar' if filled else 'quedarán vacíos'} en {row.title}{limpieza.SUFFIX}.")
        style = next((op for op in row.ops if op in limpieza.NUMBERS), "")
        if style and style != "numero_mixto":
            other = self.outcome(row, tuple("numero_mixto" if op == style else op for op in row.ops)).lost
            if other < result.lost:
                return f"{text} Tienen el otro separador decimal: con el formato «Ambos» se convierten{'' if not other else ' casi todos'}."
        elif style:
            text += " Se puede leer de dos maneras o no es un número." if result.lost == 1 else " Se pueden leer de dos maneras o no son números."
        return text + (" El original se conserva." if row.exported else " El original no se exporta.")

    def _show_examples(self, rows: list[CleanRow]) -> None:
        number, view = cqvd.format_number, self.rows_view
        one = rows[0] if len(rows) == 1 else None
        trying = not any(row.ops for row in rows)
        parts = [(row, self.outcome(row, row.ops or self.pending(row))) for row in rows]
        lost = sum(result.lost for _row, result in parts)
        text = ""
        if one:
            text = self.doubt(one) and f"{self.doubt(one)} Elegí el formato a la derecha."
        text = text or " ".join(filter(None, (self.warning(row, result) for row, result in parts[:3])))
        self.banner.setText(text)
        self.banner.setVisible(bool(text) and not self._low)
        self.btn_only.setVisible(bool(lost))
        self.btn_only.setText("Ver todos" if self._only_lost else "Ver solo el aviso" if lost == 1 else f"Ver solo los {number(lost)} avisos")
        title = f"Antes y después · {one.name}" if one else "Antes y después"
        view.lbl_title.setText(title + (" · con lo sugerido" if one and trying and self.pending(one) else ""))
        if not rows:
            view.show_message("Elegí un campo para ver sus valores." if self._rows else "")
            self.lbl_tally.setText("")
            return
        view.show_message("")
        if one:
            result = parts[0][1]
            seen = sum(value is not None for value in self.sample(one.name).values)
            total = max(one.distinct, seen)
            view.lbl_count.setText(
                "Calculando sobre todas las filas…" if result.waiting
                else f"Muestra: {number(seen)} de {number(total)} valores distintos" if total > seen else f"{number(total)} valor{'' if total == 1 else 'es'} distinto{'' if total == 1 else 's'}")
        else:
            merged = sorted((x for _row, result in parts for x in result.rows), key=lambda x: _RANK[x[2]])
            result = Outcome(tuple(merged), "string", lost, sum(r.filled for _x, r in parts), sum(r.changed for _x, r in parts),
                             max(r.decimals for _x, r in parts))
        fill_examples(self.examples, one.title if one else "Antes", self.sample(one.name).kind if one else "string", result, self._only_lost)
        tally = " · ".join(filter(None, (
            f"{number(result.changed)} {'cambia' if result.changed == 1 else 'cambian'}" if result.changed else "",
            "los vacíos se completan" if result.filled else "", f"{number(lost)} sin convertir" if lost else "",
        ))) or "Ningún valor de la muestra cambia."
        self.lbl_tally.setText(tally[:1].upper() + tally[1:])

    def _toggle_only(self) -> None:
        self._only_lost = not self._only_lost
        self._show_examples(self.chosen_rows())

    # -- cambios --------------------------------------------------------------

    def applicable(self, row: CleanRow, op: str, ops: Optional[tuple[str, ...]] = None) -> Optional[tuple[str, ...]]:
        """Las operaciones del campo con una más, o None si no sirve para su tipo. La del mismo grupo se reemplaza."""
        known = limpieza.BY_KEY[limpieza.base(op)]
        kept = [o for o in (row.ops if ops is None else ops) if not known.group or limpieza.BY_KEY[limpieza.base(o)].group != known.group]
        kind = self.sample(row.name).kind
        out = limpieza.normalize([*kept, op])
        if limpieza.kind_of(limpieza.result_type(out, kind)) != "texto":  # un número o una fecha no tienen mayúsculas ni tildes
            if op == "tildes" or known.group == "letras":
                return None
            out = tuple(o for o in out if o != "tildes" and limpieza.BY_KEY[limpieza.base(o)].group != "letras")
        # Al cambiar de tipo, lo que era para el anterior deja de servir.
        while (wrong := limpieza.problem(out, kind)) and known.group == "tipo":
            bad = next((o for o in out if limpieza.problem(tuple(x for x in out if x != o), kind) != wrong), None)
            if bad is None or bad == op:
                return None
            out = tuple(o for o in out if o != bad)
        return None if wrong else out

    def choices(self, rows: list[CleanRow], ops: Optional[tuple[str, ...]] = None, tables: bool = True) -> list[str]:
        """Las acciones que se pueden agregar a esos campos y todavía no tienen. `tables`: si se ofrece reemplazar valores."""
        found: list[str] = []
        if not rows:
            return found
        for known in limpieza.OPERATIONS:
            if known.key == "reemplazar":  # la tabla es de un campo, y se edita desde su tarjeta si ya la tiene
                row, now = rows[0], rows[0].ops if ops is None else ops
                if tables and len(rows) == 1 and self.applicable(row, limpieza.replacing({"a": "b"}), now) and not any(
                        limpieza.base(op) == "reemplazar" for op in now):
                    found.append(known.key)
                continue
            op = known.key if known.key != "completar" else "completar=0"
            fits = [self.applicable(row, op if limpieza.kind_of(self._final_kind(row, ops)) != "fecha" or op == known.key
                                    else "completar=01/01/2000", ops) for row in rows]
            if any(f is not None for f in fits) and not all(known.key in (row.ops if ops is None else ops) for row in rows):
                found.append(known.key)
        return found

    def _final_kind(self, row: CleanRow, ops: Optional[tuple[str, ...]] = None) -> str:
        return limpieza.result_type(row.ops if ops is None else ops, self.sample(row.name).kind)

    def _open_picker(self) -> None:
        rows = self.chosen_rows()
        options = self.choices(rows)
        first = [op for op in options if any(op in self.pending(row) for row in rows)]
        self.picker.open(self.btn_add, first, [op for op in options if op not in first])

    def ask_value(self, rows: list[CleanRow], ops: Optional[tuple[str, ...]] = None) -> str:
        """Pregunta con qué completar los vacíos. '' si se canceló."""
        kind = limpieza.kind_of(self._final_kind(rows[0], ops))
        text = {"texto": "Sin dato", "numero": "0", "fecha": "", "logico": "no"}[kind]
        while True:
            text, ok = QInputDialog.getText(
                self, "Completar los vacíos", "Con qué valor" + (" (día/mes/año):" if kind == "fecha" else ":"), QLineEdit.Normal, text)
            if not ok:
                return ""
            try:
                limpieza._fixed(text, kind)
                return f"completar={text.strip()}"
            except ValueError as exc:
                QMessageBox.warning(self, "Completar los vacíos", f"{exc}.")

    def add_action(self, op: str) -> None:
        """Agrega una acción a los campos elegidos en los que sirve."""
        rows = self.chosen_rows()
        if op == "completar" and rows:
            op = self.ask_value(rows)
        if op == "reemplazar":
            if len(rows) == 1:
                self.table_wanted.emit(rows[0].name)
            return
        if op and rows:
            self.edited.emit({row.name: ops for row in rows if (ops := self.applicable(row, op)) is not None})

    def remove_action(self, op: str) -> None:
        """Saca una acción y, si era la conversión, las que dependían de ella."""
        changes = {}
        for row in self.chosen_rows():
            if op in row.ops:
                left = tuple(o for o in row.ops if o != op)
                kind = self.sample(row.name).kind
                if limpieza.problem(left, kind):
                    left = tuple(o for o in left if "texto" in limpieza.BY_KEY[limpieza.base(o)].kinds)
                changes[row.name] = left
        self._dismiss_all(row for row in self.chosen_rows() if row.name in changes)
        self.edited.emit(changes)

    def _reset_chosen(self) -> None:
        rows = [row for row in self.chosen_rows() if row.ops]
        self._dismiss_all(rows)
        self.edited.emit({row.name: () for row in rows})

    def _dismiss_all(self, rows: Iterable[CleanRow]) -> None:
        """Lo que se quita a mano no se vuelve a sugerir."""
        for row in list(rows):
            self.dismiss(row.name)
        self._show_chosen()
        self.dismissed.emit()

    def _apply_suggested(self) -> None:
        rows = self.chosen_rows()
        alone = [row.name for row in rows if self.alone(row)]
        changes = self.with_suggestion(rows)
        if changes:
            self.edited.emit(changes)
        if alone:
            self.original_toggled.emit(alone, False)
