"""Íconos de línea de la aplicación: SVG de `assets/iconos`, pintados con el color que pida cada botón."""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from PyQt5.QtCore import QBuffer, QByteArray, QSize, Qt
from PyQt5.QtGui import QIcon, QImageReader, QPainter, QPixmap
from PyQt5.QtWidgets import QAbstractButton

import tema

FOLDER = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "assets" / "iconos"
_SIZES = (16, 20, 24, 32, 40, 48)  # para las escalas de Windows, del 100 % al 300 %


@lru_cache(maxsize=None)
def _source(name: str) -> str:
    return (FOLDER / f"{name}.svg").read_text(encoding="utf-8")


@lru_cache(maxsize=None)
def pixmap(name: str, color: str, size: int, ratio: float = 1.0) -> QPixmap:
    """Dibujo de `size` píxeles lógicos, para la escala `ratio` de la pantalla."""
    data = QByteArray(_source(name).replace("#000000", color).encode())
    buffer = QBuffer(data)
    reader = QImageReader(buffer, b"svg")
    pixels = round(size * ratio)
    reader.setScaledSize(QSize(pixels, pixels))
    image = reader.read()
    if image.isNull():
        raise RuntimeError(f"No se pudo dibujar el ícono «{name}»: {reader.errorString()}")
    result = QPixmap.fromImage(image)
    result.setDevicePixelRatio(ratio)
    return result


def _with_gap(pix: QPixmap) -> QPixmap:
    """Deja un cuarto más de ancho a la derecha: Qt pega el texto del botón al ícono."""
    wide = QPixmap(pix.width() * 5 // 4, pix.height())
    wide.fill(Qt.transparent)
    painter = QPainter(wide)
    painter.drawPixmap(0, 0, pix)
    painter.end()
    return wide


def icon(name: str, color: str = tema.TEXT, disabled: str = tema.DISABLED_TEXT) -> QIcon:
    result = QIcon()
    for size in _SIZES:
        result.addPixmap(_with_gap(pixmap(name, color, size)), QIcon.Normal)
        result.addPixmap(_with_gap(pixmap(name, disabled, size)), QIcon.Disabled)
    return result


def set_icon(button: QAbstractButton, name: str, color: str = tema.TEXT, disabled: str = tema.DISABLED_TEXT) -> None:
    button.setIcon(icon(name, color, disabled))
    button.setIconSize(QSize(20, 16))
