#!/usr/bin/env python3
"""Interfaz gráfica moderna de Windows (PyQt5) para ConversorQVD.

Permite seleccionar archivos o carpetas QVD (también por arrastrar y soltar),
elegir por archivo qué columnas de texto generan una columna derivada `<COL>_LIMPIO`,
exportar a Apache Parquet o CSV (con separador, comillas para saltos de línea y compresión),
seguir el progreso en vivo, cancelar de forma segura y revisar resultados sin recortes.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import dataclasses
import html
import io
import mmap
import multiprocessing
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt5.QtCore import (
    QEasingCurve,
    QEventLoop,
    QPointF,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
)
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QProgressDialog,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QShortcut,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

# En PyInstaller el módulo hermano vive en _MEIPASS o junto al script.
_APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

import actualizacion  # noqa: E402
import analisis  # noqa: E402
import calidad  # noqa: E402
import constancia  # noqa: E402
import consultas  # noqa: E402
import conversor_qvd as cqvd  # noqa: E402
import filtros  # noqa: E402
import recetas  # noqa: E402
import registro  # noqa: E402
from dialogos import FieldDialog  # noqa: E402
from panel_consulta import (  # noqa: E402
    TYPE_ICON_SIZE,
    TYPE_NAMES,
    DataTable,
    QueryPanel,
    QueryWorker,
    paint_type,
    type_icon,
)
from panel_calidad import QualityPanel  # noqa: E402
from panel_filtro import FilterPanel  # noqa: E402
from ventanas_datos import CompareDialog, FieldExplorer, TechnicalDialog  # noqa: E402


CONSOLE_EXE = "ConversorQVD-consola.exe"

# Qt agrega un botón «?» a la barra de título de todas las ventanas secundarias; acá no hace nada.
QApplication.setAttribute(Qt.AA_DisableWindowContextHelpButton, True)

# ============================================================================
# 1. Utilidades, redirección segura de consola y estilos modernos
# ============================================================================


def _resource_path(rel_path: str) -> Path:
    """Resuelve un recurso empaquetado (PyInstaller `_MEIPASS`) o local."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel_path


GUIDE_NAME = "Guia_de_uso_ConversorQVD.html"


def _guide_path() -> Optional[Path]:
    """Guía de uso junto al .exe (portable) o junto al código; None si no está."""
    base = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    guide = base / GUIDE_NAME
    return guide if guide.is_file() else None


def _format_hms(seconds: float) -> str:
    """Formatea segundos como HH:MM:SS."""
    total_s = max(0, int(round(seconds)))
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


# Cómo se muestra cada estado interno del motor: (en la lista de resultados, en el resumen del lote).
STATUS_TEXT = {
    "OK": ("Convertido", "{n} convertido(s)"),
    "SKIPPED": ("Omitido", "{n} omitido(s)"),
    "VERIFY_FAIL": ("Con diferencias", "{n} con diferencias"),
    "PERMISSION_ERROR": ("Sin acceso", "{n} con error"),
    "ERROR": ("Error", "{n} con error"),
    "CANCELLED": ("Cancelado", "{n} cancelado(s)"),
    "NO_ROWS": ("Sin filas", "{n} sin filas que cumplan el filtro"),
}


def _plural(text: str, n: int) -> str:
    """Completa `{n}` y resuelve las terminaciones `(s)` según la cantidad."""
    return text.format(n=cqvd.format_number(n)).replace("(s)", "" if n == 1 else "s")


def _summarize_batch(results: list[dict[str, Any]]) -> str:
    """Resume un lote, por ejemplo: '2 convertidos, 1 omitido, 1 con error'."""
    counts: dict[str, int] = {}
    for r in results:
        status = r.get("status", "OK")
        text = STATUS_TEXT.get(status, STATUS_TEXT["ERROR"])[1]
        if status == "OK" and r.get("inspect_only"):
            text = "{n} inspeccionado(s)"
        counts[text] = counts.get(text, 0) + 1
    return ", ".join(_plural(text, n) for text, n in counts.items())


class _QtLogStream(io.TextIOBase):
    """Stream seguro para `sys.stdout`/`sys.stderr` en modo `--windowed` (emite al log UI)."""

    def __init__(self, emit_fn, fallback=None) -> None:
        super().__init__()
        self._emit_fn = emit_fn
        self._fallback = fallback
        self._buf = ""

    def write(self, text: str) -> int:
        if not text:
            return 0
        if self._fallback is not None:
            try:
                self._fallback.write(text)
            except Exception:
                pass
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._emit_fn(line)
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            self._emit_fn(self._buf.strip())
            self._buf = ""
        if self._fallback is not None:
            try:
                self._fallback.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False


def _ensure_safe_std_streams() -> None:
    """En ejecutables `--windowed` de Windows sys.stdout/stderr pueden ser None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _install_excepthook() -> None:
    """Informa errores no previstos sin que PyQt5 termine el proceso."""

    def _hook(exc_type, exc, tb) -> None:
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            print(detail, file=sys.stderr)
        except Exception:
            pass
        # Los widgets solo se pueden usar desde el hilo principal.
        if QApplication.instance() is not None and threading.current_thread() is threading.main_thread():
            box = QMessageBox(
                QMessageBox.Critical,
                "Error inesperado",
                "Ocurrió un error inesperado. Podés seguir usando la aplicación, "
                "pero conviene revisar el último resultado.",
                QMessageBox.Ok,
                QApplication.activeWindow(),
            )
            box.setDetailedText(detail)
            box.exec_()

    sys.excepthook = _hook


class CleanTabBar(QTabBar):
    """QTabBar con fuente real DemiBold y ancho calculado para no recortar nunca el texto."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
        self.setExpanding(False)
        self.setUsesScrollButtons(False)
        self.setElideMode(Qt.ElideNone)
        self.setDrawBase(False)

    def tabSizeHint(self, index: int) -> QSize:
        fm = QFontMetrics(self.font())
        text = self.tabText(index)
        width = fm.horizontalAdvance(text) + 44
        height = max(36, fm.height() + 16)
        return QSize(width, height)


# Por comienzo del nombre del tipo: (clase de dato, explicación para el tooltip).
TYPE_INFO = {
    "BOOLEAN": ("logico", "Sí o no: ocupa muy poco y evita valores inesperados."),
    "int": ("numero", "Número entero, sin decimales."),
    "INTEGER": ("numero", "Número entero de hasta unos 2.147 millones, positivo o negativo."),
    "BIGINT": ("numero", "Número entero muy grande, para valores que no entran en INTEGER."),
    "double": ("numero", "Número con decimales."),
    "DOUBLE": ("numero", "Número con decimales. Para importes exactos conviene DECIMAL."),
    "date": ("fecha", "Fecha sin hora."),
    "DATE": ("fecha", "Fecha sin hora."),
    "timestamp": ("fecha_hora", "Fecha y hora, con precisión de microsegundos."),
    "TIMESTAMP": ("fecha_hora", "Fecha y hora."),
    "string": ("texto", "Texto de cualquier largo."),
    "VARCHAR": ("texto", "Texto de cualquier largo."),
}
TAG_ROLE = Qt.UserRole + 1


def _type_info(type_name: str) -> tuple[str, str]:
    """Clase y explicación de un tipo ('' si no es un tipo conocido)."""
    for prefix, info in TYPE_INFO.items():
        if type_name.startswith(prefix):
            return info
    return "", ""


def _split_recommendation(rec: str, notes: str) -> tuple[str, str]:
    """Separa 'INTEGER (óptimo; …)' y sus notas en tipo sugerido y detalle legible."""
    m = re.fullmatch(r"(.*?) \((.*)\)", rec)
    suggested, reason = m.groups() if m else (rec, "")
    if reason.startswith("convertible a "):
        suggested, reason = reason[len("convertible a "):], "todos los valores son de tipo sí o no"
    elif reason.startswith("o "):
        reason = f"también {reason[2:]}"
    elif reason in ("destino Parquet", "CSV UTF-8"):
        reason = ""  # repite lo que ya dice el tipo de salida
    reason = reason.replace(" -> ", "; ")
    notes = re.sub(r"rango=\[([^\[\]]+?), ([^\[\]]+?)\]", r"rango \1 a \2", notes)
    notes = re.sub(r"símbolos=\[(-?\d+), (-?\d+)\]", r"rango \1 a \2", notes)
    notes = re.sub(r"\blen=(\d+)\.\.(\d+)", r"largo \1 a \2", notes)
    notes = re.sub(r"(valores|símbolos)=\[(.*)\]", r"valores: \2", notes)
    notes = re.sub(r"~(\d+) distintos", r"unos \1 valores distintos", notes)
    detail = " · ".join(x for x in (reason, notes) if x)
    return suggested, detail[:1].upper() + detail[1:]


class TypeDelegate(QStyledItemDelegate):
    """Dibuja el tipo de dato precedido por la misma etiqueta verde de las consultas."""

    MARGIN = 6
    CHIP_WIDTH = TYPE_ICON_SIZE.width()

    def sizeHint(self, option, index) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width() + self.CHIP_WIDTH + self.MARGIN, size.height())

    def paint(self, painter: QPainter, option, index) -> None:
        tag = index.data(TAG_ROLE)
        if not tag:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        painter.save()
        area = option.rect.adjusted(self.MARGIN, 0, -self.MARGIN, 0)
        painter.save()
        painter.translate(area.left(), area.top() + (area.height() - TYPE_ICON_SIZE.height()) // 2)
        paint_type(painter, tag)
        painter.restore()
        painter.setFont(opt.font)
        painter.setPen(opt.palette.color(QPalette.Text))
        area.setLeft(area.left() + self.CHIP_WIDTH + self.MARGIN)
        painter.drawText(
            area.translated(0, -1), Qt.AlignLeft | Qt.AlignVCenter, opt.fontMetrics.elidedText(text, Qt.ElideRight, area.width())
        )
        painter.restore()


def _align_headers(table: QTableWidget, right: tuple[int, ...] = (), center: tuple[int, ...] = ()) -> None:
    """Alinea cada encabezado igual que los datos de su columna (izquierda si no se indica)."""
    for c in range(table.columnCount()):
        side = Qt.AlignRight if c in right else Qt.AlignHCenter if c in center else Qt.AlignLeft
        table.horizontalHeaderItem(c).setTextAlignment(side | Qt.AlignVCenter)


STATS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("Tipo", "Tipo de los datos guardados"),
    ("Aviso", "Campo vacío, con un solo valor o que identifica cada fila"),
    ("Distintos", "Valores distintos, sin contar nulos"),
    ("Nulos", "Filas sin valor y su porcentaje"),
    ("Mínimo", "Menor número o primera fecha"),
    ("Mediana", "Valor central: la mitad de las filas está por debajo"),
    ("Promedio", "Suma dividida por la cantidad de filas con valor"),
    ("Máximo", "Mayor número o última fecha"),
    ("Ceros", "Filas con valor 0"),
    ("Negativos", "Filas con valor menor que 0"),
    ("Largo", "Caracteres del texto más corto y del más largo (el promedio está en la ayuda de la celda)"),
    ("Vacíos", "Filas con un texto sin caracteres; no son nulos"),
    ("Más frecuente", "Porcentaje de filas y valor que más se repite"),
)


def _one_line(text: str, limit: int) -> str:
    text = " ".join(text[: limit * 4].split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _plain_tooltip(text: str, limit: int) -> str:
    """Texto de datos para un tooltip: escapado, porque Qt interpretaría las etiquetas HTML."""
    shown = text if len(text) <= limit else text[:limit] + "…"
    return f"<qt>{html.escape(shown).replace(chr(10), '<br>')}</qt>"


def _pct(value: float) -> str:
    if 0 < value < 0.1:
        return "<0,1 %"
    if 99.9 < value < 100:
        return ">99,9 %"
    return f"{cqvd.format_number(value, 1)} %"


def _stats_cells(s: "analisis.FieldStats") -> list[tuple[str, str]]:
    """Texto y ayuda de cada celda de la tabla de estadísticas, en el orden de STATS_COLUMNS."""
    fmt = analisis.format_value

    def cell(value: Any) -> tuple[str, str]:
        return (fmt(value) if value is not None else "—", "")

    length = ("—", "")
    if s.len_min is not None:
        text = fmt(s.len_min) if s.len_min == s.len_max else f"{fmt(s.len_min)} a {fmt(s.len_max)}"
        length = (text, f"Largo promedio: {cqvd.format_number(s.len_mean or 0, 1)} caracteres")
    top = ("—", "Ningún valor se repite" if s.distinct else "")
    if s.top_count:
        value = fmt(s.top_value)
        top = (
            f"{_pct(s.top_pct)} · {_one_line(value, 60) or '(texto vacío)'}",
            _plain_tooltip(f"{value}\n\n{cqvd.format_number(s.top_count)} filas", 1500),
        )
    nulls = "0" if not s.nulls else f"{cqvd.format_number(s.nulls)} · {_pct(s.null_pct)}"
    return [
        (analisis.KIND_LABELS[s.kind], ""), (s.notice, ""), cell(s.distinct), (nulls, ""), cell(s.minimum),
        cell(s.median), cell(s.mean), cell(s.maximum), cell(s.zeros), cell(s.negatives), length, cell(s.empties),
        top,
    ]


class FlexTable(QTableWidget):
    """Tabla con una columna que ocupa el espacio libre, pero nunca se achica hasta recortar el texto."""

    def __init__(self, columns: int, flex_col: int) -> None:
        super().__init__(0, columns)
        self._flex_col = flex_col

    def fit_flex_column(self) -> None:
        hdr = self.horizontalHeader()
        needed = sum(
            max(self.sizeHintForColumn(c), hdr.sectionSizeHint(c)) for c in range(self.columnCount())
        )
        mode = QHeaderView.Stretch if needed <= self.viewport().width() else QHeaderView.ResizeToContents
        if hdr.sectionResizeMode(self._flex_col) != mode:
            hdr.setSectionResizeMode(self._flex_col, mode)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_flex_column()


class LogView(QTextEdit):
    """Muestra el registro con estilo de consola. Mientras hay una tarea en curso se actualiza solo."""

    def __init__(self, log: "registro.Log") -> None:
        super().__init__()
        self._log = log
        self.setReadOnly(True)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)

    def refresh(self) -> None:
        """Redibuja sin mover la posición. Lo más reciente está arriba, así que lo que corre queda a la vista."""
        bar = self.verticalScrollBar()
        pos = bar.value()
        self.setHtml(self._log.to_html())
        bar.setValue(pos)
        if self._log.running and not self._timer.isActive():
            self._timer.start()

    def _tick(self) -> None:
        if not self._log.running:
            self._timer.stop()
        # Redibujar quitaría la selección a quien está por copiar un fragmento.
        if self.isVisible() and not self.textCursor().hasSelection():
            self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()


class KpiIcon(QWidget):
    """Ícono verde de una tarjeta del resumen, dibujado con QPainter para verse nítido en cualquier escala."""

    KINDS = ("filas", "tamano", "verificacion", "tiempo", "limpio")
    GREEN = QColor("#1F6B45")
    BACKGROUND = QColor("#E3EFE8")

    def __init__(self, kind: str, size: int = 30) -> None:
        super().__init__()
        if kind not in self.KINDS:
            raise ValueError(f"Ícono desconocido: {kind}")
        self.kind = kind
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WA_TranslucentBackground)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        s = self.width() / 30.0  # el dibujo está pensado en una grilla de 30 x 30
        p.scale(s, s)
        p.setPen(Qt.NoPen)
        p.setBrush(self.BACKGROUND)
        p.drawEllipse(QRectF(0, 0, 30, 30))
        pen = QPen(self.GREEN, 1.7)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        getattr(self, f"_draw_{self.kind}")(p)
        p.end()

    @staticmethod
    def _draw_filas(p: QPainter) -> None:
        p.drawRoundedRect(QRectF(8, 9, 14, 12), 2, 2)
        for y in (13, 17):
            p.drawLine(QPointF(8, y), QPointF(22, y))
        p.drawLine(QPointF(13, 9), QPointF(13, 21))

    @staticmethod
    def _draw_tamano(p: QPainter) -> None:
        doc = QPainterPath(QPointF(10, 7.5))
        for x, y in ((17, 7.5), (21, 11.5), (21, 22.5), (10, 22.5)):
            doc.lineTo(x, y)
        doc.closeSubpath()
        p.drawPath(doc)
        fold = QPainterPath(QPointF(17, 7.5))
        fold.lineTo(17, 11.5)
        fold.lineTo(21, 11.5)
        p.drawPath(fold)
        for y in (15.5, 19):
            p.drawLine(QPointF(13, y), QPointF(18, y))

    @staticmethod
    def _draw_verificacion(p: QPainter) -> None:
        shield = QPainterPath(QPointF(15, 7))
        shield.lineTo(21.5, 9.5)
        shield.lineTo(21.5, 14.5)
        shield.quadTo(21.5, 20.5, 15, 23.5)
        shield.quadTo(8.5, 20.5, 8.5, 14.5)
        shield.lineTo(8.5, 9.5)
        shield.closeSubpath()
        p.drawPath(shield)
        check = QPainterPath(QPointF(11.8, 15))
        check.lineTo(14.2, 17.4)
        check.lineTo(18.5, 12.6)
        p.drawPath(check)

    @staticmethod
    def _draw_tiempo(p: QPainter) -> None:
        p.drawEllipse(QPointF(15, 15), 7.5, 7.5)
        p.drawLine(QPointF(15, 15), QPointF(15, 10.5))
        p.drawLine(QPointF(15, 15), QPointF(18.5, 16.8))

    @staticmethod
    def _draw_limpio(p: QPainter) -> None:
        p.setPen(Qt.NoPen)
        p.setBrush(KpiIcon.GREEN)
        for cx, cy, r in ((13.5, 16.5, 6.5), (20, 10, 3.2)):
            star = QPainterPath(QPointF(cx, cy - r))
            for x, y in ((cx + r, cy), (cx, cy + r), (cx - r, cy), (cx, cy - r)):
                star.quadTo(cx, cy, x, y)  # puntas curvas hacia el centro: destello de cuatro puntas
            p.drawPath(star)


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


def _animations_enabled() -> bool:
    """Si Windows tiene activados los efectos de animación (Accesibilidad → Efectos visuales)."""
    if sys.platform != "win32":
        return True
    enabled = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(enabled.value)


class UpdateNotice(QPushButton):
    """Aviso de versión nueva en la cabecera, con una flecha hacia la versión actual. Se mueve unos segundos y para."""

    ARROW_SPACE = 28  # coincide con el margen izquierdo de #UpdateNotice

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("UpdateNotice")
        self.setCursor(Qt.PointingHandCursor)
        self.version = ""
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setKeyValueAt(0.5, 1.0)
        self._anim.setEndValue(0.0)
        self._anim.setDuration(900)
        self._anim.setEasingCurve(QEasingCurve.InOutSine)
        self._anim.valueChanged.connect(self._repaint_arrow)
        self.hide()

    def _repaint_arrow(self, _value=None) -> None:
        self.update(0, 0, self.ARROW_SPACE, self.height())

    def show_version(self, version: str) -> None:
        self.version = version
        self.setText(f"Hay una nueva actualización: v{version}")
        self.setAccessibleName(self.text())
        self.setToolTip("Hacé clic para ver las novedades. Antes de instalarla, pregunta.")
        self.show()
        self._play(8)

    def clear(self) -> None:
        self.version = ""
        self._anim.stop()
        self.hide()

    def _play(self, loops: int) -> None:
        if self._anim.state() != QVariantAnimation.Running and _animations_enabled():
            self._anim.setLoopCount(loops)
            self._anim.start()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._play(2)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor("#FFD98A"), 2.2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        x, y = 8.0 - 6.0 * float(self._anim.currentValue() or 0.0), self.height() / 2
        p.drawLine(QPointF(x, y), QPointF(x + 14, y))
        p.drawPolyline(QPointF(x + 5, y - 5), QPointF(x, y), QPointF(x + 5, y + 5))
        p.end()


class HelpDialog(QDialog):
    """Ventana modal de ayuda explicando qué hace ConversorQVD y cómo usar cada función."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ayuda · ConversorQVD")
        self.resize(660, 560)
        self.setMinimumSize(520, 420)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 14)
        lay.setSpacing(12)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setStyleSheet("QTextBrowser { padding: 12px; font-size: 9.5pt; }")
        browser.setHtml(
            """
            <h2 style="margin-top:0; color:#175236;">ConversorQVD %VERSION%</h2>
            <p>Convierte archivos binarios de QlikView (<b>.qvd</b>) directamente a
            <b>Apache Parquet</b> o <b>CSV</b> en streaming, sin necesidad de instalar QlikView
            y respetando los tipos reales almacenados en las tablas de símbolos.</p>

            <h3 style="color:#14211B; margin-bottom:4px;">Cómo usar la aplicación</h3>
            <ol style="margin-top:4px; line-height:1.45;">
              <li><b>Cargar archivos:</b> usá <i>+ Archivos…</i>, <i>+ Carpeta…</i> o simplemente
              arrastrá archivos/carpetas desde el Explorador hacia la ventana.</li>
              <li><b>Conocer los datos (opcional):</b> arriba de la tabla de campos, <i>Estadísticas</i> calcula
              distintos, nulos, mínimo, mediana, promedio, máximo, largo de los textos y valor más frecuente de cada
              campo, y permite exportarlos a CSV o HTML. <i>Gráficos…</i> muestra la distribución y los valores más
              frecuentes; <i>Comparar</i>, las diferencias con otro archivo. <i>Vista previa</i> muestra las primeras
              100 filas. <i>Más → Información técnica…</i> dice quién generó el archivo y de dónde salieron los datos.</li>
              <li><b>Controlar la calidad (opcional):</b> en <i>Calidad</i>, agregá lo que cada campo tiene que cumplir, o
              usá <i>Sugerir</i>. <i>Comprobar</i> cuenta las filas que no cumplen e <i>Informe…</i> guarda el resultado.
              En una fecha podés escribir <code>hoy</code>. Las reglas no cambian la conversión.</li>
              <li><b>Exportar solo una parte (opcional):</b> en <i>Campos</i>, destildá <i>Exportar</i> en los que
              no necesites. En <i>Filtrar</i>, agregá condiciones para elegir las filas: fechas, números o textos que
              contienen una palabra. Se combinan con todas, alguna o una fórmula, por ejemplo
              <code>1 Y NO (2 O 3)</code>. <i>Contar filas</i> dice cuántas cumplen. La salida termina en
              <code>_filtrado</code> y no reemplaza a la completa.</li>
              <li><b>Limpiar HTML por campo (opcional):</b> hacé clic en un QVD de la tabla izquierda
              para ver sus columnas a la derecha. Marcá las que tengan código HTML (por ejemplo
              <code>DETALLE</code> en notas) para generar una columna adicional <code>&lt;CAMPO&gt;_LIMPIO</code>
              sin etiquetas HTML y conservando párrafos. También podés usar <i>Autodetectar HTML</i>.</li>
              <li><b>Cambiar un campo (opcional):</b> con doble clic, o con <i>Cambiar campo…</i>, se le da otro
              nombre en la salida. Si el campo guarda un número y un texto, como <code>1234,5</code> y
              <code>$ 1.234,50</code>, se elige cuál exportar, o los dos.</li>
              <li><b>Elegir formato de salida:</b>
                <ul>
                  <li><b>Parquet (.parquet):</b> ideal para analítica rápida (DuckDB/Python/Spark),
                  tipado estricto y máxima compresión (<code>zstd</code> recomendada).</li>
                  <li><b>CSV (.csv / .zip / .csv.gz / .csv.zst):</b> útil para Excel u otros sistemas.
                  Podés elegir el separador (<code>;</code>, <code>,</code>, <code>TAB</code>,
                  <code>|</code> u otro), compresión (ZIP compatible >4 GB, GZIP o ZSTD) y comillas
                  dobles automáticas (<i>En texto / saltos de línea</i>) para que los Enter dentro
                  de una nota larga <b>no rompan las filas</b>. Debajo de las opciones, la aplicación
                  avisa si el separador elegido aparece dentro de los textos y sugiere otro.</li>
                  <li>Debajo se ve el <b>tamaño estimado</b> de la salida y el espacio libre en el disco.</li>
                </ul>
              </li>
              <li><b>Ejecutar y revisar:</b> hacé clic en <i>Convertir</i> (o <i>Solo inspeccionar</i>
              para revisar estructura sin escribir archivos). Seguí el progreso en tiempo real o cancelá
              sin dejar archivos corruptos. Al terminar, consultá la pestaña <i>3. Resultado de la conversión</i>
              y exportá el detalle a CSV si lo necesitás. Desde ahí podés volver a la configuración o empezar un
              <i>Nuevo lote</i>, que vacía la lista y conserva las opciones de salida.</li>
            </ol>

            <h3 style="color:#14211B; margin-bottom:4px;">Recetas y conversiones repetidas</h3>
            <p style="margin-top:4px;"><b>Recetas → Guardar como receta…</b> guarda los archivos incluidos, sus campos y
            filtros, y las opciones de salida, para repetir la conversión igual. <b>Copiar comando para programarla</b>
            sirve para ejecutarla desde el Programador de tareas de Windows, sin abrir la ventana.
            <b>Convertir solo si cambió</b> omite los QVD que siguen iguales. <b>Guardar constancia</b> deja un archivo con
            la huella SHA-256 del QVD y de la salida, las filas, los filtros y el nivel de verificación.</p>

            <h3 style="color:#14211B; margin-bottom:4px;">Consultar sin convertir</h3>
            <p style="margin-top:4px;">En la pestaña <i>2. Consultar</i>, cada archivo de la lista es una tabla y se puede
            consultar con SQL. <b>Ejemplos</b> escribe consultas frecuentes: contar por campo, buscar duplicados, cruzar dos
            archivos o unir varios con los mismos campos. Se muestran las primeras 1.000 filas; <b>Exportar</b> guarda todas
            en Parquet, CSV o una base DuckDB. Los filtros y campos elegidos en la primera pestaña no se aplican. Una
            consulta solo puede leer los archivos de la lista.</p>

            <h3 style="color:#14211B; margin-bottom:4px;">Atajos de teclado</h3>
            <p style="margin-top:4px;"><b>Ctrl+O</b> agregar archivos · <b>Ctrl+Mayús+O</b> agregar carpeta ·
            <b>Supr</b> quitar el archivo seleccionado · <b>Ctrl+Enter</b> convertir, o ejecutar la consulta ·
            <b>Mayús+Esc</b> cancelar el proceso · <b>F1</b> ayuda</p>

            <h3 style="color:#14211B; margin-bottom:4px;">Rendimiento</h3>
            <p style="margin-top:4px;">La conversión usa todos los núcleos de la PC: comprime el ZIP en varios
            hilos y limpia el HTML en varios procesos. En una PC con pocos núcleos funciona igual, aunque tarda
            más. El registro de ejecución indica cuántos usó.</p>
            <h3 style="color:#14211B; margin-bottom:4px;">Actualizaciones</h3>
            <p style="margin-top:4px;">El botón <b>Actualizar</b>, arriba a la derecha junto a <i>Ayuda</i>,
            consulta en GitHub si hay una versión nueva.
            Si la hay, muestra las novedades y pregunta antes de instalarla. Al aceptar, descarga la versión,
            comprueba que el archivo sea el publicado, cierra la aplicación, la actualiza con su guía y la
            vuelve a abrir. Si algo falla, vuelve a la versión anterior. Además, conserva la versión anterior
            en una carpeta al lado, terminada en <code>.anterior</code>. Al abrirse, la aplicación
            consulta el número de la última versión y, si hay una nueva, lo avisa junto al nombre, sin interrumpir. No
            envía datos tuyos ni de los archivos. Se puede desactivar acá abajo.</p>

            <h3 style="color:#14211B; margin-bottom:4px;">Portabilidad</h3>
            <p style="margin-top:4px;">Copiando la carpeta completa donde está <code>ConversorQVD.exe</code>
            (junto con su subcarpeta <code>_internal</code> y la guía de uso) podés ejecutarla en cualquier PC
            Windows 64 bits sin instalar Python ni dependencias.</p>
            """.replace("%VERSION%", cqvd.__version__)
        )

        btn_row = QHBoxLayout()
        guide = _guide_path()
        if guide is not None:
            self.btn_guide = QPushButton("Abrir guía completa")
            self.btn_guide.setToolTip(f"Abre {GUIDE_NAME} en el navegador: paso a paso, con capturas.")
            self.btn_guide.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(guide))))
            btn_row.addWidget(self.btn_guide)
        if isinstance(parent, MainWindow):
            self.chk_auto_update = QCheckBox("Avisar si hay una versión nueva al abrir")
            self.chk_auto_update.setToolTip("Al abrir la aplicación, consulta en GitHub el número de la última versión.")
            self.chk_auto_update.setChecked(parent.auto_update_check())
            self.chk_auto_update.toggled.connect(parent.set_auto_update_check)
            btn_row.addSpacing(8)
            btn_row.addWidget(self.chk_auto_update)
        btn_row.addStretch(1)
        btn_close = QPushButton("Cerrar")
        btn_close.setObjectName("PrimaryBtn")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)

        lay.addWidget(browser, 1)
        lay.addLayout(btn_row)



MODERN_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #E9ECEA;
    color: #14211B;
    font-family: "Segoe UI", sans-serif;
    font-size: 9pt;
}
QFrame#HeaderCard {
    background-color: #1F6B45;
    border: none;
    border-radius: 4px;
}
QFrame#HeaderCard QLabel {
    background: transparent;
    color: #FFFFFF;
}
QPushButton#UpdateNotice {
    margin-left: 28px;
    padding: 3px 12px;
    background-color: #FFE3A6;
    color: #4A2C00;
    border: none;
    border-radius: 9px;
    font-weight: 600;
}
QPushButton#UpdateNotice:hover, QPushButton#UpdateNotice:focus {
    background-color: #FFF1CF;
}
QPushButton#UpdateNotice:disabled {
    background-color: #C9D8CF;
    color: #3A4741;
}
QLabel#HeaderBadge {
    padding: 4px 10px;
}
QFrame.Card, QFrame.KpiCard {
    background-color: #FFFFFF;
    border: 1px solid #D5DBD8;
    border-radius: 4px;
}
QFrame.Card QLabel, QFrame.Card QCheckBox, QFrame.KpiCard QLabel, QWidget#InlineOpts, QFrame.Card QSplitter {
    background-color: transparent;
}
QLabel.CardTitle {
    font-size: 11pt;
    font-weight: 600;
}
QLabel.Muted, QLabel.KpiTitle, QLabel.KpiSub {
    color: #52605A;
    font-size: 8.5pt;
}
QLabel.KpiValue {
    font-size: 13pt;
    font-weight: 600;
}
QTabWidget::pane {
    border: none;
    background: transparent;
    margin-top: 6px;
}
QTabBar::tab {
    background-color: #CFD6D2;
    color: #14211B;
    border: 1px solid #C3CBC7;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    padding: 6px 14px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: #FFFFFF;
    border-top: 3px solid #1F6B45;
}
QTabBar::tab:hover:!selected {
    background-color: #DFE6E2;
}
QTabBar::tab:focus {
    border: 2px solid #1F6B45;
}
QPushButton {
    background-color: #FFFFFF;
    color: #14211B;
    border: 1px solid #7C8983;
    border-radius: 4px;
    padding: 4px 11px;
}
QPushButton:hover {
    background-color: #F0F5F2;
    border-color: #1F6B45;
}
QPushButton:pressed {
    background-color: #D5E8DD;
}
QPushButton:focus {
    border: 2px solid #1F6B45;
    padding: 3px 10px;
}
QPushButton#AccentBtn {
    color: #175236;
    border-color: #1F6B45;
}
QPushButton#SegBtn {
    background-color: transparent;
    color: #3A4741;
    border: 1px solid #C3CBC7;
    padding: 3px 10px;
}
QPushButton#SegBtn:hover {
    background-color: #F0F5F2;
}
QPushButton#SegBtn:checked {
    background-color: #D5E8DD;
    color: #175236;
    border-color: #1F6B45;
}
QPushButton#SegBtn:focus {
    border: 2px solid #1F6B45;
    padding: 2px 9px;
}
QPushButton#SegBtn:disabled {
    color: #87918C;
    border-color: #D5DBD8;
}
QTextEdit#txt_log {
    background-color: #101512;
    color: #E4EAE7;
    border: 1px solid #101512;
    border-radius: 4px;
    padding: 10px 14px;
    font-family: "Cascadia Mono", Consolas, monospace;
    font-size: 9.5pt;
    selection-background-color: #1F6B45;
    selection-color: #FFFFFF;
}
QLabel#lbl_estimate[estado="aviso"] {
    color: #A32018;
    font-weight: 600;
}
QPushButton#PrimaryBtn {
    background-color: #1F6B45;
    color: #FFFFFF;
    border-color: #1F6B45;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: #175236;
}
QPushButton#PrimaryBtn:focus {
    border-color: #14211B;
}
QPushButton#GhostBtn {
    background-color: transparent;
    color: #3A4741;
    border-color: transparent;
}
QPushButton#GhostBtn:hover {
    background-color: #E9ECEA;
    color: #14211B;
}
QPushButton#GhostBtn:pressed {
    background-color: #D5E8DD;
}
QPushButton#GhostBtn:focus {
    border-color: #1F6B45;
}
QPushButton#DangerBtn {
    color: #A32018;
    border-color: #C98B86;
}
QPushButton#DangerBtn:hover {
    background-color: #FBEDEC;
    border-color: #A32018;
}
QPushButton#HelpBtn {
    background-color: transparent;
    color: #FFFFFF;
    border-color: #FFFFFF;
}
QPushButton#HelpBtn:hover {
    background-color: #175236;
}
QPushButton:disabled, QPushButton#AccentBtn:disabled, QPushButton#PrimaryBtn:disabled, QPushButton#DangerBtn:disabled {
    background-color: #EEF0EF;
    color: #87918C;
    border-color: #C3CBC7;
}
QPushButton#GhostBtn:disabled {
    background-color: transparent;
    color: #9AA39F;
    border-color: transparent;
}
QLineEdit, QComboBox {
    background-color: #FFFFFF;
    color: #14211B;
    border: 1px solid #7C8983;
    border-radius: 4px;
    padding: 3px 8px;
    min-height: 22px;
    selection-background-color: #1F6B45;
    selection-color: #FFFFFF;
}
QLineEdit:focus, QComboBox:focus {
    border: 2px solid #1F6B45;
    padding: 2px 7px;
}
QLineEdit:disabled, QComboBox:disabled {
    background-color: #EEF0EF;
    color: #87918C;
    border-color: #C3CBC7;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox::down-arrow {
    image: url("@FLECHA@");
    width: 12px;
    height: 12px;
}
QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    color: #14211B;
    border: 1px solid #7C8983;
    selection-background-color: #D5E8DD;
    selection-color: #14211B;
    outline: 0;
}
QComboBox QAbstractItemView::item {
    min-height: 24px;
    padding: 2px 8px;
}
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {
    background-color: #D5E8DD;
    color: #14211B;
}
QPushButton::menu-indicator {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    right: 6px;
}
QPushButton#MenuBtn {
    padding-right: 22px;
}
QMenu {
    background: #FFFFFF;
    border: 1px solid #A9B5AF;
    padding: 4px;
}
QMenu::item {
    padding: 6px 18px;
}
QMenu::item:selected {
    background: #D5E8DC;
    color: #14211B;
}
QMenu::item:disabled {
    color: #87918C;
}
QMenu::separator {
    height: 1px;
    background: #D5DCD8;
    margin: 4px 8px;
}
QCheckBox {
    spacing: 7px;
}
QCheckBox:focus {
    color: #175236;
    text-decoration: underline;
}
QCheckBox:disabled {
    color: #87918C;
}
QCheckBox::indicator, QTableWidget::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid #7C8983;
    border-radius: 3px;
    background-color: #FFFFFF;
}
QCheckBox::indicator:checked, QTableWidget::indicator:checked {
    background-color: #1F6B45;
    border-color: #1F6B45;
    image: url("@TILDE@");
}
QCheckBox::indicator:disabled, QTableWidget::indicator:disabled {
    background-color: #EEF0EF;
    border-color: #C3CBC7;
}
QCheckBox::indicator:checked:disabled, QTableWidget::indicator:checked:disabled {
    background-color: #87918C;
    border-color: #87918C;
}
QTableWidget {
    background-color: #FFFFFF;
    alternate-background-color: #F5F7F6;
    border: 1px solid #C3CBC7;
    gridline-color: #C3CBC7;
    selection-background-color: #D5E8DD;
    selection-color: #14211B;
}
QTableWidget:focus {
    border-color: #1F6B45;
}
QTableWidget::item {
    padding: 1px 3px;
}
QTableWidget::item:selected {
    background-color: #D5E8DD;
    color: #14211B;
}
QHeaderView {
    background-color: #DFE6E2;
}
QTableCornerButton::section {
    background-color: #DFE6E2;
    border: none;
}
QHeaderView::section {
    background-color: #DFE6E2;
    color: #14211B;
    font-weight: 600;
    border: none;
    border-right: 1px solid #C3CBC7;
    border-bottom: 1px solid #7C8983;
    padding: 4px 6px;
}
QHeaderView::section:vertical {
    color: #52605A;
    font-weight: 400;
    border-bottom: 1px solid #C3CBC7;
    padding: 1px 6px;
}
QProgressBar {
    background-color: #CFD6D2;
    color: #14211B;
    border: none;
    text-align: center;
    border-radius: 4px;
    font-size: 8.5pt;
}
QProgressBar::chunk {
    border-radius: 4px;
    background-color: #7DBF9B;
}
QLabel#StageMsg {
    font-weight: 600;
}
QLabel#StageMsg[estado="error"] {
    color: #A32018;
}
QProgressBar[estado="error"]::chunk {
    background-color: #E3A39E;
}
QProgressBar[estado="aviso"]::chunk {
    background-color: #E8C07A;
}
QLabel#HeaderVersion {
    font-size: 8.5pt;
}
QLabel#FieldError {
    color: #A32018;
    background-color: transparent;
}
QLineEdit[invalido="true"] {
    border: 2px solid #A32018;
    padding: 2px 7px;
}
QTreeWidget, QPlainTextEdit#SqlEditor {
    background-color: #FFFFFF;
    color: #14211B;
    border: 1px solid #C3CBC7;
    border-radius: 4px;
    selection-background-color: #D5E8DD;
    selection-color: #14211B;
}
QTreeWidget::item {
    padding: 2px;
}
QTreeWidget::item:selected {
    background-color: #D5E8DD;
    color: #14211B;
}
QPlainTextEdit#SqlEditor {
    font-family: "Cascadia Mono", Consolas, monospace;
    font-size: 10pt;
    padding: 6px;
}
QTreeWidget:focus, QPlainTextEdit#SqlEditor:focus {
    border-color: #1F6B45;
}
QLabel#lbl_query_status[estado="ok"] {
    color: #1F6B45;
    font-weight: 600;
}
QLabel#lbl_query_status[estado="aviso"] {
    color: #8A4B00;
}
QLabel#lbl_query_status[estado="error"] {
    color: #A32018;
}
QScrollArea#FilterScroll, QWidget#FilterRows {
    background-color: #FFFFFF;
}
QStackedWidget#FieldsStack, QWidget#FilterPanel, QWidget#FilterCombine, QWidget#FilterSpacer {
    background-color: transparent;
}
QScrollArea#FilterScroll {
    border: 1px solid #C3CBC7;
}
QLabel#lbl_filter_status[estado="ok"] {
    color: #1F6B45;
    font-weight: 600;
}
QLabel#lbl_filter_status[estado="aviso"] {
    color: #8A4B00;
}
QFrame#RuleRow {
    background-color: transparent;
    border: none;
    border-bottom: 1px solid #E3E8E5;
}
QLabel#RuleResult {
    color: #52605A;
}
QLabel#RuleResult[estado="ok"] {
    color: #1F6B45;
}
QLabel#RuleResult[estado="aviso"], QLabel#RuleResult[estado="sin_comprobar"] {
    color: #8A4B00;
}
QLabel#RuleResult[estado="error"] {
    color: #A32018;
    font-weight: 600;
}
QWidget#ChartPage {
    background-color: #FFFFFF;
}
QWidget#ChartPage QLabel {
    background-color: transparent;
}
QListWidget#FieldList {
    background-color: #FFFFFF;
    border: 1px solid #C3CBC7;
    outline: none;
}
QListWidget#FieldList::item {
    padding: 4px;
    color: #14211B;
}
QListWidget#FieldList::item:selected {
    background-color: #D5E8DD;
    color: #14211B;
}
QLabel#ChartTitle {
    color: #175236;
    font-size: 13pt;
    font-weight: 600;
}
QLabel#EmptyMsg {
    color: #52605A;
    background-color: transparent;
    padding: 2px 4px;
}
QLabel#ResultMsg {
    background-color: #FFFFFF;
    border: 1px solid #C3CBC7;
    border-left: 4px solid #52605A;
    border-radius: 4px;
    padding: 7px 10px;
}
QLabel#lbl_sep_check {
    background-color: #FFFFFF;
    border: 1px solid #C3CBC7;
    border-left: 4px solid #52605A;
    border-radius: 4px;
    padding: 5px 9px;
}
QLabel#lbl_sep_check[estado="ok"] {
    border-left-color: #2F8A5B;
}
QLabel#lbl_sep_check[estado="aviso"] {
    border-left-color: #B36B00;
}
QLabel#ResultMsg[estado="error"] {
    border-left-color: #A32018;
}
QLabel#ResultMsg[estado="aviso"] {
    border-left-color: #B36B00;
}
QTextBrowser {
    background-color: #FFFFFF;
    color: #14211B;
    border: 1px solid #C3CBC7;
    border-radius: 4px;
}
QScrollBar:vertical {
    background: transparent;
    width: 12px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 12px;
}
QScrollBar::handle {
    background-color: #7C8983;
    margin: 2px;
}
QScrollBar::handle:vertical {
    min-height: 28px;
}
QScrollBar::handle:horizontal {
    min-width: 28px;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0;
    height: 0;
}
QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
}
QToolTip {
    background-color: #FFFFFF;
    color: #14211B;
    border: 1px solid #7C8983;
}
""".replace("@FLECHA@", _resource_path("assets/ui_flecha.png").as_posix()).replace(
    "@TILDE@", _resource_path("assets/ui_tilde.png").as_posix()
)


# ============================================================================
# 2. Estado de entrada y trabajadores en segundo plano (QThread)
# ============================================================================


@dataclass
class QvdFileItem:
    """Metadatos cargados de un QVD y columnas seleccionadas para limpieza HTML."""

    path: Path
    header: cqvd.QvdHeader
    included: bool = True
    clean_cols: set[str] = field(default_factory=set)
    numeric_cols: set[str] = field(default_factory=set)
    excluded: set[str] = field(default_factory=set)  # campos que no se exportan
    row_filter: filtros.RowFilter = field(default_factory=filtros.RowFilter)
    kinds: dict[str, str] = field(default_factory=dict)  # tipo de cada campo para el filtro; se lee al usarlo
    renames: dict[str, str] = field(default_factory=dict)  # nombre original: nombre en la salida
    duals: dict[str, str] = field(default_factory=dict)  # campos de los que se exporta el número o ambos
    dual_fields: set[str] = field(default_factory=set)  # campos que guardan número y texto
    rules: list[calidad.Rule] = field(default_factory=list)  # reglas de calidad; no cambian la conversión
    quality: Optional[calidad.Report] = None  # última comprobación de las reglas
    matched: Optional[Any] = None  # filas que cumplen el filtro actual (None: sin contar)

    @property
    def export_cols(self) -> Optional[list[str]]:
        """Campos a exportar, o None si son todos."""
        return [fh.name for fh in self.header.fields if fh.name not in self.excluded] if self.excluded else None

    @property
    def active_filter(self) -> Optional[filtros.RowFilter]:
        return self.row_filter if self.row_filter.conditions else None

    @property
    def is_partial(self) -> bool:
        return bool(self.excluded or self.row_filter.conditions)

    def load_kinds(self) -> dict[str, str]:
        if not self.kinds:
            self.kinds = filtros.field_kinds(self.header)
        return self.kinds

    def output_names(
        self, renames: Optional[dict[str, str]] = None, duals: Optional[dict[str, str]] = None
    ) -> dict[str, list[str]]:
        """Columnas que genera cada campo; lanza `SelectionError` si algún nombre no sirve."""
        return cqvd.output_field_names(
            [fh.name for fh in self.header.fields], self.renames if renames is None else renames,
            self.duals if duals is None else duals, self.clean_cols, self.export_cols,
        )

    def generated_text(self, name: str) -> str:
        """Qué se genera a partir de un campo, si no es solo una columna igual al original."""
        out, mode = self.renames.get(name, name), self.duals.get(name, "texto")
        parts = [] if name in self.excluded else [out] if out != name or mode != "texto" else []
        if mode == "ambos" and parts:
            parts.append(f"{out}{cqvd.NUMBER_SUFFIX}")
        elif mode == "numero" and parts:
            parts[0] += " (número)"
        if name in self.clean_cols:
            parts.append(f"{out}_LIMPIO")
        return ", ".join(parts)

    def to_recipe(self) -> recetas.FileRecipe:
        return recetas.FileRecipe(
            self.path.name, os.path.abspath(self.path), [fh.name for fh in self.header.fields], self.export_cols,
            self.ordered_clean_cols, self.active_filter, dict(self.renames), dict(self.duals), list(self.rules),
        )

    def apply_recipe(self, recipe: recetas.FileRecipe) -> None:
        """Copia la selección de una receta. Hay que comprobar antes que no falten campos."""
        self.excluded = set() if recipe.export is None else {fh.name for fh in self.header.fields} - set(recipe.export)
        self.clean_cols = {fh.name for fh in self.header.fields if fh.name in recipe.clean and not self.clean_blocker(fh)}
        self.row_filter = recipe.row_filter or filtros.RowFilter()
        self.renames, self.duals, self.matched = dict(recipe.renames), dict(recipe.duals), None
        self.rules, self.quality = list(recipe.rules), None

    def copy_selection(self, other: "QvdFileItem") -> list[str]:
        """Copia los campos, la limpieza, los nombres y el filtro de otro archivo.

        Si a este le falta un campo que se limpia, se filtra, se renombra o se exporta como número, no cambia nada y
        devuelve cuáles faltan. Los que el otro no tiene se exportan.
        """
        recipe = other.to_recipe()
        names = {fh.name for fh in self.header.fields}
        recipe.fields = []
        recipe.export = None
        recipe.rules = self.rules  # las reglas son de cada archivo
        missing = recipe.missing_fields(names)
        if not missing:
            self.apply_recipe(recipe)
            self.excluded = other.excluded & names
        return missing

    def selection_problem(self) -> str:
        """Por qué no se puede convertir con los campos y el filtro elegidos ('' si se puede)."""
        if self.export_cols == [] and not self.clean_cols:
            return "No hay ningún campo tildado en «Exportar»."
        try:
            self.output_names()
        except cqvd.SelectionError as exc:
            return str(exc)
        if self.active_filter is not None:
            try:
                filtros.validate(self.active_filter, self.load_kinds())
            except filtros.FilterError as exc:
                return str(exc)
            except OSError as exc:
                return cqvd.describe_error(exc)
        return ""

    @property
    def ordered_clean_cols(self) -> list[str]:
        return [fh.name for fh in self.header.fields if fh.name in self.clean_cols]

    def clean_blocker(self, fh: cqvd.QvdFieldHeader) -> str:
        """Motivo por el que un campo no admite limpieza HTML ('' si la admite)."""
        if fh.number_format_type in ("DATE", "TIMESTAMP") or fh.name in self.numeric_cols:
            return "no es texto"
        clean_name = f"{fh.name}_LIMPIO".lower()
        if any(f.name.lower() == clean_name for f in self.header.fields):
            return "ya existe"
        return ""


class BatchWorker(QThread):
    """Ejecuta la conversión/inspección de un lote de QVDs fuera del hilo de UI."""

    file_started = pyqtSignal(int, int, str)
    file_progress = pyqtSignal(int, int, dict)
    file_finished = pyqtSignal(int, dict)
    log_line = pyqtSignal(str)
    batch_finished = pyqtSignal(list, float)

    def __init__(self, tasks: list[dict[str, Any]], options: dict[str, Any]) -> None:
        super().__init__()
        self.tasks = tasks
        self.options = options
        self.cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        orig_out, orig_err = sys.stdout, sys.stderr
        stream = _QtLogStream(self.log_line.emit)
        sys.stdout = stream
        sys.stderr = stream

        t0 = time.perf_counter()
        results: list[dict[str, Any]] = []
        total = len(self.tasks)

        try:
            for idx, item in enumerate(self.tasks):
                qvd_path: Path = item["path"]
                clean_cols: list[str] = item["clean_cols"]
                if self.cancel_event.is_set():
                    results.append(
                        {
                            "qvd_path": str(qvd_path),
                            "output_path": "",
                            "status": "CANCELLED",
                            "error": "Cancelado antes de iniciar archivo.",
                            "elapsed_seconds": 0.0,
                        }
                    )
                    continue

                self.file_started.emit(idx, total, qvd_path.name)

                def _on_prog(payload: dict[str, Any], _idx: int = idx) -> None:
                    self.file_progress.emit(_idx, total, payload)

                t_file = time.perf_counter()
                try:
                    res = cqvd.process_qvd_file(
                        qvd_path=qvd_path,
                        output_dir=self.options["output_dir"],
                        compression=self.options["compression"],
                        target_chunk_mb=self.options["target_chunk_mb"],
                        inspect_only=self.options["inspect_only"],
                        skip_existing=self.options["skip_existing"],
                        skip_verify=self.options["skip_verify"],
                        skip_profile=self.options["skip_profile"],
                        verify_samples=self.options["verify_samples"],
                        verify_full=self.options["verify_full"],
                        save_report=self.options["save_report"],
                        clean_html_auto=False,
                        clean_html_cols=clean_cols,
                        progress_callback=_on_prog,
                        cancel_event=self.cancel_event,
                        output_format=self.options["output_format"],
                        csv_sep=self.options["csv_sep"],
                        csv_compression=self.options["csv_compression"],
                        csv_quoting=self.options["csv_quoting"],
                        output_stem=item.get("output_stem"),
                        export_cols=item.get("export_cols"),
                        row_filter=item.get("row_filter"),
                        renames=item.get("renames"),
                        dual_modes=item.get("duals"),
                        only_changed=self.options["only_changed"],
                        save_receipt=self.options["save_receipt"],
                    )
                except Exception as exc:
                    res = {
                        "qvd_path": str(qvd_path),
                        "output_format": self.options["output_format"],
                        "inspect_only": self.options["inspect_only"],
                        "status": "PERMISSION_ERROR" if isinstance(exc, PermissionError) else "ERROR",
                        "error": f"{type(exc).__name__}: {exc}",
                        "user_message": cqvd.describe_error(exc),
                        "elapsed_seconds": time.perf_counter() - t_file,
                    }
                    self.log_line.emit(f"[ERROR] {qvd_path.name}: {res['user_message']}")
                    self.log_line.emit("Detalle técnico:\n" + traceback.format_exc().rstrip())

                results.append(res)
                self.file_finished.emit(idx, res)
        finally:
            stream.flush()
            sys.stdout = orig_out
            sys.stderr = orig_err

        elapsed = time.perf_counter() - t0
        self.batch_finished.emit(results, elapsed)


class AutoDetectWorker(QThread):
    """Analiza tablas de símbolos de los QVD seleccionados para autodetectar HTML sin bloquear UI."""

    progress_msg = pyqtSignal(str)
    file_started = pyqtSignal(int)
    file_done = pyqtSignal(int, object, str)
    finished_detect = pyqtSignal(dict, list)

    def __init__(self, paths: list[Path]) -> None:
        super().__init__()
        self.paths = paths
        self.cancel_event = threading.Event()

    def run(self) -> None:
        detected_map: dict[str, list[str]] = {}
        errors: list[str] = []
        total = len(self.paths)
        for i, qvd_path in enumerate(self.paths, start=1):
            if self.cancel_event.is_set():
                break
            self.progress_msg.emit(f"Analizando símbolos ({i}/{total}): {qvd_path.name}...")
            self.file_started.emit(i - 1)
            cols: list[cqvd.PreparedColumn] = []
            try:
                hdr = cqvd.parse_qvd_header(qvd_path)
                with qvd_path.open("rb") as fp:
                    mm = mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ)
                    try:
                        for fh in hdr.fields:
                            if self.cancel_event.is_set():
                                break
                            cols.append(cqvd.prepare_symbol_column(mm, hdr, fh))
                        if self.cancel_event.is_set():
                            break
                        det = cqvd.detect_html_columns(cols)
                        resolved = cqvd.resolve_clean_html_columns(
                            cols, auto_detect=False, explicit_cols=det, file_label=qvd_path.name
                        )
                        detected_map[os.path.normcase(os.path.abspath(qvd_path))] = resolved
                        self.file_done.emit(i - 1, resolved, "")
                    finally:
                        cqvd.release_prepared_columns(cols)
                        mm.close()
            except Exception as exc:
                errors.append(f"{qvd_path.name}: {cqvd.describe_error(exc)}")
                self.file_done.emit(i - 1, None, f"{cqvd.describe_error(exc)}\nDetalle técnico: {type(exc).__name__}: {exc}")
        self.finished_detect.emit(detected_map, errors)


class StatsWorker(QThread):
    """Calcula las estadísticas de los campos de un QVD fuera del hilo de UI."""

    progress = pyqtSignal(float, str)
    finished_stats = pyqtSignal(str, object, str)

    def __init__(self, key: str, path: Path) -> None:
        super().__init__()
        self.key = key
        self.path = path
        self.cancel_event = threading.Event()

    def run(self) -> None:
        stats, error = None, ""
        try:
            stats = analisis.compute_field_stats(self.path, self.cancel_event, self.progress.emit)
        except Exception as exc:
            error = cqvd.describe_error(exc)
        self.finished_stats.emit(self.key, stats, error)


class QualityWorker(QThread):
    """Comprueba las reglas de calidad de un QVD fuera del hilo de UI."""

    progress = pyqtSignal(float, str)
    finished_check = pyqtSignal(object, str)

    def __init__(self, path: Path, rules: list[calidad.Rule]) -> None:
        super().__init__()
        self.path = path
        self.rules = rules
        self.cancel_event = threading.Event()

    def run(self) -> None:
        report, error = None, ""
        try:
            report = calidad.check_file(self.path, self.rules, self.cancel_event, self.progress.emit)
        except Exception as exc:
            error = cqvd.describe_error(exc)
        self.finished_check.emit(report, error)


class CountWorker(QThread):
    """Busca las filas que cumplen el filtro de un QVD fuera del hilo de UI."""

    progress = pyqtSignal(float, str)
    finished_count = pyqtSignal(object, object)

    def __init__(self, path: Path, row_filter: filtros.RowFilter) -> None:
        super().__init__()
        self.path = path
        self.row_filter = row_filter
        self.cancel_event = threading.Event()

    def run(self) -> None:
        rows, error = None, None
        try:
            rows = filtros.count_rows(self.path, self.row_filter, self.cancel_event, self.progress.emit)
        except Exception as exc:
            error = exc
        self.finished_count.emit(rows, error)


class QuickWorker(QThread):
    """Tarea corta de solo lectura (vista previa o tamaño estimado); `func` recibe el evento de cancelación.

    `finished_task` devuelve `tag` para saber a qué pedido corresponde. Hay que conectarla a un método, no a una
    lambda: la lambda se libera junto con el hilo mientras todavía se ejecuta, y eso cierra la aplicación.
    """

    finished_task = pyqtSignal(object, object, str)

    def __init__(self, tag: Any, func: Callable[[threading.Event], Any]) -> None:
        super().__init__()
        self.tag = tag
        self.func = func
        self.cancel_event = threading.Event()

    def run(self) -> None:
        result, error = None, ""
        try:
            result = self.func(self.cancel_event)
        except Exception as exc:
            error = cqvd.describe_error(exc)
        self.finished_task.emit(self.tag, result, error)


class DelimiterScanWorker(QThread):
    """Revisa en segundo plano qué separadores aparecen dentro de los textos de cada QVD.

    No toca widgets: informa el avance y cada archivo revisado por señales. `current_key` indica qué
    archivo está revisando, para que la ventana decida si vale la pena cancelarlo.
    """

    file_progress = pyqtSignal(int, int, str, float)
    file_scanned = pyqtSignal(str, object)
    finished_scan = pyqtSignal(list)

    def __init__(self, targets: list[tuple[str, Path]]) -> None:
        super().__init__()
        self.targets = targets
        self.cancel_event = threading.Event()
        self.current_key: Optional[str] = None

    def run(self) -> None:
        errors: list[str] = []
        total = len(self.targets)
        for i, (key, path) in enumerate(self.targets, start=1):
            if self.cancel_event.is_set():
                break
            self.current_key = key
            self.file_progress.emit(i, total, path.name, 0.0)
            try:
                scan = cqvd.scan_csv_delimiters(
                    path,
                    cancel_event=self.cancel_event,
                    progress=lambda frac, i=i, name=path.name: self.file_progress.emit(i, total, name, frac),
                )
            except Exception as exc:
                errors.append(f"{path.name}: {cqvd.describe_error(exc)}")
                self.file_scanned.emit(key, None)
                continue
            if scan is None:
                break
            self.file_scanned.emit(key, scan)
        self.current_key = None
        self.finished_scan.emit(errors)


class UpdateCheckWorker(QThread):
    """Consulta en GitHub la última versión publicada."""

    finished_check = pyqtSignal(object, str)

    def run(self) -> None:
        try:
            self.finished_check.emit(actualizacion.fetch_latest(), "")
        except actualizacion.UpdateError as exc:
            self.finished_check.emit(None, str(exc))
        except Exception as exc:  # cualquier otro problema se informa, nunca cierra la aplicación
            self.finished_check.emit(None, f"No se pudo consultar GitHub ({type(exc).__name__}: {exc}).")


class UpdateDownloadWorker(QThread):
    """Descarga el ZIP de la versión nueva, comprueba el SHA-256 y lo descomprime."""

    progress = pyqtSignal(int, int)
    finished_download = pyqtSignal(str, str)  # carpeta lista ('' si no), error ('' si no hubo)

    def __init__(self, info: "actualizacion.ReleaseInfo") -> None:
        super().__init__()
        self.info = info
        self.cancel_event = threading.Event()

    def run(self) -> None:
        work = actualizacion.WORK_DIR
        try:
            shutil.rmtree(work, ignore_errors=True)
            zip_path = work / self.info.asset_name
            ok = actualizacion.download_asset(
                self.info, zip_path, progress=lambda done, total: self.progress.emit(done, total),
                cancel_event=self.cancel_event,
            )
            if not ok:
                self.finished_download.emit("", "")
                return
            folder = actualizacion.prepare_update(zip_path, work)
            self.finished_download.emit(str(folder), "")
        except actualizacion.UpdateError as exc:
            self.finished_download.emit("", str(exc))
        except Exception as exc:
            self.finished_download.emit("", f"Falló la descarga ({type(exc).__name__}: {exc}).")


def _sep_label(sep: str) -> str:
    return "TAB" if sep == "\t" else f"«{sep}»"


def _places(per_file: list[tuple[str, dict[str, int]]], several_files: bool, limit: int = 2) -> str:
    """'DETALLE y COD_USUARIO' o 'DETALLE (NOTAS.qvd) y 2 columnas más', de mayor a menor."""
    flat = sorted(
        ((n, col, fname) for fname, cols in per_file for col, n in cols.items()), key=lambda x: (-x[0], x[1])
    )
    names = [f"{col} ({fname})" if several_files else col for _n, col, fname in flat[:limit]]
    rest = len(flat) - len(names)
    if rest:
        return ", ".join(names) + _plural(" y {n} columna(s) más", rest)
    return " y ".join(names) if len(names) <= 2 else ", ".join(names[:-1]) + " y " + names[-1]


def describe_delimiter_check(sep: str, scans: list[cqvd.DelimiterScan]) -> tuple[str, str, Optional[str]]:
    """Mensaje para el separador elegido: (texto, estado 'ok' | 'aviso', separador sugerido o None).

    Sugiere el primer separador que no aparece en ningún texto. Si todos aparecen, el de la lista que
    figura en menos textos, siempre que sea menos que el elegido.
    """
    several = len(scans) > 1
    lab = _sep_label(sep)
    lines: list[str] = []
    suggestion: Optional[str] = None
    state = "ok"
    if all(s.is_clean(sep) for s in scans):
        lines.append(
            f"✓ {lab} no aparece en los textos de "
            + ("los archivos marcados." if several else "este archivo.")
        )
    else:
        state = "aviso"
        per_file = [(s.path.name, s.hits.get(sep, {})) for s in scans if s.hits.get(sep)]
        counted = sep in cqvd.CSV_DELIMITERS_COUNTED
        n = sum(s.values_with(sep) for s in scans)
        if per_file:
            what = f"{cqvd.format_number(n)} textos distintos" if counted else "textos"
            lines.append(f"⚠ {lab} aparece dentro de {what} de {_places(per_file, several)}.")
        heads = [h for s in scans for h in s.header_hits.get(sep, [])]
        if heads:
            lines.append(_plural("⚠ También en el nombre de {n} columna(s): ", len(heads)) + ", ".join(heads[:3]) + ".")
        lines.append(
            "Las comillas protegen esos textos en Excel o Power BI, pero un programa que solo corte "
            f"por {lab} correría las columnas."
        )
        suggestion = cqvd.suggest_csv_delimiter(scans)
        if suggestion is not None:
            lines.append(f"{_sep_label(suggestion)} no aparece en ningún texto.")
        else:
            options = [
                (sum(s.values_with(c) for s in scans), c)
                for c in cqvd.CSV_DELIMITERS_COUNTED
                if c != sep and not any(s.header_hits.get(c) for s in scans)
            ]
            best = min(options, default=None)
            if best is not None and (not counted or best[0] < n):
                suggestion = best[1]
                lines.append(
                    f"Ningún separador está libre en estos datos; {_sep_label(suggestion)} es el que menos "
                    f"aparece ({cqvd.format_number(best[0])} textos)."
                )
            else:
                lines.append("Ningún separador está libre en estos datos.")
    newline = [(s.path.name, s.newline_hits) for s in scans if s.newline_hits]
    if newline:
        lines.append(
            f"Hay textos con saltos de línea en {_places(newline, several)}: con cualquier separador, un "
            "programa que no respete las comillas parte esas filas."
        )
    return "\n".join(lines), state, suggestion


# ============================================================================
# 3. Ventana principal
# ============================================================================


FILTER_VIEW = 3  # Campos (0), Estadísticas (1), Vista previa (2), Filtrar (3) y Calidad (4)
QUALITY_VIEW = 4


class MainWindow(QMainWindow):
    """Ventana principal moderna de ConversorQVD."""

    def __init__(self, settings: Optional[QSettings] = None) -> None:
        """`settings` guarda carpeta, formato y ventana entre sesiones; sin él no se lee ni escribe nada."""
        super().__init__()
        self._settings = settings
        self.setWindowTitle(f"ConversorQVD {cqvd.__version__}")
        self.resize(1260, 840)
        self.setMinimumSize(1040, 700)
        self.setAcceptDrops(True)

        ico = _resource_path("assets/conversor_qvd.ico")
        if ico.exists():
            self.setWindowIcon(QIcon(str(ico)))

        self.items: list[QvdFileItem] = []
        self.results: list[dict[str, Any]] = []
        self.last_batch_elapsed: float = 0.0
        self._outcome: Optional[dict[str, str]] = None
        self._worker: Optional[BatchWorker] = None
        # Proceso que ocupa la ventana sin convertir: autodetección de HTML o estadísticas.
        self._detect_worker: Optional[QThread] = None
        # Registro de la sesión y la tarea en curso de cada proceso.
        self.log = registro.Log()
        self._batch_task: Optional[registro.Task] = None
        self._batch_no = 0
        self._count_item: Optional[QvdFileItem] = None
        self._query_kind = ""  # «ver», «exportar» o «base» mientras corre una consulta
        self._query_status: Optional[dict[str, str]] = None  # último cierre, para la barra inferior
        self._panel_item: Optional[QvdFileItem] = None
        self._panel_kinds: dict[str, str] = {}
        self._detect_task: Optional[registro.Task] = None
        self._scan_task: Optional[registro.Task] = None
        self._preview_worker: Optional[QuickWorker] = None
        self._estimate_worker: Optional[QuickWorker] = None
        # Resultados por archivo; la clave incluye tamaño y fecha, para no mostrar datos de una versión anterior.
        self._stats: dict[str, list[analisis.FieldStats]] = {}
        self._after_stats: Optional[Callable[[], None]] = None  # qué sigue cuando terminan las estadísticas
        self._quality_item: Optional[QvdFileItem] = None
        self._rules_shown: tuple[Any, dict[str, str]] = (None, {})  # archivo y tipos que muestra el panel de calidad
        self._previews: dict[str, Any] = {}
        self._estimate_seq = 0
        # Por archivo incluido: bytes estimados y (unidad, bytes libres) de su carpeta de salida.
        self._estimated: Optional[list[tuple[int, Optional[tuple[str, int]]]]] = None
        self._estimate_timer = QTimer(self)
        self._estimate_timer.setSingleShot(True)
        self._estimate_timer.setInterval(400)
        self._estimate_timer.timeout.connect(self._start_estimate)
        self._scan_worker: Optional[DelimiterScanWorker] = None
        self._orphan_workers: list[QThread] = []
        # Revisión de separadores por archivo (clave con ruta, tamaño y fecha); None si no se pudo leer.
        self._delim_scans: dict[str, Optional[cqvd.DelimiterScan]] = {}
        self._delim_progress: Optional[tuple[int, int, str, float]] = None
        self._delim_rescan = False
        self._delim_stopped = False
        self._delim_errors: list[str] = []
        self._delim_timer = QTimer(self)
        self._delim_timer.setSingleShot(True)
        self._delim_timer.setInterval(300)
        self._delim_timer.timeout.connect(self._start_delim_scan)
        self._batch_start_ts: float = 0.0
        self._current_weights: list[float] = []
        self._current_file_pct: float = 0.0
        self._current_file_idx: int = 0
        self._current_rows_done: int = 0
        self._syncing_tables: bool = False
        self._closing: bool = False
        self._recipe_path: Optional[Path] = None  # última receta guardada o abierta

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(250)
        self._elapsed_timer.timeout.connect(self._on_elapsed_tick)

        self._build_ui()
        self._set_accessible_names()
        self._add_shortcuts()
        self.setStyleSheet(MODERN_QSS)
        self._match_setup_bars()
        self._on_format_changed()
        self._load_settings()
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._on_tab_changed()

    # ------------------------------------------------------------------
    # Construcción de interfaz
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # Header minimalista de 1 línea + botón Ayuda
        header_card = QFrame()
        header_card.setObjectName("HeaderCard")
        hdr_lay = QHBoxLayout(header_card)
        hdr_lay.setContentsMargins(16, 9, 14, 9)
        hdr_lay.setSpacing(10)

        lbl_title = QLabel("ConversorQVD")
        lbl_title.setFont(QFont("Segoe UI", 13, QFont.Bold))

        lbl_version = QLabel(f"v{cqvd.__version__}")
        lbl_version.setObjectName("HeaderVersion")

        self.lbl_header_badge = QLabel("Preparado")
        self.lbl_header_badge.setObjectName("HeaderBadge")

        self.btn_help = QPushButton("?  Ayuda")
        self.btn_help.setObjectName("HelpBtn")
        self.btn_help.clicked.connect(self._show_help)

        self.btn_update = QPushButton("↻  Actualizar")
        self.btn_update.setObjectName("HelpBtn")
        self.btn_update.setToolTip("Consulta en GitHub si hay una versión nueva. Antes de instalarla, pregunta.")
        self.btn_update.setAccessibleName("Buscar actualizaciones")
        self.btn_update.clicked.connect(lambda: self.check_for_updates(self))

        hdr_lay.addWidget(lbl_title)
        hdr_lay.addWidget(lbl_version)
        self.update_notice = UpdateNotice()
        self.update_notice.clicked.connect(lambda: self.check_for_updates(self))
        hdr_lay.addWidget(self.update_notice)
        hdr_lay.addStretch(1)
        hdr_lay.addWidget(self.lbl_header_badge)
        hdr_lay.addWidget(self.btn_update)
        hdr_lay.addWidget(self.btn_help)
        root.addWidget(header_card)

        # Pestañas principales con TabBar personalizado sin recortes
        self.tabs = QTabWidget()
        self.tabs.setTabBar(CleanTabBar(self.tabs))
        self.tab_setup = self._build_setup_tab()
        self.tab_results = self._build_results_tab()
        self.tabs.addTab(self.tab_setup, "1. Archivos y Campos")
        self.query_panel = QueryPanel(self._build_data_table(typed=True))
        self.query_panel.folder = lambda: str(next(iter(self._output_folders()), ""))
        self.query_panel.run_requested.connect(self._run_query)
        self.query_panel.export_requested.connect(self._export_query)
        self.query_panel.database_requested.connect(self._export_database)
        self.tabs.addTab(self.query_panel, "2. Consultar")
        self.tabs.addTab(self.tab_results, "3. Resultado de la conversión")
        root.addWidget(self.tabs, 1)

        # Barra de ejecución y progreso persistente
        progress_card = QFrame()
        progress_card.setProperty("class", "Card")
        p_lay = QVBoxLayout(progress_card)
        p_lay.setContentsMargins(14, 10, 14, 10)
        p_lay.setSpacing(8)

        info_row = QHBoxLayout()
        self.lbl_stage = ElidedLabel("Agregá archivos .qvd o una carpeta (o arrastralos aquí) para comenzar.")
        self.lbl_stage.setObjectName("StageMsg")
        self.lbl_metrics = QLabel("")
        self.lbl_metrics.setProperty("class", "Muted")
        info_row.addWidget(self.lbl_stage, 1)
        info_row.addWidget(self.lbl_metrics, 0)
        p_lay.addLayout(info_row)

        bar_and_btns = QHBoxLayout()
        bar_and_btns.setSpacing(10)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setMinimumHeight(20)

        # Ocupa el lugar de la barra cuando no hay un proceso en curso.
        self.lbl_note = ElidedLabel(elide=Qt.ElideMiddle)
        self.lbl_note.setProperty("class", "Muted")
        self.lbl_note.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.btn_back = QPushButton("Volver a configuración")
        self.btn_back.setToolTip("Ver los archivos y opciones para convertir de nuevo.")
        self.btn_back.clicked.connect(lambda: self.tabs.setCurrentWidget(self.tab_setup))
        self.btn_new_batch = QPushButton("Nuevo lote")
        self.btn_new_batch.setObjectName("AccentBtn")
        self.btn_new_batch.setToolTip("Vaciar la lista y los resultados. Conserva las opciones de salida.")
        self.btn_new_batch.clicked.connect(self._new_batch)

        self.btn_inspect = QPushButton("Solo inspeccionar")
        self.btn_inspect.setToolTip("Analiza cabeceras, símbolos y campos sin escribir archivos de salida.")
        self.btn_inspect.clicked.connect(lambda: self.start_batch(inspect_only=True))

        self.btn_convert = QPushButton("▶  Convertir a Parquet")
        self.btn_convert.setObjectName("PrimaryBtn")
        self.btn_convert.clicked.connect(lambda: self.start_batch(inspect_only=False))

        self.btn_cancel = QPushButton("Cancelar")
        self.btn_cancel.setObjectName("DangerBtn")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel_batch)

        bar_and_btns.addWidget(self.progress_bar, 1)
        bar_and_btns.addWidget(self.lbl_note, 1)
        bar_and_btns.addWidget(self.btn_back)
        bar_and_btns.addWidget(self.btn_new_batch)
        bar_and_btns.addWidget(self.btn_inspect)
        bar_and_btns.addWidget(self.btn_convert)
        bar_and_btns.addWidget(self.btn_cancel)
        p_lay.addLayout(bar_and_btns)

        root.addWidget(progress_card)
        self._update_action_buttons()

    def _match_setup_bars(self) -> None:
        """Iguala la fila de botones de archivos con la del filtro de campos, para que las tablas queden a la par.

        Se calcula con el estilo ya aplicado: el alto del campo de texto y el de los botones depende de la pantalla.
        """
        widgets = (self.btn_add_files, self.txt_field_filter, self.btn_autodetect)
        for widget in widgets:
            widget.ensurePolished()
        height = max(widget.sizeHint().height() for widget in widgets)
        for btn in self.view_buttons:
            btn.ensurePolished()
        title_height = max(26, *(btn.sizeHint().height() for btn in self.view_buttons))
        for title in self._panel_titles:
            title.setMinimumHeight(title_height)
        self._files_bar.addStrut(height)
        self._fields_bar.addStrut(height)

    # ------------------------------------------------------------------
    # Preferencias, barra inferior y nuevo lote
    # ------------------------------------------------------------------

    def _saved_combos(self) -> dict[str, QComboBox]:
        return {
            "formato": self.cmb_format,
            "compresion_parquet": self.cmb_compression,
            "separador": self.cmb_csv_sep,
            "compresion_csv": self.cmb_csv_compression,
            "comillas": self.cmb_csv_quoting,
        }

    def _load_settings(self) -> None:
        if self._settings is None:
            return
        for key, combo in self._saved_combos().items():
            idx = combo.findText(str(self._settings.value(f"salida/{key}", "")))
            if idx >= 0:
                combo.setCurrentIndex(idx)
        self.txt_csv_sep_custom.setText(str(self._settings.value("salida/separador_propio", "")))
        folder = str(self._settings.value("salida/carpeta", ""))
        # Una carpeta que ya no existe (por ejemplo, de un disco externo) no se recupera.
        if folder and os.path.isdir(folder):
            self.txt_out_dir.setText(folder)
        geometry = self._settings.value("ventana/geometria")
        if geometry:
            self.restoreGeometry(geometry)

    def _save_settings(self) -> None:
        if self._settings is None:
            return
        for key, combo in self._saved_combos().items():
            self._settings.setValue(f"salida/{key}", combo.currentText())
        self._settings.setValue("salida/separador_propio", self.txt_csv_sep_custom.text())
        self._settings.setValue("salida/carpeta", self.txt_out_dir.text().strip().strip('"'))
        self._settings.setValue("ventana/geometria", self.saveGeometry())
        self._settings.sync()

    def _on_tab_changed(self) -> None:
        self._refresh_query_tables()
        self._update_bottom_bar()
        self._reset_status()

    def _update_bottom_bar(self, busy: Optional[bool] = None) -> None:
        """Muestra las acciones de la pestaña activa, y la barra de progreso solo durante un proceso."""
        busy = self._is_busy() if busy is None else busy
        in_results = self.tabs.currentWidget() is self.tab_results
        in_setup = self.tabs.currentWidget() is self.tab_setup
        for widget, visible in (
            (self.progress_bar, busy),
            (self.lbl_note, not busy),
            (self.btn_inspect, in_setup),
            (self.btn_convert, in_setup),
            (self.btn_cancel, busy or in_setup),
            (self.btn_back, in_results),
            (self.btn_new_batch, in_results and not busy),
        ):
            widget.setVisible(visible)

    def _new_batch(self) -> None:
        if self._is_busy():
            return
        self._clear_results()
        self.txt_field_filter.clear()
        self.txt_res_filter.clear()
        self._clear_all_files()
        self.tabs.setCurrentWidget(self.tab_setup)

    def _clear_results(self) -> None:
        """Deja la pestaña de Resultados como al iniciar."""
        self.results.clear()
        self._outcome = None
        self.cmb_result_file.clear()
        self.tbl_results.setRowCount(0)
        self.tbl_batch.setRowCount(0)
        self.res_subtabs.setTabVisible(0, False)
        self.btn_open_folder.setEnabled(False)
        self.btn_export_csv.setEnabled(False)
        self.lbl_result_msg.setVisible(False)
        for value, sub in (
            (self.kpi_rows, self.kpi_rows_sub),
            (self.kpi_size, self.kpi_size_sub),
            (self.kpi_verify, self.kpi_verify_sub),
            (self.kpi_time, self.kpi_time_sub),
            (self.kpi_clean, self.kpi_clean_sub),
        ):
            value.setText("—")
            sub.setText("")
            sub.setToolTip("")
        self.kpi_verify.setStyleSheet("")
        self._filter_results_table()

    def _set_accessible_names(self) -> None:
        """Nombra los controles sin texto propio para lectores de pantalla y automatización."""
        for attr, name in {
            "tbl_files": "Archivos QVD de entrada",
            "txt_field_filter": "Filtrar columnas por nombre",
            "tbl_fields": "Campos del archivo seleccionado",
            "tbl_stats": "Estadísticas de los campos",
            "tbl_preview": "Vista previa de las primeras filas",
            "lbl_estimate": "Tamaño estimado y espacio libre",
            "txt_out_dir": "Carpeta de salida",
            "cmb_format": "Formato de salida",
            "cmb_compression": "Compresión Parquet",
            "cmb_csv_sep": "Separador CSV",
            "txt_csv_sep_custom": "Separador CSV personalizado",
            "cmb_csv_compression": "Compresión CSV",
            "cmb_csv_quoting": "Comillas CSV",
            "lbl_sep_check": "Revisión del separador",
            "progress_bar": "Progreso del lote",
            "tbl_batch": "Resumen del lote",
            "cmb_result_file": "Archivo procesado",
            "txt_res_filter": "Filtrar campos, tipos o detalles",
            "tbl_results": "Tabla de campos del resultado",
            "txt_log": "Registro de ejecución",
            "tabs": "Secciones principales",
            "res_subtabs": "Detalle del resultado",
        }.items():
            widget = getattr(self, attr)
            widget.setObjectName(attr)
            widget.setAccessibleName(name)

    def _add_shortcuts(self) -> None:
        """Atajos de teclado; `click()` no hace nada si el botón está deshabilitado."""
        for keys, button, desc in (
            ("Ctrl+O", self.btn_add_files, "Agregar archivos .qvd"),
            ("Ctrl+Shift+O", self.btn_add_folder, "Agregar los .qvd de una carpeta"),
            ("Shift+Esc", self.btn_cancel, "Cancelar el proceso en curso"),
            ("F1", self.btn_help, "Abrir la ayuda"),
        ):
            # Un botón oculto no debe responder: en Resultados, Ctrl+Enter relanzaría el lote.
            QShortcut(QKeySequence(keys), self, activated=lambda b=button: b.click() if b.isVisible() else None)
            if desc:
                shown = keys.replace("Shift", "Mayús").replace("Return", "Enter")
                button.setToolTip(f"{desc} ({shown})")
        for keys in ("Ctrl+Return", "Ctrl+Enter"):  # ejecuta la acción principal de la pestaña que se ve
            QShortcut(QKeySequence(keys), self, activated=self._run_main_action)
        self.btn_convert.setToolTip("Convertir los archivos incluidos (Ctrl+Enter)")
        QShortcut(QKeySequence("Del"), self.tbl_files, activated=self.btn_remove_file.click, context=Qt.WidgetShortcut)
        self.btn_remove_file.setToolTip("Quitar de la lista el archivo seleccionado (Supr)")

    def _run_main_action(self) -> None:
        for button in (self.btn_convert, self.query_panel.btn_run):
            if button.isVisible():
                button.click()
                return

    def _build_setup_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(6)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(8)

        # ---- Panel izquierdo: Archivos QVD ----
        left_card = QFrame()
        left_card.setProperty("class", "Card")
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(12, 12, 12, 12)
        l_lay.setSpacing(8)

        l_top = QHBoxLayout()
        lbl_files = QLabel("Archivos QVD de entrada")
        lbl_files.setProperty("class", "CardTitle")
        self.chk_recursive = QCheckBox("Subcarpetas")
        self.chk_recursive.setToolTip("Incluir archivos .qvd dentro de subcarpetas al elegir una carpeta.")
        l_top.addWidget(lbl_files, 1)
        l_top.addWidget(self.chk_recursive)
        l_lay.addLayout(l_top)
        # Los dos paneles tienen las mismas filas para que los encabezados de sus tablas queden a la par.
        self.lbl_files_meta = ElidedLabel()
        self.lbl_files_meta.setProperty("class", "Muted")
        l_lay.addWidget(self.lbl_files_meta)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.btn_add_files = QPushButton("+ Archivos…")
        self.btn_add_files.setObjectName("AccentBtn")
        self.btn_add_files.clicked.connect(self._pick_files)
        self.btn_add_folder = QPushButton("+ Carpeta…")
        self.btn_add_folder.setObjectName("AccentBtn")
        self.btn_add_folder.clicked.connect(self._pick_folder)
        self.btn_remove_file = QPushButton("Quitar")
        self.btn_remove_file.setObjectName("GhostBtn")
        self.btn_remove_file.clicked.connect(self._remove_selected_file)
        self.btn_clear_files = QPushButton("Limpiar")
        self.btn_clear_files.setObjectName("GhostBtn")
        self.btn_clear_files.clicked.connect(self._clear_all_files)
        btn_row.addWidget(self.btn_add_files)
        btn_row.addWidget(self.btn_add_folder)
        self.btn_recipes = QPushButton("Recetas")
        self.btn_recipes.setObjectName("MenuBtn")
        self.btn_recipes.setToolTip("Guardar esta configuración para repetirla igual, o abrir una guardada.")
        menu = QMenu(self.btn_recipes)
        menu.setToolTipsVisible(True)
        self.act_open_recipe = menu.addAction("Abrir receta…", self._pick_recipe)
        self.act_save_recipe = menu.addAction("Guardar como receta…", self._save_recipe_as)
        self.act_save_recipe.setToolTip("Guarda los archivos incluidos, sus campos y filtros, y las opciones de salida.")
        self.act_copy_command = menu.addAction("Copiar comando para programarla", self._copy_recipe_command)
        self.act_copy_command.setToolTip("Para el Programador de tareas de Windows. Primero hay que guardar o abrir una receta.")
        menu.addSeparator()
        self.act_copy_selection = menu.addAction("Copiar campos y filtro a los demás archivos…", self._copy_selection)
        menu.aboutToShow.connect(self._update_recipe_menu)
        self.btn_recipes.setMenu(menu)
        btn_row.addWidget(self.btn_recipes)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_remove_file)
        btn_row.addWidget(self.btn_clear_files)
        l_lay.addLayout(btn_row)
        self._files_bar = btn_row

        self.tbl_files = FlexTable(5, flex_col=1)
        self.tbl_files.setHorizontalHeaderLabels(["Incluir", "Archivo", "Filas", "Tamaño", "HTML"])
        _align_headers(self.tbl_files, right=(2, 3), center=(4,))
        self.tbl_files.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_files.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_files.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_files.setAlternatingRowColors(True)
        self.tbl_files.verticalHeader().setVisible(False)
        self.tbl_files.verticalHeader().setDefaultSectionSize(26)
        f_hdr = self.tbl_files.horizontalHeader()
        f_hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        f_hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        f_hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        f_hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        f_hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.tbl_files.horizontalHeaderItem(4).setToolTip("Cantidad de campos que generan una columna _LIMPIO")
        self.tbl_files.itemSelectionChanged.connect(self._on_file_selection_changed)
        self.tbl_files.itemChanged.connect(self._on_file_item_changed)
        l_lay.addWidget(self.tbl_files, 1)

        # ---- Panel derecho: Campos del QVD seleccionado ----
        right_card = QFrame()
        right_card.setProperty("class", "Card")
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(12, 12, 12, 12)
        r_lay.setSpacing(8)

        self.lbl_fields_title = ElidedLabel("Campos del archivo seleccionado")
        self.lbl_fields_title.setProperty("class", "CardTitle")
        self.lbl_fields_meta = ElidedLabel("Hacé clic en un archivo de la izquierda para elegir qué campos limpiar.")
        self.lbl_fields_meta.setProperty("class", "Muted")
        self._panel_titles = (lbl_files, self.lbl_fields_title)
        for title in self._panel_titles:
            title.setMinimumHeight(26)
        title_row = QHBoxLayout()
        title_row.setSpacing(4)
        title_row.addWidget(self.lbl_fields_title, 1)
        self.view_group = QButtonGroup(self)
        self.view_buttons: list[QPushButton] = []
        for i, (text, tip) in enumerate((
            ("Campos", "Columnas del archivo y limpieza de HTML."),
            ("Estadísticas", "Distintos, nulos, mínimo, máximo, mediana y largo de los textos de cada campo."),
            ("Vista previa", f"Primeras {analisis.PREVIEW_ROWS} filas del archivo."),
            ("Filtrar", "Elegir qué filas se exportan, con condiciones sobre los campos."),
            ("Calidad", "Reglas que cada campo tiene que cumplir, y cuántas filas no las cumplen."),
        )):
            btn = QPushButton(text)
            btn.setObjectName("SegBtn")
            btn.setCheckable(True)
            btn.setChecked(i == 0)
            btn.setToolTip(tip)
            self.view_group.addButton(btn, i)
            self.view_buttons.append(btn)
        for i in (0, FILTER_VIEW, 1, 2, QUALITY_VIEW):
            title_row.addWidget(self.view_buttons[i])
        self.view_group.idClicked.connect(self._set_fields_view)
        r_lay.addLayout(title_row)
        r_lay.addWidget(self.lbl_fields_meta)

        r_bar = QHBoxLayout()
        r_bar.setSpacing(6)
        self.txt_field_filter = QLineEdit()
        self.txt_field_filter.setPlaceholderText("Filtrar columnas por nombre…")
        self.txt_field_filter.setClearButtonEnabled(True)
        self.txt_field_filter.textChanged.connect(self._filter_fields_table)

        self.btn_autodetect = QPushButton("Autodetectar HTML")
        self.btn_autodetect.setObjectName("AccentBtn")
        self.btn_autodetect.setToolTip(
            "<qt><b>Busca y marca las columnas que tienen etiquetas HTML</b>, como &lt;p&gt; o &lt;br&gt;, "
            "en todos los archivos incluidos.<br><br>"
            "Al convertir, cada columna marcada genera otra terminada en <b>_LIMPIO</b>, con el texto sin "
            "etiquetas y con sus párrafos. La columna original no cambia.<br><br>"
            "Analiza una muestra de los valores: revisá las marcas antes de convertir.</qt>"
        )
        self.btn_autodetect.clicked.connect(self._run_autodetect)

        self.btn_more = QPushButton("Más")
        self.btn_more.setObjectName("MenuBtn")
        self.btn_more.setToolTip("Tildar o destildar todos los campos a la vez, y la información técnica del archivo.")
        more = QMenu(self.btn_more)
        more.setToolTipsVisible(True)
        self.act_export_all = more.addAction("Exportar ninguno", self._toggle_export_all)
        self.act_export_all.setToolTip("Tilda o destilda todos los campos de la columna Exportar.")
        self.act_uncheck_cols = more.addAction("Limpiar ninguno", self._clear_current_file_clean_cols)
        self.act_uncheck_cols.setToolTip("Quita la selección _LIMPIO del archivo actual.")
        more.addSeparator()
        self.act_technical = more.addAction("Información técnica…", self._show_technical)
        self.act_technical.setToolTip("Quién generó el archivo, cuándo, de dónde salieron los datos y cuánto ocupa cada campo.")
        self.btn_more.setMenu(more)

        r_bar.addWidget(self.txt_field_filter, 1)
        self.btn_rename = QPushButton("Cambiar campo…")
        self.btn_rename.setToolTip(
            "Cambia el nombre del campo seleccionado en la salida. Si guarda número y texto, permite elegir cuál exportar."
        )
        self.btn_rename.clicked.connect(lambda: self._edit_field())
        r_bar.addWidget(self.btn_autodetect)
        r_bar.addWidget(self.btn_rename)
        r_bar.addWidget(self.btn_more)
        self.btn_calc_stats = QPushButton("Calcular")
        self.btn_calc_stats.setObjectName("AccentBtn")
        self.btn_calc_stats.setToolTip(
            "Calcula las estadísticas del archivo seleccionado, sobre todas las filas. "
            "En archivos de varios GB puede tardar cerca de un minuto; se puede cancelar."
        )
        self.btn_calc_stats.clicked.connect(lambda: self._run_stats())
        self.btn_export_stats = QPushButton("Exportar…")
        self.btn_export_stats.setToolTip("Guarda las estadísticas en CSV o en una página HTML.")
        self.btn_export_stats.clicked.connect(self._export_stats)
        self.btn_charts = QPushButton("Gráficos…")
        self.btn_charts.setToolTip(
            "Distribución y valores más frecuentes de cada campo. También con doble clic en un campo de la tabla."
        )
        self.btn_charts.clicked.connect(lambda: self._show_charts())
        self.btn_compare = QPushButton("Comparar")
        self.btn_compare.setObjectName("MenuBtn")
        self.btn_compare.setToolTip("Compara las estadísticas de este archivo con las de otro de la lista.")
        self.menu_compare = QMenu(self.btn_compare)
        self.menu_compare.aboutToShow.connect(self._fill_compare_menu)
        self.btn_compare.setMenu(self.menu_compare)
        r_bar.addWidget(self.btn_calc_stats)
        r_bar.addWidget(self.btn_charts)
        r_bar.addWidget(self.btn_compare)
        r_bar.addWidget(self.btn_export_stats)
        self.btn_add_condition = QPushButton("+ Condición")
        self.btn_add_condition.clicked.connect(lambda: self.filter_panel.add_condition())
        self.btn_count = QPushButton("Contar filas")
        self.btn_count.setObjectName("AccentBtn")
        self.btn_count.setToolTip(
            "Calcula cuántas filas cumplen, sin convertir. Buscar en textos de varios GB puede tardar cerca de medio "
            "minuto; se puede cancelar."
        )
        self.btn_count.clicked.connect(self._run_count)
        self.btn_clear_filter = QPushButton("Quitar filtro")
        self.btn_clear_filter.setObjectName("GhostBtn")
        self.btn_clear_filter.clicked.connect(lambda: self.filter_panel.clear_conditions())
        self.btn_add_rule = QPushButton("+ Regla")
        self.btn_add_rule.clicked.connect(lambda: self.quality_panel.add_rule())
        self.btn_suggest = QPushButton("Sugerir")
        self.btn_suggest.setToolTip(
            "Agrega reglas según las estadísticas del archivo; si hace falta, las calcula. Revisalas: que hoy se cumplan no "
            "significa que siempre tengan que cumplirse."
        )
        self.btn_suggest.clicked.connect(self._suggest_rules)
        self.btn_check = QPushButton("Comprobar")
        self.btn_check.setObjectName("AccentBtn")
        self.btn_check.setToolTip("Cuenta las filas que no cumplen cada regla, sobre todo el archivo y sin aplicar el filtro.")
        self.btn_check.clicked.connect(self._run_quality)
        self.btn_quality_report = QPushButton("Informe…")
        self.btn_quality_report.setToolTip("Guarda el resultado en una página HTML para compartir.")
        self.btn_quality_report.clicked.connect(self._export_quality)
        self._quality_buttons = (self.btn_add_rule, self.btn_suggest, self.btn_check, self.btn_quality_report)
        self._filter_spacer = QWidget()
        self._filter_spacer.setObjectName("FilterSpacer")
        self._filter_spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        for widget in (self.btn_add_condition, self.btn_count, self.btn_clear_filter, *self._quality_buttons):
            r_bar.addWidget(widget)
        r_bar.addWidget(self._filter_spacer, 1)
        r_lay.addLayout(r_bar)
        self._fields_bar = r_bar

        self.tbl_fields = FlexTable(6, flex_col=5)
        self.tbl_fields.setHorizontalHeaderLabels(
            ["Exportar", "Limpiar", "Columna origen", "Formato", "Distintos", "Se genera"]
        )
        self.tbl_fields.horizontalHeaderItem(0).setToolTip("Campos que van a la salida")
        self.tbl_fields.horizontalHeaderItem(1).setToolTip("Genera otra columna, terminada en _LIMPIO, sin etiquetas HTML")
        self.tbl_fields.horizontalHeaderItem(5).setToolTip(
            "Columnas de la salida, cuando no es solo una igual a la original.\nDoble clic en un campo para cambiarle el nombre."
        )
        self.tbl_fields.horizontalHeaderItem(4).setToolTip("Valores distintos del campo, sin contar nulos")
        _align_headers(self.tbl_fields, right=(4,))
        self.tbl_fields.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_fields.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_fields.setAlternatingRowColors(True)
        self.tbl_fields.verticalHeader().setVisible(False)
        self.tbl_fields.verticalHeader().setDefaultSectionSize(26)
        c_hdr = self.tbl_fields.horizontalHeader()
        c_hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        c_hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        c_hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        c_hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        c_hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        c_hdr.setSectionResizeMode(5, QHeaderView.Stretch)
        self.tbl_fields.itemChanged.connect(self._on_field_item_changed)
        # Las dos primeras columnas son casillas: un doble clic ahí no abre la ventana del campo.
        self.tbl_fields.cellDoubleClicked.connect(lambda r, c: self._edit_field(r) if c >= 2 else None)
        self.tbl_fields.itemSelectionChanged.connect(self._update_rename_button)
        self.lbl_fields_empty = QLabel("Ningún campo coincide con el filtro.")
        self.lbl_fields_empty.setObjectName("EmptyMsg")
        self.lbl_fields_empty.setVisible(False)
        # Dentro de la tabla, para no empujarla hacia abajo al aparecer.
        QVBoxLayout(self.tbl_fields.viewport()).addWidget(self.lbl_fields_empty, 0, Qt.AlignTop)

        self.tbl_stats = self._build_data_table()
        self.tbl_stats.setColumnCount(len(STATS_COLUMNS))
        self.tbl_stats.setHorizontalHeaderLabels([name for name, _tip in STATS_COLUMNS])
        _align_headers(self.tbl_stats, right=tuple(range(2, 12)))
        for c, (_name, tip) in enumerate(STATS_COLUMNS):
            self.tbl_stats.horizontalHeaderItem(c).setToolTip(tip)
        self.tbl_stats.verticalHeader().setVisible(True)
        self.tbl_stats.verticalHeader().setMaximumWidth(220)
        self.tbl_stats.setCornerButtonEnabled(False)
        self.tbl_stats.setIconSize(TYPE_ICON_SIZE)
        self.tbl_preview = self._build_data_table(typed=True)
        self._shown_preview: Optional[tuple[Any, list[str]]] = None  # lo que ya está en la tabla
        self.lbl_stats_msg = QLabel("")
        self.lbl_preview_msg = QLabel("")
        for table, label in ((self.tbl_stats, self.lbl_stats_msg), (self.tbl_preview, self.lbl_preview_msg)):
            label.setObjectName("EmptyMsg")
            label.setWordWrap(True)
            QVBoxLayout(table.viewport()).addWidget(label, 0, Qt.AlignTop)
        self.fields_stack = QStackedWidget()
        self.fields_stack.setObjectName("FieldsStack")
        for table in (self.tbl_fields, self.tbl_stats, self.tbl_preview):
            self.fields_stack.addWidget(table)
        self.filter_panel = FilterPanel()
        self.filter_panel.changed.connect(self._on_filter_changed)
        self.fields_stack.addWidget(self.filter_panel)
        self.quality_panel = QualityPanel()
        self.quality_panel.changed.connect(self._on_rules_changed)
        self.fields_stack.addWidget(self.quality_panel)
        self.tbl_stats.cellDoubleClicked.connect(lambda r, _c: self._show_charts(r))
        self.tbl_stats.verticalHeader().sectionDoubleClicked.connect(self._show_charts)
        r_lay.addWidget(self.fields_stack, 1)
        self._set_fields_view(0)

        splitter.addWidget(left_card)
        splitter.addWidget(right_card)
        splitter.setSizes([520, 680])
        lay.addWidget(splitter, 1)

        # ---- Tarjeta de opciones de salida (Parquet o CSV) ----
        opts_card = QFrame()
        opts_card.setProperty("class", "Card")
        o_lay = QVBoxLayout(opts_card)
        o_lay.setContentsMargins(12, 10, 12, 10)
        o_lay.setSpacing(8)

        # Fila 1: Carpeta de salida
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        lbl_out = QLabel("Carpeta de salida:")
        self.txt_out_dir = QLineEdit()
        lbl_out.setBuddy(self.txt_out_dir)
        self.txt_out_dir.setPlaceholderText("Misma carpeta de cada .qvd (opcional)")
        self.btn_out_dir = QPushButton("Elegir…")
        self.btn_out_dir.clicked.connect(self._pick_output_dir)
        self.btn_out_clear = QPushButton("Misma carpeta")
        self.btn_out_clear.clicked.connect(lambda: self.txt_out_dir.clear())
        row1.addWidget(lbl_out)
        row1.addWidget(self.txt_out_dir, 1)
        row1.addWidget(self.btn_out_dir)
        row1.addWidget(self.btn_out_clear)
        o_lay.addLayout(row1)

        # Fila 2: Selector de formato + opciones específicas Parquet / CSV
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        lbl_fmt = QLabel("Formato de salida:")
        self.cmb_format = QComboBox()
        lbl_fmt.setBuddy(self.cmb_format)
        self.cmb_format.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cmb_format.setMinimumContentsLength(22)
        self.cmb_format.addItem("Parquet (.parquet)", "parquet")
        self.cmb_format.addItem("CSV (.csv / comprimido)", "csv")
        self.cmb_format.currentIndexChanged.connect(self._on_format_changed)

        row2.addWidget(lbl_fmt)
        row2.addWidget(self.cmb_format)
        row2.addSpacing(6)

        # Contenedor opciones Parquet
        self.w_parquet_opts = QWidget()
        self.w_parquet_opts.setObjectName("InlineOpts")
        pq_lay = QHBoxLayout(self.w_parquet_opts)
        pq_lay.setContentsMargins(0, 0, 0, 0)
        pq_lay.setSpacing(8)
        lbl_pq_comp = QLabel("Compresión:")
        self.cmb_compression = QComboBox()
        lbl_pq_comp.setBuddy(self.cmb_compression)
        self.cmb_compression.addItems(list(cqvd.VALID_COMPRESSIONS))
        self.cmb_compression.setCurrentText("zstd")
        pq_lay.addWidget(lbl_pq_comp)
        pq_lay.addWidget(self.cmb_compression)
        pq_lay.addStretch(1)

        # Contenedor opciones CSV
        self.w_csv_opts = QWidget()
        self.w_csv_opts.setObjectName("InlineOpts")
        csv_lay = QHBoxLayout(self.w_csv_opts)
        csv_lay.setContentsMargins(0, 0, 0, 0)
        csv_lay.setSpacing(8)

        lbl_sep = QLabel("Separador:")
        self.cmb_csv_sep = QComboBox()
        lbl_sep.setBuddy(self.cmb_csv_sep)
        self.cmb_csv_sep.setMinimumContentsLength(14)
        self.cmb_csv_sep.addItem("Punto y coma (;)", ";")
        self.cmb_csv_sep.addItem("Coma (,)", ",")
        self.cmb_csv_sep.addItem("Tabulador (TAB)", "TAB")
        self.cmb_csv_sep.addItem("Pipe (|)", "|")
        self.cmb_csv_sep.addItem("Otro…", "__custom__")
        self.cmb_csv_sep.currentIndexChanged.connect(self._on_csv_sep_changed)

        self.txt_csv_sep_custom = QLineEdit()
        self.txt_csv_sep_custom.setMaxLength(2)
        self.txt_csv_sep_custom.setFixedWidth(40)
        self.txt_csv_sep_custom.setVisible(False)
        self.txt_csv_sep_custom.textChanged.connect(self._validate_csv_sep)
        self.lbl_sep_error = QLabel("")
        self.lbl_sep_error.setObjectName("FieldError")
        self.lbl_sep_error.setWordWrap(True)

        lbl_ccomp = QLabel("Compresión:")
        self.cmb_csv_compression = QComboBox()
        lbl_ccomp.setBuddy(self.cmb_csv_compression)
        self.cmb_csv_compression.setMinimumContentsLength(15)
        self.cmb_csv_compression.addItem("Sin comprimir (.csv)", "none")
        self.cmb_csv_compression.addItem("ZIP (.zip)", "zip")
        self.cmb_csv_compression.addItem("GZIP (.csv.gz)", "gzip")
        self.cmb_csv_compression.addItem("ZSTD (.csv.zst)", "zstd")

        lbl_quote = QLabel("Comillas:")
        self.cmb_csv_quoting = QComboBox()
        lbl_quote.setBuddy(self.cmb_csv_quoting)
        self.cmb_csv_quoting.setMinimumContentsLength(22)
        self.cmb_csv_quoting.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cmb_csv_quoting.setToolTip(
            "Protege campos con saltos de línea o delimitadores entre comillas dobles RFC-4180."
        )
        self.cmb_csv_quoting.addItem("Texto y saltos (recomendado)", "needed")
        self.cmb_csv_quoting.addItem("Todos los valores", "all_valid")

        csv_lay.addWidget(lbl_sep)
        csv_lay.addWidget(self.cmb_csv_sep)
        csv_lay.addWidget(self.txt_csv_sep_custom)
        csv_lay.addWidget(self.lbl_sep_error, 1)

        # Compresión y comillas van en su propia fila para que no se recorten en ventanas angostas.
        self.w_csv_opts2 = QWidget()
        self.w_csv_opts2.setObjectName("InlineOpts")
        csv_lay2 = QHBoxLayout(self.w_csv_opts2)
        csv_lay2.setContentsMargins(0, 0, 0, 0)
        csv_lay2.setSpacing(8)
        csv_lay2.addWidget(lbl_ccomp)
        csv_lay2.addWidget(self.cmb_csv_compression)
        csv_lay2.addSpacing(12)
        csv_lay2.addWidget(lbl_quote)
        csv_lay2.addWidget(self.cmb_csv_quoting)
        csv_lay2.addStretch(1)

        # Revisión del separador contra los textos de los archivos marcados.
        self.w_csv_check = QWidget()
        self.w_csv_check.setObjectName("InlineOpts")
        check_lay = QHBoxLayout(self.w_csv_check)
        check_lay.setContentsMargins(0, 0, 0, 0)
        check_lay.setSpacing(8)
        self.lbl_sep_check = QLabel("")
        self.lbl_sep_check.setWordWrap(True)
        self.lbl_sep_check.setTextFormat(Qt.PlainText)
        self.lbl_sep_check.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.btn_use_sep = QPushButton("")
        self.btn_use_sep.clicked.connect(self._apply_suggested_sep)
        self.btn_scan_ctl = QPushButton("Detener revisión")
        self.btn_scan_ctl.setObjectName("GhostBtn")
        self.btn_scan_ctl.clicked.connect(self._toggle_delim_scan)
        check_lay.addWidget(self.lbl_sep_check, 1)
        check_lay.addWidget(self.btn_use_sep, 0, Qt.AlignTop)
        check_lay.addWidget(self.btn_scan_ctl, 0, Qt.AlignTop)
        self._suggested_sep: Optional[str] = None

        row2.addWidget(self.w_parquet_opts, 1)
        row2.addWidget(self.w_csv_opts, 1)
        o_lay.addLayout(row2)
        o_lay.addWidget(self.w_csv_opts2)
        o_lay.addWidget(self.w_csv_check)
        for combo in (self.cmb_format, self.cmb_compression, self.cmb_csv_sep, self.cmb_csv_compression, self.cmb_csv_quoting):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
            combo.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        # Fila 3: Banderas generales
        row3 = QHBoxLayout()
        row3.setSpacing(18)
        self.chk_skip_existing = QCheckBox("Omitir si la salida ya existe")
        self.chk_verify = QCheckBox("Verificar integridad contra QVD")
        self.chk_verify.setChecked(True)
        self.chk_verify.setToolTip(
            "Compara una muestra de hasta 1.000 filas de la salida con el QVD. Los archivos chicos se comparan enteros."
        )
        self.chk_verify_full = QCheckBox("Verificar todas las filas")
        self.chk_verify_full.setToolTip(
            "Relee la salida completa y compara todas las filas y todos los campos con el QVD.\n"
            "Es la verificación más segura. En archivos grandes tarda más."
        )
        self.chk_verify.toggled.connect(self.chk_verify_full.setEnabled)
        self.chk_profile = QCheckBox("Perfilar tipos y nulos")
        self.chk_profile.setChecked(True)
        self.chk_save_report = QCheckBox("Guardar reporte JSON")
        row3.addWidget(self.chk_skip_existing)
        row3.addWidget(self.chk_verify)
        row3.addWidget(self.chk_verify_full)
        row3.addWidget(self.chk_profile)
        row3.addWidget(self.chk_save_report)
        self.chk_only_changed = QCheckBox("Convertir solo si cambió")
        self.chk_only_changed.setToolTip(
            "Omite los QVD que no cambiaron desde la última conversión con las mismas opciones.\n"
            "Lo sabe por la constancia que queda junto a la salida."
        )
        self.chk_receipt = QCheckBox("Guardar constancia")
        self.chk_receipt.setToolTip(
            "Deja junto a la salida un archivo terminado en .constancia.json, con la huella SHA-256 del QVD y de la salida,\n"
            "las filas, los filtros y el nivel de verificación."
        )
        # Omitir lo que existe impediría actualizar lo que cambió: se usa una de las dos.
        self.chk_only_changed.toggled.connect(lambda on: on and self.chk_skip_existing.setChecked(False))
        self.chk_skip_existing.toggled.connect(lambda on: on and self.chk_only_changed.setChecked(False))
        row3.addStretch(1)
        row4 = QHBoxLayout()
        row4.setSpacing(18)
        row4.addWidget(self.chk_only_changed)
        row4.addWidget(self.chk_receipt)
        row4.addStretch(1)
        o_lay.addLayout(row3)
        o_lay.addLayout(row4)

        # Fila 4: tamaño estimado de la salida y espacio disponible
        self.lbl_estimate = ElidedLabel("")
        self.lbl_estimate.setProperty("class", "Muted")
        self.lbl_estimate.setToolTip(
            "Se calcula con una muestra de filas de cada archivo: puede diferir del tamaño final alrededor de un 25 %."
        )
        o_lay.addWidget(self.lbl_estimate)
        self.txt_out_dir.textChanged.connect(self._schedule_estimate)
        for combo in (self.cmb_format, self.cmb_compression, self.cmb_csv_compression, self.cmb_csv_quoting):
            combo.currentIndexChanged.connect(self._schedule_estimate)

        lay.addWidget(opts_card)
        return w

    @staticmethod
    def _build_data_table(typed: bool = False) -> QTableWidget:
        """Tabla de solo lectura con desplazamiento horizontal. `typed`: numerada, con tipos y orden por columna."""
        table = DataTable() if typed else QTableWidget(0, 0)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        table.setWordWrap(False)
        table.verticalHeader().setVisible(typed)
        table.verticalHeader().setDefaultSectionSize(26)
        return table

    def _build_kpi_card(
        self, title: str, icon: str, initial_val: str = "—"
    ) -> tuple[QFrame, QLabel, QLabel]:
        card = QFrame()
        card.setProperty("class", "KpiCard")
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(12, 10, 12, 8)
        c_lay.setSpacing(2)
        ico = KpiIcon(icon)
        ico.setObjectName(f"kpi_icon_{icon}")
        t_lbl = QLabel(title)
        t_lbl.setObjectName(f"kpi_titulo_{icon}")
        t_lbl.setProperty("class", "KpiTitle")
        v_lbl = QLabel(initial_val)
        v_lbl.setProperty("class", "KpiValue")
        v_lbl.setWordWrap(True)
        s_lbl = QLabel("")
        s_lbl.setProperty("class", "KpiSub")
        s_lbl.setWordWrap(True)
        for lbl in (t_lbl, v_lbl, s_lbl):
            lbl.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        c_lay.addWidget(ico, 0, Qt.AlignHCenter)
        c_lay.addSpacing(2)
        c_lay.addWidget(t_lbl)
        c_lay.addWidget(v_lbl)
        c_lay.addWidget(s_lbl)
        return card, v_lbl, s_lbl

    def _build_results_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(6)

        # Barra superior de resultado seleccionado
        top_card = QFrame()
        top_card.setProperty("class", "Card")
        t_lay = QHBoxLayout(top_card)
        t_lay.setContentsMargins(12, 10, 12, 10)
        t_lay.setSpacing(8)
        lbl_sel = QLabel("Archivo procesado:")

        self.cmb_result_file = QComboBox()
        lbl_sel.setBuddy(self.cmb_result_file)
        self.cmb_result_file.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_result_file.setMinimumContentsLength(22)
        self.cmb_result_file.currentIndexChanged.connect(self._on_result_selected)

        self.btn_open_folder = QPushButton("Abrir carpeta destino")
        self.btn_open_folder.setEnabled(False)
        self.btn_open_folder.clicked.connect(self._open_result_folder)
        self.btn_export_csv = QPushButton("Exportar tabla CSV…")
        self.btn_export_csv.setEnabled(False)
        self.btn_export_csv.clicked.connect(self._export_results_csv)

        t_lay.addWidget(lbl_sel)
        t_lay.addWidget(self.cmb_result_file, 1)
        t_lay.addWidget(self.btn_open_folder)
        t_lay.addWidget(self.btn_export_csv)
        lay.addWidget(top_card)

        # Explicación de errores y avisos del archivo elegido
        self.lbl_result_msg = QLabel("")
        self.lbl_result_msg.setObjectName("ResultMsg")
        self.lbl_result_msg.setWordWrap(True)
        self.lbl_result_msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_result_msg.setVisible(False)
        lay.addWidget(self.lbl_result_msg)

        # 5 tarjetas KPI con valor + subtexto (sin recortes)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        c1, self.kpi_rows, self.kpi_rows_sub = self._build_kpi_card("Filas totales", "filas")
        c2, self.kpi_size, self.kpi_size_sub = self._build_kpi_card("Tamaño salida", "tamano")
        c3, self.kpi_verify, self.kpi_verify_sub = self._build_kpi_card("Verificación", "verificacion")
        self.lbl_verify_title = c3.findChild(QLabel, "kpi_titulo_verificacion")
        c4, self.kpi_time, self.kpi_time_sub = self._build_kpi_card("Tiempo", "tiempo")
        c5, self.kpi_clean, self.kpi_clean_sub = self._build_kpi_card("Campos _LIMPIO", "limpio")
        for card in (c1, c2, c3, c4, c5):
            kpi_row.addWidget(card, 1)
        lay.addLayout(kpi_row)

        # Sub-tabs con CleanTabBar sin recortes
        self.res_subtabs = QTabWidget()
        self.res_subtabs.setTabBar(CleanTabBar(self.res_subtabs))

        tbl_page = QWidget()
        tp_lay = QVBoxLayout(tbl_page)
        tp_lay.setContentsMargins(0, 2, 0, 0)
        tp_lay.setSpacing(8)

        self.txt_res_filter = QLineEdit()
        self.txt_res_filter.setPlaceholderText("Filtrar campos, tipos o detalles…")
        self.txt_res_filter.setClearButtonEnabled(True)
        self.txt_res_filter.textChanged.connect(self._filter_results_table)
        tp_lay.addWidget(self.txt_res_filter)
        self.lbl_results_empty = QLabel("")
        self.lbl_results_empty.setObjectName("EmptyMsg")
        self.lbl_results_empty.setVisible(False)
        tp_lay.addWidget(self.lbl_results_empty)

        self.tbl_results = QTableWidget(0, 7)
        self.tbl_results.setHorizontalHeaderLabels(
            ["Columna", "QVD XML", "Símbolos reales", "Tipo salida", "Nulos", "Tipo sugerido", "Detalle"]
        )
        _align_headers(self.tbl_results, right=(4,))
        self.tbl_results.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_results.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_results.setAlternatingRowColors(True)
        self.tbl_results.setWordWrap(False)
        self.tbl_results.verticalHeader().setVisible(False)
        self.tbl_results.verticalHeader().setDefaultSectionSize(26)
        r_hdr = self.tbl_results.horizontalHeader()
        r_hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        r_hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        r_hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        r_hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        r_hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        r_hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        r_hdr.setSectionResizeMode(6, QHeaderView.Stretch)
        self._type_delegate = TypeDelegate(self.tbl_results)
        for col in (3, 5):
            self.tbl_results.setItemDelegateForColumn(col, self._type_delegate)
        for col, tip in (
            (1, "Formato que declara la cabecera del QVD. Puede no coincidir con los datos."),
            (2, "Tipos que tienen realmente los valores guardados y cuántos distintos hay de cada uno."),
            (3, "Tipo con el que se escribe la columna."),
            (5, "Tipo recomendado según los datos. Es orientativo: no cambia el archivo generado."),
        ):
            self.tbl_results.horizontalHeaderItem(col).setToolTip(tip)
        tp_lay.addWidget(self.tbl_results, 1)

        log_page = QWidget()
        lp_lay = QVBoxLayout(log_page)
        lp_lay.setContentsMargins(0, 2, 0, 0)
        lp_lay.setSpacing(8)
        log_bar = QHBoxLayout()
        log_bar.setSpacing(6)
        lbl_log = QLabel("Todo lo que se ejecutó desde que abriste la aplicación; lo más reciente, arriba.")
        lbl_log.setProperty("class", "Muted")
        self.btn_log_copy = QPushButton("Copiar")
        self.btn_log_copy.setToolTip("Copia el texto que se ve en el registro.")
        self.btn_log_copy.clicked.connect(self._copy_log)
        self.btn_log_tech = QPushButton("Copiar detalle técnico")
        self.btn_log_tech.setToolTip("Copia también los mensajes internos del motor, para pedir ayuda a sistemas.")
        self.btn_log_tech.clicked.connect(self._copy_technical_log)
        self.btn_log_save = QPushButton("Guardar…")
        self.btn_log_save.setToolTip("Guarda el registro y el detalle técnico en un archivo de texto.")
        self.btn_log_save.clicked.connect(self._save_log)
        self.btn_log_clear = QPushButton("Limpiar")
        self.btn_log_clear.setObjectName("GhostBtn")
        self.btn_log_clear.setToolTip("Borra las tareas terminadas del registro.")
        self.btn_log_clear.clicked.connect(self._clear_log)
        self.chk_log_hide = QCheckBox("Ocultar valores")
        self.chk_log_hide.setChecked(True)
        self.chk_log_hide.setToolTip(
            "Al copiar o guardar, quita los valores de los datos: ejemplos, rangos, filtros y diferencias.\n"
            "Los nombres de archivos, carpetas y campos se mantienen."
        )
        log_bar.addWidget(lbl_log, 1)
        log_bar.addWidget(self.chk_log_hide)
        for btn in (self.btn_log_copy, self.btn_log_tech, self.btn_log_save, self.btn_log_clear):
            log_bar.addWidget(btn)
        lp_lay.addLayout(log_bar)
        self.txt_log = LogView(self.log)
        lp_lay.addWidget(self.txt_log, 1)

        self.tbl_batch = QTableWidget(0, 7)
        self.tbl_batch.setHorizontalHeaderLabels(
            ["Archivo", "Estado", "Filas", "Tamaño salida", "Cambio", "Diferencias", "Tiempo"]
        )
        _align_headers(self.tbl_batch, right=(2, 3, 4, 5, 6))
        self.tbl_batch.horizontalHeaderItem(4).setToolTip("Tamaño de la salida respecto del QVD original.")
        self.tbl_batch.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_batch.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_batch.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_batch.setAlternatingRowColors(True)
        self.tbl_batch.verticalHeader().setVisible(False)
        self.tbl_batch.verticalHeader().setDefaultSectionSize(26)
        b_hdr = self.tbl_batch.horizontalHeader()
        b_hdr.setSectionResizeMode(QHeaderView.ResizeToContents)
        b_hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl_batch.itemSelectionChanged.connect(self._on_batch_row_selected)
        self.tbl_batch.itemActivated.connect(lambda _item: self.res_subtabs.setCurrentIndex(1))

        self.res_subtabs.addTab(self.tbl_batch, "Resumen del lote")
        self.res_subtabs.addTab(tbl_page, "Tabla de campos")
        self.res_subtabs.addTab(log_page, "Registro de ejecución")
        self.res_subtabs.setTabVisible(0, False)  # solo aporta con más de un archivo
        lay.addWidget(self.res_subtabs, 1)
        return w

    # ------------------------------------------------------------------
    # Ayuda y eventos de formato de salida
    # ------------------------------------------------------------------

    def _show_help(self) -> None:
        dlg = HelpDialog(self)
        dlg.exec_()

    # ------------------------------------------------------------------
    # Actualización desde GitHub: al abrir solo avisa; instala cuando la persona lo pide
    # ------------------------------------------------------------------

    def auto_update_check(self) -> bool:
        return self._settings is None or self._settings.value("actualizaciones/avisar_al_abrir", True, type=bool)

    def set_auto_update_check(self, enabled: bool) -> None:
        if self._settings is not None:
            self._settings.setValue("actualizaciones/avisar_al_abrir", enabled)
            self._settings.sync()

    def start_update_check(self) -> None:
        """Averigua en segundo plano si hay una versión nueva. Sin conexión no muestra nada."""
        if not self.auto_update_check():
            return
        found: list[str] = []
        # Un hilo común, sin Qt: si se cierra la ventana con la consulta en curso, no hay que esperarlo.
        thread = threading.Thread(target=lambda: found.append(actualizacion.latest_version()), daemon=True)
        timer = QTimer(self)

        def look() -> None:
            if thread.is_alive():
                return
            timer.stop()
            if found and found[0] and actualizacion.is_newer(found[0], cqvd.__version__):
                self.update_notice.show_version(found[0])

        timer.timeout.connect(look)
        thread.start()
        timer.start(250)

    @staticmethod
    def _can_self_update() -> bool:
        """Solo el .exe portable se reemplaza solo; desde el código fuente se ofrece la página."""
        return bool(getattr(sys, "frozen", False))

    @staticmethod
    def _app_dir() -> Path:
        return Path(sys.executable).resolve().parent

    def _run_with_progress(self, owner: QWidget, worker: QThread, label: str, done_signal) -> Optional[tuple]:
        """Corre `worker` con un diálogo de espera; devuelve lo que emite `done_signal` o None si se canceló."""
        dlg = QProgressDialog(label, "Cancelar", 0, 0, owner)
        dlg.setWindowTitle("Actualización")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        result: list = []
        loop = QEventLoop()
        done_signal.connect(lambda *args: (result.append(args), loop.quit()))
        dlg.canceled.connect(loop.quit)
        if hasattr(worker, "progress"):
            def on_progress(done: int, total: int) -> None:
                if total > 0:
                    dlg.setMaximum(1000)
                    dlg.setValue(int(done * 1000 / total))
                    dlg.setLabelText(f"{label}\n{cqvd._format_size(done)} de {cqvd._format_size(total)}")
            worker.progress.connect(on_progress)
        worker.start()
        dlg.show()
        loop.exec_()
        cancelled = not result
        dlg.close()
        if cancelled and not hasattr(worker, "cancel_event"):
            # La consulta no se puede interrumpir: se deja terminar sola, sin trabar la ventana.
            self._orphan_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._orphan_workers.remove(w))
            return None
        if cancelled:
            worker.cancel_event.set()
        worker.wait()
        return None if cancelled else result[0]

    def _ask_update(self, owner: QWidget, info: "actualizacion.ReleaseInfo", can_install: bool) -> str:
        """Pregunta qué hacer con la versión nueva: 'install', 'page' o 'later'."""
        notes = [
            line.strip().lstrip("-").strip().replace("**", "").replace("`", "")
            for line in info.notes.splitlines()
            if line.strip().startswith("- ")
        ]
        box = QMessageBox(owner)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Actualización disponible")
        box.setText(f"Hay una versión nueva: {info.version}. Tenés la {cqvd.__version__}.")
        detail = "\n".join(f"• {n}" for n in notes[:6])
        if can_install:
            size = cqvd._format_size(info.size)
            question = (
                f"¿Querés actualizar ahora? Se descargan unos {size}. Después, la aplicación se cierra, "
                "se actualiza (con la guía de uso incluida) y vuelve a abrirse."
            )
        else:
            question = "Esta copia no se puede actualizar sola. ¿Querés abrir la página de descarga?"
        box.setInformativeText((detail + "\n\n" if detail else "") + question)
        btn_install = box.addButton("Actualizar ahora", QMessageBox.AcceptRole) if can_install else None
        btn_page = box.addButton("Ver en GitHub" if can_install else "Abrir página de descarga", QMessageBox.HelpRole)
        btn_later = box.addButton("Ahora no", QMessageBox.RejectRole)
        box.setDefaultButton(btn_install or btn_page)
        box.setEscapeButton(btn_later)
        box.exec_()
        clicked = box.clickedButton()
        if btn_install is not None and clicked is btn_install:
            return "install"
        return "page" if clicked is btn_page else "later"

    def check_for_updates(self, owner: Optional[QWidget] = None) -> None:
        """Consulta GitHub; si hay versión nueva, pregunta y, si la persona acepta, la instala."""
        owner = owner or self
        if self._is_busy():
            QMessageBox.information(owner, "Actualizar", "Esperá a que termine el proceso en curso.")
            return
        worker = UpdateCheckWorker()
        checked = self._run_with_progress(owner, worker, "Consultando en GitHub la última versión…", worker.finished_check)
        if checked is None:
            return
        info, error = checked
        if info is None:
            QMessageBox.warning(owner, "Actualizar", error)
            return
        if not actualizacion.is_newer(info.version, cqvd.__version__):
            self.update_notice.clear()
            QMessageBox.information(
                owner, "Actualizar", f"Tenés la última versión ({cqvd.__version__})."
            )
            return
        can_install = self._can_self_update()
        if can_install:
            try:
                actualizacion.check_writable(self._app_dir())
            except actualizacion.UpdateError as exc:
                self._log_message("Actualización", str(exc))
                can_install = False
        choice = self._ask_update(owner, info, can_install)
        if choice == "page":
            QDesktopServices.openUrl(QUrl(info.page_url))
        if choice != "install":
            return
        worker = UpdateDownloadWorker(info)
        downloaded = self._run_with_progress(
            owner, worker, f"Descargando ConversorQVD {info.version}…", worker.finished_download
        )
        if downloaded is None:
            shutil.rmtree(actualizacion.WORK_DIR, ignore_errors=True)
            return
        folder, error = downloaded
        if error or not folder:
            QMessageBox.warning(owner, "Actualización", error or "Se canceló la descarga.")
            return
        try:
            actualizacion.launch_updater(self._app_dir(), Path(folder), info.version, os.getpid())
        except OSError as exc:
            QMessageBox.warning(owner, "Actualización", f"No se pudo iniciar la actualización ({exc}).")
            return
        if isinstance(owner, QDialog) and owner is not self:
            owner.accept()
        self.close()
        QApplication.quit()

    def _on_format_changed(self) -> None:
        fmt = self.cmb_format.currentData() or "parquet"
        is_csv = fmt == "csv"
        self.w_parquet_opts.setVisible(not is_csv)
        self.w_csv_opts.setVisible(is_csv)
        self.w_csv_opts2.setVisible(is_csv)
        self.btn_convert.setText("▶  Convertir a CSV" if is_csv else "▶  Convertir a Parquet")
        self._schedule_delim_scan()

    def _on_csv_sep_changed(self) -> None:
        is_custom = (self.cmb_csv_sep.currentData() == "__custom__")
        self.txt_csv_sep_custom.setVisible(is_custom)
        self._validate_csv_sep()
        if is_custom and not self.txt_csv_sep_custom.text():
            self.txt_csv_sep_custom.setFocus()

    def _validate_csv_sep(self) -> None:
        """Muestra junto al campo por qué el separador elegido no sirve."""
        try:
            self._resolve_selected_csv_sep()
            problem = ""
        except ValueError as exc:
            problem = str(exc)
        self.lbl_sep_error.setText(problem)
        self._set_state(self.txt_csv_sep_custom, "invalido", "true" if problem else "")
        self._update_delim_check()

    @staticmethod
    def _set_state(widget: QWidget, prop: str, value: str) -> None:
        """Cambia una propiedad usada por el QSS y vuelve a aplicar el estilo."""
        if (widget.property(prop) or "") != value:
            widget.setProperty(prop, value)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def _resolve_selected_csv_sep(self) -> str:
        data = self.cmb_csv_sep.currentData()
        return cqvd.normalize_csv_delimiter(self.txt_csv_sep_custom.text() if data == "__custom__" else str(data))

    # ------------------------------------------------------------------
    # Drag & Drop y gestión de archivos / campos
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        if self._is_busy():
            return
        raw_paths: list[str] = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local:
                raw_paths.append(local)
        if raw_paths:
            self._add_input_paths(raw_paths)

    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Seleccionar archivos QlikView (.qvd)",
            "",
            "Archivos QVD (*.qvd);;Todos los archivos (*.*)",
        )
        if files:
            self._add_input_paths(files)

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Seleccionar carpeta con archivos .qvd")
        if folder:
            self._add_input_paths([folder])

    def _pick_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Seleccionar carpeta destino")
        if folder:
            self.txt_out_dir.setText(folder)

    def _add_input_paths(self, raw_paths: list[str]) -> None:
        try:
            resolved = cqvd.resolve_inputs(raw_paths, recursive=self.chk_recursive.isChecked())
        except Exception as exc:
            QMessageBox.warning(self, "Entrada no válida", str(exc))
            return

        if not resolved:
            QMessageBox.information(self, "Sin archivos QVD", "No se encontraron archivos .qvd en la selección.")
            return

        existing_keys = {os.path.normcase(os.path.abspath(it.path)) for it in self.items}
        added = 0
        errors: list[str] = []

        for p in resolved:
            key = os.path.normcase(os.path.abspath(p))
            if key in existing_keys:
                continue
            try:
                hdr = cqvd.parse_qvd_header(p)
                self.items.append(QvdFileItem(
                    path=p, header=hdr, numeric_cols=cqvd.find_numeric_fields(hdr), dual_fields=cqvd.find_dual_fields(hdr),
                ))
                existing_keys.add(key)
                added += 1
            except Exception as exc:
                errors.append(f"{p.name}: {cqvd.describe_error(exc)}")
                self._log_message(
                    "Agregar archivo",
                    f"{p.name}: {cqvd.describe_error(exc)}\nDetalle técnico: {type(exc).__name__}: {exc}",
                    registro.ERROR,
                )

        if added:
            self._refresh_files_table(select_last=(self.tbl_files.currentRow() < 0))
            if self.tbl_files.currentRow() < 0 and self.items:
                self.tbl_files.selectRow(0)
            self._reset_status()
            self._schedule_delim_scan()
            self._schedule_estimate()
        if errors:
            QMessageBox.warning(
                self,
                "Algunos archivos no pudieron leerse",
                "\n".join(errors[:10]),
            )
        self._update_action_buttons()

    def _remove_selected_file(self) -> None:
        row = self.tbl_files.currentRow()
        if 0 <= row < len(self.items):
            self.items.pop(row)
            self._refresh_files_table()
            if self.items:
                self.tbl_files.selectRow(min(row, len(self.items) - 1))
            else:
                self._refresh_fields_table(None)
            self._update_action_buttons()
            self._reset_status()
            self._schedule_delim_scan()
            self._schedule_estimate()

    def _clear_all_files(self) -> None:
        self.items.clear()
        self._refresh_files_table()
        self._refresh_fields_table(None)
        self._update_action_buttons()
        self._reset_status()
        self._schedule_delim_scan()
        self._schedule_estimate()

    def _reset_status(self) -> None:
        """Sin proceso en curso: en Resultados muestra el último cierre; si no, describe la lista actual."""
        if self._is_busy():
            return
        included = [it for it in self.items if it.included]
        self.lbl_files_meta.setText(
            _plural("{n} archivo(s)", len(self.items)) + _plural(" · {n} incluido(s)", len(included))
            if self.items
            else "Todavía no hay archivos en la lista."
        )
        if self._outcome is not None and self.tabs.currentWidget() is self.tab_results:
            self._show_status(**self._outcome)
            return
        if self._query_status is not None and self.tabs.currentWidget() is self.query_panel:
            self._show_status(**self._query_status)
            return
        note = ""
        if self.items and self.tabs.currentWidget() is self.query_panel:
            text = _plural("{n} tabla(s) para consultar.", len(self.items))
        elif not self.items:
            text = "Agregá archivos .qvd o una carpeta (o arrastralos aquí) para comenzar."
        elif not included:
            text = "Marcá al menos un archivo para convertir."
        else:
            text = _plural("{n} archivo(s) listo(s) para convertir.", len(included))
            note = _plural("{n} fila(s)", sum(it.header.no_of_records for it in included))
            note += f" · {cqvd._format_size(sum(it.header.file_size for it in included))}"
        self._show_status("Preparado", text, note)

    def _show_status(self, badge: str, text: str, note: str = "", metrics: str = "", state: str = "") -> None:
        """Estados posibles: Preparado, Procesando, Verificando, Completado, Con avisos, Con errores y Cancelado."""
        self.lbl_header_badge.setText(badge)
        self.lbl_stage.setText(text)
        self.lbl_note.setText(note)
        self.lbl_metrics.setText(metrics)
        self._set_state(self.lbl_stage, "estado", state)

    @staticmethod
    def _fill_clean_cell(cell: QTableWidgetItem, clean_list: list[str]) -> None:
        cell.setText(str(len(clean_list)) if clean_list else "—")
        cell.setToolTip("\n".join(f"{c}_LIMPIO" for c in clean_list) or "Sin limpieza HTML")
        cell.setTextAlignment(Qt.AlignCenter)
        cell.setForeground(QColor("#175236" if clean_list else "#52605A"))
        cell.setFont(QFont("Segoe UI", 9, QFont.Bold if clean_list else QFont.Normal))

    def _refresh_files_table(self, select_last: bool = False) -> None:
        cur_row = self.tbl_files.currentRow()
        self._syncing_tables = True
        try:
            self.tbl_files.setRowCount(len(self.items))
            for r, it in enumerate(self.items):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk_item.setCheckState(Qt.Checked if it.included else Qt.Unchecked)

                is_repeated = sum(o.path.name.lower() == it.path.name.lower() for o in self.items) > 1
                name_item = QTableWidgetItem(
                    f"{it.path.name}  ({it.path.parent.name})" if is_repeated else it.path.name
                )
                if it.is_partial:
                    name_item.setText(f"{name_item.text()}  · parcial")
                name_item.setToolTip(str(it.path) + ("\nSe exporta solo una parte: hay un filtro o campos sin tildar." if it.is_partial else ""))
                name_item.setFont(QFont("Segoe UI", 9, QFont.Bold))

                rows_item = QTableWidgetItem(cqvd.format_number(it.header.no_of_records))
                rows_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                size_item = QTableWidgetItem(cqvd._format_size(it.header.file_size))
                size_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                clean_item = QTableWidgetItem()
                self._fill_clean_cell(clean_item, it.ordered_clean_cols)
                chk_item.setData(Qt.AccessibleTextRole, f"Incluir {it.path.name}")

                self.tbl_files.setItem(r, 0, chk_item)
                self.tbl_files.setItem(r, 1, name_item)
                self.tbl_files.setItem(r, 2, rows_item)
                self.tbl_files.setItem(r, 3, size_item)
                self.tbl_files.setItem(r, 4, clean_item)
        finally:
            self._syncing_tables = False
        self.tbl_files.fit_flex_column()

        if select_last and self.items:
            self.tbl_files.selectRow(0)
        elif 0 <= cur_row < len(self.items):
            self.tbl_files.selectRow(cur_row)

    def _on_file_item_changed(self, item: QTableWidgetItem) -> None:
        if self._syncing_tables or item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self.items):
            self.items[row].included = item.checkState() == Qt.Checked
            self._update_action_buttons()
            self._reset_status()
            self._schedule_delim_scan()
            self._schedule_estimate()

    def _on_file_selection_changed(self) -> None:
        row = self.tbl_files.currentRow()
        if 0 <= row < len(self.items):
            self._refresh_fields_table(self.items[row])
        else:
            self._refresh_fields_table(None)

    def _refresh_fields_table(self, file_item: Optional[QvdFileItem]) -> None:
        self._syncing_tables = True
        try:
            if file_item is None:
                self.lbl_fields_title.setText("Campos del archivo seleccionado")
                self.lbl_fields_meta.setText("Seleccioná un archivo en la tabla de la izquierda.")
                self.tbl_fields.setRowCount(0)
                self._refresh_extra_views()
                return

            hdr = file_item.header
            self.lbl_fields_title.setText(f"Campos de {file_item.path.name}")
            self.tbl_fields.setRowCount(len(hdr.fields))
            self._update_export_button(file_item)
            for r, fh in enumerate(hdr.fields):
                exp_item = QTableWidgetItem()
                exp_item.setData(Qt.AccessibleTextRole, f"Exportar {fh.name}")
                exp_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                exp_item.setCheckState(Qt.Unchecked if fh.name in file_item.excluded else Qt.Checked)
                self.tbl_fields.setItem(r, 0, exp_item)
                blocker = file_item.clean_blocker(fh)
                is_clean_eligible = not blocker
                chk_item = QTableWidgetItem()
                chk_item.setData(Qt.AccessibleTextRole, f"Limpiar HTML de {fh.name}")
                if is_clean_eligible:
                    chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    chk_item.setCheckState(Qt.Checked if fh.name in file_item.clean_cols else Qt.Unchecked)
                else:
                    chk_item.setFlags(Qt.ItemIsSelectable)
                    chk_item.setCheckState(Qt.Unchecked)

                col_item = QTableWidgetItem(fh.name)
                col_item.setFont(QFont("Segoe UI", 9, QFont.Bold))
                col_item.setToolTip(fh.name)
                fmt_item = QTableWidgetItem(cqvd._build_xml_fmt_label(fh))
                sym_item = QTableWidgetItem(cqvd.format_number(fh.no_of_symbols))
                sym_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                self.tbl_fields.setItem(r, 1, chk_item)
                self.tbl_fields.setItem(r, 2, col_item)
                self.tbl_fields.setItem(r, 3, fmt_item)
                self.tbl_fields.setItem(r, 4, sym_item)
                self.tbl_fields.setItem(r, 5, QTableWidgetItem())
                self._fill_generated_cell(r, file_item)
                self._paint_exported(r, fh.name not in file_item.excluded)
        finally:
            self._syncing_tables = False
        self.tbl_fields.fit_flex_column()
        self._refresh_extra_views()
        self._filter_fields_table()

    def _on_field_item_changed(self, item: QTableWidgetItem) -> None:
        if self._syncing_tables or item.column() not in (0, 1):
            return
        file_row = self.tbl_files.currentRow()
        if not (0 <= file_row < len(self.items)):
            return
        file_item = self.items[file_row]
        f_row = item.row()
        if not (0 <= f_row < len(file_item.header.fields)):
            return
        col_name = file_item.header.fields[f_row].name
        checked = item.checkState() == Qt.Checked
        if item.column() == 0:
            (file_item.excluded.discard if checked else file_item.excluded.add)(col_name)
            self._syncing_tables = True
            self._paint_exported(f_row, checked)
            self._fill_generated_cell(f_row, file_item)
            self._syncing_tables = False
            self._on_selection_edited(file_item)
            return
        if checked:
            file_item.clean_cols.add(col_name)
        else:
            file_item.clean_cols.discard(col_name)

        self._syncing_tables = True
        try:
            self._fill_generated_cell(f_row, file_item)
            self.tbl_fields.fit_flex_column()
            clean_cell = self.tbl_files.item(file_row, 4)
            if clean_cell is not None:
                self._fill_clean_cell(clean_cell, file_item.ordered_clean_cols)
        finally:
            self._syncing_tables = False
        self._schedule_estimate()
        self._update_delim_check()

    def _fill_generated_cell(self, row: int, it: QvdFileItem) -> None:
        fh = it.header.fields[row]
        text, blocker = it.generated_text(fh.name), it.clean_blocker(fh)
        cell = self.tbl_fields.item(row, 5)
        cell.setText(text or (f"({blocker})" if blocker else "—"))
        cell.setForeground(QColor("#175236" if text else "#52605A"))
        cell.setFont(QFont("Segoe UI", 9, QFont.Bold if text else QFont.Normal))
        tips = [text] if text else [{
            "no es texto": "Solo se puede limpiar HTML en columnas de texto.",
            "ya existe": f"El archivo ya tiene una columna {fh.name}_LIMPIO.",
        }.get(blocker, "")]
        tips.append("Doble clic para cambiar el nombre" + (" o exportar el número." if fh.name in it.dual_fields else "."))
        cell.setToolTip("\n".join(t for t in tips if t))

    def _edit_field(self, row: Optional[int] = None) -> None:
        """Cambia el nombre de un campo en la salida y, si guarda número y texto, cuál se exporta."""
        it = self._current_item()
        row = self.tbl_fields.currentRow() if row is None else row
        if it is None or not 0 <= row < len(it.header.fields) or self._is_busy():
            return
        name = it.header.fields[row].name

        def changed(new: str, dual: str) -> tuple[dict[str, str], dict[str, str]]:
            renames = {k: v for k, v in it.renames.items() if k != name} | ({name: new} if new != name else {})
            duals = {k: v for k, v in it.duals.items() if k != name} | ({name: dual} if dual != "texto" else {})
            return renames, duals

        def check(new: str, dual: str) -> str:
            try:
                it.output_names(*changed(new, dual))
            except cqvd.SelectionError as exc:
                return str(exc)
            return ""

        has_both = name in it.dual_fields or name in it.duals
        dialog = FieldDialog(
            self, name, it.renames.get(name, name), it.duals.get(name, "texto") if has_both else None, check
        )
        if dialog.exec_() != QDialog.Accepted:
            return
        it.renames, it.duals = changed(dialog.name(), dialog.dual())
        self._syncing_tables = True
        self._fill_generated_cell(row, it)
        self._syncing_tables = False
        self.tbl_fields.fit_flex_column()
        self._schedule_estimate()

    def _paint_exported(self, row: int, exported: bool) -> None:
        name = self.tbl_fields.item(row, 2)
        font = name.font()
        font.setStrikeOut(not exported)
        name.setFont(font)
        name.setForeground(QColor("#1B2420" if exported else "#87918C"))

    def _update_rename_button(self) -> None:
        self.btn_rename.setEnabled(self.tbl_fields.currentRow() >= 0 and not self._is_busy())

    def _update_export_button(self, it: QvdFileItem) -> None:
        self.act_export_all.setText("Exportar todos" if it.excluded else "Exportar ninguno")

    def _toggle_export_all(self) -> None:
        it = self._current_item()
        if it is None:
            return
        it.excluded = set() if it.excluded else {fh.name for fh in it.header.fields}
        self._refresh_fields_table(it)
        self._on_selection_edited(it)

    def _on_selection_edited(self, it: QvdFileItem) -> None:
        """Cambiaron los campos o el filtro de un archivo: actualiza todo lo que depende de eso."""
        self._update_export_button(it)
        self._refresh_files_table()
        self._schedule_estimate()
        self._update_delim_check()

    # ------------------------------------------------------------------
    # Recetas y copia de la selección
    # ------------------------------------------------------------------

    def _update_recipe_menu(self) -> None:
        self.act_save_recipe.setEnabled(any(it.included for it in self.items))
        self.act_copy_command.setEnabled(self._recipe_path is not None)
        self.act_copy_selection.setEnabled(self._current_item() is not None and len(self.items) > 1)

    def _copy_selection(self) -> None:
        source = self._current_item()
        if source is None:
            return
        others = [it for it in self.items if it is not source]
        answer = self._ask(
            "Copiar campos y filtro",
            f"¿Copiar la selección de {source.path.name} a {_plural('{n} archivo(s)', len(others))}?",
            "Se copian los campos a exportar, los nombres, la limpieza de HTML y el filtro. "
            "Reemplaza lo que esos archivos tengan elegido.",
            "Copiar",
        )
        if not answer:
            return
        failed = [(it, missing) for it in others if (missing := it.copy_selection(source))]
        self._after_selection_replaced()
        if failed:
            QMessageBox.warning(
                self, "Algunos archivos no se modificaron",
                "Les faltan campos que la selección usa:\n\n" + self._list_missing(failed),
            )

    @staticmethod
    def _list_missing(failed: list[tuple[QvdFileItem, list[str]]]) -> str:
        lines = [f"• {it.path.name}: {', '.join(missing[:6])}{'…' if len(missing) > 6 else ''}" for it, missing in failed[:10]]
        return "\n".join(lines + ([f"… y {len(failed) - 10} más"] if len(failed) > 10 else []))

    def _ask(self, title: str, text: str, info: str, accept: str) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(title)
        box.setText(text)
        box.setInformativeText(info)
        yes = box.addButton(accept, QMessageBox.AcceptRole)
        box.setEscapeButton(box.addButton("Cancelar", QMessageBox.RejectRole))
        box.exec_()
        return box.clickedButton() is yes

    def _after_selection_replaced(self) -> None:
        """Cambió la selección de varios archivos a la vez: se vuelve a mostrar todo lo que depende de ella."""
        self._previews.clear()
        self._panel_item = None
        self._refresh_files_table()
        self._refresh_fields_table(self._current_item())
        self._update_action_buttons()
        self._reset_status()
        self._schedule_delim_scan()
        self._schedule_estimate()

    def _build_recipe(self, name: str) -> recetas.Recipe:
        """Receta con los archivos incluidos y las opciones a la vista. Lanza ValueError si el separador no sirve."""
        out = self._output_settings()
        if self._is_csv():
            out["csv_sep"] = self._resolve_selected_csv_sep()
        folder = self.txt_out_dir.text().strip().strip('"')
        return recetas.Recipe(
            name, [it.to_recipe() for it in self.items if it.included], os.path.abspath(folder) if folder else "",
            verify=self.chk_verify.isChecked(), verify_full=self.chk_verify_full.isChecked(),
            profile=self.chk_profile.isChecked(), only_changed=self.chk_only_changed.isChecked(),
            receipt=self.chk_receipt.isChecked(), **out,
        )

    def _save_recipe_as(self) -> None:
        for it in self.items:
            problem = it.selection_problem() if it.included else ""
            if problem:
                QMessageBox.warning(self, "Falta corregir la selección", f"{it.path.name}: {problem}")
                return
        start = self._recipe_path or Path.home() / "Documents" / f"receta{recetas.SUFFIX}"
        path, _ = QFileDialog.getSaveFileName(self, "Guardar receta", str(start), f"Recetas (*{recetas.SUFFIX})")
        if path:
            self._save_recipe(Path(path))

    def _save_recipe(self, path: Path) -> None:
        name = re.sub(r"(\.receta)?(\.json)?$", "", path.name, flags=re.I) or "receta"
        path = path.with_name(name + recetas.SUFFIX)
        try:
            recipe = self._build_recipe(name)
            recetas.save(recipe, path)
        except ValueError as exc:
            QMessageBox.warning(self, "No se pudo guardar la receta", str(exc))
            return
        except OSError as exc:
            QMessageBox.warning(self, "No se pudo guardar la receta", cqvd.describe_error(exc))
            return
        self._recipe_path = path
        self._log_message(
            "Receta guardada", f"{path} · {_plural('{n} archivo(s)', len(recipe.files))}", registro.OK
        )
        self._show_status("Receta", f"Guardada como {path.name}.", note=str(path.parent))

    def _pick_recipe(self) -> None:
        start = self._recipe_path.parent if self._recipe_path else Path.home() / "Documents"
        path, _ = QFileDialog.getOpenFileName(self, "Abrir receta", str(start), f"Recetas (*{recetas.SUFFIX});;JSON (*.json)")
        if path:
            self._open_recipe(Path(path))

    def _open_recipe(self, path: Path) -> None:
        """Carga los QVD de la receta que falten en la lista y les aplica su selección.

        A un archivo al que le falta un campo no se le aplica nada y queda sin incluir: con un filtro incompleto se
        exportarían filas de más.
        """
        try:
            recipe = recetas.load(path)
        except recetas.RecipeError as exc:
            QMessageBox.warning(self, "No se pudo abrir la receta", str(exc))
            return
        absent: list[str] = []
        for part in recipe.files:
            if any(recipe.match(it.path) is part for it in self.items):
                continue
            try:
                found, lost = recetas.Recipe(recipe.name, [part]).sources()
            except (recetas.RecipeError, OSError, ValueError):
                found, lost = [], [part.name]
            absent += lost
            if found:
                self._add_input_paths([str(p) for p in found])
        failed: list[tuple[QvdFileItem, list[str]]] = []
        for it in self.items:
            part = recipe.match(it.path)
            it.included = part is not None
            if part is None:
                continue
            missing = part.missing_fields(fh.name for fh in it.header.fields)
            if missing:
                it.included = False
                failed.append((it, missing))
            else:
                it.apply_recipe(part)
        self._apply_recipe_options(recipe)
        self._recipe_path = path
        self._after_selection_replaced()
        used = sum(it.included for it in self.items)
        problems = []
        if absent:
            problems.append("No se encontraron:\n" + "\n".join(f"• {a}" for a in absent[:10]))
        if failed:
            problems.append("Quedaron sin incluir, porque les faltan campos:\n" + self._list_missing(failed))
        self._log_message(
            "Receta abierta", "\n".join([f"{recipe.name} · {_plural('{n} archivo(s)', used)}", *problems]),
            registro.WARN if problems else registro.OK,
        )
        self._show_status("Receta", f"{recipe.name}: {_plural('{n} archivo(s) listo(s) para convertir', used)}.")
        if problems:
            QMessageBox.warning(self, "La receta no se pudo aplicar completa", "\n\n".join(problems))

    def _apply_recipe_options(self, recipe: recetas.Recipe) -> None:
        self.txt_out_dir.setText(recipe.output_dir)
        for combo, value in (
            (self.cmb_format, recipe.output_format), (self.cmb_csv_compression, recipe.csv_compression),
            (self.cmb_csv_quoting, recipe.csv_quoting),
        ):
            combo.setCurrentIndex(combo.findData(value))
        self.cmb_compression.setCurrentText(recipe.compression)
        self._select_csv_sep(cqvd.normalize_csv_delimiter(recipe.csv_sep))
        for box, on in (
            (self.chk_verify, recipe.verify), (self.chk_verify_full, recipe.verify_full), (self.chk_profile, recipe.profile),
            (self.chk_skip_existing, False), (self.chk_only_changed, recipe.only_changed), (self.chk_receipt, recipe.receipt),
        ):
            box.setChecked(on)

    def _recipe_command(self) -> str:
        """Comando que ejecuta la última receta sin abrir la ventana y deja un registro al lado."""
        if getattr(sys, "frozen", False):
            program = f'"{Path(sys.executable).with_name(CONSOLE_EXE)}"'
        else:
            program = f'"{sys.executable}" "{Path(cqvd.__file__).resolve()}"'
        log = self._recipe_path.with_name(self._recipe_path.name.replace(recetas.SUFFIX, "") + ".log")
        return f'{program} --recipe "{self._recipe_path}" --log "{log}"'

    def _copy_recipe_command(self) -> None:
        QApplication.clipboard().setText(self._recipe_command())
        self._show_status("Receta", "Comando copiado. En la guía está cómo programarlo en Windows.")

    def _clear_current_file_clean_cols(self) -> None:
        file_row = self.tbl_files.currentRow()
        if not (0 <= file_row < len(self.items)):
            return
        self.items[file_row].clean_cols.clear()
        self._schedule_estimate()
        self._refresh_fields_table(self.items[file_row])
        self._refresh_files_table()

    def _filter_fields_table(self) -> None:
        q = self.txt_field_filter.text().strip().lower()
        for r in range(self.tbl_fields.rowCount()):
            it = self.tbl_fields.item(r, 2)
            match = (not q) or (it is not None and q in it.text().lower())
            self.tbl_fields.setRowHidden(r, not match)
        for r in range(self.tbl_stats.rowCount()):
            self.tbl_stats.setRowHidden(r, q not in self.tbl_stats.verticalHeaderItem(r).text().lower())
        for c in range(self.tbl_preview.columnCount()):
            self.tbl_preview.setColumnHidden(c, q not in self.tbl_preview.horizontalHeaderItem(c).text().lower())
        rows = range(self.tbl_fields.rowCount())
        self.lbl_fields_empty.setVisible(bool(rows) and all(self.tbl_fields.isRowHidden(r) for r in rows))

    # ------------------------------------------------------------------
    # Estadísticas y vista previa del archivo seleccionado
    # ------------------------------------------------------------------

    def _current_item(self) -> Optional[QvdFileItem]:
        row = self.tbl_files.currentRow()
        return self.items[row] if 0 <= row < len(self.items) else None

    def _set_fields_view(self, index: int) -> None:
        """Cambia el panel derecho entre Campos (0), Estadísticas (1), Vista previa (2), Filtrar (3) y Calidad (4)."""
        self.view_buttons[index].setChecked(True)
        self.fields_stack.setCurrentIndex(index)
        self.btn_autodetect.setVisible(index == 0)
        self.btn_rename.setVisible(index == 0)
        self.btn_more.setVisible(index == 0)
        self.txt_field_filter.setVisible(index not in (FILTER_VIEW, QUALITY_VIEW))
        self._filter_spacer.setVisible(index in (FILTER_VIEW, QUALITY_VIEW))
        for widget in (self.btn_add_condition, self.btn_count, self.btn_clear_filter):
            widget.setVisible(index == FILTER_VIEW)
        for widget in self._quality_buttons:
            widget.setVisible(index == QUALITY_VIEW)
        for widget in (self.btn_calc_stats, self.btn_charts, self.btn_compare, self.btn_export_stats):
            widget.setVisible(index == 1)
        self._refresh_extra_views()
        self._filter_fields_table()

    def _refresh_extra_views(self) -> None:
        """Actualiza la vista de estadísticas o la previa, solo si es la que está a la vista."""
        index = self.fields_stack.currentIndex()
        it = self._current_item()
        if it is not None:
            hdr = it.header
            rf = it.active_filter
            total = hdr.no_of_records if rf is None or it.matched is None else len(it.matched)
            shown = min(analisis.PREVIEW_ROWS, total)
            self.lbl_fields_meta.setText(
                f"Tabla '{hdr.table_name}' · {cqvd.format_number(hdr.no_of_records)} filas · {len(hdr.fields)} columnas · "
                + (
                    "Elegí qué exportar y qué limpiar.",
                    "Se calculan sobre todas las filas.",
                    f"Se muestran las primeras {shown}" + (" que cumplen el filtro." if rf else "."),
                    "Elegí qué filas exportar.",
                    "Se comprueban todas las filas.",
                )[index]
            )
        if index == 1:
            self._refresh_stats_view()
        elif index == 2:
            self._refresh_preview_view()
        elif index == FILTER_VIEW:
            self._load_filter_panel()
        elif index == QUALITY_VIEW:
            self._load_quality_panel()

    # ---- reglas de calidad

    def _load_quality_panel(self) -> None:
        it = self._current_item()
        kinds: dict[str, str] = {}
        if it is not None:
            try:
                kinds = it.load_kinds()
            except OSError as exc:
                self._log_message("No se pudo leer el archivo", cqvd.describe_error(exc), registro.ERROR)
        wanted = [r for r in it.rules if r.field in kinds] if it is not None else []
        # Si ya muestra estas reglas no se rearma: la persona puede estar escribiendo en una.
        if self._rules_shown != (it, kinds) or self.quality_panel.rules() != wanted:
            self.quality_panel.load(kinds, wanted)
            self._rules_shown = (it, dict(kinds))
        self._show_quality_status()

    def _on_rules_changed(self) -> None:
        it = self._current_item()
        if it is not None:
            # Una regla sobre un campo que este archivo no tiene no se ve, pero se conserva.
            hidden = [r for r in it.rules if r.field not in it.kinds]
            it.rules = self.quality_panel.rules() + hidden
            self._show_quality_status()

    @staticmethod
    def _rule_problem(rule: calidad.Rule, kinds: dict[str, str]) -> str:
        try:
            calidad.validate_rule(rule, kinds)
        except filtros.FilterError as exc:
            return str(exc)
        return ""

    def _show_quality_status(self, busy: Optional[bool] = None) -> None:
        it = self._current_item()
        busy = self._is_busy() if busy is None else busy
        rules = it.rules if it is not None else []
        report = it.quality if it is not None else None
        problems = [self._rule_problem(r, it.kinds) for r in self.quality_panel.rules()] if it is not None else []
        self.quality_panel.show_results(report, problems)
        current = report is not None and [r.rule for r in report.results] == rules
        text, state = "", ""
        if any(problems):
            text, state = "Completá las reglas marcadas para poder comprobar.", "aviso"
        elif current and rules:
            text = report.summary
            state = "ok" if report.count(calidad.OK) == len(rules) else "aviso"
        elif rules:
            text = "Apretá Comprobar para contar las filas que no cumplen."
        missing = [r.field for r in rules if it is not None and it.kinds and r.field not in it.kinds]
        if missing:
            text = " ".join(filter(None, (text, f"Hay reglas sobre campos que este archivo no tiene: {', '.join(missing)}.")))
        self.quality_panel.lbl_status.setText(text)
        self.quality_panel.lbl_status.setVisible(bool(text))
        self._set_state(self.quality_panel.lbl_status, "estado", state)
        self.quality_panel.setEnabled(not busy)
        self.btn_add_rule.setEnabled(not busy and it is not None and bool(it.kinds))
        self.btn_suggest.setEnabled(not busy and it is not None)
        self.btn_check.setEnabled(not busy and bool(rules) and not any(problems))
        self.btn_quality_report.setEnabled(not busy and current and bool(rules))

    def _suggest_rules(self) -> None:
        it = self._current_item()
        if it is None or self._is_busy():
            return
        stats = self._stats.get(self._scan_key(it.path))
        if stats is None:
            self._run_stats(then=self._suggest_rules)
            return
        used = {(r.field, r.check) for r in it.rules}
        new = [r for r in calidad.suggest_rules(stats) if (r.field, r.check) not in used]
        it.rules = it.rules + new
        self._refresh_extra_views()
        self.lbl_stage.setText(
            _plural("Se agregaron {n} regla(s) sugerida(s). Revisalas antes de comprobar.", len(new)) if new
            else "No hay más reglas para sugerir."
        )

    def _run_quality(self) -> None:
        it = self._current_item()
        if self._is_busy() or it is None or not it.rules:
            return
        self._show_status("Procesando", f"Comprobando las reglas de {it.path.name}...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setValue(0)
        self._stop_delim_scan()
        self._quality_item = it
        worker = QualityWorker(it.path, list(it.rules))
        self._detect_worker = worker
        self._detect_task = self.log.begin("Reglas de calidad", it.path.name, [("check", "Comprobación de las reglas")])
        self._detect_task.start_step("check")
        self.txt_log.refresh()
        worker.progress.connect(self._on_quality_progress)
        worker.finished_check.connect(self._on_quality_finished)
        self._update_action_buttons(detecting=True)
        worker.start()

    def _on_quality_progress(self, frac: float, label: str) -> None:
        if self._detect_worker is None or self._detect_worker.cancel_event.is_set():
            return
        self.progress_bar.setValue(int(frac * 1000))
        self.lbl_stage.setText(f"Calidad: {label}...")
        if self._detect_task is not None:
            self._detect_task.pct = frac
            self._detect_task.start_step("check", detail=label)

    def _on_quality_finished(self, report: Optional[calidad.Report], error: str) -> None:
        self._release_detect_worker()
        it, self._quality_item = self._quality_item, None
        task, self._detect_task = self._detect_task, None
        if report is not None and it is not None:
            it.quality = report
            for res in report.results:
                if res.problem and res.rule.field in it.kinds and res.kind != it.kinds[res.rule.field]:
                    it.kinds[res.rule.field] = res.kind  # el tipo real no era el que parecía: se ofrecen sus reglas
        if task is not None:
            if error:
                task.note(error, registro.ERROR)
            elif report is not None:
                for res in report.results:
                    if res.state != calidad.OK:
                        task.note(
                            f"{res.rule.field} {calidad.describe(res.rule, res.kind)}: {calidad.result_text(res, report.rows)}",
                            registro.ERROR if res.state == calidad.FAILED_ERROR else registro.WARN,
                        )
                task.end_step("check", registro.OK, report.summary)
        self._finish_task(task, report is None and not error, bool(error), "Comprobación terminada")
        self.progress_bar.setValue(0)
        if self._closing:
            self.close()
            return
        self._update_action_buttons()
        self._refresh_extra_views()
        self._reset_status()
        if not self._delim_stopped:
            self._schedule_delim_scan()
        if self._estimated is None:
            self._schedule_estimate()
        if error:
            self.lbl_header_badge.setText("Con errores")
            self.lbl_stage.setText("No se pudieron comprobar las reglas.")
            QMessageBox.warning(self, "No se pudieron comprobar las reglas", error)
        elif report is None:
            self.lbl_header_badge.setText("Cancelado")
            self.lbl_stage.setText("Comprobación de reglas cancelada.")
        else:
            self.lbl_stage.setText(f"Calidad: {report.summary}.")

    def _ask_save_path(self, title: str, name: str, kinds: str) -> Optional[Path]:
        path, _ = QFileDialog.getSaveFileName(self, title, name, kinds)
        return Path(path) if path else None

    def _save_file(self, title: str, out: Path, write: Callable[[Path], None]) -> bool:
        """Guarda y avisa cómo salió."""
        try:
            write(out)
        except OSError as exc:
            QMessageBox.warning(
                self, "No se pudo exportar",
                f"No se pudo guardar:\n{out}\n\nSi el archivo está abierto en otro programa, cerralo y volvé a intentar.\n\n"
                f"Detalle: {exc.strerror or exc}",
            )
            return False
        QMessageBox.information(self, "Exportado", f"{title} en:\n{out}")
        return True

    def _export_quality(self) -> None:
        it = self._current_item()
        if it is None or it.quality is None:
            return
        out = self._ask_save_path("Guardar informe de calidad", f"{it.path.stem}_calidad.html", "Página HTML (*.html)")
        if out is not None:
            examples = self.quality_panel.chk_examples.isChecked()
            self._save_file("Informe guardado", out, lambda p: calidad.export_html([it.quality], p, examples))

    # ---- gráficos, comparación e información técnica

    def _show_charts(self, row: int = -1) -> None:
        it = self._current_item()
        stats = self._stats.get(self._scan_key(it.path)) if it is not None else None
        if not stats:
            return
        row = row if row >= 0 else max(0, self.tbl_stats.currentRow())
        FieldExplorer(self, it.path.name, stats, stats[min(row, len(stats) - 1)].name).exec_()

    def _fill_compare_menu(self) -> None:
        self.menu_compare.clear()
        current = self._current_item()
        others = [it for it in self.items if it is not current]
        if not others:
            self.menu_compare.addAction("Agregá otro archivo a la lista para compararlo").setEnabled(False)
        names = [it.path.name for it in others]
        for it in others:
            label = it.path.name if names.count(it.path.name) == 1 else str(it.path)
            self.menu_compare.addAction(f"Con {label}".replace("&", "&&"), lambda other=it: self._compare_with(other))

    def _compare_with(self, other: QvdFileItem) -> None:
        """Calcula las estadísticas que falten y muestra la comparación."""
        it = self._current_item()
        if it is None or self._is_busy():
            return
        for part in (it, other):
            if self._scan_key(part.path) not in self._stats:
                self._run_stats(part, then=lambda: self._compare_with(other))
                return
        pair = [(p.path.name, self._stats[self._scan_key(p.path)]) for p in (it, other)]
        if pair[0][0] == pair[1][0]:
            pair = [(str(p.path), s[1]) for p, s in zip((it, other), pair)]
        CompareDialog(self, pair[0], pair[1], self._export_comparison).exec_()

    def _export_comparison(self, diffs: list[analisis.FieldDiff], first: str, second: str) -> None:
        name = f"{Path(first).stem}_comparado_con_{Path(second).stem}.csv"
        out = self._ask_save_path("Exportar comparación", name, "CSV para Excel (*.csv)")
        if out is not None:
            self._save_file("Comparación guardada", out, lambda p: analisis.export_diff_csv(diffs, p, first, second))

    def _show_technical(self) -> None:
        it = self._current_item()
        if it is None:
            return
        try:
            info = analisis.technical_info(it.path)
        except Exception as exc:
            QMessageBox.warning(self, "No se pudo leer la información", cqvd.describe_error(exc))
            return
        TechnicalDialog(self, it.path, info).exec_()

    # ---- filtro de filas

    def _load_filter_panel(self) -> None:
        it = self._current_item()
        kinds: dict[str, str] = {}
        error = ""
        if it is not None:
            try:
                kinds = it.load_kinds()
            except OSError as exc:
                error = cqvd.describe_error(exc)
        wanted = it.row_filter if it is not None else filtros.RowFilter()
        # Si ya muestra este filtro no se rearma: la persona puede estar escribiendo en una condición.
        if self._panel_item is not it or self._panel_kinds != kinds or self.filter_panel.row_filter() != wanted:
            self.filter_panel.load(kinds, wanted)
            self._panel_item, self._panel_kinds = it, dict(kinds)
        self._show_filter_status(error)

    def _on_filter_changed(self) -> None:
        it = self._current_item()
        if it is None:
            return
        new = self.filter_panel.row_filter()
        if new != it.row_filter:
            was_partial = it.is_partial
            it.row_filter, it.matched = new, None
            prefix = self._scan_key(it.path) + "|"
            self._previews = {k: v for k, v in self._previews.items() if not k.startswith(prefix)}
            if was_partial != it.is_partial:
                self._refresh_files_table()
            self._schedule_estimate()
        self._show_filter_status()

    def _show_filter_status(self, error: str = "") -> None:
        """Debajo de las condiciones: qué falta corregir o cuántas filas cumplen."""
        it = self._current_item()
        rf = it.active_filter if it is not None else None
        problem = error
        if rf is not None and not problem:
            try:
                filtros.validate(rf, it.kinds)
            except filtros.FilterError as exc:
                problem = str(exc)
        text, state = problem, "aviso" if problem else ""
        if rf is not None and not problem:
            if it.matched is None:
                text = "Apretá Contar filas para saber cuántas cumplen y verlas en Vista previa."
            else:
                n, total = len(it.matched), it.header.no_of_records
                text = (
                    f"Cumplen {cqvd.format_number(n)} de {cqvd.format_number(total)} filas "
                    f"({cqvd.format_number(n / max(1, total) * 100, 1)} %)."
                )
                state = "ok" if n else "aviso"
        self.filter_panel.set_status(text)
        self._set_state(self.filter_panel.lbl_status, "estado", state)
        busy = self._is_busy()
        self.btn_count.setEnabled(not busy and rf is not None and not problem)
        self.btn_clear_filter.setEnabled(not busy and rf is not None)
        self.btn_add_condition.setEnabled(not busy and it is not None and bool(it.kinds))

    def _run_count(self) -> None:
        it = self._current_item()
        if self._is_busy() or it is None or it.active_filter is None:
            return
        self._show_status("Procesando", f"Contando las filas de {it.path.name} que cumplen el filtro...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setValue(0)
        self._stop_delim_scan()
        self._count_item = it
        worker = CountWorker(it.path, it.active_filter)
        self._detect_worker = worker
        self._detect_task = self.log.begin("Filtro de filas", it.path.name, [("count", "Búsqueda de las filas")])
        for line in filtros.describe(it.active_filter, it.kinds):
            self._detect_task.note(line, "info")
        self._detect_task.start_step("count")
        self.txt_log.refresh()
        worker.progress.connect(self._on_count_progress)
        worker.finished_count.connect(self._on_count_finished)
        self._update_action_buttons(detecting=True)
        worker.start()

    def _on_count_progress(self, frac: float, label: str) -> None:
        if self._detect_worker is None or self._detect_worker.cancel_event.is_set():
            return
        self.progress_bar.setValue(int(frac * 1000))
        self.lbl_stage.setText(f"Filtro: {label}...")
        if self._detect_task is not None:
            self._detect_task.pct = frac
            self._detect_task.start_step("count", detail=label)

    def _on_count_finished(self, rows: Optional[Any], error: Optional[Exception]) -> None:
        self._release_detect_worker()
        it, self._count_item = self._count_item, None
        task, self._detect_task = self._detect_task, None
        message = cqvd.describe_error(error) if error is not None else ""
        text = ""
        if rows is not None and it is not None:
            it.matched = rows
            text = f"{cqvd.format_number(len(rows))} de {cqvd.format_number(it.header.no_of_records)} filas"
        if isinstance(error, filtros.FilterError) and error.kind and it is not None:
            it.kinds[error.field] = error.kind  # el campo tiene otro tipo del que parecía: se ofrecen sus operadores
        if task is not None:
            if message:
                task.note(message, registro.ERROR)
            elif rows is not None:
                task.end_step("count", registro.OK, f"cumplen {text}")
        self._finish_task(task, rows is None and not message, bool(message), "Terminado sin errores")
        self.progress_bar.setValue(0)
        if self._closing:
            self.close()
            return
        self._update_action_buttons()
        self._refresh_extra_views()
        self._reset_status()
        if not self._delim_stopped:
            self._schedule_delim_scan()
        self._schedule_estimate()
        if message:
            self.lbl_header_badge.setText("Con errores")
            self.lbl_stage.setText("No se pudieron contar las filas.")
            QMessageBox.warning(self, "No se pudieron contar las filas", message)
        elif rows is None:
            self.lbl_header_badge.setText("Cancelado")
            self.lbl_stage.setText("Conteo de filas cancelado.")
        else:
            self.lbl_stage.setText(f"Cumplen el filtro {text}.")

    def _refresh_stats_view(self) -> None:
        it = self._current_item()
        stats = self._stats.get(self._scan_key(it.path)) if it is not None else None
        for btn in (self.btn_export_stats, self.btn_charts):
            btn.setEnabled(bool(stats) and not self._is_busy())
        if it is None:
            self.lbl_stats_msg.setText("Seleccioná un archivo en la tabla de la izquierda.")
        else:
            self.lbl_stats_msg.setText("Apretá Calcular para ver las estadísticas de los campos de este archivo.")
        self.lbl_stats_msg.setVisible(not stats)
        self.tbl_stats.setRowCount(len(stats or ()))
        icons = {k: type_icon(k, self.devicePixelRatioF()) for k in TYPE_NAMES} if stats else {}
        for r, s in enumerate(stats or ()):
            # El nombre va en el encabezado de fila: queda fijo al desplazarse hacia la derecha.
            name_item = QTableWidgetItem(s.name)
            name_item.setToolTip(s.name)
            name_item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self.tbl_stats.setVerticalHeaderItem(r, name_item)
            for c, (text, tip) in enumerate(_stats_cells(s)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(tip or text)
                if c == 0:  # el tipo se ve como ícono y su nombre, al pasar el mouse
                    kind = s.icon_kind
                    cell = QTableWidgetItem(icons[kind], "")
                    cell.setToolTip(TYPE_NAMES[kind])
                    cell.setData(Qt.AccessibleTextRole, TYPE_NAMES[kind])
                if 2 <= c <= 11:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 1:
                    cell.setForeground(QColor("#8A4B00"))
                self.tbl_stats.setItem(r, c, cell)
        if stats:
            self._fit_data_columns(self.tbl_stats)

    @staticmethod
    def _fit_data_columns(table: QTableWidget, limit: int = 240) -> None:
        table.resizeColumnsToContents()
        for c in range(table.columnCount()):
            table.setColumnWidth(c, min(table.columnWidth(c) + 6, limit))

    def _run_stats(self, it: Optional[QvdFileItem] = None, then: Optional[Callable[[], None]] = None) -> None:
        """Calcula las estadísticas de `it` (el seleccionado si no se indica); `then` se llama solo si salió bien."""
        it = it or self._current_item()
        if self._is_busy() or it is None:
            return
        self._after_stats = then
        self._show_status("Procesando", f"Calculando estadísticas de {it.path.name}...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setValue(0)
        # Las dos tareas leen el archivo completo: la revisión del separador se pausa y sigue después.
        self._stop_delim_scan()
        worker = StatsWorker(self._scan_key(it.path), it.path)
        self._detect_worker = worker
        self._detect_task = self.log.begin(
            "Estadísticas", it.path.name, [("count", "Conteo de valores y nulos"), ("fields", "Análisis de los campos")]
        )
        self._detect_task.start_step("count")
        self.txt_log.refresh()
        worker.progress.connect(self._on_stats_progress)
        worker.finished_stats.connect(self._on_stats_finished)
        self._update_action_buttons(detecting=True)
        worker.start()

    def _on_stats_progress(self, frac: float, label: str) -> None:
        if self._detect_worker is None or self._detect_worker.cancel_event.is_set():
            return
        self.progress_bar.setValue(int(frac * 1000))
        self.lbl_stage.setText(f"Estadísticas: {label}...")
        if self._detect_task is not None:
            self._detect_task.pct = frac
            if label.startswith("Analizando "):
                self._detect_task.start_step("fields", detail=label[len("Analizando "):])

    def _on_stats_finished(self, key: str, stats: Optional[list["analisis.FieldStats"]], error: str) -> None:
        self._release_detect_worker()
        task, self._detect_task = self._detect_task, None
        then, self._after_stats = self._after_stats, None
        if task is not None:
            if error:
                task.note(error, registro.ERROR)
            elif stats is not None:
                task.end_step("fields", registro.OK, _plural("{n} campo(s)", len(stats)))
        self._finish_task(task, stats is None and not error, bool(error), "Terminado sin errores")
        self.progress_bar.setValue(0)
        if self._closing:
            self.close()
            return
        if stats is not None:
            self._stats[key] = stats
        self._update_action_buttons()
        self._refresh_extra_views()
        self._filter_fields_table()
        self._reset_status()
        if not self._delim_stopped:
            self._schedule_delim_scan()
        if self._estimated is None:
            self._schedule_estimate()
        if error:
            self.lbl_header_badge.setText("Con errores")
            self.lbl_stage.setText("No se pudieron calcular las estadísticas.")
            QMessageBox.warning(self, "No se pudieron calcular las estadísticas", error)
        elif stats is None:
            self.lbl_header_badge.setText("Cancelado")
            self.lbl_stage.setText("Cálculo de estadísticas cancelado.")
        else:
            self.lbl_stage.setText(_plural("Estadísticas listas: {n} campo(s).", len(stats)))
            if then is not None:
                then()

    def _export_stats(self) -> None:
        it = self._current_item()
        stats = self._stats.get(self._scan_key(it.path)) if it is not None else None
        if not stats:
            return
        out_path, chosen = QFileDialog.getSaveFileName(
            self,
            "Exportar estadísticas",
            f"{it.path.stem}_estadisticas.csv",
            "CSV para Excel (*.csv);;Página HTML (*.html)",
        )
        if not out_path:
            return
        out = Path(out_path)
        if "html" in chosen.lower() and out.suffix.lower() not in (".html", ".htm"):
            out = out.with_suffix(".html")
            if out.exists() and QMessageBox.question(
                self, "Reemplazar archivo", f"Ya existe {out.name}. ¿Querés reemplazarlo?"
            ) != QMessageBox.Yes:
                return
        try:
            if out.suffix.lower() in (".html", ".htm"):
                analisis.export_stats_html(stats, out, it.path.name)
            else:
                analisis.export_stats_csv(stats, out)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "No se pudo exportar",
                f"No se pudo guardar:\n{out}\n\n"
                "Si el archivo está abierto en otro programa (por ejemplo, Excel), cerralo y volvé a intentar.\n\n"
                f"Detalle: {exc.strerror or exc}",
            )
            return
        QMessageBox.information(self, "Exportado", f"Estadísticas guardadas en:\n{out}")

    def _refresh_preview_view(self) -> None:
        it = self._current_item()
        data = self._previews.get(self._preview_key(it)) if it is not None else None
        if isinstance(data, analisis.Preview):
            self._fill_preview(it, data)
            return
        self._shown_preview = None
        self.tbl_preview.setRowCount(0)
        self.tbl_preview.setColumnCount(0)
        self.lbl_preview_msg.setVisible(True)
        if it is None:
            self.lbl_preview_msg.setText("Seleccioná un archivo en la tabla de la izquierda.")
        elif isinstance(data, str):
            self.lbl_preview_msg.setText(f"No se pudo leer la vista previa: {data}")
        elif it.active_filter is not None and it.matched is None:
            self.lbl_preview_msg.setText(
                "Este archivo tiene un filtro. Andá a Filtrar y apretá Contar filas para ver las primeras que cumplen."
            )
        else:
            self.lbl_preview_msg.setText("Leyendo las primeras filas…")
            self._start_preview(it)

    def _preview_key(self, it: QvdFileItem) -> str:
        rf = it.active_filter
        return self._scan_key(it.path) + (f"|{rf!r}" if rf is not None else "")

    def _start_preview(self, it: QvdFileItem) -> None:
        if self._preview_worker is not None:
            return  # al terminar, se vuelve a mirar qué archivo está seleccionado
        key, path = self._preview_key(it), it.path
        rows = it.matched[: analisis.PREVIEW_ROWS] if it.active_filter is not None else None
        worker = QuickWorker(key, lambda ev: analisis.preview_rows(path, cancel_event=ev, row_numbers=rows))
        worker.finished_task.connect(self._on_preview_ready)
        self._preview_worker = worker
        worker.start()

    def _on_preview_ready(self, key: str, result: Optional["analisis.Preview"], error: str) -> None:
        worker, self._preview_worker = self._preview_worker, None
        if worker is not None:
            worker.wait()
        if result is None and not error:
            return
        self._previews[key] = result if result is not None else error
        if error:
            self._log_message("Vista previa", error, registro.ERROR)
        self._refresh_extra_views()
        self._filter_fields_table()

    def _fill_preview(self, it: QvdFileItem, data: "analisis.Preview") -> None:
        columns: list[tuple[str, list[Any]]] = []
        types = []
        for name, values, kind in zip(data.names, data.columns, data.types):
            if name not in it.excluded:
                types.append(kind)
                columns.append((name, values))
            if name in it.clean_cols:
                types.append("string")
                columns.append((f"{name}_LIMPIO", [cqvd.clean_html_text(v) for v in values]))
        self.lbl_preview_msg.setVisible(data.rows == 0)
        self.lbl_preview_msg.setText(
            "Ninguna fila cumple el filtro." if it.active_filter is not None else "El archivo no tiene filas."
        )
        names = [name for name, _values in columns]
        if self._shown_preview is not None and self._shown_preview[0] is data and self._shown_preview[1] == names:
            return  # se llama cada vez que algo cambia en la ventana: no hay que perder el orden elegido
        self._shown_preview = (data, names)
        self._fill_data_table(self.tbl_preview, columns)
        self.tbl_preview.show_types(
            types, [values for _name, values in columns], "Ordena solo las filas que se ven. No cambia la conversión."
        )

    def _fill_data_table(self, table: QTableWidget, columns: list[tuple[str, list[Any]]]) -> None:
        """Muestra filas de datos; cada columna es (nombre, valores)."""
        table.setColumnCount(len(columns))
        table.setRowCount(len(columns[0][1]) if columns else 0)
        table.setHorizontalHeaderLabels([name for name, _values in columns])
        null_font = QFont("Segoe UI", 9)
        null_font.setItalic(True)
        for c, (name, values) in enumerate(columns):
            numeric = any(isinstance(v, (int, float)) for v in values)
            side = Qt.AlignRight if numeric else Qt.AlignLeft
            table.horizontalHeaderItem(c).setTextAlignment(side | Qt.AlignVCenter)
            table.horizontalHeaderItem(c).setToolTip(name)
            for r, v in enumerate(values):
                if v is None:
                    cell = QTableWidgetItem("nulo")
                    cell.setFont(null_font)
                    cell.setForeground(QColor("#87918C"))
                else:
                    text = analisis.format_value(v, thousands=False)
                    cell = QTableWidgetItem(_one_line(text, 200))
                    if isinstance(v, str) and (len(text) > 25 or "\n" in text):
                        cell.setToolTip(_plain_tooltip(text, 1500))
                cell.setTextAlignment(side | Qt.AlignVCenter)
                table.setItem(r, c, cell)
        self._fit_data_columns(table)

    # ------------------------------------------------------------------
    # Consultas SQL sobre los archivos de la lista
    # ------------------------------------------------------------------

    def _refresh_query_tables(self) -> None:
        if self.tabs.currentWidget() is not self.query_panel or self._is_busy():
            return
        if [t.header for t in self.query_panel.tables] != [it.header for it in self.items]:
            try:
                self.query_panel.set_tables(consultas.make_tables([it.header for it in self.items]))
            except (OSError, ValueError) as exc:  # el archivo se movió o se dañó después de agregarlo
                self.query_panel.set_tables([])
                self.query_panel.show_message(cqvd.describe_error(exc), "error")
            self._query_status = None

    def _start_query(self, kind: str, title: str, sql: str, func: Callable[..., Any]) -> None:
        if self._is_busy() or not self.items:
            return
        paths = [it.path for it in self.items]
        self._query_kind = kind
        self._query_status = None
        self._show_status("Procesando", f"{title}...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setRange(0, 0)  # no se puede saber cuánto falta
        self.query_panel.show_message(f"{title}…")
        if kind == "ver":
            self._fill_data_table(self.query_panel.results, [])  # que no quede a la vista el resultado anterior
        self._stop_delim_scan()
        # Las cabeceras se leen de nuevo: el archivo pudo cambiar desde que se agregó.
        worker = QueryWorker(lambda cancel, report: func(consultas.make_tables(paths), cancel, report))
        self._detect_worker = worker
        self._detect_task = self.log.begin("Consulta SQL", title, [("query", title)])
        if sql.strip():
            self._detect_task.note(sql.strip(), "info", without_values="(texto de la consulta oculto)")
        self._detect_task.start_step("query")
        self.txt_log.refresh()
        worker.progress.connect(self._on_query_progress)
        worker.finished_task.connect(self._on_query_finished)
        self._update_action_buttons(detecting=True)
        worker.start()

    def _run_query(self, sql: str) -> None:
        self._start_query(
            "ver", "Ejecutando la consulta", sql,
            lambda tables, cancel, report: consultas.preview(tables, sql, cancel=cancel, progress=report),
        )

    def _export_query(self, sql: str, path: Path) -> None:
        opts = {}
        if consultas.output_kind(path)[0] == "csv":
            try:
                sep = self._resolve_selected_csv_sep()
            except ValueError as exc:
                QMessageBox.warning(self, "Separador CSV inválido", str(exc))
                return
            opts = {"csv_sep": sep, "csv_quoting": self.cmb_csv_quoting.currentData() or "needed"}
        self._start_query(
            "exportar", f"Exportando a {path.name}", sql,
            lambda tables, cancel, report: consultas.export(tables, sql, path, cancel, report, **opts),
        )

    def _export_database(self, path: Path) -> None:
        self._start_query(
            "base", f"Exportando a {path.name}", "",
            lambda tables, cancel, report: consultas.export_database(tables, path, cancel, report),
        )

    def _on_query_progress(self, text: str) -> None:
        if self._detect_worker is None or self._detect_worker.cancel_event.is_set():
            return
        self.lbl_stage.setText(text)
        if self._detect_task is not None:
            self._detect_task.start_step("query", detail=text)

    def _on_query_finished(self, result: Any, error: str, cancelled: bool) -> None:
        self._release_detect_worker()
        kind, self._query_kind = self._query_kind, ""
        task, self._detect_task = self._detect_task, None
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        num = cqvd.format_number
        path = None
        if cancelled:
            text, state, badge = "Consulta cancelada.", "", "Cancelado"
        elif error:
            text, state, badge = error, "error", "Con errores"
        else:
            secs = registro.format_secs(result.seconds)
            state, badge = ("aviso", "Con avisos") if result.notices else ("ok", "Completado")
            if kind == "ver":
                rows = len(result.rows)
                text = (
                    f"Primeras {num(rows)} filas, en {secs}. Para tener todas, usá Exportar." if result.more
                    else _plural("{n} fila(s)", rows) + f", en {secs}."
                )
            else:
                path = result.path
                text = f"{path.name}: {num(result.rows)} filas, {cqvd._format_size(result.size)}, en {secs}."
            text = "\n".join([text, *result.notices])
        if task is not None:
            if error:
                task.note(error, registro.ERROR)
            elif not cancelled:
                task.end_step("query", registro.OK, text.split("\n")[0])
                for notice in result.notices:
                    task.note(notice)
        self._finish_task(task, cancelled, bool(error), "Terminado sin errores")
        if self._closing:
            self.close()
            return
        if kind == "ver" and result is not None:
            columns = [list(v) for v in zip(*result.rows)] or [[] for _ in result.names]
            self._fill_data_table(self.query_panel.results, list(zip(result.names, columns)))
            self.query_panel.show_result(result.types, columns, result.more)
            self._fit_data_columns(self.query_panel.results)
        self.query_panel.show_message(text, state, path)
        closing = "Consulta cancelada." if cancelled else "La consulta no se pudo completar." if error else "Consulta terminada."
        self._query_status = {"badge": badge, "text": closing, "state": state if state == "error" else ""}
        self._update_action_buttons()
        self._refresh_extra_views()
        self._reset_status()
        if not self._delim_stopped:
            self._schedule_delim_scan()
        self._schedule_estimate()

    # ------------------------------------------------------------------
    # Tamaño estimado de la salida y espacio libre
    # ------------------------------------------------------------------

    def _output_settings(self) -> dict[str, Any]:
        """Opciones que cambian el tamaño de la salida."""
        try:
            sep = self._resolve_selected_csv_sep() if self._is_csv() else ";"
        except ValueError:
            sep = ";"
        return {
            "output_format": self.cmb_format.currentData() or "parquet",
            "compression": self.cmb_compression.currentText(),
            "csv_sep": sep,
            "csv_compression": self.cmb_csv_compression.currentData() or "none",
            "csv_quoting": self.cmb_csv_quoting.currentData() or "needed",
        }

    def _output_folders(self) -> list[Path]:
        raw = self.txt_out_dir.text().strip().strip('"')
        return [Path(raw) if raw else it.path.parent for it in self.items if it.included]

    def _schedule_estimate(self) -> None:
        self._estimate_seq += 1
        self._estimated = None
        if self._estimate_worker is not None:
            self._estimate_worker.cancel_event.set()
        self._show_estimate()
        if any(it.included for it in self.items):
            self._estimate_timer.start()
        else:
            self._estimate_timer.stop()

    def _start_estimate(self) -> None:
        if self._estimate_worker is not None:
            self._estimate_timer.start()  # el anterior ya está cancelado: se espera a que termine
            return
        if self._is_busy() or self._closing:
            return
        settings = self._output_settings()
        included = [it for it in self.items if it.included]
        targets = [
            (it.path, it.ordered_clean_cols, d, it.export_cols, it.matched if it.active_filter is not None else None,
             dict(it.duals))
            for it, d in zip(included, self._output_folders())
        ]
        if not targets:
            return

        def task(ev: threading.Event) -> Optional[list[tuple[int, Optional[tuple[str, int]]]]]:
            # El espacio libre también se consulta aquí: una carpeta de red caída trabaría la ventana.
            sizes = []
            for path, clean, folder, export, rows, duals in targets:
                size = analisis.estimate_output_size(
                    path, clean_cols=clean, cancel_event=ev, export_cols=export, row_numbers=rows, dual_modes=duals,
                    **settings,
                )
                if size is None:
                    return None
                sizes.append((size, analisis.free_space(folder)))
            return sizes

        self._estimate_worker = QuickWorker(self._estimate_seq, task)
        self._estimate_worker.finished_task.connect(self._on_estimate_ready)
        self._estimate_worker.start()

    def _on_estimate_ready(self, seq: int, sizes: Optional[list], error: str) -> None:
        worker, self._estimate_worker = self._estimate_worker, None
        if worker is not None:
            worker.wait()
        if seq != self._estimate_seq or self._closing:
            return
        self._estimated = sizes
        if error:
            self._log_message("Tamaño estimado", error)
        self._show_estimate(failed=bool(error))

    def _space_check(self) -> list[tuple[str, int, int]]:
        """Por unidad de destino: nombre, bytes estimados y bytes libres."""
        drives: dict[str, list[int]] = {}
        for size, info in self._estimated or ():
            if info is not None:
                drives.setdefault(info[0], [0, info[1]])[0] += size
        return [(name, need, free) for name, (need, free) in drives.items()]

    def _show_estimate(self, failed: bool = False) -> None:
        state = ""
        if not any(it.included for it in self.items):
            text = ""
        elif self._estimated is None:
            text = "No se pudo estimar el tamaño de la salida." if failed else "Estimando el tamaño de la salida…"
        else:
            text = f"Salida estimada: unos {cqvd._format_size(sum(size for size, _free in self._estimated))}"
            if any(it.included and it.active_filter is not None and it.matched is None for it in self.items):
                text += " sin descontar el filtro"
            for name, need, free in self._space_check():
                text += f" · Libres en {name} {cqvd._format_size(free)}"
                if need > free:
                    state = "aviso"
            if state:
                text += " · Puede no alcanzar el espacio."
        self.lbl_estimate.setText(text)
        self._set_state(self.lbl_estimate, "estado", state)

    def _confirm_space(self) -> bool:
        """Pregunta antes de convertir si la salida estimada no entra en el disco."""
        short = [(name, need, free) for name, need, free in self._space_check() if need > free]
        if not short:
            return True
        detail = "\n".join(
            f"• {name}: harían falta unos {cqvd._format_size(need)} y hay {cqvd._format_size(free)} libres."
            for name, need, free in short
        )
        answer = QMessageBox.question(
            self,
            "Puede faltar espacio",
            f"La salida estimada no entra en el disco:\n\n{detail}\n\n"
            "La estimación es aproximada. ¿Querés convertir igual?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    # ------------------------------------------------------------------
    # Autodetección en segundo plano
    # ------------------------------------------------------------------

    def _run_autodetect(self) -> None:
        if self._is_busy():
            return
        targets = [it.path for it in self.items if it.included]
        if not targets:
            QMessageBox.information(self, "Sin archivos", "Incluí al menos un archivo QVD primero.")
            return

        self._show_status("Procesando", "Analizando muestras de símbolos para detectar HTML...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setRange(0, 0)  # sin porcentaje: no se sabe cuánto falta
        self._detect_worker = AutoDetectWorker(targets)
        self._detect_worker.progress_msg.connect(lambda text: self.lbl_stage.setText(text))
        self._detect_worker.finished_detect.connect(self._on_autodetect_finished)
        self._detect_worker.file_started.connect(self._on_detect_file_started)
        self._detect_worker.file_done.connect(self._on_detect_file_done)
        self._detect_task = self.log.begin(
            "Detección de HTML", _plural("{n} archivo(s)", len(targets)), [(str(i), p.name) for i, p in enumerate(targets)]
        )
        self.txt_log.refresh()
        self._update_action_buttons(detecting=True)
        self._detect_worker.start()

    def _on_detect_file_started(self, idx: int) -> None:
        if self._detect_task is not None:
            self._detect_task.start_step(str(idx))
            self._detect_task.pct = idx / max(1, len(self._detect_task.steps))

    def _on_detect_file_done(self, idx: int, cols: Optional[list[str]], error: str) -> None:
        task = self._detect_task
        if task is None:
            return
        if error:
            task.end_step(str(idx), registro.ERROR)
            task.note(f"{task.steps[idx].label}: {error}", registro.ERROR)
        else:
            found = f"{_plural('{n} columna(s)', len(cols))}: {', '.join(cols)}" if cols else "sin HTML"
            task.end_step(str(idx), registro.OK, found)

    def _finish_task(self, task: Optional["registro.Task"], cancelled: bool, failed: bool, ok_text: str) -> None:
        if task is None:
            return
        if cancelled:
            task.finish(registro.CANCELLED, "Cancelado")
        elif failed:
            task.finish(registro.ERROR, "Terminó con error")
        else:
            task.finish(registro.OK, ok_text)
        self.txt_log.refresh()

    def _on_autodetect_finished(self, detected_map: dict[str, list[str]], errors: list[str]) -> None:
        # Cancelar descarta todo lo detectado; si terminó, se suma a lo que ya estaba marcado.
        cancelled = self._detect_worker is not None and self._detect_worker.cancel_event.is_set()
        added = 0
        if not cancelled:
            for it in self.items:
                new_cols = set(detected_map.get(os.path.normcase(os.path.abspath(it.path)), ())) - it.clean_cols
                it.clean_cols |= new_cols
                added += len(new_cols)

        self._release_detect_worker()
        self._finish_task(self._detect_task, cancelled, bool(errors), "Terminado sin errores")
        self._detect_task = None
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        if self._closing:
            self.close()
            return
        self._refresh_files_table()
        row = self.tbl_files.currentRow()
        if 0 <= row < len(self.items):
            self._refresh_fields_table(self.items[row])
        self._update_action_buttons()
        self._schedule_estimate()

        self._reset_status()
        if cancelled:
            self.lbl_header_badge.setText("Cancelado")
            self.lbl_stage.setText("Autodetección cancelada. La selección no cambió.")
            return
        total_detected = sum(len(v) for v in detected_map.values())
        if total_detected == 0:
            self.lbl_stage.setText("Autodetección finalizada: no se encontraron columnas con HTML.")
        else:
            self.lbl_stage.setText(
                _plural("Autodetección finalizada: {n} columna(s) con HTML", total_detected)
                + _plural(", {n} nueva(s) marcada(s).", added)
            )
        if errors:
            QMessageBox.warning(self, "Avisos durante autodetección", "\n".join(errors[:8]))

    # ------------------------------------------------------------------
    # Revisión del separador CSV contra los textos
    # ------------------------------------------------------------------

    @staticmethod
    def _scan_key(path: Path) -> str:
        """Identifica el archivo y su versión: si cambia el tamaño o la fecha, se vuelve a revisar."""
        try:
            st = os.stat(path)
            stamp = f"{st.st_size}|{st.st_mtime_ns}"
        except OSError:
            stamp = "?"
        return f"{os.path.normcase(os.path.abspath(path))}|{stamp}"

    def _is_csv(self) -> bool:
        return (self.cmb_format.currentData() or "parquet") == "csv"

    def _delim_targets(self) -> list[tuple[str, Path]]:
        return [(self._scan_key(it.path), it.path) for it in self.items if it.included]

    def _schedule_delim_scan(self) -> None:
        """Pide una revisión en breve: así varios cambios seguidos (agregar, marcar) disparan una sola."""
        self._delim_stopped = False
        self._delim_timer.start()
        self._update_delim_check()

    def _start_delim_scan(self) -> None:
        if (
            self._closing
            or self._delim_stopped
            or (self._worker is not None and self._worker.isRunning())
            or isinstance(self._detect_worker, (StatsWorker, CountWorker, QualityWorker))
        ):
            self._update_delim_check()
            return
        targets = self._delim_targets() if self._is_csv() else []
        worker = self._scan_worker
        if worker is not None and worker.isRunning():
            # Sigue si el archivo que revisa todavía hace falta; al terminar se revisa lo que falte.
            if worker.current_key not in {k for k, _p in targets}:
                worker.cancel_event.set()
            self._delim_rescan = True
            return
        missing = [(k, p) for k, p in targets if k not in self._delim_scans]
        if missing:
            self._delim_progress = (1, len(missing), missing[0][1].name, 0.0)
            self._delim_errors = []
            self._scan_worker = DelimiterScanWorker(missing)
            self._scan_worker.file_progress.connect(self._on_delim_progress)
            self._scan_worker.file_scanned.connect(self._on_delim_scanned)
            self._scan_worker.finished_scan.connect(self._on_delim_finished)
            self._scan_task = self.log.begin(
                "Revisión del separador CSV", _plural("{n} archivo(s)", len(missing)), [(k, p.name) for k, p in missing]
            )
            self.txt_log.refresh()
            self._scan_worker.start()
        self._update_delim_check()

    def _stop_delim_scan(self, by_user: bool = False) -> None:
        if by_user:
            self._delim_stopped = True
        self._delim_timer.stop()
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._scan_worker.cancel_event.set()
        self._update_delim_check()

    def _toggle_delim_scan(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self._stop_delim_scan(by_user=True)
        else:
            self._delim_stopped = False
            self._start_delim_scan()

    def _on_delim_progress(self, idx: int, total: int, name: str, frac: float) -> None:
        self._delim_progress = (idx, total, name, frac)
        if self._scan_task is not None and idx <= len(self._scan_task.steps):
            self._scan_task.start_step(self._scan_task.steps[idx - 1].key)
            self._scan_task.pct = (idx - 1 + frac) / max(1, total)
        self._update_delim_check()

    def _on_delim_scanned(self, key: str, scan: Optional[cqvd.DelimiterScan]) -> None:
        self._delim_scans[key] = scan
        if self._scan_task is not None:
            if scan is None:
                self._scan_task.end_step(key, registro.ERROR)
            else:
                self._scan_task.end_step(key, registro.OK, self._describe_scan(scan))

    def _describe_scan(self, scan: cqvd.DelimiterScan) -> str:
        try:
            sep = cqvd.normalize_csv_delimiter(self._resolve_selected_csv_sep())
        except ValueError:
            return ""
        shown = "TAB" if sep == "\t" else sep
        if scan.is_clean(sep):
            return f"«{shown}» no aparece en los textos"
        places = sorted({*scan.hits.get(sep, {}), *scan.header_hits.get(sep, [])})
        return f"«{shown}» aparece en {', '.join(places[:3])}" + ("…" if len(places) > 3 else "")

    def _on_delim_finished(self, errors: list[str]) -> None:
        worker, self._scan_worker = self._scan_worker, None
        task, self._scan_task = self._scan_task, None
        for text in errors if task is not None else ():
            task.note(text, registro.ERROR)
        self._finish_task(
            task, worker is not None and worker.cancel_event.is_set(), bool(errors), "Terminado sin errores"
        )
        if worker is not None:
            worker.wait()
        self._delim_progress = None
        self._delim_errors = errors
        if self._closing:
            self.close()
            return
        if self._delim_rescan:
            self._delim_rescan = False
            self._start_delim_scan()
            return
        self._update_delim_check()

    def _delim_state(self) -> tuple[str, list[cqvd.DelimiterScan], list[str]]:
        """('vacio' | 'pendiente' | 'listo', revisiones disponibles, archivos que no se pudieron revisar)."""
        targets = self._delim_targets()
        if not targets:
            return "vacio", [], []
        scans: list[cqvd.DelimiterScan] = []
        failed: list[str] = []
        pending = False
        for (key, path), it in zip(targets, [it for it in self.items if it.included]):
            if key not in self._delim_scans:
                pending = True
            elif self._delim_scans[key] is None:
                failed.append(path.name)
            else:
                scan, skip = self._delim_scans[key], it.excluded - it.clean_cols
                if skip:  # lo que no se exporta no puede romper el CSV
                    scan = dataclasses.replace(
                        scan,
                        hits={s: {c: n for c, n in cols.items() if c not in skip} for s, cols in scan.hits.items()},
                        header_hits={s: [c for c in cols if c not in skip] for s, cols in scan.header_hits.items()},
                        newline_hits={c: n for c, n in scan.newline_hits.items() if c not in skip},
                    )
                scans.append(scan)
        return ("pendiente" if pending else "listo"), scans, failed

    def _update_delim_check(self) -> None:
        """Muestra bajo las opciones CSV si el separador elegido aparece dentro de los textos."""
        if not hasattr(self, "lbl_sep_check"):
            return
        state, scans, failed = self._delim_state()
        try:
            sep = self._resolve_selected_csv_sep()
        except ValueError:
            sep = None
        self.w_csv_check.setVisible(self._is_csv() and state != "vacio" and sep is not None)
        scanning = self._scan_worker is not None and self._scan_worker.isRunning()
        self._suggested_sep = None
        text, look = "", ""
        if state == "pendiente":
            if scanning and self._delim_progress is not None:
                idx, total, name, frac = self._delim_progress
                which = f"{name} ({idx} de {total})" if total > 1 else name
                text = f"Revisando si el separador aparece dentro de los textos… {which} · {frac:.0%}"
            elif self._delim_stopped:
                text = "Revisión detenida: no se sabe si el separador aparece dentro de los textos."
            else:
                text = "Revisando si el separador aparece dentro de los textos…"
        elif sep is not None:
            text, look, self._suggested_sep = describe_delimiter_check(sep, scans) if scans else ("", "ok", None)
            if failed:
                text = (text + "\n" if text else "") + "No se pudo revisar: " + ", ".join(failed) + "."
                look = "aviso"
        self.lbl_sep_check.setText(text)
        self._set_state(self.lbl_sep_check, "estado", look)
        self.btn_use_sep.setVisible(self._suggested_sep is not None and not scanning)
        if self._suggested_sep is not None:
            self.btn_use_sep.setText(f"Usar {_sep_label(self._suggested_sep)}")
        self.btn_scan_ctl.setVisible(scanning or (state == "pendiente" and self._delim_stopped))
        self.btn_scan_ctl.setText("Detener revisión" if scanning else "Revisar")

    def _select_csv_sep(self, sep: str) -> None:
        idx = self.cmb_csv_sep.findData("TAB" if sep == "\t" else sep)
        if idx >= 0:
            self.cmb_csv_sep.setCurrentIndex(idx)
        else:
            self.cmb_csv_sep.setCurrentIndex(self.cmb_csv_sep.findData("__custom__"))
            self.txt_csv_sep_custom.setText(sep)
        self._validate_csv_sep()

    def _apply_suggested_sep(self) -> None:
        if self._suggested_sep is not None:
            self._select_csv_sep(self._suggested_sep)

    def _ask_delimiter_conflict(self, text: str, info: str, suggestion: Optional[str]) -> str:
        """Pregunta antes de convertir: 'use' (usar `suggestion`), 'continue' o 'cancel'."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Separador CSV")
        box.setText(text)
        box.setInformativeText(info)
        btn_use = box.addButton(f"Usar {_sep_label(suggestion)}", QMessageBox.AcceptRole) if suggestion else None
        btn_go = box.addButton("Convertir igual", QMessageBox.DestructiveRole)
        btn_cancel = box.addButton("Cancelar", QMessageBox.RejectRole)
        box.setDefaultButton(btn_use or btn_cancel)
        box.setEscapeButton(btn_cancel)
        box.exec_()
        clicked = box.clickedButton()
        if btn_use is not None and clicked is btn_use:
            return "use"
        return "continue" if clicked is btn_go else "cancel"

    def _confirm_delimiter(self, sep: str) -> Optional[str]:
        """Separador con el que convertir, o None si la persona canceló."""
        state, scans, _failed = self._delim_state()
        if state == "pendiente":
            choice = self._ask_delimiter_conflict(
                "Todavía no terminó la revisión del separador.",
                f"No se sabe si {_sep_label(sep)} aparece dentro de los textos. ¿Convertir igual?",
                None,
            )
            return sep if choice == "continue" else None
        if not scans or all(s.is_clean(sep) for s in scans):
            return sep
        text, _look, suggestion = describe_delimiter_check(sep, scans)
        # La primera línea dice dónde aparece; sin el símbolo de aviso queda como título de la pregunta.
        first, *rest = text.split("\n")
        choice = self._ask_delimiter_conflict(first.removeprefix("⚠ "), "\n\n".join(rest), suggestion)
        if choice == "cancel":
            return None
        if choice == "use" and suggestion is not None:
            self._select_csv_sep(suggestion)
            return suggestion
        return sep

    # ------------------------------------------------------------------
    # Ejecución de lote, progreso en tiempo real y cancelación
    # ------------------------------------------------------------------

    def _is_busy(self) -> bool:
        return (self._worker is not None and self._worker.isRunning()) or (
            self._detect_worker is not None and self._detect_worker.isRunning()
        )

    def _update_action_buttons(self, detecting: bool = False) -> None:
        running_batch = self._worker is not None and self._worker.isRunning()
        busy = running_batch or detecting
        has_included = any(it.included for it in self.items)

        self.btn_convert.setEnabled(not busy and has_included)
        self.btn_inspect.setEnabled(not busy and has_included)
        self.btn_autodetect.setEnabled(not busy and has_included)
        self.btn_cancel.setEnabled(busy)
        self.query_panel.set_busy(busy)
        self._update_bottom_bar(busy)
        for w_ctrl in (
            self.btn_add_files,
            self.btn_add_folder,
            self.btn_remove_file,
            self.btn_clear_files,
            self.btn_out_dir,
            self.btn_out_clear,
            self.cmb_format,
            self.cmb_compression,
            self.cmb_csv_sep,
            self.txt_csv_sep_custom,
            self.cmb_csv_compression,
            self.cmb_csv_quoting,
            self.btn_update,
            self.update_notice,
            self.btn_use_sep,
            self.btn_scan_ctl,
            self.chk_recursive,
            self.btn_more,
            self.filter_panel,
            self.btn_calc_stats,
            *self.view_buttons,
            self.tbl_files,
            self.tbl_fields,
            self.txt_out_dir,
            self.chk_skip_existing,
            self.chk_verify,
            self.chk_verify_full,
            self.chk_profile,
            self.chk_save_report,
            self.chk_only_changed,
            self.chk_receipt,
            self.btn_recipes,
        ):
            w_ctrl.setEnabled(not busy)
        self.chk_verify_full.setEnabled(not busy and self.chk_verify.isChecked())
        self.btn_rename.setEnabled(not busy and self.tbl_fields.currentRow() >= 0)
        it = self._current_item()
        self.btn_calc_stats.setEnabled(not busy and it is not None)
        self.btn_compare.setEnabled(not busy and it is not None)
        self._show_filter_status()
        self._show_quality_status(busy)
        if busy:
            for btn in (self.btn_count, self.btn_clear_filter, self.btn_add_condition):
                btn.setEnabled(False)
        for btn in (self.btn_export_stats, self.btn_charts):
            btn.setEnabled(not busy and it is not None and bool(self._stats.get(self._scan_key(it.path))))

    def _release_worker(self) -> None:
        """Suelta el hilo de conversión recién cuando `run()` terminó por completo."""
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.wait()

    def _release_detect_worker(self) -> None:
        worker, self._detect_worker = self._detect_worker, None
        if worker is not None:
            worker.wait()

    def _confirm_close(self) -> bool:
        answer = QMessageBox.question(
            self,
            "Hay un proceso en curso",
            "¿Querés cancelarlo y salir?\n\nLas salidas del archivo en curso no se guardarán.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def _stop_quick_workers(self) -> None:
        """Vista previa y estimación solo leen y terminan enseguida: al salir se cancelan y se las espera."""
        self._estimate_timer.stop()
        for worker in (self._preview_worker, self._estimate_worker):
            if worker is not None:
                worker.cancel_event.set()
                worker.wait()

    def closeEvent(self, event) -> None:
        if not self._is_busy():
            self._save_settings()
            self._stop_quick_workers()
            if self._scan_worker is not None and self._scan_worker.isRunning():
                # La revisión no guarda nada: se detiene y la ventana se cierra cuando el hilo termina.
                self._closing = True
                self._scan_worker.cancel_event.set()
                event.ignore()
                return
            event.accept()
            return
        if not self._closing:
            confirmed = self._confirm_close()
            # El proceso pudo terminar mientras la pregunta estaba abierta.
            if not self._is_busy():
                if confirmed:
                    self._save_settings()
                event.setAccepted(confirmed)
                return
            if confirmed:
                self._closing = True
                for worker in (self._worker, self._detect_worker, self._scan_worker):
                    if worker is not None:
                        worker.cancel_event.set()
                self.btn_cancel.setEnabled(False)
                self.lbl_header_badge.setText("Cerrando…")
                self.lbl_stage.setText("Cancelando y limpiando temporales antes de salir...")
        event.ignore()

    def _ask_existing_outputs(self, paths: list[Path]) -> str:
        """Pregunta qué hacer con salidas que ya existen: 'replace', 'skip' o 'cancel'."""
        names = "\n".join(f"• {p.name}" for p in paths[:8])
        if len(paths) > 8:
            names += f"\n… y {len(paths) - 8} más"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Salidas existentes")
        box.setText(
            "Ya existe 1 archivo de salida." if len(paths) == 1 else f"Ya existen {len(paths)} archivos de salida."
        )
        box.setInformativeText(f"{names}\n\n¿Qué querés hacer?")
        btn_replace = box.addButton("Reemplazar", QMessageBox.DestructiveRole)
        btn_skip = box.addButton("Omitir existentes", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("Cancelar", QMessageBox.RejectRole)
        box.setDefaultButton(btn_skip)
        box.setEscapeButton(btn_cancel)
        box.exec_()
        clicked = box.clickedButton()
        if clicked is btn_replace:
            return "replace"
        return "skip" if clicked is btn_skip else "cancel"

    def start_batch(self, inspect_only: bool) -> None:
        if self._is_busy():
            return
        included = [it for it in self.items if it.included]
        if not included:
            QMessageBox.information(self, "Sin archivos", "Marcá al menos un archivo .qvd para procesar.")
            return
        for it in included if not inspect_only else ():
            problem = it.selection_problem()
            if problem:
                self.tabs.setCurrentWidget(self.tab_setup)
                self.tbl_files.selectRow(self.items.index(it))
                self._set_fields_view(0 if "«Exportar»" in problem else FILTER_VIEW)
                QMessageBox.warning(self, "Falta corregir la selección", f"{it.path.name}: {problem}")
                return

        output_format = self.cmb_format.currentData() or "parquet"
        csv_sep = ";"
        try:
            # El separador solo importa al escribir CSV.
            if output_format == "csv" and not inspect_only:
                csv_sep = self._resolve_selected_csv_sep()
        except ValueError as exc:
            QMessageBox.warning(self, "Separador CSV inválido", str(exc))
            return
        if output_format == "csv" and not inspect_only:
            confirmed = self._confirm_delimiter(csv_sep)
            if confirmed is None:
                return
            csv_sep = confirmed
        if not inspect_only and not self._confirm_space():
            return

        raw_out = self.txt_out_dir.text().strip().strip('"')
        out_dir = Path(raw_out) if raw_out else None
        csv_compression = self.cmb_csv_compression.currentData() or "none"
        stems = cqvd.assign_output_stems(
            [it.path for it in included], out_dir, [it.is_partial and not inspect_only for it in included]
        )
        tasks = [
            {
                "path": it.path,
                "clean_cols": it.ordered_clean_cols,
                "output_stem": stem,
                "export_cols": it.export_cols,
                "row_filter": it.active_filter,
                "renames": dict(it.renames),
                "duals": dict(it.duals),
                "kinds": dict(it.kinds),
            }
            for it, stem in zip(included, stems)
        ]

        skip_existing = self.chk_skip_existing.isChecked()
        if not inspect_only and not skip_existing:
            outputs = [
                cqvd.resolve_output_path(
                    it.path, out_dir or it.path.parent, output_format, csv_compression, output_stem=stem
                )
                for it, stem in zip(included, stems)
            ]
            # Con «solo si cambió», se actualiza sin preguntar lo que generó este programa y tiene su constancia.
            known = self.chk_only_changed.isChecked()
            existing = [
                p for p, stem in zip(outputs, stems)
                if os.path.exists(p) and not (known and constancia.path_for(p.parent, stem).exists())
            ]
            if existing:
                choice = self._ask_existing_outputs(existing)
                if choice == "cancel":
                    return
                skip_existing = choice == "skip"

        options = {
            "output_dir": out_dir,
            "output_format": output_format,
            "compression": self.cmb_compression.currentText(),
            "csv_sep": csv_sep,
            "csv_compression": csv_compression,
            "csv_quoting": self.cmb_csv_quoting.currentData() or "needed",
            "target_chunk_mb": 128,
            "inspect_only": inspect_only,
            "skip_existing": skip_existing,
            "skip_verify": not self.chk_verify.isChecked(),
            "verify_full": self.chk_verify_full.isChecked(),
            "skip_profile": not self.chk_profile.isChecked(),
            "verify_samples": 1000,
            "save_report": self.chk_save_report.isChecked(),
            "only_changed": self.chk_only_changed.isChecked(),
            "save_receipt": self.chk_receipt.isChecked(),
        }

        # Ponderamos el progreso global por tamaño de cada QVD (evita saltos bruscos en lotes mixtos).
        raw_weights = [max(1.0, float(it.header.file_size)) for it in included]
        total_w = sum(raw_weights)
        self._current_weights = [w / total_w for w in raw_weights]
        self._current_file_pct = 0.0
        self._current_file_idx = 0
        self._current_rows_done = 0

        self._clear_results()
        self.progress_bar.setValue(0)
        self._set_state(self.progress_bar, "estado", "")
        self._show_status("Procesando", "Iniciando proceso...", metrics="Transcurrido: 00:00:00")

        self._batch_start_ts = time.perf_counter()
        self._elapsed_timer.start()

        # La revisión compite por el disco con la conversión: se pausa y se retoma al terminar el lote.
        self._stop_delim_scan()
        self._batch_no += 1
        self._worker = BatchWorker(tasks, options)
        self._worker.file_started.connect(self._on_worker_file_started)
        self._worker.file_progress.connect(self._on_worker_file_progress)
        self._worker.file_finished.connect(self._on_worker_file_finished)
        self._worker.log_line.connect(self._on_engine_line)
        self._worker.batch_finished.connect(self._on_worker_batch_finished)
        self._worker.start()
        # Después de start(): antes, isRunning() todavía es False y "Cancelar" quedaba deshabilitado.
        self._update_action_buttons()
        for it, stem in zip(included, stems):
            if stem not in (it.path.stem, it.path.stem + cqvd.PARTIAL_SUFFIX):
                self._log_message("Nombre repetido en el lote", f"{it.path} se guardará como '{stem}'.")

    def _cancel_batch(self) -> None:
        for worker, text in (
            (self._worker, "Cancelando de forma segura y limpiando temporales..."),
            (
                self._detect_worker,
                "Cancelando el cálculo de estadísticas..."
                if isinstance(self._detect_worker, StatsWorker)
                else "Cancelando el conteo de filas..."
                if isinstance(self._detect_worker, CountWorker)
                else "Cancelando la comprobación de las reglas..."
                if isinstance(self._detect_worker, QualityWorker)
                else "Cancelando la consulta..."
                if isinstance(self._detect_worker, QueryWorker)
                else "Cancelando la autodetección...",
            ),
        ):
            if worker is not None and worker.isRunning():
                worker.cancel_event.set()
                self.btn_cancel.setEnabled(False)
                self.lbl_stage.setText(text)

    def _on_worker_file_started(self, idx: int, total: int, fname: str) -> None:
        self._current_file_idx = idx
        self._current_file_pct = 0.0
        self._current_rows_done = 0
        self.lbl_stage.setText(f"[{idx + 1}/{total}] {fname} — Iniciando...")
        self._begin_file_task(idx, total, fname)

    def _on_worker_file_progress(self, idx: int, total: int, payload: dict[str, Any]) -> None:
        self._current_file_idx = idx
        self._current_file_pct = float(payload.get("pct", 0.0))
        if "rows_done" in payload:
            self._current_rows_done = int(payload["rows_done"])

        self._advance_file_task(payload)
        fname = payload.get("file", "")
        msg = payload.get("message", "")
        if not self._closing:
            self.lbl_header_badge.setText("Verificando" if payload.get("stage") == "verifying" else "Procesando")
        self.lbl_stage.setText(f"[{idx + 1}/{total}] {fname} — {msg}")

        overall = sum(self._current_weights[:idx]) + self._current_weights[idx] * self._current_file_pct
        self.progress_bar.setValue(int(round(min(1.0, max(0.0, overall)) * 1000)))
        self._refresh_metrics_label(overall)

    def _on_elapsed_tick(self) -> None:
        idx = self._current_file_idx
        if self._current_weights and 0 <= idx < len(self._current_weights):
            overall = sum(self._current_weights[:idx]) + self._current_weights[idx] * self._current_file_pct
        else:
            overall = 0.0
        self._refresh_metrics_label(overall)

    def _refresh_metrics_label(self, overall: float) -> None:
        elapsed = max(0.0, time.perf_counter() - self._batch_start_ts)
        parts = [f"Transcurrido: {_format_hms(elapsed)}"]
        if 0.02 <= overall < 0.999 and elapsed >= 1.5:
            eta = elapsed * (1.0 - overall) / overall
            parts.append(f"Restan ~{_format_hms(eta)}")
        if self._current_rows_done > 0 and elapsed >= 0.5:
            speed = self._current_rows_done / elapsed
            if speed >= 1000:
                parts.append(f"{cqvd.format_number(speed)} filas/s")
        self.lbl_metrics.setText("  ·  ".join(parts))

    def _on_worker_file_finished(self, idx: int, res: dict[str, Any]) -> None:
        self.results.append(res)
        self._finish_file_task(res)
        name = Path(res["qvd_path"]).name
        status = res.get("status", "OK")
        tag = STATUS_TEXT.get(status, STATUS_TEXT["ERROR"])[0]
        if status == "OK" and res.get("inspect_only"):
            tag = "Inspeccionado"
        elif status in ("OK", "VERIFY_FAIL"):
            tag += f" · {str(res.get('output_format', 'parquet')).upper()}"
        self.cmb_result_file.addItem(f"{name}  [{tag}]", len(self.results) - 1)
        self.btn_open_folder.setEnabled(True)
        self.btn_export_csv.setEnabled(True)

    def _on_worker_batch_finished(self, results: list[dict[str, Any]], elapsed: float) -> None:
        self._elapsed_timer.stop()
        self.last_batch_elapsed = elapsed
        cancelled = any(r.get("status") == "CANCELLED" for r in results)
        has_err = any(r.get("status") not in ("OK", "SKIPPED", "CANCELLED", "NO_ROWS") for r in results)

        summary = _summarize_batch([r for r in results if r.get("status") != "CANCELLED"])
        warned = any(
            _has_warning(r) or r.get("status") == "NO_ROWS" for r in results
        )
        self._set_state(self.progress_bar, "estado", "error" if has_err else "aviso" if warned else "")
        if not cancelled:
            self.progress_bar.setValue(1000)
        self._outcome = {
            "badge": "Cancelado" if cancelled else "Con errores" if has_err else "Con avisos" if warned else "Completado",
            "text": f"{'Proceso cancelado' if cancelled else 'Finalizado'}{': ' + summary if summary else ''}.",
            "note": self._describe_outputs(results),
            "metrics": f"Tiempo total: {_format_hms(elapsed)}",
            "state": "error" if has_err else "",
        }
        self._release_worker()
        if self._closing:
            self.close()
            return
        self._update_action_buttons()
        self._schedule_delim_scan()
        self._schedule_estimate()

        if self.results:
            self._fill_batch_table()
            self._on_result_selected(self.cmb_result_file.currentIndex())
            self.tabs.setCurrentWidget(self.tab_results)
        self._reset_status()

    @staticmethod
    def _describe_outputs(results: list[dict[str, Any]]) -> str:
        """Indica dónde quedaron los archivos generados."""
        if all(r.get("inspect_only") for r in results):
            return "Solo se inspeccionó: no se escribieron archivos."
        written = [r for r in results if r.get("status") in ("OK", "VERIFY_FAIL")]
        folders = {str(Path(r["output_path"]).parent) for r in written}
        if not folders:
            return "No se guardaron archivos nuevos."
        if len(folders) == 1:
            return f"Guardado en {folders.pop()}"
        return f"Guardado en {len(folders)} carpetas, junto a cada .qvd"

    def _fill_batch_table(self) -> None:
        """Una fila por archivo. Se muestra solo si el lote tiene más de uno."""
        several = len(self.results) > 1
        self.res_subtabs.setTabVisible(0, several)
        self.res_subtabs.setCurrentIndex(0 if several else 1)
        self.tbl_batch.blockSignals(True)
        self.tbl_batch.setRowCount(len(self.results))
        for r, res in enumerate(self.results):
            status = res.get("status", "OK")
            label = STATUS_TEXT.get(status, STATUS_TEXT["ERROR"])[0]
            if status == "OK" and res.get("inspect_only"):
                label = "Inspeccionado"
            elif status == "OK" and _has_warning(res):
                label = "Convertido con avisos"
            elif res.get("skip_reason") == "unchanged":
                label = "Sin cambios"
            out_sz, qvd_sz = res.get("output_size_bytes"), int(res.get("qvd_size_bytes", 0))
            rows, ver = res.get("no_of_records"), res.get("verification")
            change = "—"
            if out_sz is not None and qvd_sz > 0:
                change = f"{(out_sz / qvd_sz - 1) * 100:+.1f}%".replace(".", ",").replace("-", "−")
            vals = [
                Path(res["qvd_path"]).name,
                label,
                "—" if rows is None else cqvd.format_number(rows),
                "—" if out_sz is None else cqvd._format_size(out_sz),
                change,
                f"{cqvd.format_number(ver['mismatches'])} ({_level(ver)})" if ver else "—",
                _format_hms(float(res.get("elapsed_seconds", 0.0))),
            ]
            for c, txt in enumerate(vals):
                cell = QTableWidgetItem(txt)
                cell.setToolTip(str(res["qvd_path"]) if c == 0 else txt)
                if c >= 2:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 0:
                    cell.setFont(QFont("Segoe UI", 9, QFont.Bold))
                elif c == 1 and status in ("ERROR", "PERMISSION_ERROR", "VERIFY_FAIL"):
                    cell.setForeground(QColor("#A32018"))
                elif c == 1 and label == "Convertido con avisos":
                    cell.setForeground(QColor("#8A4B00"))
                self.tbl_batch.setItem(r, c, cell)
        self.tbl_batch.selectRow(max(0, self.cmb_result_file.currentIndex()))
        self.tbl_batch.blockSignals(False)

    def _on_batch_row_selected(self) -> None:
        row = self.tbl_batch.currentRow()
        if 0 <= row < self.cmb_result_file.count():
            self.cmb_result_file.setCurrentIndex(row)

    def _log_message(self, title: str, text: str, state: str = registro.WARN) -> None:
        self.log.message(title, text, state)
        self.txt_log.refresh()

    def _log_text(self) -> str:
        return f"ConversorQVD {cqvd.__version__} · Registro de ejecución\n\n{self.log.to_text(self.chk_log_hide.isChecked())}\n"

    def _log_full_text(self) -> str:
        return f"{self._log_text()}\n{'=' * 30} Detalle técnico {'=' * 30}\n\n{self.log.technical_text(self.chk_log_hide.isChecked())}\n"

    def _flash_button(self, button: QPushButton, text: str) -> None:
        original = button.property("texto") or button.text()
        button.setProperty("texto", original)
        button.setText(text)
        timer = QTimer(button)  # hijo del botón: si la ventana se cierra antes, no queda nada pendiente
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: button.setText(original))
        timer.start(1500)

    def _copy_log(self) -> None:
        QApplication.clipboard().setText(self._log_text())
        self._flash_button(self.btn_log_copy, "✓ Copiado")

    def _copy_technical_log(self) -> None:
        QApplication.clipboard().setText(self._log_full_text())
        self._flash_button(self.btn_log_tech, "✓ Copiado")

    def _save_log(self) -> None:
        name = f"ConversorQVD_registro_{time.strftime('%Y%m%d-%H%M%S')}.txt"
        out_path, _ = QFileDialog.getSaveFileName(self, "Guardar registro", name, "Texto (*.txt)")
        if not out_path:
            return
        try:
            Path(out_path).write_text(self._log_full_text(), encoding="utf-8-sig")
        except OSError as exc:
            QMessageBox.warning(self, "No se pudo guardar", f"No se pudo guardar:\n{out_path}\n\nDetalle: {exc.strerror or exc}")
            return
        self._flash_button(self.btn_log_save, "✓ Guardado")

    def _clear_log(self) -> None:
        self.log.clear()
        self.txt_log.refresh()

    # ---- pasos de la conversión

    def _begin_file_task(self, idx: int, total: int, fname: str) -> None:
        opts = self._worker.options if self._worker is not None else {}
        clean = self._worker.tasks[idx]["clean_cols"] if self._worker is not None else []
        steps = [("read", "Lectura del archivo")]
        if opts.get("inspect_only"):
            title, sub = "Inspección", ""
        else:
            title = "Conversión"
            if self._worker is not None and self._worker.tasks[idx].get("row_filter") is not None:
                steps.append(("filter", "Filtro de filas"))
            if opts.get("output_format") == "csv":
                comp = opts.get("csv_compression", "none")
                sub = "a CSV" + ("" if comp == "none" else f" en {comp.upper()}")
                write = "Escritura del CSV" + ("" if comp == "none" else f" y compresión {comp.upper()}")
            else:
                comp = opts.get("compression", "none")
                sub, write = f"a Parquet ({comp})", "Escritura del Parquet"
            if clean:
                steps.append(("clean", "Limpieza de HTML"))
            steps.append(("write", write))
            if not opts.get("skip_verify"):
                steps.append(("verify", "Verificación contra el QVD"))
            if not opts.get("skip_profile"):
                steps.append(("profile", "Tipos y nulos"))
            if opts.get("save_receipt") or opts.get("only_changed"):
                steps.append(("receipt", "Constancia"))
        where = f" · archivo {idx + 1} de {total}" if total > 1 else ""
        self._batch_task = self.log.begin(title, f"{fname} {sub}".rstrip() + where, steps)
        self._batch_task.batch = self._batch_no
        self._batch_task.start_step("read")
        rf = self._worker.tasks[idx].get("row_filter") if self._worker is not None else None
        if rf is not None and not opts.get("inspect_only"):
            kinds = self._worker.tasks[idx].get("kinds")
            for line, hidden in zip(filtros.describe(rf, kinds), filtros.describe(rf, kinds, values=False)):
                self._batch_task.note(line, "info", without_values=hidden)
        self.txt_log.refresh()

    def _advance_file_task(self, payload: dict[str, Any]) -> None:
        task, stage = self._batch_task, payload.get("stage")
        if task is None:
            return
        task.pct = float(payload.get("pct", 0.0))
        if stage == "symbols":
            message = str(payload.get("message", ""))
            task.start_step("read", detail=message.split(": ", 1)[-1])
        elif stage == "filtering":
            task.start_step("filter", detail=str(payload.get("message", "")).split(": ", 1)[-1])
        elif stage == "writing":
            task.start_step("clean", "write")
            write, clean = task.step("write"), task.step("clean")
            if write is not None and payload.get("total_rows"):
                write.detail = f"{cqvd.format_number(payload.get('rows_done', 0))} de {cqvd.format_number(payload['total_rows'])} filas"
            if clean is not None and write is not None and "clean_seconds" in payload:
                # Se alternan por lotes: a cada paso se le cuenta solo su tiempo.
                clean.secs = payload["clean_seconds"]
                write.secs = max(0.0, time.perf_counter() - write.started - clean.secs)
        elif stage == "receipt":
            self._close_write_steps(task)
            task.start_step("receipt")
        elif stage in ("verifying", "profiling"):
            key = "verify" if stage == "verifying" else "profile"
            self._close_write_steps(task)
            message = str(payload.get("message", ""))
            detail = message.split(": ", 1)[1] if stage == "profiling" and ": " in message else ""
            if stage == "verifying" and payload.get("total_rows"):
                detail = f"{cqvd.format_number(payload['rows_done'])} de {cqvd.format_number(payload['total_rows'])} filas"
            task.start_step(key, detail=detail)

    @staticmethod
    def _close_write_steps(task: "registro.Task") -> None:
        write, clean = task.step("write"), task.step("clean")
        if write is not None and write.state == registro.RUNNING:
            clean_secs = (clean.secs or 0.0) if clean is not None else 0.0
            task.end_step("write", secs=max(0.0, time.perf_counter() - write.started - clean_secs))

    def _finish_file_task(self, res: dict[str, Any]) -> None:
        task, self._batch_task = self._batch_task, None
        if task is None:
            return
        status = res.get("status", "OK")
        if res.get("row_filter"):
            task.end_step(
                "filter",
                registro.OK if res.get("no_of_records") else registro.WARN,
                f"cumplen {cqvd.format_number(res.get('no_of_records', 0))} de {cqvd.format_number(res['source_rows'])} filas",
            )
        if res.get("excluded_columns"):
            task.note(f"Campos que no se exportan: {', '.join(res['excluded_columns'])}", "info")
        if res.get("renamed_columns"):
            task.note("Campos renombrados: " + ", ".join(f"{a} → {b}" for a, b in res["renamed_columns"].items()), "info")
        if status == "NO_ROWS":
            task.finish(registro.WARN, "Ninguna fila cumple el filtro: no se creó el archivo")
        elif status == "SKIPPED":
            task.steps = []
            task.finish(
                registro.OK,
                "Sin cambios desde la última conversión" if res.get("skip_reason") == "unchanged"
                else "Omitido: la salida ya existía",
            )
        elif status == "CANCELLED":
            task.finish(registro.CANCELLED, "Cancelado. No se guardó una salida nueva")
        elif status in ("OK", "VERIFY_FAIL"):
            self._close_write_steps(task)
            cols, skipped = res.get("clean_html_columns") or [], res.get("clean_html_skipped") or []
            write, clean = task.step("write"), task.step("clean")
            if clean is not None:
                total = res.get("clean_seconds")
                task.end_step(
                    "clean", registro.WARN if skipped else registro.OK, ", ".join(f"{c}_LIMPIO" for c in cols),
                    secs=total,
                )
                if skipped:
                    task.note(f"No se limpió {', '.join(skipped)}: no es texto o ya existe su versión _LIMPIO.")
            if write is not None and res.get("output_size_bytes") is not None:
                write.detail = (
                    f"{cqvd.format_number(res.get('no_of_records', 0))} filas · {cqvd._format_size(res['output_size_bytes'])}"
                )
            ver = res.get("verification")
            state, summary = registro.OK, "Inspección terminada" if res.get("inspect_only") else "Terminado sin errores"
            for step in task.steps:
                if step.key in ("read", "profile"):
                    step.detail = ""
            if ver:
                n_diff = int(ver.get("mismatches", 0))
                checked = f"{cqvd.format_number(ver.get('checked_rows', 0))} filas comparadas ({_level(ver)})"
                failed = status == "VERIFY_FAIL"
                task.end_step(
                    "verify",
                    registro.ERROR if failed else registro.OK,
                    _plural("{n} diferencia(s) en ", n_diff) + checked if failed else f"{checked}, sin diferencias",
                )
                if failed:
                    state, summary = registro.ERROR, "La salida tiene diferencias con el QVD: se guardó aparte"
            # Con un paso en error, finish(ERROR) marcaría también los que terminaron bien.
            for step in task.steps:
                if step.state == registro.RUNNING:
                    task.end_step(step.key)
            if state == registro.OK and any(s == registro.WARN for s, _t in task.notes):
                state, summary = registro.WARN, "Terminado con avisos"
            task.finish(state, summary)
        else:
            task.note(str(res.get("user_message") or res.get("error", "")), registro.ERROR)
            if res.get("error"):
                task.note(f"Detalle técnico: {res['error']}", registro.ERROR)
            task.finish(registro.ERROR, "Terminó con error")
        self.txt_log.refresh()

    def _on_engine_line(self, line: str) -> None:
        """Mensajes del motor: van al detalle técnico, y al registro solo los que le sirven a la persona."""
        self.log.technical.append(line)
        task = self._batch_task
        if task is not None and line.startswith("[AVISO] "):
            task.note(line[8:])
        elif task is not None and line.startswith("Recursos: "):
            task.note(line, "info")

    # ------------------------------------------------------------------
    # Resultados, tabla de campos y exportación
    # ------------------------------------------------------------------

    def _show_result_message(self, res: dict[str, Any]) -> None:
        """Explica en palabras simples qué pasó con el archivo, si hace falta."""
        status = res.get("status", "OK")
        state, parts = "", []
        if status in ("ERROR", "PERMISSION_ERROR"):
            state = "error"
            parts.append(f"No se pudo procesar. {res.get('user_message') or res.get('error', '')}")
            parts.append("El detalle técnico está en «Registro de ejecución».")
        elif status == "VERIFY_FAIL":
            state = "error"
            n_diff = int((res.get("verification") or {}).get("mismatches", 0))
            parts.append(
                _plural("La salida tiene {n} diferencia(s) con el QVD. ", n_diff)
                + f"Se guardó aparte, como «{Path(res['output_path']).name}»: no la uses sin revisar el «Registro de "
                "ejecución»." + (" La salida anterior no se modificó." if res.get("previous_output_kept") else "")
            )
        elif status == "CANCELLED":
            parts.append("Se canceló antes de terminar. No se guardó una salida nueva.")
        elif status == "NO_ROWS":
            state = "aviso"
            parts.append("Ninguna fila cumple el filtro: no se creó el archivo de salida.")
        elif status == "SKIPPED":
            parts.append(
                "El QVD y las opciones no cambiaron desde la última conversión: la salida sigue vigente."
                if res.get("skip_reason") == "unchanged"
                else "La salida ya existía y no se modificó."
            )
        skipped = res.get("clean_html_skipped") or []
        if skipped:
            state = state or "aviso"
            parts.append(
                f"No se limpió el HTML de: {', '.join(skipped)}. "
                "La columna no es de texto o ya existe su versión _LIMPIO."
            )
        if res.get("dual_text_columns"):
            state = state or "aviso"
            parts.append(cqvd.describe_dual_text(res["dual_text_columns"]) + " Para conservarlo, usá «Cambiar campo…».")
        if res.get("dual_only_text"):
            state = state or "aviso"
            parts.append(cqvd.describe_only_text(res["dual_only_text"]))
        if res.get("receipt_error"):
            state = state or "aviso"
            parts.append("La salida se guardó, pero no se pudo escribir la constancia.")
        self.lbl_result_msg.setText("\n".join(parts))
        self.lbl_result_msg.setVisible(bool(parts))
        self._set_state(self.lbl_result_msg, "estado", state)

    def _on_result_selected(self, combo_idx: int) -> None:
        if combo_idx < 0 or combo_idx >= len(self.results):
            return
        res = self.results[combo_idx]
        if self.tbl_batch.rowCount() and self.tbl_batch.currentRow() != combo_idx:
            self.tbl_batch.selectRow(combo_idx)
        self._show_result_message(res)
        rows = int(res.get("no_of_records", 0))
        qvd_sz = int(res.get("qvd_size_bytes", 0))
        out_sz = res.get("output_size_bytes", res.get("parquet_size_bytes"))
        elapsed_f = float(res.get("elapsed_seconds", 0.0))
        clean_cols = res.get("clean_html_columns") or []
        fmt = str(res.get("output_format", "parquet")).upper()
        csv_opts = res.get("csv_options")

        self.kpi_rows.setText(cqvd.format_number(rows) if rows or res.get("status") == "OK" else "—")
        cols_text = _plural("{n} columna(s) en salida", len(res.get("profiles") or [])) if res.get("profiles") else ""
        self.kpi_rows_sub.setText(
            f"de {cqvd.format_number(res['source_rows'])}" + (f" · {cols_text}" if cols_text else "")
            if res.get("row_filter")
            else cols_text
        )
        self.kpi_rows_sub.setToolTip("\n".join((res.get("row_filter") or {}).get("description", [])))

        if out_sz is not None and qvd_sz > 0:
            change = (1 - int(out_sz) / qvd_sz) * 100
            self.kpi_size.setText(cqvd._format_size(int(out_sz)))
            self.kpi_size_sub.setText(
                f"{'Reducción' if change >= 0 else 'Aumento'} del {cqvd.format_number(abs(change), 1)}%"
            )
            comp = (csv_opts or {}).get("compression", "none")
            fmt_desc = fmt if comp == "none" else f"{fmt} con compresión {comp.upper()}"
            self.kpi_size_sub.setToolTip(f"QVD original: {cqvd._format_size(qvd_sz)}. Salida: {fmt_desc}.")
        elif qvd_sz > 0:
            self.kpi_size.setText("—")
            self.kpi_size_sub.setText(f"QVD original: {cqvd._format_size(qvd_sz)}")
            self.kpi_size_sub.setToolTip("")
        else:
            self.kpi_size.setText("—")
            self.kpi_size_sub.setText("")
            self.kpi_size_sub.setToolTip("")

        ver = res.get("verification")
        self.lbl_verify_title.setText("Verificación" + (f" ({_level(ver)})" if ver else ""))
        if ver:
            ok_v = ver.get("mismatches", 0) == 0
            n_diff = int(ver.get("mismatches", 0))
            self.kpi_verify.setText("Correcta" if ok_v else "Con diferencias")
            self.kpi_verify.setStyleSheet(
                f"color: {'#1F6B45' if ok_v else '#A32018'}; font-size: 13pt; font-weight: 600;"
            )
            self.kpi_verify_sub.setText(
                _plural("{n} diferencia(s) en ", n_diff) + _plural("{n} fila(s)", int(ver.get("checked_rows", 0)))
            )
            self.kpi_verify_sub.setToolTip(
                "Se comparó toda la salida con el QVD."
                if _level(ver) == cqvd.VERIFY_ALL
                else "Se comparó una muestra de filas con el QVD. Para comparar todas, tildá «Verificar todas las "
                "filas» y volvé a convertir."
            )
        elif res.get("inspect_only"):
            self.kpi_verify.setText("Inspección")
            self.kpi_verify.setStyleSheet("color: #52605A; font-size: 13pt; font-weight: 600;")
            self.kpi_verify_sub.setText("Sin escritura de archivo")
        else:
            st = res.get("status", "—")
            self.kpi_verify.setText("Sin verificar" if st == "OK" else STATUS_TEXT.get(st, STATUS_TEXT["ERROR"])[0])
            self.kpi_verify.setStyleSheet(
                f"color: {'#A32018' if st in ('ERROR', 'PERMISSION_ERROR') else '#52605A'}; font-size: 13pt; font-weight: 600;"
            )
            self.kpi_verify_sub.setText("")

        self.kpi_time.setText(_format_hms(elapsed_f))
        self.kpi_time_sub.setText(f"Lote total: {_format_hms(self.last_batch_elapsed)}")

        if clean_cols:
            self.kpi_clean.setText(_plural("{n} campo(s)", len(clean_cols)))
            self.kpi_clean_sub.setText(", ".join(f"{c}_LIMPIO" for c in clean_cols))
        else:
            self.kpi_clean.setText("Ninguno")
            self.kpi_clean_sub.setText("Sin limpieza HTML")

        profiles = res.get("profiles") or []
        self.tbl_results.setRowCount(len(profiles))
        for r, p in enumerate(profiles):
            total_r = int(p.get("total_rows", 0))
            null_c = int(p.get("null_count", -1))
            if null_c < 0:
                null_str = "—"
            elif total_r > 0:
                null_str = f"{cqvd.format_number(null_c)} ({cqvd.format_number(null_c / total_r * 100, 1)}%)"
            else:
                null_str = "0"

            rec = p.get("recommendation", "")
            suggested, detail = _split_recommendation(rec, p.get("notes", ""))

            vals = [
                p.get("name", ""),
                p.get("xml_format", ""),
                "—" if p.get("xml_format") == "(derivada)" else p.get("symbol_summary", ""),
                p.get("parquet_type", ""),
                null_str,
                suggested,
                detail,
            ]
            is_derived = p.get("xml_format") == "(derivada)"
            is_optimal = "óptimo" in rec.lower()
            is_suggest = any(
                k in rec for k in ("BOOLEAN", "INTEGER", "BIGINT", "DATE", "TIMESTAMP", "DOUBLE", "convertible")
            )

            for c_idx, txt in enumerate(vals):
                cell = QTableWidgetItem(txt)
                cell.setToolTip(txt)
                if c_idx == 2 and is_derived:
                    cell.setToolTip(p.get("symbol_summary", ""))
                if c_idx == 4 and null_c < 0:
                    cell.setToolTip("Los nulos no se cuentan al inspeccionar.")
                if c_idx in (3, 5):
                    tag, explanation = _type_info(txt)
                    if tag:
                        cell.setData(TAG_ROLE, tag)
                        cell.setToolTip(f"{txt}: {explanation[0].lower()}{explanation[1:]}")
                if c_idx == 4:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c_idx == 0:
                    cell.setFont(QFont("Segoe UI", 9, QFont.Bold))
                    if is_derived:
                        cell.setForeground(QColor("#175236"))
                elif c_idx == 5:
                    if is_optimal:
                        cell.setForeground(QColor("#1F6B45"))
                    elif is_suggest:
                        cell.setForeground(QColor("#8A4B00"))
                self.tbl_results.setItem(r, c_idx, cell)
        self._filter_results_table()

    def _filter_results_table(self) -> None:
        q = self.txt_res_filter.text().strip().lower()
        for r in range(self.tbl_results.rowCount()):
            if not q:
                self.tbl_results.setRowHidden(r, False)
                continue
            hit = False
            for c in range(self.tbl_results.columnCount()):
                it = self.tbl_results.item(r, c)
                if it is not None and q in it.text().lower():
                    hit = True
                    break
            self.tbl_results.setRowHidden(r, not hit)

        rows = range(self.tbl_results.rowCount())
        if not rows:
            text = "No hay tabla de campos para este resultado." if self.results else ""
        elif all(self.tbl_results.isRowHidden(r) for r in rows):
            text = "Ningún campo coincide con el filtro."
        else:
            text = ""
        self.lbl_results_empty.setText(text)
        self.lbl_results_empty.setVisible(bool(text))

    def _open_result_folder(self) -> None:
        idx = self.cmb_result_file.currentIndex()
        if not (0 <= idx < len(self.results)):
            return
        res = self.results[idx]
        out_p = res.get("output_path") or res.get("parquet_path")
        target = Path(out_p).parent if out_p else Path(res["qvd_path"]).parent
        if target.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _export_results_csv(self) -> None:
        idx = self.cmb_result_file.currentIndex()
        if not (0 <= idx < len(self.results)):
            return
        res = self.results[idx]
        profiles = res.get("profiles") or []
        if not profiles:
            QMessageBox.information(self, "Sin datos", "Este resultado no tiene tabla de campos para exportar.")
            return
        default_name = f"{Path(res['qvd_path']).stem}_campos.csv"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar tabla de campos a CSV",
            default_name,
            "CSV UTF-8 (*.csv)",
        )
        if not out_path:
            return
        try:
            with open(out_path, "w", newline="", encoding="utf-8-sig") as fp:
                writer = csv.writer(fp, delimiter=";")  # Excel en español espera punto y coma
                writer.writerow(
                    ["Columna", "QVD XML", "Símbolos reales", "Tipo salida", "Total filas", "Nulos", "Recomendación", "Notas"]
                )
                for p in profiles:
                    writer.writerow(
                        [
                            p.get("name", ""),
                            p.get("xml_format", ""),
                            p.get("symbol_summary", ""),
                            p.get("parquet_type", ""),
                            p.get("total_rows", 0),
                            p.get("null_count", -1),
                            p.get("recommendation", ""),
                            p.get("notes", ""),
                        ]
                    )
        except OSError as exc:
            QMessageBox.warning(
                self,
                "No se pudo exportar",
                f"No se pudo guardar:\n{out_path}\n\n"
                "Si el archivo está abierto en otro programa (por ejemplo, Excel), cerralo y volvé a intentar.\n\n"
                f"Detalle: {exc.strerror or exc}",
            )
            return
        QMessageBox.information(self, "Exportado", f"Tabla guardada en:\n{out_path}")


# ============================================================================
# 4. Smoke test headless (+ capturas visuales opcionales) y punto de entrada
# ============================================================================


def _verify_tab_bars_not_clipped(win: MainWindow) -> None:
    """Verifica por métricas reales de fuente que ningún tab quede más angosto que su texto."""
    for bar_name, bar in (("tabs", win.tabs.tabBar()), ("res_subtabs", win.res_subtabs.tabBar())):
        fm = QFontMetrics(bar.font())
        for i in range(bar.count()):
            if not bar.isTabVisible(i):
                continue
            rect = bar.tabRect(i)
            text_w = fm.horizontalAdvance(bar.tabText(i))
            if rect.width() < text_w + 16:
                raise AssertionError(
                    f"Tab '{bar.tabText(i)}' en {bar_name} recortada: ancho={rect.width()} < texto={text_w}+16"
                )


def _run_smoke_test(qvd_path: Path, dump_dir: Optional[Path] = None) -> int:
    """Prueba headless (Parquet + CSV ZIP + HelpDialog + métricas de tabs y screenshots)."""
    if not qvd_path.exists():
        print(f"[SMOKE FAIL] No existe el archivo: {qvd_path}", file=sys.stderr)
        return 1

    win = MainWindow()
    win.show()
    QApplication.processEvents()

    win._add_input_paths([str(qvd_path)])
    if len(win.items) != 1:
        print(f"[SMOKE FAIL] Se esperaba 1 archivo cargado, hay {len(win.items)}", file=sys.stderr)
        return 1

    item = win.items[0]
    preferred = [fh.name for fh in item.header.fields if fh.name.lower() in ("col_html", "detalle")]
    if preferred:
        item.clean_cols.add(preferred[0])
    win._refresh_files_table()
    win.tbl_files.selectRow(0)
    QApplication.processEvents()

    if dump_dir is not None:
        dump_dir.mkdir(parents=True, exist_ok=True)
        win.grab().save(str(dump_dir / "tab1_parquet.png"))

        # Capturar ayuda
        dlg = HelpDialog(win)
        dlg.show()
        QApplication.processEvents()
        dlg.grab().save(str(dump_dir / "help_dialog.png"))
        dlg.close()

    # Estadísticas, vista previa y tamaño estimado
    win._set_fields_view(1)
    win._run_stats()
    win._set_fields_view(2)
    deadline = time.time() + 60
    while time.time() < deadline and (
        win._detect_worker is not None or win.tbl_preview.columnCount() == 0 or win._estimated is None
    ):
        QApplication.processEvents()
        time.sleep(0.02)
    if not win._stats or win.tbl_preview.columnCount() == 0 or win._estimated is None:
        print("[SMOKE FAIL] Estadísticas, vista previa o estimación incompletas", file=sys.stderr)
        return 1
    if dump_dir is not None:
        win.grab().save(str(dump_dir / "tab1_previa.png"))
        win._set_fields_view(1)
        QApplication.processEvents()
        win.grab().save(str(dump_dir / "tab1_estadisticas.png"))

    # Filtro de filas: «vacío O no vacío» lo cumplen todas
    win._set_fields_view(FILTER_VIEW)
    name = item.header.fields[0].name
    win.filter_panel.add_condition(filtros.Condition(name, "empty"))
    win.filter_panel.add_condition(filtros.Condition(name, "not_empty"))
    win.filter_panel.cmb_mode.setCurrentIndex(win.filter_panel.cmb_mode.findData("any"))
    win._run_count()
    deadline = time.time() + 60
    while time.time() < deadline and win._detect_worker is not None:
        QApplication.processEvents()
        time.sleep(0.02)
    if item.matched is None or len(item.matched) != item.header.no_of_records:
        print("[SMOKE FAIL] El filtro de filas no contó bien", file=sys.stderr)
        return 1
    if dump_dir is not None:
        win.grab().save(str(dump_dir / "tab1_filtrar.png"))
    win.filter_panel.clear_conditions()
    win._set_fields_view(0)

    with tempfile.TemporaryDirectory() as tmp_out:
        win.txt_out_dir.setText(tmp_out)

        # Consulta SQL: cuenta las filas y exporta el resultado
        win.tabs.setCurrentWidget(win.query_panel)
        table = consultas.ident(win.query_panel.tables[0].name)
        sql = f"SELECT count(*) AS FILAS FROM {table}"
        for ask in (lambda: win._run_query(sql), lambda: win._export_query(sql, Path(tmp_out) / "consulta.parquet")):
            ask()
            deadline = time.time() + 60
            while time.time() < deadline and win._detect_worker is not None:
                QApplication.processEvents()
                time.sleep(0.02)
        counted = win.query_panel.results.item(0, 0)
        if counted is None or counted.text() != str(item.header.no_of_records) or not (Path(tmp_out) / "consulta.parquet").exists():
            print(f"[SMOKE FAIL] La consulta SQL falló: {win.query_panel.lbl_status.text()}", file=sys.stderr)
            return 1
        win.tabs.setCurrentWidget(win.tab_setup)

        # 1) Probar conversión Parquet
        loop1 = QEventLoop()
        win.start_batch(inspect_only=False)
        assert win._worker is not None
        win._worker.batch_finished.connect(lambda _r, _e: loop1.quit())
        QTimer.singleShot(30_000, loop1.quit)
        loop1.exec_()
        QApplication.processEvents()

        if not win.results or win.results[0].get("status") != "OK":
            print(f"[SMOKE FAIL] Parquet fallo: {win.results}", file=sys.stderr)
            return 1
        pq_out = Path(win.results[0]["output_path"])
        if not pq_out.exists() or win.tbl_results.rowCount() == 0:
            print("[SMOKE FAIL] Parquet no escrito o tabla vacía", file=sys.stderr)
            return 1
        _verify_tab_bars_not_clipped(win)
        if dump_dir is not None:
            win.grab().save(str(dump_dir / "tab2_results.png"))

        # 2) Cambiar a CSV ZIP con separador ';' y captura Tab 1 en modo CSV
        win.tabs.setCurrentWidget(win.tab_setup)
        idx_csv = win.cmb_format.findData("csv")
        win.cmb_format.setCurrentIndex(idx_csv)
        idx_zip = win.cmb_csv_compression.findData("zip")
        win.cmb_csv_compression.setCurrentIndex(idx_zip)
        QApplication.processEvents()
        if dump_dir is not None:
            win.grab().save(str(dump_dir / "tab1_csv.png"))
            win.cmb_csv_sep.showPopup()
            QApplication.processEvents()
            win.cmb_csv_sep.view().window().grab().save(str(dump_dir / "combo_popup.png"))
            win.cmb_csv_sep.hidePopup()
            QApplication.processEvents()

        # Espera la revisión del separador: si quedara pendiente, convertir pediría confirmación.
        deadline = time.time() + 60
        while win._delim_state()[0] == "pendiente" and time.time() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        if dump_dir is not None:
            win.grab().save(str(dump_dir / "tab1_csv_revision.png"))

        loop2 = QEventLoop()
        win.start_batch(inspect_only=False)
        assert win._worker is not None
        win._worker.batch_finished.connect(lambda _r, _e: loop2.quit())
        QTimer.singleShot(30_000, loop2.quit)
        loop2.exec_()
        QApplication.processEvents()

        if not win.results or win.results[0].get("status") != "OK":
            print(f"[SMOKE FAIL] CSV ZIP fallo: {win.results}", file=sys.stderr)
            return 1
        zip_out = Path(win.results[0]["output_path"])
        if not zip_out.exists() or zip_out.suffix.lower() != ".zip":
            print(f"[SMOKE FAIL] No se generó ZIP CSV: {zip_out}", file=sys.stderr)
            return 1

        print(
            f"[SMOKE OK] {qvd_path.name} -> {pq_out.name} + {zip_out.name} | "
            f"filas_tabla_ui={win.tbl_results.rowCount()} | clean_cols={win.results[0].get('clean_html_columns')}"
        )

    win.close()
    return 0


def _has_warning(res: dict[str, Any]) -> bool:
    """Se convirtió, pero hay algo para revisar."""
    return any(res.get(k) for k in ("clean_html_skipped", "dual_text_columns", "dual_only_text", "receipt_error"))


def _level(ver: dict[str, Any]) -> str:
    """Nivel de verificación, siempre a la vista: «muestra» o «todas las filas»."""
    return str(ver.get("level") or cqvd.verification_level(ver))


def _show_update_result(win: QWidget, result: dict) -> None:
    """Al volver a abrirse después de actualizar, cuenta cómo salió."""
    if result.get("status") == "ok":
        backup = result.get("detail", "")
        text = f"ConversorQVD se actualizó a la versión {cqvd.__version__}."
        if backup:
            text += (
                f"\n\nLa versión anterior quedó en:\n{backup}\n\nSi algo no funciona, podés abrirla desde ahí. "
                "Se reemplaza en la próxima actualización; si no la necesitás, podés borrar esa carpeta."
            )
        QMessageBox.information(win, "Actualización", text)
    else:
        QMessageBox.warning(
            win,
            "Actualización",
            f"No se pudo actualizar a la versión {result.get('version', '')}: {result.get('detail', '')}\n\n"
            f"Seguís con la versión {cqvd.__version__}. Detalle en {result.get('log', '')}.",
        )


def main(argv: Optional[list[str]] = None) -> int:
    multiprocessing.freeze_support()
    _ensure_safe_std_streams()

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--smoke-test", type=Path, default=None)
    parser.add_argument("--dump-screenshots", type=Path, default=None)
    ns, remaining = parser.parse_known_args(argv)

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication([sys.argv[0]] + remaining)
    app.setApplicationName("ConversorQVD")
    _install_excepthook()

    if ns.smoke_test is not None:
        return _run_smoke_test(ns.smoke_test, ns.dump_screenshots)

    settings = QSettings(QSettings.IniFormat, QSettings.UserScope, "ConversorQVD", "ConversorQVD")
    win = MainWindow(settings)
    if remaining:
        win._add_input_paths(remaining)
    win.show()
    win.start_update_check()
    update = actualizacion.read_result()
    if update is not None:
        QTimer.singleShot(400, lambda: _show_update_result(win, update))
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
