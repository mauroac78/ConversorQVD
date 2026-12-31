"""Campo para escribir una fecha o elegirla en un calendario."""

from __future__ import annotations

import re
from typing import Callable, Optional

from PyQt5.QtCore import QDate, QEvent, QLocale, QObject, QPoint, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QKeySequence, QPalette, QTextCharFormat
from PyQt5.QtWidgets import (
    QApplication, QCalendarWidget, QComboBox, QFrame, QHBoxLayout, QLineEdit, QPushButton, QSizePolicy, QStyle,
    QStyleOptionComboBox, QStylePainter, QTableView, QVBoxLayout, QWidget,
)

import filtros
import iconos
import tema

SPANISH = QLocale(QLocale.Spanish, QLocale.Argentina)
MONTHS = (
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
)


def date_text(day: QDate) -> str:
    return f"{day.day():02d}/{day.month():02d}/{day.year():04d}"


def read_date(text: str) -> Optional[QDate]:
    """La fecha escrita, en cualquiera de las formas que acepta el filtro; None si está vacía o no es válida."""
    try:
        found = filtros.parse_date(text)
    except filtros.FilterError:
        return None
    return QDate(found.year, found.month, found.day)


_PARTIAL = re.compile(r"\d{0,2}|\d{2}/\d{0,2}|\d{2}/\d{2}/\d{0,4}")  # lo que deja `with_slashes`


def pasted_date(text: str) -> Optional[QDate]:
    """La fecha de un texto pegado entero, o None. Nunca se arma con una parte: sería otra fecha."""
    clean = re.sub(r"[ T]00:00(:00(\.0+)?)?$", "", text.strip())  # Excel y QlikView agregan la medianoche
    if re.fullmatch(r"\d{8}", clean):
        clean = f"{clean[:2]}/{clean[2:4]}/{clean[4:]}"
    return read_date(clean)


def with_slashes(text: str, deleting: bool = False) -> str:
    """Lo escrito, como dd/mm/aaaa: las barras se agregan solas. Al borrar no se vuelve a poner la que se acaba de quitar."""
    year_first = re.match(r"\s*(\d{4}-\d{1,2}-\d{1,2})(?=$|[\sT])", text)
    if year_first:  # de otro programa, con el año adelante; si no existe ese día, queda como está
        found = read_date(year_first[1])
        return text if found is None else date_text(found)
    parts = [""]
    for ch in text:
        if ch in "0123456789":
            if len(parts) < 3 and len(parts[-1]) == 2:
                parts.append("")
            if len(parts) < 3 or len(parts[-1]) < 4:
                parts[-1] += ch
        elif ch in "/-. " and parts[-1] and len(parts) < 3:
            parts[-1] = parts[-1].zfill(2)
            parts.append("")
    if not deleting and len(parts) < 3 and len(parts[-1]) == 2:
        parts.append("")
    return "/".join(parts)


class CenteredCombo(QComboBox):
    """Lista desplegable con el texto centrado, cerrada y abierta."""

    def paintEvent(self, _event) -> None:
        painter, option = QStylePainter(self), QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.CC_ComboBox, option)
        painter.setPen(self.palette().color(QPalette.Text))
        area = self.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, self)
        painter.drawText(area, Qt.AlignCenter, self.currentText())

    def add(self, text: str, data: object = None) -> None:
        self.addItem(text, data)
        self.setItemData(self.count() - 1, Qt.AlignCenter, Qt.TextAlignmentRole)


class CalendarPopup(QFrame):
    """Un mes a la vista, del ancho del campo. Nunca toma el teclado: el cursor sigue en el campo y se puede escribir."""

    picked = pyqtSignal(str)

    def __init__(self, parent: QWidget, moving_today: bool) -> None:
        """`moving_today`: ofrece también la palabra «hoy», que en una regla es la fecha en que se comprueba."""
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setObjectName("CalendarPopup")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        self.cmb_month, self.cmb_year = CenteredCombo(), CenteredCombo()
        for name in MONTHS:
            self.cmb_month.add(name)
        self.btn_prev, self.btn_next = QPushButton("‹"), QPushButton("›")
        self.btn_prev_year, self.btn_next_year = QPushButton("‹"), QPushButton("›")
        for before, combo, after, name in (
            (self.btn_prev_year, self.cmb_year, self.btn_next_year, "Año"), (self.btn_prev, self.cmb_month, self.btn_next, "Mes"),
        ):
            row = QHBoxLayout()
            row.setSpacing(4)
            for button, tip in ((before, f"{name} anterior"), (after, f"{name} siguiente")):
                button.setObjectName("CalendarArrow")
                button.setToolTip(tip)
                button.setAccessibleName(tip)
            combo.setAccessibleName(name)
            combo.setMaxVisibleItems(12)
            combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            row.addWidget(before)
            row.addWidget(combo, 1)
            row.addWidget(after)
            lay.addLayout(row)
        self.calendar = QCalendarWidget()
        self.calendar.setLocale(SPANISH)
        self.calendar.setFirstDayOfWeek(Qt.Monday)
        self.calendar.setNavigationBarVisible(False)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.calendar.setHorizontalHeaderFormat(QCalendarWidget.SingleLetterDayNames)
        self.calendar.setDateRange(QDate(1, 1, 1), QDate(9999, 12, 31))
        self.calendar.setAccessibleName("Calendario")
        self.calendar.setMinimumWidth(1)
        days = self.calendar.findChild(QTableView)
        days.horizontalHeader().setMinimumSectionSize(16)  # los siete días entran en el ancho del campo
        days.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._style_days()
        lay.addWidget(self.calendar)
        foot = QHBoxLayout()
        foot.setSpacing(4)
        self.btn_today = QPushButton("Hoy")
        self.btn_today.setToolTip("Escribe la fecha de hoy.")
        self.btn_moving = QPushButton("Siempre «hoy»")
        self.btn_moving.setToolTip("Escribe la palabra «hoy»: la regla usa la fecha del día en que se comprueba.")
        self.btn_moving.setVisible(moving_today)
        foot.addWidget(self.btn_today)
        foot.addWidget(self.btn_moving)
        foot.addStretch(1)
        lay.addLayout(foot)
        for widget in self.findChildren(QWidget):
            widget.setFocusPolicy(Qt.NoFocus)
        self.btn_prev.clicked.connect(self.calendar.showPreviousMonth)
        self.btn_next.clicked.connect(self.calendar.showNextMonth)
        self.btn_prev_year.clicked.connect(self.calendar.showPreviousYear)
        self.btn_next_year.clicked.connect(self.calendar.showNextYear)
        for combo in (self.cmb_month, self.cmb_year):
            combo.activated.connect(lambda _i: self.calendar.setCurrentPage(
                self.cmb_year.currentData(), self.cmb_month.currentIndex() + 1))
        self.calendar.currentPageChanged.connect(self._show_page)
        self.calendar.clicked.connect(lambda day: self.picked.emit(date_text(day)))
        self.btn_today.clicked.connect(lambda: self.picked.emit(date_text(QDate.currentDate())))
        self.btn_moving.clicked.connect(lambda: self.picked.emit("hoy"))

    def _style_days(self) -> None:
        plain, head, today = QTextCharFormat(), QTextCharFormat(), QTextCharFormat()
        plain.setForeground(QColor(tema.TEXT))
        for day in (Qt.Saturday, Qt.Sunday):  # Qt los pinta de rojo, que acá significa error
            self.calendar.setWeekdayTextFormat(day, plain)
        head.setForeground(QColor(tema.MUTED))
        self.calendar.setHeaderTextFormat(head)
        today.setForeground(QColor(tema.ACTION))
        today.setFontWeight(75)
        today.setToolTip("Hoy")
        self.calendar.setDateTextFormat(QDate.currentDate(), today)

    def _show_page(self, year: int, month: int) -> None:
        self.cmb_month.setCurrentIndex(month - 1)
        if self.cmb_year.currentData() != year:
            self.cmb_year.clear()
            for y in range(max(1, year - 60), min(9999, year + 60) + 1):
                self.cmb_year.add(str(y), y)
            self.cmb_year.setCurrentIndex(self.cmb_year.findData(year))

    def go_to(self, day: QDate) -> None:
        self.calendar.setSelectedDate(day)
        self.calendar.setCurrentPage(day.year(), day.month())
        self._show_page(day.year(), day.month())

    def follow(self, text: str) -> None:
        """Se mueve con lo que se va escribiendo: primero el día, después el mes y al final el año."""
        day = read_date(text)
        if day is None:
            typed = re.fullmatch(r"(\d\d)(?:/(\d\d)?(?:/\d{0,3})?)?", text)
            if typed is None:
                return
            month = int(typed[2]) if typed[2] else self.calendar.monthShown()
            if not 1 <= month <= 12:
                return
            day = QDate(self.calendar.yearShown(), month, int(typed[1]))
            if not day.isValid():  # el 31 de un mes de 30, o el 29 de febrero hasta saber el año
                self.calendar.setCurrentPage(self.calendar.yearShown(), month)
                return
        self.go_to(day)

    def place(self, edit: QWidget) -> None:
        """Debajo del campo o, si no entra, arriba."""
        self.setFixedWidth(max(edit.width(), self.layout().minimumSize().width()))  # en una tarjeta angosta, que entren los botones
        self.adjustSize()
        top = edit.mapToGlobal(QPoint(0, 0))
        screen = QApplication.screenAt(top) or QApplication.primaryScreen()
        area, y = screen.availableGeometry(), top.y() + edit.height() + 2
        if y + self.height() > area.bottom():
            y = max(area.top(), top.y() - self.height() - 2)
        self.move(max(area.left(), min(top.x(), area.right() - self.width())), y)

    def owns(self, widget: Optional[QWidget]) -> bool:
        """Es parte del calendario, incluida la lista desplegada de meses o de años."""
        while widget is not None and widget is not self:
            widget = widget.parentWidget()
        return widget is self


class DateLineEdit(QLineEdit):
    """Un campo de texto que, con `use_calendar(True)`, es una fecha: pone las barras solo y muestra un calendario.

    Se abre con un clic o al escribir. El teclado sigue siempre en el campo, y el calendario acompaña lo escrito.
    """

    def __init__(self, moving_today: bool = False, start: Callable[[], str] = lambda: "") -> None:
        """`start`: con el campo vacío, la fecha desde la que se abre el calendario."""
        super().__init__()
        self._moving_today, self._start = moving_today, start
        self._popup: Optional[CalendarPopup] = None
        self._before = ""
        self._dates = self._dismissed = self._select = self._typing = False
        self.act_calendar = self.addAction(iconos.icon("calendario", tema.ACTION), QLineEdit.TrailingPosition)
        self.act_calendar.setToolTip("Mostrar u ocultar el calendario (Alt + flecha abajo)")
        self.act_calendar.triggered.connect(self.toggle_calendar)
        self.act_calendar.setVisible(False)
        self.textEdited.connect(self._on_edited)
        self.textChanged.connect(self._on_changed)

    def use_calendar(self, on: bool) -> None:
        self._dates = on
        self.act_calendar.setVisible(on)
        if on:
            self._tidy()
        else:
            self.close_calendar()

    def calendar_open(self) -> bool:
        return self._popup is not None and self._popup.isVisible()

    def toggle_calendar(self) -> None:
        self.setFocus()
        if self.calendar_open():
            self.close_calendar()
        else:
            self.open_calendar()

    def open_calendar(self) -> None:
        if not self._dates or not self.isEnabled() or self.calendar_open():
            return
        if self._popup is None:
            self._popup = CalendarPopup(self, self._moving_today)
            self._popup.picked.connect(self._on_picked)
        self._dismissed = False
        self._popup.go_to(read_date(self.text()) or read_date(self._start()) or QDate.currentDate())
        self._popup.place(self)
        self._popup.show()
        QApplication.instance().installEventFilter(self)

    def close_calendar(self) -> None:
        if self.calendar_open():
            QApplication.instance().removeEventFilter(self)
            self._popup.hide()

    def _tidy(self) -> None:
        """Una fecha completa queda siempre como dd/mm/aaaa."""
        day = read_date(self.text())
        if day is not None and date_text(day) != self.text():
            self.setText(date_text(day))

    def _on_edited(self, text: str) -> None:
        if not self._dates:
            return
        if self._moving_today and re.search(r"[^\W\d_]", text):  # «hoy»
            return
        if not self._typing:  # pegado o arrastrado: es una fecha entera o queda como vino, marcada como inválida
            day = pasted_date(text)
            if day is not None:
                self.setText(date_text(day))
        # En el medio no se reacomoda: se está corrigiendo una parte. Tampoco un texto pegado que no era una fecha.
        elif self.cursorPosition() == len(text) and _PARTIAL.fullmatch(self._before):
            shaped = with_slashes(text, deleting=len(text) < len(self._before))
            if shaped != text:
                self.setText(shaped)
        self._before = self.text()
        if not self._dismissed:
            self.open_calendar()
            if self.calendar_open():
                self._popup.follow(self.text())

    def _on_changed(self, text: str) -> None:
        if not self.isModified():
            self._before = text

    def _on_picked(self, text: str) -> None:
        self.close_calendar()
        self.setText(text)

    def _step(self, key: int) -> None:
        """Con el calendario abierto, las flechas cambian el día, y Re Pág y Av Pág, el mes."""
        day = read_date(self.text())
        if day is None:
            day = self._popup.calendar.selectedDate()
        elif key in (Qt.Key_Up, Qt.Key_Down):
            day = day.addDays(1 if key == Qt.Key_Down else -1)
        else:
            day = day.addMonths(1 if key == Qt.Key_PageDown else -1)
        if day.isValid() and 1 <= day.year() <= 9999:
            self.setText(date_text(day))
            self._popup.go_to(day)

    def event(self, event) -> bool:
        # Antes que los atajos de la ventana, y que el cierre de un cuadro con Escape o Enter.
        if self._dates and event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress):
            key, run = event.key(), None
            plain = not event.modifiers() & ~Qt.KeypadModifier  # Ctrl+Enter y otras combinaciones son de la ventana
            if key == Qt.Key_Down and event.modifiers() & Qt.AltModifier:
                run = self.toggle_calendar
            elif plain and self.calendar_open() and key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_PageUp, Qt.Key_PageDown):
                run = lambda: self._step(key)  # noqa: E731
            elif plain and self.calendar_open() and key in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
                run = self._dismiss
            if run is not None:
                event.accept()
                if event.type() == QEvent.KeyPress:
                    run()
                return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        self._typing = not event.matches(QKeySequence.Paste)
        super().keyPressEvent(event)
        self._typing = False

    def _dismiss(self) -> None:
        self.close_calendar()
        self._dismissed = True  # no vuelve a abrirse solo mientras se siga en el campo
        self._tidy()

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.LeftButton:
            self.open_calendar()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if self._select and self._dates and not self.hasSelectedText():
            self.selectAll()  # el primer clic deja la fecha lista para reemplazarla escribiendo
        self._select = False

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._select = event.reason() == Qt.MouseFocusReason

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if event.reason() != Qt.PopupFocusReason:  # se desplegó la lista de meses o de años
            self.close_calendar()
            self._dismissed = False
            if self._dates:
                self._tidy()

    def hideEvent(self, event) -> None:
        self.close_calendar()
        super().hideEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Mientras está abierto: un clic afuera lo cierra, y si el campo se mueve, lo acompaña."""
        kind = event.type()
        if kind == QEvent.MouseButtonPress and isinstance(watched, QWidget):
            if not self._popup.owns(watched) and watched is not self and not self.isAncestorOf(watched):
                self.close_calendar()
        elif kind in (QEvent.Move, QEvent.Resize) and isinstance(watched, QWidget) and self.calendar_open():
            if watched is self or watched.isAncestorOf(self):
                if self.visibleRegion().isEmpty():
                    self.close_calendar()
                else:
                    self._popup.place(self)
        return super().eventFilter(watched, event)
