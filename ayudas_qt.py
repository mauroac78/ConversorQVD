"""Ayudas para las ventanas: pantallas chicas, textos largos, rueda del ratón y contraste. No conocen la aplicación."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from contextlib import contextmanager
from typing import Iterable, Iterator

from PyQt5.QtCore import QCoreApplication, QEvent, QObject, QSize, Qt, QTranslator, QUrl
from PyQt5.QtGui import QColor, QDesktopServices, QFont, QIcon, QPalette
from PyQt5.QtWidgets import QApplication, QComboBox, QFrame, QHeaderView, QLabel, QPushButton, QScrollArea, QSizePolicy, QStyle, QTableWidget, QToolButton, QWidget

import iconos
import tema

HINT_COLOR = QColor(tema.MUTED)  # 5,9 a 1 sobre blanco


# Textos propios de Qt que se ven en la aplicación. Qt los trae en inglés.
_SPANISH = {
    "ok": "Aceptar", "cancel": "Cancelar", "yes": "Sí", "no": "No", "close": "Cerrar", "save": "Guardar", "discard": "Descartar",
    "open": "Abrir", "apply": "Aplicar", "reset": "Restablecer", "retry": "Reintentar", "ignore": "Ignorar", "abort": "Anular",
    "show details...": "Ver detalles…", "hide details...": "Ocultar detalles…", "undo": "Deshacer", "redo": "Rehacer", "cut": "Cortar",
    "copy": "Copiar", "paste": "Pegar", "delete": "Eliminar", "select all": "Seleccionar todo", "copy link location": "Copiar enlace",
}


class _Spanish(QTranslator):
    def isEmpty(self) -> bool:
        return False

    def translate(self, _context, source, _disambiguation=None, _n=-1) -> str:
        return _SPANISH.get((source or "").replace("&", "").strip().lower(), "")  # '' deja el texto original


def use_spanish(app: QCoreApplication) -> None:
    """Pone en castellano los botones y menús propios de Qt (Yes, Cancel, Copy…)."""
    if app.findChild(_Spanish) is None:
        app.installTranslator(_Spanish(app))


@contextmanager
def filling(table: QTableWidget) -> Iterator[None]:
    """Para llenar una tabla: las columnas que se ajustan al texto se miden una sola vez, al final, y no con cada celda."""
    header = table.horizontalHeader()
    fitted = [c for c in range(header.count()) if header.sectionResizeMode(c) == QHeaderView.ResizeToContents]
    for c in fitted:
        header.setSectionResizeMode(c, QHeaderView.Fixed)
    try:
        yield
    finally:
        for c in fitted:
            header.setSectionResizeMode(c, QHeaderView.ResizeToContents)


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


def elided(text: str, widget: QWidget, width: int = 380) -> str:
    return widget.fontMetrics().elidedText(text, Qt.ElideMiddle, width)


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


class EdgeToggle(QToolButton):
    """Flecha chica, al borde de un panel, para ocultarlo o volver a mostrarlo."""

    WIDTH = 14

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("SideToggle")
        self.setFixedSize(self.WIDTH, 44)
        self.setIconSize(QSize(14, 14))
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)

    def describe(self, to_left: bool, name: str, tip: str) -> None:
        self.setIcon(QIcon(iconos.pixmap("plegar" if to_left else "desplegar", tema.MUTED, 14, self.devicePixelRatioF())))
        self.setAccessibleName(name)
        self.setToolTip(tip)


def resize_to_screen(widget: QWidget, width: int, height: int) -> None:
    """Tamaño inicial, sin pasarse de la pantalla."""
    parent = widget.parentWidget()
    screen = (parent.window().windowHandle().screen() if parent is not None and parent.window().windowHandle() is not None
              else QApplication.primaryScreen())
    title = widget.style().pixelMetric(QStyle.PM_TitleBarHeight)
    free = screen.availableGeometry().size() - QSize(16, title + 16)
    widget.resize(QSize(width, height).boundedTo(free))


class ElidedButton(QPushButton):
    """Botón que abrevia su texto al ancho disponible, en lugar de ensanchar lo que lo contiene."""

    def __init__(self, tip: str) -> None:
        super().__init__()
        self._full_text, self._tip = "", tip
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def set_text(self, text: str, names: Iterable[str] = ()) -> None:
        """`names`: lo que el texto resume, para verlo completo en el tooltip."""
        self._full_text = text
        self.setAccessibleName(text)
        self.setToolTip("\n".join([*names, *([""] if names else []), self._tip]))
        self._refresh()

    def _refresh(self) -> None:
        room = max(0, self.width() - 26)  # los márgenes y el borde
        self.setText(self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, room))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh()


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
