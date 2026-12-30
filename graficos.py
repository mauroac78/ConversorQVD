"""Gráficos de un campo, dibujados con Qt: histograma y valores más frecuentes. Una sola serie, un solo color."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import QPointF, QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PyQt5.QtWidgets import QSizePolicy, QToolTip, QWidget

import analisis
import conversor_qvd as cqvd
import tema

BAR = QColor(tema.GRAPH)
BAR_HOVER = QColor(tema.GRAPH_HOVER)
TAIL = QColor(tema.GRAPH_TAIL)  # los valores alejados, que comparten una barra
INK = QColor(tema.TEXT)
MUTED = QColor(tema.MUTED)
GRID = QColor(tema.BORDER)
LENGTH_TITLE = "Filas por largo del texto, en caracteres"


def _share(count: int, total: int) -> str:
    pct = 100 * count / total if total else 0.0
    return "menos de 0,1 %" if 0 < pct < 0.1 else f"{cqvd.format_number(pct, 1)} %"


def _one_line(value: object) -> str:
    return " ".join(analisis.format_value(value).split()) or "(vacío)"


class _Chart(QWidget):
    """Base: qué barra está bajo el mouse y su detalle."""

    def __init__(self) -> None:
        super().__init__()
        self.setMouseTracking(True)
        self._total = 0
        self._hover = -1

    def _bar_at(self, _pos) -> int:
        raise NotImplementedError

    def _tip(self, _index: int) -> str:
        raise NotImplementedError

    def mouseMoveEvent(self, event) -> None:
        index = self._bar_at(event.pos())
        if index != self._hover:
            self._hover = index
            self.update()
        if index >= 0:
            QToolTip.showText(event.globalPos(), self._tip(index), self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _event) -> None:
        self._hover = -1
        self.update()


class Histogram(_Chart):
    """Filas por tramo de valores o por período."""

    RIGHT, TOP, BOTTOM = 8, 12, 24

    def __init__(self) -> None:
        super().__init__()
        self._bars: list[analisis.Bar] = []
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("Histograma")

    def show_bars(self, bars: list[analisis.Bar], total: int) -> None:
        self._bars, self._total, self._hover = bars, total, -1
        self.setAccessibleDescription("; ".join(f"{b.detail}: {cqvd.format_number(b.count)} filas" for b in bars))
        self.update()

    def _marks(self) -> list[int]:
        """Cantidades que se escriben en el eje: la mayor y la mitad."""
        top = max((b.count for b in self._bars), default=0)
        return [top, top // 2] if top >= 2 else [top]

    @property
    def _left(self) -> int:
        """Lugar para los números del eje, a la izquierda de las barras."""
        fm = QFontMetrics(self.font())
        return max(fm.horizontalAdvance(cqvd.format_number(n)) for n in self._marks()) + 10

    def _slot(self) -> float:
        return (self.width() - self._left - self.RIGHT) / max(1, len(self._bars))

    def _bar_at(self, pos) -> int:
        # Vale toda la columna, no solo la barra: las chicas también se pueden señalar.
        index = int((pos.x() - self._left) // self._slot()) if self._bars else -1
        return index if 0 <= index < len(self._bars) else -1

    def _tip(self, index: int) -> str:
        bar = self._bars[index]
        return f"{bar.detail}\n{cqvd.format_number(bar.count)} filas ({_share(bar.count, self._total)})"

    def paintEvent(self, _event) -> None:
        if not self._bars:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        fm = QFontMetrics(self.font())
        base = self.height() - self.BOTTOM
        room = max(1, base - self.TOP)
        top = max(b.count for b in self._bars) or 1
        slot = self._slot()
        gap = 2 if slot >= 6 else 1
        width = min(48.0, max(1.0, slot - gap))
        left = self._left
        for value in self._marks():
            y = base - room * value / top
            p.setPen(GRID)
            p.drawLine(QPointF(left, y), QPointF(self.width() - self.RIGHT, y))
            p.setPen(MUTED)
            text = cqvd.format_number(value)
            p.drawText(QPointF(left - 8 - fm.horizontalAdvance(text), y + fm.ascent() / 2 - 1), text)
        for i, bar in enumerate(self._bars):
            if not bar.count:
                continue
            height = max(2.0, room * bar.count / top)
            rect = QRectF(left + i * slot + (slot - width) / 2, base - height, width, height)
            radius = min(4.0, width / 2, height)
            path = QPainterPath()  # redondeada solo arriba: la base apoya en el eje
            path.moveTo(rect.bottomLeft())
            path.lineTo(rect.left(), rect.top() + radius)
            path.quadTo(rect.topLeft(), QPointF(rect.left() + radius, rect.top()))
            path.lineTo(rect.right() - radius, rect.top())
            path.quadTo(rect.topRight(), QPointF(rect.right(), rect.top() + radius))
            path.lineTo(rect.bottomRight())
            path.closeSubpath()
            p.fillPath(path, BAR_HOVER if i == self._hover else TAIL if bar.tail else BAR)
        p.setPen(QColor(tema.DISABLED_TEXT))
        p.drawLine(QPointF(left, base), QPointF(self.width() - self.RIGHT, base))
        # Se escriben las etiquetas que entran sin tocarse; las de los extremos, siempre.
        p.setPen(MUTED)
        last = len(self._bars) - 1
        taken: list[tuple[float, float]] = []
        for i in [0, last, *range(1, last)]:
            text = self._bars[i].label
            w = fm.horizontalAdvance(text)
            x = min(max(left, left + (i + 0.5) * slot - w / 2), self.width() - self.RIGHT - w)
            if all(x >= b + 10 or x + w <= a - 10 for a, b in taken):
                taken.append((x, x + w))
                p.drawText(QPointF(x, base + 6 + fm.ascent()), text)


class BoxPlot(_Chart):
    """Diagrama de caja horizontal. Los atípicos son puntos; los que quedan muy lejos se juntan en el borde, con una flecha."""

    SIDE, MIDDLE = 14, 44

    def __init__(self) -> None:
        super().__init__()
        self._box: Optional[analisis.Box] = None
        self._limits = (0.0, 0.0)
        self.setFixedHeight(104)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName("Diagrama de caja")

    def show_box(self, box: Optional[analisis.Box], minimum: float, maximum: float, total: int) -> None:
        self._box, self._total, self._hover = box, total, -1
        if box is not None:
            # Más allá de tres cajas y media, un valor suelto aplastaría el dibujo.
            far = 3.5 * (box.q3 - box.q1)
            self._limits = max(float(minimum), box.q1 - far), min(float(maximum), box.q3 + far)
            self._ends = float(minimum), float(maximum)
            self.setAccessibleDescription(box_text(box, total))
        self.update()

    def _x(self, value: float) -> float:
        lo, hi = self._limits
        return self.SIDE + (self.width() - 2 * self.SIDE) * (min(max(value, lo), hi) - lo) / ((hi - lo) or 1)

    def _bar_at(self, pos) -> int:
        box = self._box
        if box is None:
            return -1
        near = [(abs(self._x(v) - pos.x()), i) for i, v in enumerate(box.points)]
        if near and min(near)[0] <= 5:
            return min(near)[1] + 1
        return 0 if self._x(box.low) <= pos.x() <= self._x(box.high) else -1

    def _tip(self, index: int) -> str:
        box, v = self._box, analisis.format_value
        if index == 0:
            return (
                f"La mitad de las filas está entre {v(box.q1)} y {v(box.q3)}\nMediana: {v(box.median)}\n"
                f"Valores usuales: de {v(box.low)} a {v(box.high)}"
            )
        return f"Valor atípico: {v(box.points[index - 1])}"

    def paintEvent(self, _event) -> None:
        box = self._box
        if box is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        fm, y = QFontMetrics(self.font()), self.MIDDLE
        q1, q2, q3, low, high = (self._x(v) for v in (box.q1, box.median, box.q3, box.low, box.high))
        p.setPen(QPen(BAR_HOVER, 1.6))
        p.drawLine(QPointF(low, y), QPointF(q1, y))
        p.drawLine(QPointF(q3, y), QPointF(high, y))
        for x in (low, high):
            p.drawLine(QPointF(x, y - 9), QPointF(x, y + 9))
        p.setBrush(QColor(tema.SELECTED))
        p.drawRoundedRect(QRectF(q1, y - 17, max(2.0, q3 - q1), 34), 3, 3)
        p.setPen(QPen(BAR_HOVER, 3))
        p.drawLine(QPointF(q2, y - 16), QPointF(q2, y + 16))
        p.setPen(Qt.NoPen)
        lo, hi = self._limits
        for i, value in enumerate(box.points):
            color = QColor(tema.CAUTION)
            color.setAlpha(255 if self._hover == i + 1 else 130)
            p.setBrush(color)
            x = self._x(value)
            if lo <= value <= hi:
                p.drawEllipse(QPointF(x, y), 3.5, 3.5)
            else:
                d = 7 if value > hi else -7
                p.drawPolygon(QPolygonF([QPointF(x, y - 5), QPointF(x + d, y), QPointF(x, y + 5)]))
        # Debajo, los números de la caja; en los extremos, el mínimo y el máximo. Se escriben los que entran.
        p.setPen(MUTED)
        taken: list[tuple[float, float, int]] = []
        for value, x, row in (
            (self._ends[0], self._x(lo), 1), (self._ends[1], self._x(hi), 1), (box.median, q2, 0), (box.q1, q1, 0), (box.q3, q3, 0),
        ):
            text = analisis.format_value(round(value, 2) if isinstance(value, float) else value)
            w = fm.horizontalAdvance(text)
            left = min(max(0.0, x - w / 2), self.width() - w)
            if all(r != row or left >= b + 8 or left + w <= a - 8 for a, b, r in taken):
                taken.append((left, left + w, row))
                p.drawText(QPointF(left, y + 20 + fm.ascent() + row * (fm.height() + 1)), text)


def box_text(box: analisis.Box, total: int) -> str:
    """Lo que dice el diagrama de caja, en palabras."""
    v = analisis.format_value
    text = f"La mitad de las filas está entre {v(round(box.q1, 2))} y {v(round(box.q3, 2))}. "
    if not box.outliers:
        return text + "No hay valores atípicos."
    sides = [f"{cqvd.format_number(n)} {side}" for n, side in ((box.below, "por debajo"), (box.above, "por encima")) if n]
    return text + f"Valores atípicos: {cqvd.format_number(box.outliers)} fila(s), {_share(box.outliers, total)} ({' y '.join(sides)})."


class TopValues(_Chart):
    """Los valores que más se repiten, uno por renglón."""

    ROW = 24

    def __init__(self) -> None:
        super().__init__()
        self._top: list[tuple[object, int]] = []
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAccessibleName("Valores más frecuentes")

    def show_values(self, top: list[tuple[object, int]], total: int) -> None:
        self._top, self._total, self._hover = top, total, -1
        self.setFixedHeight(max(1, len(top)) * self.ROW)
        self.setAccessibleDescription("; ".join(f"{_one_line(v)}: {cqvd.format_number(n)} filas" for v, n in top))
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(400, max(1, len(self._top)) * self.ROW)

    def _bar_at(self, pos) -> int:
        index = pos.y() // self.ROW
        return index if 0 <= index < len(self._top) else -1

    def _tip(self, index: int) -> str:
        value, count = self._top[index]
        return f"{analisis.format_value(value) or '(vacío)'}\n{cqvd.format_number(count)} filas ({_share(count, self._total)})"

    def paintEvent(self, _event) -> None:
        if not self._top:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        fm = QFontMetrics(self.font())
        numbers = [f"{cqvd.format_number(n)} · {_share(n, self._total)}" for _v, n in self._top]
        right = max(fm.horizontalAdvance(t) for t in numbers) + 8
        names = [_one_line(v) for v, _n in self._top]
        left = min(max(fm.horizontalAdvance(t) for t in names) + 10, int(self.width() * 0.42))
        room = max(10, self.width() - left - right - 8)
        top = self._top[0][1]
        for i, (_value, count) in enumerate(self._top):
            y = i * self.ROW
            base = y + (self.ROW + fm.ascent() - fm.descent()) / 2
            p.setPen(INK)
            p.drawText(QPointF(0, base), fm.elidedText(names[i], Qt.ElideRight, left - 10))
            width = max(2.0, room * count / top)
            rect = QRectF(left, y + 5, width, self.ROW - 10)
            path = QPainterPath()
            radius = min(4.0, width / 2)
            path.moveTo(rect.topLeft())
            path.lineTo(rect.right() - radius, rect.top())
            path.quadTo(rect.topRight(), QPointF(rect.right(), rect.top() + radius))
            path.lineTo(rect.right(), rect.bottom() - radius)
            path.quadTo(rect.bottomRight(), QPointF(rect.right() - radius, rect.bottom()))
            path.lineTo(rect.bottomLeft())
            path.closeSubpath()
            p.fillPath(path, BAR_HOVER if i == self._hover else BAR)
            p.setPen(MUTED)
            p.drawText(QPointF(left + width + 8, base), numbers[i])


def field_summary(s: analisis.FieldStats) -> str:
    """Los números principales de un campo, en una línea."""
    v = analisis.format_value
    parts = [f"{v(s.distinct)} valores distintos", f"{v(s.nulls)} nulos ({cqvd.format_number(s.null_pct, 1)} %)" if s.nulls else "sin nulos"]
    if s.minimum is not None:
        parts.append(f"de {v(s.minimum)} a {v(s.maximum)}")
    if s.median is not None:
        parts.append(f"mediana {v(s.median)}")
    if s.len_max is not None:
        parts.append(f"de {v(s.len_min)} a {v(s.len_max)} caracteres")
    return " · ".join(parts)


def bars_title(s: analisis.FieldStats) -> str:
    return "Filas por fecha" if s.kind == "fecha" else "Distribución de los valores"


def tail_note(s: analisis.FieldStats) -> Optional[str]:
    far = sum(b.count for b in s.bars if b.tail)
    if not far:
        return None
    return f"Las barras claras juntan {cqvd.format_number(far)} fila(s) con valores muy alejados del resto."


def no_box_note(s: analisis.FieldStats) -> str:
    """Por qué un número no tiene diagrama de caja."""
    if s.kind != "numero" or s.minimum == s.maximum:
        return ""
    return "Sin diagrama de caja: el campo parece un código o una categoría, o la mitad de sus filas tiene el mismo valor."
