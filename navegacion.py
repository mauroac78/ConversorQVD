"""Barra superior con las secciones de la ventana. No conoce la aplicación: muestra una página por vez."""

from __future__ import annotations

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QFont, QFontMetrics, QIcon
from PyQt5.QtWidgets import QStackedWidget, QTabBar, QToolButton, QVBoxLayout, QWidget

import ayudas_qt
import iconos
import tema

ICON = 18


class NavBar(QTabBar):
    """Solapas de la barra superior. En ventanas angostas se ven sin íconos y más juntas."""

    HEIGHT = 48

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("NavBar")
        self.setFont(ayudas_qt.font(QFont.DemiBold, tema.PT_NAV))
        self.setIconSize(QSize(ICON, ICON))
        self.setExpanding(False)
        self.setElideMode(Qt.ElideNone)
        self.setDrawBase(False)
        ayudas_qt.ignore_wheel(self)
        self.setFocusPolicy(Qt.TabFocus)  # el contorno del foco es para quien usa el teclado
        self.setProperty("amplio", True)
        self._padding = 18
        self._icons: list[QIcon] = []

    def add(self, text: str, icon: QIcon) -> None:
        self._icons.append(icon)
        self.addTab(icon, text)

    def set_width(self, window_width: int) -> None:
        """Se adapta al ancho de la ventana."""
        roomy = window_width >= 1240
        padding = 18 if roomy else 12 if window_width >= 1000 else 8
        if padding == self._padding:
            return
        self._padding = padding
        self.setProperty("amplio", roomy)
        self.style().unpolish(self)
        self.style().polish(self)
        for i, icon in enumerate(self._icons):
            self.setTabIcon(i, icon if roomy else QIcon())
        self.updateGeometry()

    def tabSizeHint(self, index: int) -> QSize:
        width = QFontMetrics(self.font()).horizontalAdvance(self.tabText(index)) + 2 * self._padding
        if not self.tabIcon(index).isNull():
            width += ICON + 8
        return QSize(width, self.HEIGHT)

    def minimumTabSizeHint(self, index: int) -> QSize:
        return self.tabSizeHint(index)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Home:
            self.setCurrentIndex(0)
        elif event.key() == Qt.Key_End:
            self.setCurrentIndex(self.count() - 1)
        else:
            super().keyPressEvent(event)

    def tabLayoutChange(self) -> None:
        super().tabLayoutChange()
        for arrow in self.findChildren(QToolButton):  # las flechas de desplazamiento no son una parada del teclado
            arrow.setFocusPolicy(Qt.NoFocus)


class Sections(QWidget):
    """Las páginas. La solapa elegida en `bar` manda; dos solapas pueden compartir una página."""

    currentChanged = pyqtSignal(int)
    focusLost = pyqtSignal(int)  # se ocultó el control que tenía el foco

    def __init__(self) -> None:
        super().__init__()
        self.bar = NavBar()
        self._pages: list[QWidget] = []
        self._stack = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._stack)
        self.bar.currentChanged.connect(self._show)

    def addTab(self, page: QWidget, text: str, icon: str) -> None:
        self._pages.append(page)
        if self._stack.indexOf(page) < 0:
            self._stack.addWidget(page)
        self.bar.add(text, iconos.icon(icon, tema.SHELL_IDLE, tema.SHELL_DISABLED))

    def _show(self, index: int) -> None:
        if index < len(self._pages):
            before = self.window().focusWidget()
            self._stack.setCurrentWidget(self._pages[index])
            self.currentChanged.emit(index)
            if before is not None and not before.isVisible():
                self.focusLost.emit(index)

    def step(self, by: int) -> None:
        self.setCurrentIndex((self.currentIndex() + by) % self.count())

    def tabBar(self) -> NavBar:
        return self.bar

    def count(self) -> int:
        return self.bar.count()

    def tabText(self, index: int) -> str:
        return self.bar.tabText(index)

    def currentIndex(self) -> int:
        return self.bar.currentIndex()

    def setCurrentIndex(self, index: int) -> None:
        self.bar.setCurrentIndex(index)

    def currentWidget(self) -> QWidget:
        return self._pages[self.currentIndex()]

    def setCurrentWidget(self, page: QWidget) -> None:
        if self.currentWidget() is not page:
            self.setCurrentIndex(self._pages.index(page))
