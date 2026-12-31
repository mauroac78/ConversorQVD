"""Ayudas para las ventanas: pantallas chicas, textos largos, rueda del ratón y contraste. No conocen la aplicación."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from PyQt5.QtCore import QEvent, QObject, QSize, Qt, QUrl
from PyQt5.QtGui import QColor, QDesktopServices, QFont, QPalette
from PyQt5.QtWidgets import QApplication, QComboBox, QFrame, QLabel, QScrollArea, QSizePolicy, QStyle, QWidget

import tema

HINT_COLOR = QColor(tema.MUTED)  # 5,9 a 1 sobre blanco


class _HintColor(QObject):
    """Qt recalcula el color del texto de ayuda, a media transparencia, cada vez que aplica la hoja de estilos."""

    _EVENTS = {QEvent.Polish, QEvent.PaletteChange, QEvent.StyleChange, QEvent.EnabledChange, QEvent.DynamicPropertyChange,
               QEvent.Show}

    def eventFilter(self, widget: QObject, event: QEvent) -> bool:
        if event.type() in self._EVENTS:
            self.apply(widget)
        return False

    @staticmethod
    def apply(widget: QWidget) -> None:
        palette = widget.palette()
        groups = (QPalette.Active, QPalette.Inactive, QPalette.Disabled)
        if any(palette.color(g, QPalette.PlaceholderText) != HINT_COLOR for g in groups):
            palette.setColor(QPalette.PlaceholderText, HINT_COLOR)
            widget.setPalette(palette)


def set_hint_color(widget: QWidget) -> None:
    """Texto de ayuda opaco, para que se lea bien."""
    widget.installEventFilter(_HintColor(widget))
    _HintColor.apply(widget)


def show_in_folder(path: Path) -> bool:
    """Abre la carpeta con el archivo ya seleccionado. Si el archivo no está, solo la carpeta; False si tampoco está.

    Con una ruta relativa o que no existe, el Explorador abre otra carpeta sin avisar: por eso se revisa antes.
    """
    path = Path(os.path.abspath(path))
    if os.name == "nt" and path.exists():
        # El Explorador no acepta la opción y la ruta como argumentos separados: va todo en un texto.
        explorer = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "explorer.exe")
        subprocess.Popen(f'"{explorer}" /select,"{path}"')
        return True
    return path.parent.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


class _WheelGuard(QObject):
    def eventFilter(self, widget: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Wheel:
            event.ignore()  # sigue hacia la página, que se desplaza
            return True
        return False


def ignore_wheel(*widgets: QWidget) -> None:
    """La rueda sobre una lista cerrada o unas pestañas desplaza la página en lugar de cambiar la opción.

    Vale también con el foco puesto: queda ahí después de elegir. La lista abierta se desplaza como siempre.
    """
    for widget in widgets:
        if isinstance(widget, QComboBox):
            widget.setFocusPolicy(Qt.StrongFocus)
        widget.installEventFilter(_WheelGuard(widget))


def scrollable(page: QWidget) -> QScrollArea:
    """Permite que la ventana sea más chica que `page`: lo que no entra se alcanza desplazando."""
    area = QScrollArea()
    area.setObjectName("BodyScroll")
    area.setFrameShape(QFrame.NoFrame)
    area.setWidgetResizable(True)
    area.setFocusPolicy(Qt.NoFocus)
    area.setWidget(page)
    return area


def font(weight: int = QFont.Normal, points: float = tema.PT) -> QFont:
    """Letra de la aplicación, para las celdas y los textos que no toman la hoja de estilos."""
    result = QFont(tema.FONT, -1, weight)
    result.setPointSizeF(points)
    return result


def resize_to_screen(widget: QWidget, width: int, height: int) -> None:
    """Tamaño inicial, sin pasarse de la pantalla."""
    parent = widget.parentWidget()
    screen = (parent.window().windowHandle().screen() if parent is not None and parent.window().windowHandle() is not None
              else QApplication.primaryScreen())
    title = widget.style().pixelMetric(QStyle.PM_TitleBarHeight)
    free = screen.availableGeometry().size() - QSize(16, title + 16)
    widget.resize(QSize(width, height).boundedTo(free))


class ElidedLabel(QLabel):
    """Etiqueta de una línea que abrevia el texto al ancho disponible y lo muestra completo en el tooltip."""

    def __init__(self, text: str = "", elide: Qt.TextElideMode = Qt.ElideRight) -> None:
        super().__init__()
        self._full_text = ""
        self._elide = elide
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = text
        self._refresh()

    def text(self) -> str:
        """Texto completo, aunque en pantalla se vea abreviado."""
        return self._full_text

    def _refresh(self) -> None:
        shown = self.fontMetrics().elidedText(self._full_text, self._elide, max(0, self.width() - 4))
        super().setText(shown)
        self.setToolTip(self._full_text if shown != self._full_text else "")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh()
