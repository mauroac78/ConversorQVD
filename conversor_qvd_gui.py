#!/usr/bin/env python3
"""Interfaz gráfica moderna de Windows (PyQt5) para ConversorQVD.

Permite seleccionar archivos o carpetas QVD (también por arrastrar y soltar),
elegir por archivo qué columnas de texto generan una columna derivada `<COL>_LIMPIO`,
exportar a Apache Parquet, Excel o CSV (con separador, comillas para saltos de línea y compresión),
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
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt5.QtCore import (
    QEasingCurve,
    QEvent,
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
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QShortcut,
    QSizePolicy,
    QSpacerItem,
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
import base_duckdb  # noqa: E402
import comparador  # noqa: E402
import ayudas_qt  # noqa: E402
from ayudas_qt import ElidedLabel  # noqa: E402
import calidad  # noqa: E402
import constancia  # noqa: E402
import consultas  # noqa: E402
import conversor_qvd as cqvd  # noqa: E402
import escritores  # noqa: E402
import excel  # noqa: E402
import filas  # noqa: E402
import filtros  # noqa: E402
import limpieza  # noqa: E402
import piezas  # noqa: E402
import recetas  # noqa: E402
import recorrido  # noqa: E402
import iconos  # noqa: E402
import navegacion  # noqa: E402
import registro  # noqa: E402
import tema  # noqa: E402
from dialogos import FieldDialog, NameDelegate  # noqa: E402
from panel_comparar import ComparePanel, CompareWorker, ExportDialog  # noqa: E402
from panel_consulta import (  # noqa: E402
    SAVE_FILTERS,
    TYPE_ICON_SIZE,
    TYPE_NAMES,
    DataTable,
    FilterInfo,
    QueryPanel,
    QueryWorker,
    SqlHighlighter,
    paint_type,
    type_icon,
)
from panel_calidad import QualityPanel, SuggestDialog  # noqa: E402
from piezas import RowsDialog, RowsView  # noqa: E402
from seccion_archivos import FILE_ROLE, FileDelegate, FilesPage, file_marks, rows_text  # noqa: E402
from seccion_convertir import NO_FILES, ConvertPage, PlanRow  # noqa: E402
from revision_limpieza import ReviewDialog  # noqa: E402
from seccion_filas import EXAMPLES, RowsPanel  # noqa: E402
from seccion_limpieza import CleanPanel, CleanRow  # noqa: E402
from tabla_reemplazos import TableDialog  # noqa: E402
from panel_filtro import FilterPanel  # noqa: E402
from ventanas_datos import ChartPanel, CompareDialog, FieldExplorer, TechnicalPanel  # noqa: E402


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


# Cómo se muestra cada estado interno del motor: (en la lista de resultados, en el resumen del lote).
STATUS_TEXT = {
    "OK": ("Convertido", "{n} convertido(s)"),
    "SKIPPED": ("Omitido", "{n} omitido(s)"),
    "VERIFY_FAIL": ("Con diferencias", "{n} con diferencias"),
    "PERMISSION_ERROR": ("Sin acceso", "{n} con error"),
    "ERROR": ("Error", "{n} con error"),
    "CANCELLED": ("Cancelado", "{n} cancelado(s)"),
    "NO_ROWS": ("Sin filas", "{n} sin filas que cumplan el filtro"),
    base_duckdb.NOT_SAVED: ("Sin guardar", "{n} sin guardar"),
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
        if status == "OK" and r.get("database_table"):
            text = "{n} tabla(s)"
        counts[text] = counts.get(text, 0) + 1
    if "{n} tabla(s)" in counts:  # todas van a una sola base
        n = counts.pop("{n} tabla(s)")
        counts = {f"1 base guardada · {_plural('{n} tabla(s)', n)}": 1, **counts}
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
        self.setFont(ayudas_qt.font(QFont.DemiBold))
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
    elif reason in ("destino Parquet", "CSV UTF-8", "Excel"):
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
    ("Vacíos", "Filas con un texto sin caracteres o solo con espacios; no son nulos"),
    ("Más frecuente", "Valor que más se repite y qué porcentaje es de las filas con dato (sin contar los nulos)"),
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
            _plain_tooltip(f"{value}\n\n{cqvd.format_number(s.top_count)} filas" + (f"\n{s.used_note}" if s.used_note else ""), 1500),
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
            max(self.sizeHintForColumn(c), hdr.sectionSizeHint(c)) for c in range(self.columnCount()) if not self.isColumnHidden(c)
        )
        mode = QHeaderView.Stretch if needed <= self.viewport().width() else QHeaderView.ResizeToContents
        if hdr.sectionResizeMode(self._flex_col) != mode:
            hdr.setSectionResizeMode(self._flex_col, mode)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_flex_column()


class FieldsTable(FlexTable):
    """Tabla de campos. Con varias filas elegidas, tildar una casilla (o la barra espaciadora) las cambia a todas."""

    bulk_toggled = pyqtSignal(int, bool)  # columna y estado nuevo
    CHECKS = (0, 1)

    def chosen_rows(self) -> list[int]:
        return sorted(i.row() for i in self.selectionModel().selectedRows() if not self.isRowHidden(i.row()))

    def _toggle_all(self, row: int, col: int) -> None:
        cell = self.item(row, col)
        if cell is not None:
            self.bulk_toggled.emit(col, cell.checkState() != Qt.Checked)

    def mousePressEvent(self, event) -> None:
        index = self.indexAt(event.pos())
        rows = self.chosen_rows()
        if (
            event.button() == Qt.LeftButton and event.modifiers() == Qt.NoModifier and index.isValid()
            and index.column() in self.CHECKS and len(rows) > 1 and index.row() in rows
        ):
            self._toggle_all(index.row(), index.column())
            self._swallow = True  # al soltar el botón, Qt volvería a cambiar esta casilla
            return
        self._swallow = False
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if getattr(self, "_swallow", False):
            self._swallow = False
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if self.indexAt(event.pos()).column() in self.CHECKS:
            self.mousePressEvent(event)  # dos clics rápidos son dos cambios, también con varias filas
        else:
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:
        rows = self.chosen_rows()
        if event.key() == Qt.Key_Space and event.modifiers() == Qt.NoModifier and rows:
            col = self.currentColumn() if self.currentColumn() in self.CHECKS else 0
            self._toggle_all(self.currentRow() if self.currentRow() in rows else rows[0], col)
        else:
            super().keyPressEvent(event)


class LogView(QTextEdit):
    """Muestra el registro con estilo de consola. Mientras hay una tarea en curso se actualiza solo."""

    refreshed = pyqtSignal()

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
        self.refreshed.emit()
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
    GREEN = QColor(tema.ACTION)
    BACKGROUND = QColor(tema.POSITIVE)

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
        pen = QPen(QColor(tema.NOTICE_ARROW), 2.2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        x, y = 14.0, self.height() / 2 - 5.0 - 3.0 * float(self._anim.currentValue() or 0.0)
        p.drawLine(QPointF(x, y), QPointF(x, y + 13))
        p.drawPolyline(QPointF(x - 5, y + 5), QPointF(x, y), QPointF(x + 5, y + 5))
        p.end()



def _save_problem(path: Any, exc: OSError) -> str:
    if isinstance(exc, escritores.ProtectedFileError):
        return f"{exc.strerror}\n\nNo se guardó ni se modificó nada."
    return (
        f"No se pudo guardar:\n{path}\n\nSi el archivo está abierto en otro programa (por ejemplo, Excel), cerralo y volvé a "
        f"intentar.\n\nDetalle: {exc.strerror or exc}"
    )


class HelpDialog(QDialog):
    """Ventana modal de ayuda explicando qué hace ConversorQVD y cómo usar cada función."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ayuda · ConversorQVD")
        self.setMinimumSize(520, 320)
        ayudas_qt.resize_to_screen(self, 660, 560)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 14)
        lay.setSpacing(12)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setStyleSheet("QTextBrowser { padding: 12px; font-size: 10pt; }")
        browser.setHtml(
            """
            <h2 style="margin-top:0; color:%ACENTO%;">ConversorQVD %VERSION%</h2>
            <p>Convierte archivos binarios de QlikView (<b>.qvd</b>) directamente a
            <b>Apache Parquet</b>, <b>CSV</b>, <b>Excel</b> o una base <b>DuckDB</b> en streaming, sin necesidad de instalar QlikView
            y respetando los tipos reales almacenados en las tablas de símbolos.</p>
            <p>¿Primera vez? <b>Ayuda → Recorrido guiado</b> muestra cada paso con carteles, sobre archivos inventados que
            se borran al terminar.</p>

            <h3 style="color:%TEXTO%; margin-bottom:4px;">Cómo usar la aplicación</h3>
            <ol style="margin-top:4px; line-height:1.45;">
              <li><b>Cargar archivos:</b> usá <i>Archivos…</i>, <i>Carpeta…</i> o simplemente
              arrastrá archivos/carpetas desde el Explorador hacia la ventana. La lista queda a la izquierda en todas las
              secciones, menos en Consultar; la flecha del borde la oculta para dejar más lugar. Los
              paneles de la derecha tienen la suya.</li>
              <li><b>Conocer los datos (opcional):</b> en la sección <i>Explorar</i>, <i>Estadísticas</i> calcula
              distintos, nulos, mínimo, mediana, promedio, máximo, largo de los textos y valor más frecuente de cada
              campo, y permite exportarlos a CSV o HTML. Al lado se dibuja el campo elegido, y
              <i>Ampliar gráficos</i> los muestra todos; <i>Comparar</i>, las diferencias de estadísticas con otro archivo. <i>Vista previa</i> muestra las primeras
              100 filas del original. <i>Información técnica</i> dice quién generó el archivo y de dónde salieron los datos.</li>
              <li><b>Controlar la calidad (opcional):</b> en <i>Explorar → Calidad</i>, agregá lo que cada campo tiene que cumplir, o
              usá <i>Sugerir…</i>. <i>Comprobar</i> cuenta las filas que no cumplen y las muestra abajo; <i>Guardar informe…</i> guarda el resultado.
              En una fecha podés escribir <code>hoy</code>. <b>Es un CUIT o CUIL válido</b> comprueba que tenga 11 dígitos y que el
              verificador sea correcto, con guiones, barras o sin nada, y <b>Es un e-mail bien
              escrito</b>, que tenga la forma <code>nombre@dominio.com</code>. <i>Marcar</i> agrega a la salida
              una columna que dice qué filas no cumplen, y <i>Quitar</i> las deja afuera; si no elegís nada, salen todas igual.</li>
              <li><b>Comparar dos versiones (opcional):</b> agregá a la lista el archivo de antes y el de ahora. En <i>Explorar →
              Comparar</i>, elegí la <b>clave</b>, el campo que identifica a cada fila, y apretá <i>Comparar</i>. Muestra las filas
              cambiadas, con cada valor antes y después, las nuevas y las eliminadas. <i>Exportar diferencias…</i> guarda todas.
              Compara los archivos originales completos, sin filtros ni limpiezas.</li>
              <li><b>Exportar solo una parte (opcional):</b> en <i>Preparar salida → Campos</i>, destildá <i>Exportar</i> en los que
              no necesites. En <i>Filtrar</i>, agregá condiciones para elegir las filas: fechas, números o textos que
              contienen una palabra. Se combinan con todas, alguna o una fórmula, por ejemplo
              <code>1 Y NO (2 O 3)</code>. <i>Contar filas</i> dice cuántas cumplen y muestra las primeras. La salida termina en
              <code>_filtrado</code> y no reemplaza a la completa. <i>Vista de salida</i> muestra las primeras filas tal como
              van a quedar.</li>
              <li><b>Limpiar los datos (opcional):</b> en <i>Preparar salida → Limpieza</i> elegí uno o varios campos y
              <i>Agregar acción…</i>: quitar espacios, HTML o tildes; convertir en número o fecha, como <code>$ 1.234,56</code> en
              <code>1234,56</code>, o en verdadero o falso; completar los vacíos con el promedio, la mediana, el valor más frecuente o uno fijo; redondear,
              tratar los valores atípicos, <b>reemplazar valores</b> con una tabla de lo que dice y lo que debe decir, o completar
              con el valor de la fila anterior. El promedio, la mediana y los demás cálculos usan <b>todas las filas del archivo</b>,
              aunque haya un filtro. <i>Revisar sugerencias</i> muestra, según una muestra, lo que propone la aplicación, y también
              qué columnas no conviene exportar porque están vacías, casi vacías o tienen un solo valor. Nada se aplica solo. El campo
              original no cambia: el resultado va en otra columna, <code>&lt;CAMPO&gt;_LIMPIO</code>. Lo que no se puede
              convertir queda vacío y se avisa.</li>
              <li><b>Quitar o marcar filas (opcional):</b> en <i>Limpieza → Filas</i>, <i>Buscar</i> encuentra las filas repetidas, en toda la fila
              o en los campos que elijas, y las que tienen un valor atípico. Se quitan solo si lo elegís: de las repetidas puede quedar
              la primera, la última o la de mayor valor en un campo. <i>Marcar</i> no quita nada: agrega una columna que dice cuáles son. Se comparan los valores ya limpios. <i>Guardar las quitadas aparte…</i> las deja en otro archivo.</li>
              <li><b>Cambiar un campo (opcional):</b> doble clic en <i>Nombre en la salida</i>, o F2, para
              escribir otro nombre. Si el campo guarda un número y un texto, como <code>1234,5</code> y
              <code>$ 1.234,50</code>, con <i>Cambiar campo…</i> se elige cuál exportar, o los dos.</li>
              <li><b>Elegir formato y carpeta:</b> en la sección <i>Convertir</i>.
                <ul>
                  <li><b>Parquet (.parquet):</b> ideal para analítica rápida (DuckDB/Python/Spark),
                  tipado estricto y máxima compresión (<code>zstd</code> recomendada).</li>
                  <li><b>CSV (.csv / .zip / .csv.gz / .csv.zst):</b> útil para Excel u otros sistemas.
                  Podés elegir el separador (<code>;</code>, <code>,</code>, <code>TAB</code>,
                  <code>|</code> u otro), compresión (ZIP compatible >4 GB, GZIP o ZSTD) y comillas
                  dobles automáticas (<i>En texto / saltos de línea</i>) para que los Enter dentro
                  de una nota larga <b>no rompan las filas</b>. Debajo de las opciones, la aplicación
                  avisa si el separador elegido aparece dentro de los textos y sugiere otro.</li>
                  <li><b>Excel (.xlsx):</b> un libro por archivo, con números, fechas y textos como tales. Entran hasta 1.048.575
                  filas: si hay más, ese archivo no se convierte y la aplicación lo avisa antes de empezar.</li>
                  <li><b>Base DuckDB (.duckdb):</b> una sola base con una tabla por cada elemento. Si uno falla, la
                  base no se guarda y la anterior queda como estaba.</li>
                  <li><b>Qué convertir:</b> se puede tildar una opción o varias. <b>Archivos procesados</b> son los
                  marcados, como quedaron en <i>Preparar salida</i>; <b>Consulta</b>, el resultado completo de la última;
                  <b>Archivos originales</b>, los marcados, completos y sin cambios. Cada tarjeta dice cuántas filas
                  tiene. Un archivo que no cambiaste sale una sola vez, aunque pidas las dos formas.</li>
                  <li><b>Qué se va a escribir</b> muestra cada archivo que se va a generar, si ya existe uno con ese
                  nombre, el <b>tamaño estimado</b> y el espacio libre en el disco.</li>
                </ul>
              </li>
              <li><b>Ejecutar y revisar:</b> hacé clic en <i>Convertir</i> (o <i>Solo inspeccionar</i>
              para revisar estructura sin escribir archivos). Seguí el progreso en tiempo real o cancelá
              sin dejar archivos corruptos. Al terminar, la aplicación pasa a <i>Resultados</i>; con
              <i>Guardar campos…</i> se exporta el detalle a CSV. Desde ahí podés volver a la configuración o empezar un
              <i>Nuevo lote</i>, que vacía la lista y conserva las opciones de salida.</li>
            </ol>

            <h3 style="color:%TEXTO%; margin-bottom:4px;">Recetas y conversiones repetidas</h3>
            <p style="margin-top:4px;"><b>Recetas → Guardar como receta…</b> guarda los archivos incluidos, sus campos y
            filtros, y las opciones de salida, para repetir la conversión igual. <b>Copiar comando para programarla</b>
            sirve para ejecutarla desde el Programador de tareas de Windows, sin abrir la ventana.
            <b>Convertir solo si cambió</b> omite los QVD que siguen iguales. <b>Guardar constancia</b> deja un archivo con
            la huella SHA-256 del QVD y de la salida, las filas, los filtros y el nivel de verificación.</p>

            <h3 style="color:%TEXTO%; margin-bottom:4px;">Consultar sin convertir</h3>
            <p style="margin-top:4px;">En la sección <i>Consultar</i>, cada archivo de la lista es una tabla y se puede
            consultar con SQL. <b>Ejemplos</b> escribe consultas frecuentes: contar por campo, buscar duplicados, cruzar dos
            archivos, unir varios con los mismos campos, convertir tipos o numerar y acumular filas. Si la consulta tiene un
            error, lo marca y, cuando sabe cómo se arregla, ofrece <b>Corregir</b>. Se muestran las primeras 1.000 filas; <b>Elegir formato y guardar…</b> lleva a
            <i>Convertir</i> para guardarlas todas, en Parquet, CSV, Excel o una base DuckDB. Las consultas usan solo las filas que cumplen
            los filtros de <i>Preparar salida</i>; para usar todas, elegí <b>Originales completos</b>. Las tablas con filtro tienen el ícono en naranja. Los campos y las
            limpiezas elegidos ahí no se aplican. Una
            consulta solo puede leer los archivos de la lista.</p>

            <h3 style="color:%TEXTO%; margin-bottom:4px;">Atajos de teclado</h3>
            <p style="margin-top:4px;"><b>Ctrl+O</b> agregar archivos · <b>Ctrl+Mayús+O</b> agregar carpeta ·
            <b>Supr</b> quitar el archivo seleccionado · <b>Ctrl+Enter</b> convertir, o ejecutar la consulta ·
            <b>Ctrl+Tab</b> pasar a la sección siguiente · <b>Ctrl+B</b> ocultar o mostrar la lista · <b>Ctrl+Mayús+B</b>, el panel de la derecha · <b>Mayús+Esc</b> cancelar el proceso · <b>F1</b> ayuda</p>

            <h3 style="color:%TEXTO%; margin-bottom:4px;">Rendimiento</h3>
            <p style="margin-top:4px;">La conversión usa todos los núcleos de la PC: comprime el ZIP en varios
            hilos y limpia el HTML en varios procesos. En una PC con pocos núcleos funciona igual, aunque tarda
            más. El registro de ejecución indica cuántos usó.</p>
            <h3 style="color:%TEXTO%; margin-bottom:4px;">Actualizaciones</h3>
            <p style="margin-top:4px;"><b>Ayuda → Buscar actualizaciones…</b> consulta en GitHub si hay una versión nueva.
            Si la hay, muestra las novedades y pregunta antes de instalarla. Al aceptar, descarga la versión,
            comprueba que el archivo sea el publicado, cierra la aplicación, la actualiza con su guía y la
            vuelve a abrir. Si algo falla, vuelve a la versión anterior. Además, conserva la versión anterior
            en una carpeta al lado, terminada en <code>.anterior</code>. Al abrirse, la aplicación
            consulta el número de la última versión y, si hay una nueva, lo avisa debajo del nombre, sin interrumpir. No
            envía datos tuyos ni de los archivos. Se puede desactivar acá abajo.</p>

            <h3 style="color:%TEXTO%; margin-bottom:4px;">Portabilidad</h3>
            <p style="margin-top:4px;">Copiando la carpeta completa donde está <code>ConversorQVD.exe</code>
            (junto con su subcarpeta <code>_internal</code> y la guía de uso) podés ejecutarla en cualquier PC
            Windows 64 bits sin instalar Python ni dependencias.</p>
            """.replace("%VERSION%", cqvd.__version__).replace("%ACENTO%", tema.ACTION_DARK).replace("%TEXTO%", tema.TEXT)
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



MODERN_QSS = tema.stylesheet(
    arrow=_resource_path("assets/ui_flecha.png").as_posix(), check=_resource_path("assets/ui_tilde.png").as_posix()
)


# ============================================================================
# 2. Estado de entrada y trabajadores en segundo plano (QThread)
# ============================================================================


def _file_stamp(path: Path) -> Optional[tuple[int, int]]:
    try:
        st = os.stat(path)
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


@dataclass
class QvdFileItem:
    """Un QVD de la lista y todo lo que se eligió para su salida."""

    path: Path
    header: cqvd.QvdHeader
    included: bool = True
    clean_cols: set[str] = field(default_factory=set)  # campos que se limpian
    clean_ops: dict[str, tuple[str, ...]] = field(default_factory=dict)  # con qué; los que no están, solo HTML
    numeric_cols: set[str] = field(default_factory=set)
    excluded: set[str] = field(default_factory=set)  # campos que no se exportan
    new_fields: list[str] = field(default_factory=list)  # aparecieron al releer el archivo y falta mirarlos
    row_filter: filtros.RowFilter = field(default_factory=filtros.RowFilter)  # solo las condiciones
    row_rules: filas.RowDrop = field(default_factory=filas.RowDrop)  # lo elegido en Limpieza: filas repetidas o con atípicos que se quitan
    drop_clean: bool = True  # se comparan los valores limpios: «Ana » y «Ana» son la misma
    kinds: dict[str, str] = field(default_factory=dict)  # tipo de cada campo para el filtro; se lee al usarlo
    renames: dict[str, str] = field(default_factory=dict)  # nombre original: nombre en la salida
    duals: dict[str, str] = field(default_factory=dict)  # campos de los que se exporta el número o ambos
    dual_fields: set[str] = field(default_factory=set)  # campos que guardan número y texto
    rules: list[calidad.Rule] = field(default_factory=list)  # reglas de calidad; algunas quitan o marcan filas
    quality: Optional[calidad.Report] = None  # última comprobación de las reglas
    rows_found: tuple[Any, Any] = (None, None)  # último filtro contado y las filas que salen
    counted: tuple[Any, list[int], Any] = (None, [], None)  # ese filtro, cuántas cumplen cada condición y qué se encontró
    looked: tuple[Any, Any] = (None, None)  # última búsqueda de repetidas y atípicos: qué se buscó y qué se encontró
    looked_with: Any = None  # las reglas con las que se resolvió
    stamp: Any = field(init=False)  # tamaño y fecha del archivo al leer la cabecera
    failed_stamp: Any = field(init=False, default=None)  # los de un cambio que no se pudo leer, para avisarlo una vez

    def __post_init__(self) -> None:
        self.stamp = _file_stamp(self.path)

    def reload(self, header: Optional[cqvd.QvdHeader] = None, stamp: Optional[tuple[int, int]] = None) -> str:
        """Vuelve a leer la cabecera y descarta lo calculado con la anterior. Lo que se preparó a mano se conserva.

        Si se habían elegido los campos a exportar, los nuevos no se suman solos: es lo mismo que hace una receta.
        Devuelve qué campos aparecieron o faltan ('' si son los mismos). `header` y `stamp`: si ya se leyeron aparte.
        """
        before = [fh.name for fh in self.header.fields]
        if header is None:
            stamp, header = _file_stamp(self.path), cqvd.parse_qvd_header(self.path)
        self.header = header
        names = [fh.name for fh in self.header.fields]
        fresh, gone = [n for n in names if n not in before], [n for n in before if n not in names]
        self.new_fields = [n for n in self.new_fields if n in names] + fresh
        parts = []
        if fresh:
            does = "no se exporta" if self.excluded else "se exporta"
            parts.append(f"campo nuevo que {does}: {fresh[0]}" if len(fresh) == 1 else f"campos nuevos que {does}n: {', '.join(fresh)}")
        if self.excluded:
            self.excluded |= set(fresh)
        if gone:
            parts.append(f"ya no {'está' if len(gone) == 1 else 'están'} {', '.join(gone)}")
        self.numeric_cols, self.dual_fields = cqvd.find_numeric_fields(self.header), cqvd.find_dual_fields(self.header)
        self.kinds, self.quality, self.matched, self.counted, self.stamp = {}, None, None, (None, [], None), stamp
        return "; ".join(parts)

    def set_exported(self, names: set[str], on: bool) -> None:
        self.excluded = self.excluded - names if on else self.excluded | names
        self.new_fields = []  # quien elige los campos ya los vio

    def new_fields_note(self) -> str:
        """Para el plan: qué pasa con los campos que aparecieron desde que se preparó la salida."""
        if not self.new_fields:
            return ""
        out = [n for n in self.new_fields if n in self.excluded]
        return f"Campos nuevos {'sin exportar' if out else 'que se exportan'}: {', '.join(out or self.new_fields)}"

    @property
    def export_cols(self) -> Optional[list[str]]:
        """Campos a exportar, o None si son todos."""
        return [fh.name for fh in self.header.fields if fh.name not in self.excluded] if self.excluded else None

    @property
    def exported_duals(self) -> list[str]:
        """Campos de los que sale el número."""
        return sorted(self.duals.keys() - self.excluded)

    @property
    def active_filter(self) -> Optional[filtros.RowFilter]:
        """Las condiciones y las filas que se quitan o se marcan. None: salen todas, sin nada agregado."""
        drop = self.drop_rules.active
        if drop is None:
            return self.row_filter if self.row_filter.conditions else None
        return replace(self.row_filter, drop=drop)

    @property
    def drop(self) -> filas.RowDrop:
        """Qué filas se quitan o se marcan: lo elegido en Limpieza y lo que hacen las reglas de Calidad."""
        return replace(self.row_rules, checks=tuple(rule for rule in self.rules if rule.action))

    @drop.setter
    def drop(self, drop: filas.RowDrop) -> None:
        self.row_rules = replace(drop, checks=())

    @property
    def query_filter(self) -> Optional[filtros.RowFilter]:
        """Lo que quita filas, sin las columnas que solo las marcan. None: salen todas."""
        rule = self.active_filter
        return rule.rows_only if rule is not None else None

    @property
    def rows_problem(self) -> str:
        """Qué le falta al filtro o a las reglas de filas ('' si nada, o si todavía no se leyeron los tipos)."""
        if self.active_filter is not None and self.kinds:
            try:
                filtros.validate(self.active_filter, self.kinds)
            except filtros.FilterError as exc:
                return str(exc)
        return ""

    @property
    def drop_rules(self) -> filas.RowDrop:
        """Las reglas para quitar filas, con las limpiezas de los campos si se comparan los valores limpios."""
        return replace(self.drop, clean=tuple(self.clean_specs.items())) if self.drop_clean else self.drop

    @property
    def matched(self) -> Optional[Any]:
        """Filas que salen con lo elegido ahora (None: sin contar)."""
        if self.active_filter is not None and (self.rows_found[1] is None or self.rows_found[0] != self.active_filter):
            self._reuse_search()
        return self.rows_found[1] if self.rows_found[1] is not None and self.rows_found[0] == self.active_filter else None

    @matched.setter
    def matched(self, rows: Optional[Any]) -> None:
        self.rows_found = (self.active_filter, rows)

    @property
    def filtered(self) -> Optional[int]:
        """Filas que cumplen las condiciones, antes de quitar repetidas o atípicos (None: sin contar)."""
        if self.matched is None:
            return None
        found = self.counted[2] if self.counted[0] == self.active_filter else None
        return found.filtered if self.drop.only_removes is not None and found is not None else len(self.matched)

    @property
    def found(self) -> Optional[filas.Findings]:
        """Lo encontrado al buscar filas repetidas y atípicos, si sigue sirviendo para las reglas de ahora."""
        rules, found = self.looked
        if found is None or rules != (self.row_filter, self.drop_rules.search):
            return None
        if self.looked_with != self.drop_rules:
            self._reuse_search()
        return self.looked[1]

    def keep_search(self, found: filas.Findings) -> None:
        self.looked, self.looked_with = ((self.row_filter, self.drop_rules.search), found), self.drop_rules

    def _reuse_search(self) -> None:
        """Con lo que ya se buscó, qué filas salen si solo cambió qué se hace con ellas."""
        rules, found = self.looked
        if found is None or found.search is None or rules != (self.row_filter, self.drop_rules.search):
            return
        rows, found = found.search.choose(self.drop_rules)
        self.keep_search(found)
        if self.active_filter is not None:
            self.rows_found = (self.active_filter, rows)
            same = self.counted[0] is not None and replace(self.counted[0], drop=None) == self.row_filter
            self.counted = (self.active_filter, self.counted[1] if same else [], found)

    @property
    def mark_columns(self) -> dict[str, str]:
        """Columnas que dicen qué filas son repetidas o tienen atípicos, con el nombre que llevan en la salida."""
        if not self.drop.marks:
            return {}
        try:
            taken = [column for columns in self.output_names().values() for column in columns]
        except cqvd.SelectionError:
            taken = []
        return filas.mark_names(self.drop, taken)

    @property
    def output_width(self) -> int:
        """Cuántas columnas tiene la salida; lanza `SelectionError` si algún nombre no sirve."""
        return sum(map(len, self.output_names().values())) + len(self.drop.marks)

    @property
    def is_partial(self) -> bool:
        return bool(self.excluded or self.query_filter is not None)

    @property
    def is_untouched(self) -> bool:
        """Si la salida no tiene nada distinto del QVD: ni campos de menos, filtros, limpiezas, nombres o formatos elegidos."""
        return not (self.is_partial or self.drop.marks or self.clean_cols or self.renames or any(mode != "ambos" for mode in self.duals.values()))

    @property
    def matched_each(self) -> list[int]:
        """Filas que cumplen cada condición por separado; vacía si no se contaron con el filtro actual."""
        return self.counted[1] if self.matched is not None and self.counted[0] == self.active_filter else []

    def filtered_fields(self) -> dict[str, str]:
        """Campos que usa el filtro, con sus condiciones."""
        found: dict[str, list[str]] = {}
        for cond in self.active_filter.conditions if self.active_filter is not None else ():
            found.setdefault(cond.field, []).append(filtros.describe_condition(cond, self.kinds.get(cond.field, filtros.TEXTO)))
        return {name: "; ".join(parts) for name, parts in found.items()}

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

    def changed(self, name: str, new: str, dual: str) -> tuple[dict[str, str], dict[str, str]]:
        """Los nombres y los modos de salida, con el cambio de un campo."""
        renames = {k: v for k, v in self.renames.items() if k != name} | ({name: new} if new != name else {})
        duals = {k: v for k, v in self.duals.items() if k != name} | ({name: dual} if dual != "texto" else {})
        return renames, duals

    def change_problem(self, name: str, new: str, dual: str) -> str:
        """Por qué un campo no puede salir con ese nombre y ese modo ('' si puede)."""
        try:
            self.output_names(*self.changed(name, new, dual))
        except cqvd.SelectionError as exc:
            return str(exc)
        return ""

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
            {name: ops for name, ops in self.clean_specs.items() if ops != limpieza.HTML},
        )

    def apply_recipe(self, recipe: recetas.FileRecipe) -> None:
        """Copia la selección de una receta. Hay que comprobar antes que no falten campos."""
        self.excluded = set() if recipe.export is None else {fh.name for fh in self.header.fields} - set(recipe.export)
        self.clean_cols = {fh.name for fh in self.header.fields if fh.name in recipe.clean and not self.clean_blocker(fh)}
        self.clean_ops = {name: ops for name, ops in recipe.clean_ops.items() if name in self.clean_cols}
        self.rules, self.quality, self.new_fields = list(recipe.rules), None, []
        rules = recipe.row_filter or filtros.RowFilter()
        self.row_filter, self.drop = replace(rules, drop=None), replace(rules.drop or filas.RowDrop(), clean=())
        # Una receta sin limpiezas en esos campos no dice nada: ahí las dos formas dan lo mismo.
        self.drop_clean = True
        self.drop_clean = bool(rules.drop is None or rules.drop.clean or self.active_filter is None or not self.active_filter.drop.clean)
        self.renames, self.duals, self.matched = dict(recipe.renames), dict(recipe.duals), None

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
        if recipe.row_filter is not None and recipe.row_filter.drop is not None:
            recipe.row_filter = replace(recipe.row_filter, drop=replace(recipe.row_filter.drop, checks=()).active)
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

    @property
    def clean_specs(self) -> limpieza.Specs:
        """Las limpiezas de cada campo, en el orden del archivo."""
        return {name: self.clean_ops.get(name, limpieza.HTML) for name in self.ordered_clean_cols}

    def set_clean(self, name: str, ops: tuple[str, ...]) -> None:
        self.clean_ops.pop(name, None)
        (self.clean_cols.add if ops else self.clean_cols.discard)(name)
        if ops and ops != limpieza.HTML:
            self.clean_ops[name] = ops

    def clean_blocker(self, fh: cqvd.QvdFieldHeader) -> str:
        """Motivo por el que un campo no se puede limpiar ('' si se puede)."""
        clean_name = f"{fh.name}_LIMPIO".lower()
        if any(f.name.lower() == clean_name for f in self.header.fields):
            return "ya existe"
        return ""


@dataclass
class Output:
    """Algo que se va a escribir: un archivo procesado, el resultado de la consulta o un original."""

    kind: str  # "files", "query" u "originals"
    item: Optional[QvdFileItem]  # None en la consulta
    stem: str  # nombre sin extensión; en una base, el de la tabla
    path: Path
    single: bool = False  # se pidió procesado y original, pero no tiene cambios: va una sola vez


APP_ID = "ConversorQVD.Aplicacion"
QUERY_LABEL = "Resultado de la consulta"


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

        try:
            if self.options["output_format"] == "duckdb" and not self.options["inspect_only"]:
                results = self._build_database()
            for idx, item in enumerate(self.tasks if not results else ()):
                qvd_path: Path = item["path"]
                if self.cancel_event.is_set():
                    results.append(
                        {
                            "qvd_path": str(qvd_path),
                            "output_path": "",
                            "status": "CANCELLED",
                            "error": "Cancelado antes de iniciar archivo.",
                            "elapsed_seconds": 0.0,
                            **self._tag(idx),
                        }
                    )
                    continue

                results.append(self._convert(idx, self.options))
                results[-1].update(self._tag(idx))
                self.file_finished.emit(idx, results[-1])
        except Exception as exc:  # fuera de un archivo: el lote termina igual, para que la ventana no quede ocupada
            self.log_line.emit("[ERROR] El proceso se interrumpió.\nDetalle técnico:\n" + traceback.format_exc().rstrip())
            results = self._interrupted(results, exc)
        finally:
            stream.flush()
            sys.stdout = orig_out
            sys.stderr = orig_err

        elapsed = time.perf_counter() - t0
        self.batch_finished.emit(results, elapsed)

    def _interrupted(self, results: list[dict[str, Any]], exc: Exception) -> list[dict[str, Any]]:
        """Un resultado por tarea: los que ya había y, en las demás, el error que frenó el lote."""
        failed = {
            "status": "ERROR", "error": f"{type(exc).__name__}: {exc}", "elapsed_seconds": 0.0, "output_path": "",
            "user_message": f"El proceso se interrumpió por un error inesperado. {cqvd.describe_error(exc)}",
        }
        done = {r["task"]: r for r in results if "task" in r}
        return [
            done.get(i) or {**failed, "qvd_path": str(t["path"]), "task": i, "label": t.get("label", ""), "filters": t.get("filters", {}),
                            "sql": t.get("sql", "")}
            for i, t in enumerate(self.tasks)
        ]

    def _build_database(self) -> list[dict[str, Any]]:
        """Todos los archivos a una sola base. Cada uno pasa antes por un Parquet temporal."""
        options = {
            **self.options, "output_format": "parquet", "compression": "snappy", "skip_existing": False,
            "only_changed": False, "save_receipt": False, "save_report": False,
        }
        total, share = len(self.tasks), 0.85  # el resto del avance de cada archivo es la copia a su tabla

        def progress(idx: int, frac: float, text: str) -> None:
            self.file_progress.emit(idx, total, {
                "file": self.tasks[idx]["path"].name, "stage": "database", "pct": share + (1 - share) * frac, "message": text,
            })

        results = base_duckdb.build(
            self.options["database"], [task["table"] for task in self.tasks],
            lambda idx, folder: {
                **self._convert(idx, {**options, "output_dir": folder}, share), **self._tag(idx),
            },
            self.file_finished.emit, self.cancel_event.is_set, progress,
        )
        done = len(results)
        for idx, task in enumerate(self.tasks):
            if idx >= done:
                results.append({"status": "CANCELLED", "error": "Cancelado antes de iniciar archivo.", "elapsed_seconds": 0.0})
            for key, value in {"qvd_path": str(task["path"]), **self._tag(idx)}.items():
                results[idx].setdefault(key, value)
        return results

    def _convert(self, idx: int, options: dict[str, Any], share: float = 1.0) -> dict[str, Any]:
        """Convierte un archivo. Un error queda en el resultado, para que siga el resto del lote."""
        item, total = self.tasks[idx], len(self.tasks)
        qvd_path: Path = item["path"]
        self.file_started.emit(idx, total, item["label"])
        if item["kind"] == "query":
            return self._convert_query(idx, options, share)

        def _on_prog(payload: dict[str, Any]) -> None:
            self.file_progress.emit(idx, total, {**payload, "pct": payload.get("pct", 0.0) * share})

        t_file = time.perf_counter()
        try:
            return cqvd.process_qvd_file(
                qvd_path=qvd_path,
                output_dir=options["output_dir"],
                compression=options["compression"],
                target_chunk_mb=options["target_chunk_mb"],
                inspect_only=options["inspect_only"],
                skip_existing=options["skip_existing"],
                skip_verify=options["skip_verify"],
                skip_profile=options["skip_profile"],
                verify_samples=options["verify_samples"],
                verify_full=options["verify_full"],
                save_report=options["save_report"],
                clean_html_auto=False,
                clean_html_cols=item["clean_cols"],
                progress_callback=_on_prog,
                cancel_event=self.cancel_event,
                output_format=options["output_format"],
                csv_sep=options["csv_sep"],
                csv_compression=options["csv_compression"],
                csv_quoting=options["csv_quoting"],
                csv_extras=options["csv_extras"],
                include_values=options["include_values"],
                output_stem=item.get("output_stem"),
                export_cols=item.get("export_cols"),
                row_filter=item.get("row_filter"),
                renames=item.get("renames"),
                dual_modes=item.get("duals"),
                only_changed=options["only_changed"],
                save_receipt=options["save_receipt"],
            )
        except Exception as exc:
            res = {
                "qvd_path": str(qvd_path),
                "output_format": options["output_format"],
                "inspect_only": options["inspect_only"],
                "status": "PERMISSION_ERROR" if isinstance(exc, PermissionError) else "ERROR",
                "error": f"{type(exc).__name__}: {exc}",
                "user_message": cqvd.describe_error(exc),
                "elapsed_seconds": time.perf_counter() - t_file,
            }
            self.log_line.emit(f"[ERROR] {qvd_path.name}: {res['user_message']}")
            self.log_line.emit("Detalle técnico:\n" + traceback.format_exc().rstrip())
            return res

    def _tag(self, idx: int) -> dict[str, Any]:
        """Qué se pidió, para contarlo en Resultados aunque la tarea no haya terminado."""
        task = self.tasks[idx]
        return {"task": idx, "label": task["label"], "filters": task["filters"], "sql": task.get("sql", "")}

    def _convert_query(self, idx: int, options: dict[str, Any], share: float) -> dict[str, Any]:
        """Guarda el resultado completo de la consulta y lo describe igual que un archivo convertido."""
        item, total, start = self.tasks[idx], len(self.tasks), time.perf_counter()
        path = item["target"] if options["database"] is None else options["output_dir"] / f"consulta_{idx}.parquet"
        res = {"kind": "query", "qvd_path": str(item["path"]), "output_format": options["output_format"], "output_path": str(path)}
        if options["skip_existing"] and path.exists():
            return {**res, "status": "SKIPPED", "elapsed_seconds": 0.0}
        last = [0.0]

        def report(text: str) -> None:
            now = time.monotonic()
            if now - last[0] >= 0.1:  # el motor avisa en cada lote: la ventana no necesita tantos
                last[0] = now
                self.file_progress.emit(idx, total, {"file": item["label"], "stage": "query", "pct": 0.0, "message": text})

        extra = {"compression": options["compression"]}
        if options["output_format"] == "csv":
            extra = {k: options[k] for k in ("csv_sep", "csv_quoting", "csv_extras")}
        try:
            done = consultas.export(
                consultas.make_tables(item["paths"], item["row_filters"]), item["sql"], path, self.cancel_event, report,
                kept=item.get("kept"), **extra
            )
        except cqvd.ConversionCancelledError as exc:
            return {**res, "status": "CANCELLED", "error": str(exc), "elapsed_seconds": time.perf_counter() - start}
        except Exception as exc:
            text = str(exc) if isinstance(exc, consultas.QueryError) else cqvd.describe_error(exc)
            self.log_line.emit(f"[ERROR] {item['label']}: {text}")
            self.log_line.emit("Detalle técnico:\n" + traceback.format_exc().rstrip())
            return {**res, "status": "ERROR", "error": f"{type(exc).__name__}: {exc}", "user_message": text,
                    "elapsed_seconds": time.perf_counter() - start}
        self.file_progress.emit(idx, total, {"file": item["label"], "stage": "query", "pct": share, "message": "Guardada"})
        return {
            **res, "status": "OK", "no_of_records": done.rows, "output_size_bytes": done.size, "elapsed_seconds": done.seconds,
            "query_filtered": done.filtered, "query_unfiltered": item["unfiltered"], "query_notices": done.notices,
            "profiles": [
                {"name": name, "xml_format": "(consulta)", "symbol_summary": "—", "parquet_type": kind, "total_rows": done.rows,
                 "null_count": nulls, "recommendation": "", "notes": ""}
                for name, kind, nulls in done.fields
            ],
        }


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

    def __init__(self, key: str, path: Path, clean: limpieza.Specs) -> None:
        super().__init__()
        self.key = key
        self.path = path
        self.clean = clean
        self.cancel_event = threading.Event()

    def run(self) -> None:
        stats, error = None, ""
        try:
            stats = analisis.compute_field_stats(self.path, self.cancel_event, self.progress.emit, self.clean)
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

    def __init__(self, path: Path, row_filter: filtros.RowFilter, examples: int = 0) -> None:
        """`examples`: cuántos grupos de filas repetidas traer, para mostrarlos aunque no se quiten."""
        super().__init__()
        self.found, self.examples = filas.Findings(), examples
        self.path = path
        self.row_filter = row_filter
        self.each: list[int] = []  # filas que cumplen cada condición
        self.cancel_event = threading.Event()

    def run(self) -> None:
        rows, error = None, None
        try:
            rows = filtros.count_rows(self.path, self.row_filter, self.cancel_event, self.progress.emit, self.each, self.found, self.examples)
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
    status = pyqtSignal(str)  # está esperando a la red o reintenta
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
                cancel_event=self.cancel_event, status=self.status.emit,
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


# Vistas del archivo elegido, en el orden de `fields_stack`
FIELDS_VIEW, STATS_VIEW, PREVIEW_VIEW, FILTER_VIEW, QUALITY_VIEW, OUTPUT_VIEW, TECH_VIEW, CLEAN_VIEW, COMPARE_VIEW = range(9)
FILES, EXPLORE, PREPARE, QUERY, CONVERT, RESULTS = range(6)  # secciones, en el orden de la barra superior
CLEAN_BLOCKERS = {  # lo que devuelve `clean_blocker`, explicado en Limpieza
    "ya existe": "el archivo ya tiene una columna con ese nombre y _LIMPIO al final",
}
SECTION_VIEWS = {  # Explorar muestra el original; Preparar salida, lo que se va a exportar
    EXPLORE: (PREVIEW_VIEW, STATS_VIEW, QUALITY_VIEW, TECH_VIEW, COMPARE_VIEW),
    PREPARE: (FIELDS_VIEW, CLEAN_VIEW, FILTER_VIEW, OUTPUT_VIEW),
}
QUICK_ROWS = 2_000_000  # hasta cuántas filas se vuelven a buscar solas las repetidas al cambiar una regla
SIDE_WIDTH, SIDE_NARROW, SIDE_MIN, SIDE_MAX = 300, 240, 230, 600  # ancho de la lista de archivos
NAME_COL = 6  # columna de la tabla de campos con el nombre de salida; se ve al lado del original


class MainWindow(QMainWindow):
    """Ventana principal moderna de ConversorQVD."""

    disk_changed = pyqtSignal()

    def __init__(self, settings: Optional[QSettings] = None) -> None:
        """`settings` guarda carpeta, formato y ventana entre sesiones; sin él no se lee ni escribe nada."""
        super().__init__()
        self._settings = settings
        self._warn_on_close = settings is not None  # las ventanas del recorrido y de las pruebas no tienen nada que cuidar
        self._saved_work: dict[str, str] = {}  # lo preparado en cada archivo, como quedó en la última receta guardada o abierta
        self._disk_check: Optional[threading.Thread] = None
        self.disk_changed.connect(self._reload_changed)
        self.setWindowTitle(f"ConversorQVD {cqvd.__version__}")
        self.setMinimumSize(880, 420)
        ayudas_qt.resize_to_screen(self, 1260, 840)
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
        self._tables_cache: list[consultas.Table] = []  # tablas de los originales, para el plan de Convertir
        self._query_run: Optional[dict[str, Any]] = None  # última consulta ejecutada: qué la define y qué dio
        self._tally_worker: Optional[QuickWorker] = None  # cuenta las filas que faltan saber en Convertir
        self._tally_failed: set[str] = set()  # lo que no se pudo contar: no se insiste
        self._query_unfiltered = False  # se eligió no aplicar los filtros cargados
        self._query_status: Optional[dict[str, str]] = None  # último cierre, para la barra inferior
        self._panel_item: Optional[QvdFileItem] = None
        self._panel_kinds: dict[str, str] = {}
        self._detect_task: Optional[registro.Task] = None
        self._scan_task: Optional[registro.Task] = None
        self._preview_worker: Optional[QuickWorker] = None
        self._sample_worker: Optional[QuickWorker] = None
        self._values_worker: Optional[QuickWorker] = None
        self._values_wanted: list[tuple[str, Path, str, tuple[str, ...]]] = []
        self._clean_values: dict[tuple[str, str, tuple[str, ...]], tuple[str, ...]] = {}  # limpiezas ya calculadas, por archivo y campo
        self._estimate_worker: Optional[QuickWorker] = None
        # Resultados por archivo; la clave incluye tamaño y fecha, para no mostrar datos de una versión anterior.
        self._stats: dict[str, list[analisis.FieldStats]] = {}
        self._after_stats: Optional[Callable[[], None]] = None  # qué sigue cuando terminan las estadísticas
        self._quality_item: Optional[QvdFileItem] = None
        self._compare_done: Callable[[Any], str] = str
        self._compare_failed: Callable[[str], None] = lambda _text: None
        self._compare_stamps: list[str] = []  # los dos archivos, como estaban al comparar
        self._rows_worker: Optional[QuickWorker] = None  # filas de ejemplo de Calidad y de Filtrar
        self._tour: Optional[recorrido.Tour] = None
        # Las ventanas de práctica se ocultan y no se destruyen: Python podría hacerlo desde un hilo y cerrar el programa.
        self._tour_windows: list[QMainWindow] = []
        self._rows_open = ""  # pedido de más filas que todavía se está leyendo
        self._rules_shown: tuple[Any, dict[str, str]] = (None, {})  # archivo y tipos que muestra el panel de calidad
        self._previews: dict[str, Any] = {}
        self._samples: dict[str, Any] = {}  # muestra de cada campo para la limpieza, o el error
        self._estimate_seq = 0
        # Por archivo incluido: bytes estimados y (unidad, bytes libres) de su carpeta de salida.
        self._estimated: Optional[list[tuple[int, Optional[tuple[str, int]]]]] = None
        self._existing: Optional[list[tuple[bool, bool]]] = None  # por archivo incluido: ya existe, y tiene constancia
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

        # Control que tenía el foco al empezar un proceso, y el que lo recibió al bloquearse.
        self._focus_moved: Optional[tuple[QWidget, Optional[QWidget]]] = None

        self._narrow = False
        self._side_hidden = False  # la persona ocultó la lista de archivos
        self._side_width = SIDE_WIDTH  # el que eligió con la ventana ancha

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(250)
        self._elapsed_timer.timeout.connect(self._on_elapsed_tick)

        self._build_ui()
        self._set_accessible_names()
        self._add_shortcuts()
        self.setStyleSheet(MODERN_QSS)
        self._on_format_changed()
        self._load_settings()
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.focusLost.connect(self._recover_focus)
        self._on_tab_changed()
        self.tbl_files.setFocus()  # si no, al abrir queda marcado «Ayuda», el primer botón

    # ------------------------------------------------------------------
    # Construcción de interfaz
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Las secciones se crean antes que su contenido; la barra con sus nombres va en la cabecera.
        self.tabs = navegacion.Sections()
        root.addWidget(self._build_header())

        self.side_panel = self._build_side_panel()
        self.fields_card = self._build_fields_card()
        self.files_page = FilesPage()
        self.files_page.recipe_requested.connect(self._pick_recipe)
        self.files_page.include_all_requested.connect(self._include_all)
        self.files_page.file_selected.connect(self.tbl_files.selectRow)
        self.files_page.file_opened.connect(lambda _row: self.tabs.setCurrentIndex(PREPARE))
        self.query_panel = QueryPanel(self._build_data_table(typed=True))
        self.query_panel.folder = lambda: str(next((o.path.parent for o in self._planned_outputs()), ""))
        self.query_panel.run_requested.connect(self._run_query)
        self.query_panel.btn_convert.clicked.connect(self._go_convert_query)
        self.query_panel.editor.textChanged.connect(self._sync_query_result)
        self.query_panel.cmb_rows.currentIndexChanged.connect(self._sync_query_result)
        self.tab_files = ayudas_qt.scrollable(self.files_page)
        self.tab_fields = ayudas_qt.scrollable(self.fields_card)
        self.tab_convert = ayudas_qt.scrollable(self._build_convert_page())
        self.tab_results = ayudas_qt.scrollable(self._build_results_tab())
        for page, text, icon in (
            (self.tab_files, "Archivos", "carpeta"), (self.tab_fields, "Explorar", "grafico"),
            (self.tab_fields, "Preparar salida", "ajustes"), (self.query_panel, "Consultar", "lupa"),
            (self.tab_convert, "Convertir", "convertir"), (self.tab_results, "Resultados", "verificado"),
        ):
            self.tabs.addTab(page, text, icon)

        body = self._body = QSplitter(Qt.Horizontal)
        body.setHandleWidth(4)
        body.setChildrenCollapsible(False)
        body.addWidget(self.side_panel)
        # La flecha va en el borde de la lista: si está oculta, queda en el borde de la ventana.
        self.btn_side = piezas.EdgeToggle()
        self.btn_side.clicked.connect(self._toggle_side_panel)
        content = QWidget()
        c_lay = QHBoxLayout(content)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(2)
        c_lay.addWidget(self.btn_side, 0, Qt.AlignVCenter)
        c_lay.addWidget(self.tabs, 1)
        body.addWidget(content)
        body.setStretchFactor(0, 0)
        body.setStretchFactor(1, 1)
        body.setSizes([SIDE_WIDTH, 940])
        body.splitterMoved.connect(self._on_side_resized)
        frame = QVBoxLayout()
        frame.setContentsMargins(10, 10, 10, 10)
        frame.addWidget(body)
        root.addLayout(frame, 1)

        # Barra de ejecución y progreso persistente
        progress_card = QFrame()
        progress_card.setObjectName("Footer")
        p_lay = self._footer_layout = QVBoxLayout(progress_card)
        p_lay.setContentsMargins(14, 10, 14, 10)
        p_lay.setSpacing(8)

        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        self.lbl_header_badge = QLabel("Preparado")
        self.lbl_header_badge.setObjectName("StatusBadge")
        info_row.addWidget(self.lbl_header_badge)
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

        self.btn_back = QPushButton("Volver a Convertir")
        self.btn_back.setToolTip("Ver los archivos y opciones para convertir de nuevo.")
        self.btn_back.clicked.connect(lambda: self.tabs.setCurrentIndex(CONVERT))
        self.btn_new_batch = QPushButton("Nuevo lote")
        self.btn_new_batch.setObjectName("AccentBtn")
        self.btn_new_batch.setToolTip("Vaciar la lista y los resultados. Conserva las opciones de salida.")
        self.btn_new_batch.clicked.connect(self._new_batch)

        self.btn_inspect = QPushButton("Solo inspeccionar")
        iconos.set_icon(self.btn_inspect, "inspeccionar")
        self.btn_inspect.setToolTip("Analiza cabeceras, símbolos y campos sin escribir archivos de salida.")
        self.btn_inspect.clicked.connect(lambda: self.start_batch(inspect_only=True))

        self.btn_convert = QPushButton("Convertir a Parquet")
        iconos.set_icon(self.btn_convert, "ejecutar", tema.ACTION_TEXT)
        self.btn_convert.setObjectName("PrimaryBtn")
        self.btn_convert.clicked.connect(self._convert)

        # Lleva a la sección que sigue; no hace falta usarlo para convertir.
        self.btn_next = QPushButton("")
        self.btn_next.setObjectName("PrimaryBtn")
        self.btn_next.clicked.connect(self._go_next)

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
        bar_and_btns.addWidget(self.btn_next)
        bar_and_btns.addWidget(self.btn_cancel)
        p_lay.addLayout(bar_and_btns)

        root.addWidget(progress_card)
        self._update_action_buttons()

    def _build_header(self) -> QWidget:
        header = QFrame()
        header.setObjectName("HeaderCard")
        rows = QVBoxLayout(header)
        rows.setContentsMargins(18, 0, 12, 0)
        rows.setSpacing(0)
        lay = QHBoxLayout()
        lay.setSpacing(8)
        rows.addLayout(lay)

        lbl_logo = QLabel()
        lbl_logo.setPixmap(iconos.pixmap("marca", tema.MINT, 26, self.devicePixelRatioF()))
        lbl_title = QLabel(f'Conversor<span style="color:{tema.MINT}">QVD</span>')
        lbl_title.setAccessibleName("ConversorQVD")
        lbl_title.setToolTip(f"ConversorQVD {cqvd.__version__}")
        lbl_title.setFont(ayudas_qt.font(QFont.Bold, tema.PT_BRAND))
        self.lbl_version = QLabel(f"v{cqvd.__version__}")
        self.lbl_version.setObjectName("HeaderVersion")

        self.btn_recipes = QPushButton("Recetas")
        iconos.set_icon(self.btn_recipes, "recetas", tema.SHELL_IDLE, tema.SHELL_DISABLED)
        self.btn_recipes.setObjectName("HelpBtn")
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

        self.btn_help = QPushButton("Ayuda")
        iconos.set_icon(self.btn_help, "ayuda", tema.SHELL_IDLE, tema.SHELL_DISABLED)
        self.btn_help.setObjectName("HelpBtn")
        help_menu = QMenu(self.btn_help)
        help_menu.setToolTipsVisible(True)
        self.act_help = help_menu.addAction("Cómo usar la aplicación\tF1", self._show_help)
        self.act_tour = help_menu.addAction("Recorrido guiado", lambda: self.start_tour())
        self.act_tour.setToolTip("Explica cada paso con carteles, en una ventana de práctica. Tus archivos no se tocan.")
        self.menu_tour = help_menu.addMenu("Recorrido por sección")
        for name in recorrido.SECTIONS:
            self.menu_tour.addAction(name, lambda n=name: self.start_tour(n))
        help_menu.addSeparator()
        self.act_update = help_menu.addAction("Buscar actualizaciones…", lambda: self.check_for_updates(self))
        self.act_update.setToolTip("Consulta en GitHub si hay una versión nueva. Antes de instalarla, pregunta.")
        self.btn_help.setMenu(help_menu)

        lay.addWidget(lbl_logo)
        lay.addWidget(lbl_title)
        lay.addWidget(self.lbl_version)
        lay.addStretch(1)
        lay.addWidget(self.tabs.tabBar(), 20)
        lay.addStretch(1)
        lay.addWidget(self.btn_recipes)
        lay.addWidget(self.btn_help)

        self.update_notice = UpdateNotice()
        self.update_notice.clicked.connect(lambda: self.check_for_updates(self))
        rows.addWidget(self.update_notice, 0, Qt.AlignLeft)
        return header

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.tabs.tabBar().set_width(self.width())
        self.lbl_version.setVisible(self.width() >= 1100)
        self.files_page.tiles.setVisible(self.height() >= 650)  # con poco alto, los totales le dejan lugar a la tabla
        self.convert_page.set_columns(2 if self.width() >= 1000 else 1)
        narrow = self.width() < 1080
        if narrow != self._narrow:  # solo al cruzar el límite, para respetar el ancho que haya elegido la persona
            self._narrow = narrow
            self._apply_side_width()
        low = self.height() < 650
        self._footer_layout.setContentsMargins(14, 6 if low else 10, 14, 6 if low else 10)
        self._footer_layout.setSpacing(4 if low else 8)
        for picture in self.tab_results.findChildren(KpiIcon):
            picture.setVisible(not low)

    def _apply_side_width(self) -> None:
        side = min(self._side_width, SIDE_NARROW) if self._narrow else self._side_width
        self._body.setSizes([side, max(1, self._body.width() - side)])

    def _on_side_resized(self) -> None:
        if not self._narrow:
            self._side_width = self.side_panel.width()

    def _toggle_side_panel(self) -> None:
        """Oculta o muestra la lista de archivos. La selección y las casillas no cambian."""
        if self.btn_side.isHidden():
            return  # la sección no usa la lista
        inside = self.side_panel.isAncestorOf(self.focusWidget()) if self.focusWidget() is not None else False
        self._side_hidden = not self._side_hidden
        if inside:
            self.btn_side.setFocus()  # el control que tenía el foco deja de verse
        self._show_side_panel()

    def _show_side_panel(self) -> None:
        # En Consultar ocupa su lugar la lista de tablas; al convertir solo una consulta, los archivos marcados no cuentan.
        query = self.tabs.currentIndex() == QUERY or (self.tabs.currentIndex() == CONVERT and not self._uses_list())
        self.side_panel.setVisible(not query and not self._side_hidden)
        self.btn_side.setVisible(not query)
        self.files_page.set_list_visible(not self._side_hidden)
        self.btn_side.describe(
            not self._side_hidden, "Mostrar lista" if self._side_hidden else "Ocultar lista",
            ("Vuelve a mostrar la lista de archivos" if self._side_hidden else "Oculta la lista de archivos, para ganar lugar") + " (Ctrl+B)",
        )

    def _panes(self) -> dict[int, "piezas.SidePane"]:
        """Las vistas que tienen un panel a la derecha."""
        return {STATS_VIEW: self.stats_pane, FILTER_VIEW: self.filter_panel.pane, QUALITY_VIEW: self.quality_panel.pane,
                CLEAN_VIEW: self.rows_panel.pane if self._rows_mode else self.clean_panel.pane, COMPARE_VIEW: self.compare_panel.pane}

    def _toggle_right_pane(self) -> None:
        pane = self._panes().get(self.fields_stack.currentIndex())
        if pane is not None and pane.isVisible():
            pane.toggle()

    def keyPressEvent(self, event) -> None:
        """Ctrl+Tab y Ctrl+Mayús+Tab recorren las secciones."""
        if event.modifiers() & Qt.ControlModifier and event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self.tabs.step(-1 if event.key() == Qt.Key_Backtab else 1)
        else:
            super().keyPressEvent(event)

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
        try:
            width = int(self._settings.value("ventana/ancho_lista", SIDE_WIDTH))
        except (TypeError, ValueError):
            width = SIDE_WIDTH
        self._side_width = max(SIDE_MIN, min(SIDE_MAX, width))
        self._side_hidden = str(self._settings.value("ventana/lista_oculta", "")) == "1"
        self._apply_side_width()
        self._show_side_panel()
        closed = str(self._settings.value("ventana/paneles_ocultos", "")).split()
        for view, pane in self._panes().items():
            pane.set_hidden(str(view) in closed)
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
        self._settings.setValue("ventana/ancho_lista", self._side_width)
        self._settings.setValue("ventana/lista_oculta", "1" if self._side_hidden else "0")
        self._settings.setValue("ventana/paneles_ocultos", " ".join(str(v) for v, pane in self._panes().items() if pane.hidden_side))
        self._settings.sync()

    def _on_tab_changed(self) -> None:
        section = self.tabs.currentIndex()
        self._show_side_panel()
        if section in SECTION_VIEWS:
            for i, button in enumerate(self.view_buttons):
                button.setVisible(i in SECTION_VIEWS[section])
            self._set_fields_view(self._section_view[section])
        self._refresh_query_tables()
        self._refresh_plan()
        self._update_bottom_bar()
        self._reset_status()
        if section == RESULTS:
            self._update_result_actions()
            self._filter_results_table()
            self._show_result_of_item()

    def _go_next(self) -> None:
        # Hace lo mismo que la solapa: lo tildado en Convertir no cambia solo.
        self.tabs.setCurrentIndex(PREPARE if self.tabs.currentIndex() == EXPLORE else CONVERT)

    def _update_bottom_bar(self, busy: Optional[bool] = None) -> None:
        """Muestra las acciones de la sección activa, y la barra de progreso solo durante un proceso."""
        busy = self._is_busy() if busy is None else busy
        section = self.tabs.currentIndex()
        self.btn_next.setText("Preparar salida" if section == EXPLORE else "Ir a Convertir")
        for widget, visible in (
            (self.progress_bar, busy),
            (self.lbl_note, not busy),
            (self.btn_inspect, section == FILES or (section == CONVERT and self._chosen("files"))),
            (self.btn_convert, section == CONVERT),
            (self.btn_next, section in (FILES, EXPLORE, PREPARE) and not busy),
            (self.btn_cancel, busy),
            (self.btn_back, section == RESULTS),
            (self.btn_new_batch, section == RESULTS and not busy),
        ):
            widget.setVisible(visible)
        self.btn_new_batch.setEnabled(bool(self.items or self.results))

    def _new_batch(self) -> None:
        if self._is_busy() or not self._confirm_loss("¿Empezar un lote nuevo?", self.items, "Empezar de nuevo"):
            return
        self._clear_results()
        self.txt_field_filter.clear()
        self.txt_res_filter.clear()
        self._clear_all_files()
        self._set_source("files")
        self.tabs.setCurrentIndex(FILES)

    def _clear_results(self) -> None:
        """Deja la pestaña de Resultados como al iniciar."""
        self.results.clear()
        self._outcome = None
        self.cmb_result_file.clear()
        self.tbl_batch.setRowCount(0)
        self.res_subtabs.setTabVisible(0, False)
        self._clear_result_detail()

    def _clear_result_detail(self, message: str = "") -> None:
        """Sin un resultado elegido no queda a la vista nada de otro. `message`: por qué no hay ninguno."""
        self.cmb_result_file.setCurrentIndex(-1)
        self.tbl_batch.blockSignals(True)
        self.tbl_batch.setCurrentCell(-1, -1)
        self.tbl_batch.clearSelection()
        self.tbl_batch.blockSignals(False)
        self.tbl_results.setRowCount(0)
        self._update_result_actions()
        self.lbl_result_msg.setText(message)
        self.lbl_result_msg.setVisible(bool(message))
        self._set_state(self.lbl_result_msg, "estado", "")
        self.lbl_verify_title.setText("Verificación")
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
            "tbl_output": "Primeras filas de la salida",
            "tbl_plan": "Qué se va a escribir",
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
        self.tabs.tabBar().setAccessibleName("Secciones principales")

    def _add_shortcuts(self) -> None:
        """Atajos de teclado; `click()` no hace nada si el botón está deshabilitado."""
        for keys, button, desc in (
            ("Ctrl+O", self.btn_add_files, "Agregar archivos .qvd"),
            ("Ctrl+Shift+O", self.btn_add_folder, "Agregar los .qvd de una carpeta"),
            ("Shift+Esc", self.btn_cancel, "Cancelar el proceso en curso"),
        ):
            QShortcut(QKeySequence(keys), self, activated=button.click)  # sirve también con la lista oculta
            if desc:
                shown = keys.replace("Shift", "Mayús").replace("Return", "Enter")
                button.setToolTip(f"{desc} ({shown})")
        QShortcut(QKeySequence("F1"), self, activated=self._show_help)
        QShortcut(QKeySequence("Ctrl+B"), self, activated=self._toggle_side_panel)
        QShortcut(QKeySequence("Ctrl+Shift+B"), self, activated=self._toggle_right_pane)
        for keys in ("Ctrl+Return", "Ctrl+Enter"):  # ejecuta la acción principal de la pestaña que se ve
            QShortcut(QKeySequence(keys), self, activated=self._run_main_action)
        QShortcut(QKeySequence("Del"), self.tbl_files, activated=self.btn_remove_file.click, context=Qt.WidgetShortcut)
        self.btn_remove_file.setToolTip("Quitar de la lista el archivo seleccionado (Supr)")

    def _run_main_action(self) -> None:
        for button in (self.btn_convert, self.query_panel.btn_run):
            if button.isVisible():
                button.click()
                return

    def _build_side_panel(self) -> QWidget:
        """Lista de archivos, a la vista en todas las secciones menos Consultar."""
        card = QFrame()
        card.setProperty("class", "Card")
        card.setMinimumWidth(SIDE_MIN)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        top = QHBoxLayout()
        lbl_files = QLabel("Archivos")
        lbl_files.setProperty("class", "CardTitle")
        self.chk_recursive = QCheckBox("Subcarpetas")
        self.chk_recursive.setToolTip("Incluir archivos .qvd dentro de subcarpetas al elegir una carpeta.")
        top.addWidget(lbl_files, 1)
        top.addWidget(self.chk_recursive)
        lay.addLayout(top)

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        self.btn_add_files = QPushButton("Archivos…")
        iconos.set_icon(self.btn_add_files, "archivo_nuevo", tema.ACTION)
        self.btn_add_files.setObjectName("AccentBtn")
        self.btn_add_files.clicked.connect(self._pick_files)
        self.btn_add_folder = QPushButton("Carpeta…")
        iconos.set_icon(self.btn_add_folder, "carpeta_nueva", tema.ACTION)
        self.btn_add_folder.setObjectName("AccentBtn")
        self.btn_add_folder.clicked.connect(self._pick_folder)
        add_row.addWidget(self.btn_add_files, 1)
        add_row.addWidget(self.btn_add_folder, 1)
        lay.addLayout(add_row)

        self.tbl_files = FlexTable(5, flex_col=1)
        self.tbl_files.setHorizontalHeaderLabels(["Incluir", "Archivo", "Filas", "Tamaño", "HTML"])
        _align_headers(self.tbl_files, right=(2, 3), center=(4,))
        self.tbl_files.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_files.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_files.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_files.setTabKeyNavigation(False)
        self.tbl_files.setShowGrid(False)
        self.tbl_files.verticalHeader().setVisible(False)
        self.tbl_files.horizontalHeader().setVisible(False)
        self.tbl_files.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.tbl_files.setColumnWidth(0, 30)
        self.tbl_files.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self._file_delegate = FileDelegate(self.tbl_files)
        self.tbl_files.setItemDelegate(self._file_delegate)
        for col in (2, 3, 4):  # el nombre ya muestra estos datos en su segundo y tercer renglón
            self.tbl_files.setColumnHidden(col, True)
        self.tbl_files.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tbl_files.itemSelectionChanged.connect(self._on_file_selection_changed)
        self.tbl_files.itemChanged.connect(self._on_file_item_changed)
        lay.addWidget(self.tbl_files, 1)

        self.lbl_files_meta = ElidedLabel()
        self.lbl_files_meta.setProperty("class", "Muted")
        lay.addWidget(self.lbl_files_meta)
        remove_row = QHBoxLayout()
        remove_row.setSpacing(6)
        self.btn_remove_file = QPushButton("Quitar")
        self.btn_remove_file.clicked.connect(self._ask_remove_file)
        self.btn_clear_files = QPushButton("Vaciar lista")
        self.btn_clear_files.setToolTip("Quita todos los archivos de la lista. No los borra del disco.")
        self.btn_clear_files.clicked.connect(self._ask_clear_files)
        for button in (self.btn_remove_file, self.btn_clear_files):
            remove_row.addWidget(button)
        remove_row.addStretch(1)
        lay.addLayout(remove_row)
        return card

    def _build_fields_card(self) -> QWidget:
        """Vistas del archivo elegido: la misma tarjeta sirve a Explorar y a Preparar salida, cada una con las suyas."""
        right_card = QFrame()
        right_card.setProperty("class", "Card")
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(12, 12, 12, 12)
        r_lay.setSpacing(8)

        self.lbl_fields_title = ElidedLabel("Ningún archivo elegido")
        self.lbl_fields_title.setProperty("class", "PageTitle")
        self.lbl_fields_meta = ElidedLabel("Elegí un archivo en la lista de la izquierda.")
        self.lbl_fields_meta.setProperty("class", "Muted")
        title_row = QHBoxLayout()
        title_row.setSpacing(12)
        self.lbl_fields_meta.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        title_row.addWidget(self.lbl_fields_title, 2)
        title_row.addWidget(self.lbl_fields_meta, 3)
        tabs_box = QFrame()
        tabs_box.setObjectName("ViewTabs")
        tabs_row = QHBoxLayout(tabs_box)
        tabs_row.setContentsMargins(0, 0, 0, 0)
        tabs_row.setSpacing(4)
        self.view_group = QButtonGroup(self)
        self.view_buttons: list[QRadioButton] = []
        for i, (text, tip) in enumerate((
            ("Campos", "Qué campos se exportan y con qué nombre."),
            ("Estadísticas", "Distintos, nulos, mínimo, máximo, mediana y largo de los textos de cada campo."),
            ("Vista previa", f"Primeras {analisis.PREVIEW_ROWS} filas del archivo, con los datos originales."),
            ("Filtrar", "Elegir qué filas se exportan, con condiciones sobre los campos."),
            ("Calidad", "Reglas que cada campo tiene que cumplir, y cuántas filas no las cumplen."),
            ("Vista de salida", f"Primeras {analisis.PREVIEW_ROWS} filas como van a quedar al convertir."),
            ("Información técnica", "Quién generó el archivo, cuándo, de dónde salieron los datos y cuánto ocupa cada campo."),
            ("Limpieza", "Quitar espacios, HTML o signos de moneda, y convertir textos en números o fechas."),
            ("Comparar", "Qué filas son nuevas, cuáles se eliminaron y qué valores cambiaron entre dos versiones de un archivo."),
        )):
            btn = QRadioButton(text)  # un lector de pantalla dice cuál está elegida; con un botón diría «casilla»
            btn.setObjectName("ViewTab")
            btn.setChecked(i == 0)
            btn.setToolTip(tip)
            self.view_group.addButton(btn, i)
            self.view_buttons.append(btn)
        self._section_view = {EXPLORE: PREVIEW_VIEW, PREPARE: FIELDS_VIEW}  # la última vista usada en cada sección
        for i in (*SECTION_VIEWS[EXPLORE], *SECTION_VIEWS[PREPARE]):
            tabs_row.addWidget(self.view_buttons[i])
        tabs_row.addStretch(1)
        self.view_group.idToggled.connect(lambda i, on: on and self._show_fields_view(i))
        r_lay.addLayout(title_row)
        r_lay.addWidget(tabs_box)

        r_bar = QHBoxLayout()
        r_bar.setSpacing(6)
        self.txt_field_filter = QLineEdit()
        self.txt_field_filter.setPlaceholderText("Filtrar columnas por nombre…")
        self.txt_field_filter.setClearButtonEnabled(True)
        ayudas_qt.set_hint_color(self.txt_field_filter)
        self.txt_field_filter.textChanged.connect(self._filter_fields_table)

        self.btn_clean_more = QPushButton("Más")
        self.btn_clean_more.setObjectName("MenuBtn")
        self.btn_clean_more.setToolTip("Detectar etiquetas HTML o quitar todas las limpiezas.")
        detect_tip = (
            "<qt><b>Busca y marca las columnas que tienen etiquetas HTML</b>, como &lt;p&gt; o &lt;br&gt;, "
            "en el archivo elegido o en todos los incluidos.<br><br>"
            "Al convertir, cada columna marcada genera otra terminada en <b>_LIMPIO</b>, con el texto sin "
            "etiquetas y con sus párrafos. La columna original no cambia.<br><br>"
            "Analiza una muestra de los valores: revisá las marcas antes de convertir.</qt>"
        )
        clean_menu = QMenu(self.btn_clean_more)
        clean_menu.setToolTipsVisible(True)
        self.act_detect_one = clean_menu.addAction("Detectar HTML en este archivo", lambda: self._run_autodetect(only_current=True))
        self.act_detect_all = clean_menu.addAction("Detectar HTML en todos los archivos incluidos", lambda: self._run_autodetect())
        for action in (self.act_detect_one, self.act_detect_all):
            action.setToolTip(detect_tip)
        clean_menu.addSeparator()
        self.act_clear_clean = clean_menu.addAction("Quitar todas las limpiezas", self._ask_clear_clean)
        self.act_clear_clean.setToolTip("Los campos de este archivo vuelven a salir como están.")
        self.btn_clean_more.setMenu(clean_menu)

        self.btn_more = QPushButton("Más")
        self.btn_more.setObjectName("MenuBtn")
        self.btn_more.setToolTip("Tildar o destildar todos los campos a la vez.")
        more = QMenu(self.btn_more)
        more.setToolTipsVisible(True)
        self.act_export_all = more.addAction("Exportar ninguno", self._toggle_export_all)
        self.act_export_all.setToolTip("Tilda o destilda todos los campos de la columna Exportar.")
        self.btn_more.setMenu(more)

        r_bar.addWidget(self.txt_field_filter, 1)
        self._r_bar, self.r_spacer = r_bar, QSpacerItem(0, 0)
        r_bar.addItem(self.r_spacer)
        self.btn_rename = QPushButton("Cambiar campo…")
        self.btn_rename.setToolTip(
            "Cambia el nombre del campo seleccionado en la salida. Si guarda número y texto, permite elegir cuál exportar."
        )
        self.btn_rename.clicked.connect(lambda: self._edit_field())
        self.lbl_chosen = QLabel("")
        self.lbl_chosen.setProperty("class", "Muted")
        self.btn_export_chosen = QPushButton("Exportar")
        self.btn_export_chosen.setToolTip("Tilda «Exportar» en los campos elegidos (barra espaciadora).")
        self.btn_export_chosen.clicked.connect(lambda: self._set_checked(0, True))
        self.btn_skip_chosen = QPushButton("No exportar")
        self.btn_skip_chosen.setToolTip("Destilda «Exportar» en los campos elegidos (barra espaciadora).")
        self.btn_skip_chosen.clicked.connect(lambda: self._set_checked(0, False))
        self._chosen_widgets = (self.lbl_chosen, self.btn_export_chosen, self.btn_skip_chosen)
        for widget in self._chosen_widgets:
            r_bar.addWidget(widget)
        self.clean_panel = CleanPanel()
        self.rows_panel, self._rows_mode = RowsPanel(), False
        self.clean_mode = piezas.Segment(((False, "Valores"), (True, "Filas")), "Qué se limpia")
        self.clean_mode.buttons[False].setToolTip("Corregir los valores de cada campo.")
        self.clean_mode.buttons[True].setToolTip("Quitar filas repetidas o con valores atípicos.")
        self.clean_mode.chosen.connect(self._set_rows_mode)
        self.clean_mode.set(False)
        self.clean_mode.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        r_bar.insertWidget(0, self.clean_mode)
        self.btn_review_clean = QPushButton("Revisar sugerencias…")
        self.btn_review_clean.setObjectName("AccentBtn")
        self.btn_review_clean.setToolTip(
            "Muestra, campo por campo, lo que se sugiere y cómo quedaría, para aceptarlo o no. Nada se aplica solo."
        )
        self.btn_review_clean.clicked.connect(self._review_suggestions)
        self._clean_widgets = (self.clean_panel.scope, self.btn_clean_more, self.btn_review_clean)
        for widget in self._clean_widgets:
            r_bar.addWidget(widget)
        r_bar.addWidget(self.rows_panel.btn_search)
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
        self.btn_compare = QPushButton("Comparar")
        self.btn_compare.setObjectName("MenuBtn")
        self.btn_compare.setToolTip("Compara las estadísticas de este archivo con las de otro de la lista.")
        self.menu_compare = QMenu(self.btn_compare)
        self.menu_compare.aboutToShow.connect(self._fill_compare_menu)
        self.btn_compare.setMenu(self.menu_compare)
        self.btn_copy_tech = QPushButton("Copiar")
        self.btn_copy_tech.setToolTip("Copia todo como texto, para pegarlo en un documento o en Excel.")
        self.btn_copy_tech.clicked.connect(lambda: self.technical_panel.copy())
        r_bar.addWidget(self.btn_copy_tech)
        r_bar.addWidget(self.btn_calc_stats)
        r_bar.addWidget(self.btn_compare)
        r_bar.addWidget(self.btn_export_stats)
        self.btn_add_condition = QPushButton("+ Condición")
        self.btn_add_condition.clicked.connect(
            lambda: (self.filter_panel.pane.set_hidden(False), self.filter_panel.add_condition()))  # se completa en el panel
        self.btn_count = QPushButton("Contar filas")
        self.btn_count.setObjectName("PrimaryBtn")
        self.btn_count.setToolTip(
            "Calcula cuántas filas cumplen, sin convertir. Buscar en textos de varios GB puede tardar cerca de medio "
            "minuto; se puede cancelar."
        )
        self.btn_count.clicked.connect(lambda: self._run_count())
        self.btn_count_output = QPushButton("Contar filas")  # el mismo, en Vista de salida
        self.btn_count_output.setObjectName("AccentBtn")
        self.btn_count_output.setToolTip(self.btn_count.toolTip())
        self.btn_count_output.clicked.connect(lambda: self._run_count())
        self.btn_clear_filter = QPushButton("Quitar filtro")
        self.btn_clear_filter.clicked.connect(self._ask_clear_filter)
        self.btn_add_rule = QPushButton("+ Regla")
        self.btn_add_rule.clicked.connect(lambda: (self.quality_panel.pane.set_hidden(False), self.quality_panel.add_rule()))
        self.btn_suggest = QPushButton("Sugerir…")
        self.btn_suggest.setToolTip(
            "Propone reglas según las estadísticas del archivo, para que elijas cuáles agregar. Si hace falta, las calcula."
        )
        self.btn_suggest.clicked.connect(self._suggest_rules)
        self.btn_check = QPushButton("Comprobar")
        self.btn_check.setObjectName("PrimaryBtn")
        self.btn_check.setToolTip("Cuenta las filas que no cumplen cada regla, sobre todo el archivo y sin aplicar el filtro.")
        self.btn_check.clicked.connect(self._run_quality)
        self.btn_quality_report = QPushButton("Guardar informe…")
        self.btn_quality_report.setToolTip("Guarda el resultado en una página HTML para compartir.")
        self.btn_quality_report.clicked.connect(self._export_quality)
        r_bar.addWidget(self.btn_count_output)
        r_lay.addLayout(r_bar)

        self.tbl_fields = FieldsTable(7, flex_col=5)
        self.tbl_fields.setHorizontalHeaderLabels(
            ["Exportar", "Limpiar", "Columna origen", "Formato", "Distintos", "Se genera", "Nombre en la salida"]
        )
        self.tbl_fields.horizontalHeaderItem(0).setToolTip("Campos que van a la salida")
        self.tbl_fields.setColumnHidden(1, True)  # la limpieza tiene su propia solapa
        self.tbl_fields.horizontalHeaderItem(5).setToolTip(
            "Columnas de la salida, cuando no es solo una igual a la original."
        )
        self.tbl_fields.horizontalHeaderItem(NAME_COL).setToolTip(
            "Doble clic o F2 para cambiarlo. Vacío: vuelve al nombre original."
        )
        self.tbl_fields.horizontalHeaderItem(4).setToolTip("Valores distintos del campo, sin contar nulos")
        _align_headers(self.tbl_fields, right=(4,))
        self.tbl_fields.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_fields.setEditTriggers(QAbstractItemView.DoubleClicked)  # solo se puede editar el nombre de salida
        self.tbl_fields.setItemDelegateForColumn(NAME_COL, NameDelegate(self.tbl_fields, self._name_problem, self._rename_field))
        QShortcut(QKeySequence(Qt.Key_F2), self.tbl_fields, self._edit_name, context=Qt.WidgetShortcut)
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
        c_hdr.setSectionResizeMode(NAME_COL, QHeaderView.ResizeToContents)
        c_hdr.moveSection(NAME_COL, 3)
        self.tbl_fields.itemChanged.connect(self._on_field_item_changed)
        # Las casillas y el nombre, que se edita en su lugar, no abren la ventana del campo.
        self.tbl_fields.cellDoubleClicked.connect(lambda r, c: self._edit_field(r) if 2 <= c < NAME_COL else None)
        self.tbl_fields.itemSelectionChanged.connect(self._update_rename_button)
        self.tbl_fields.bulk_toggled.connect(self._set_checked)
        self.lbl_fields_empty = QLabel("Ningún campo coincide con el filtro.")
        self.lbl_fields_empty.setObjectName("EmptyMsg")
        self.lbl_fields_empty.setVisible(False)
        # Dentro de la tabla, para no empujarla hacia abajo al aparecer.
        QVBoxLayout(self.tbl_fields.viewport()).addWidget(self.lbl_fields_empty, 0, Qt.AlignTop)

        self.tbl_stats = self._build_data_table()
        self.tbl_stats.setColumnCount(len(STATS_COLUMNS))
        self.tbl_stats.setHorizontalHeaderLabels([name for name, _tip in STATS_COLUMNS])
        _align_headers(self.tbl_stats, center=tuple(range(len(STATS_COLUMNS))))
        for c, (_name, tip) in enumerate(STATS_COLUMNS):
            self.tbl_stats.horizontalHeaderItem(c).setToolTip(tip)
        self.tbl_stats.verticalHeader().setVisible(True)
        self.tbl_stats.verticalHeader().setMaximumWidth(220)
        self.tbl_stats.setCornerButtonEnabled(False)
        self.tbl_stats.setIconSize(TYPE_ICON_SIZE)
        self.tbl_preview = self._build_data_table(typed=True)
        self.tbl_output = self._build_data_table(typed=True)
        self._shown_preview: dict[QTableWidget, Any] = {}  # lo que ya está en cada una de las dos tablas
        self.lbl_stats_msg = QLabel("")
        self.lbl_preview_msg = QLabel("")
        self.lbl_output_msg = QLabel("")
        for table, label in (
            (self.tbl_stats, self.lbl_stats_msg), (self.tbl_preview, self.lbl_preview_msg), (self.tbl_output, self.lbl_output_msg)
        ):
            label.setObjectName("EmptyMsg")
            label.setWordWrap(True)
            QVBoxLayout(table.viewport()).addWidget(label, 0, Qt.AlignTop)
        self.fields_stack = QStackedWidget()
        self.fields_stack.setObjectName("FieldsStack")
        self.tbl_stats.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_stats.setTabKeyNavigation(False)
        self.tbl_stats.setMinimumWidth(200)
        self.chart_panel = ChartPanel()
        self.chart_panel.enlarge_requested.connect(lambda: self._show_charts())
        self.stats_split = QSplitter(Qt.Horizontal)
        self.stats_split.setHandleWidth(4)
        self.stats_split.setChildrenCollapsible(False)
        self.stats_split.addWidget(self.tbl_stats)
        self.stats_pane = piezas.SidePane(self.chart_panel, "los gráficos")
        self.stats_split.addWidget(self.stats_pane)
        self.stats_split.setStretchFactor(0, 1)
        self.stats_split.setSizes([640, 304])
        for page in (self.tbl_fields, self.stats_split, self.tbl_preview):
            self.fields_stack.addWidget(page)
        self.filter_panel = FilterPanel()
        self.filter_panel.changed.connect(self._on_filter_changed)
        self.filter_panel.toolbar.addStretch(1)
        for widget in (self.btn_clear_filter, self.btn_add_condition, self.btn_count):
            self.filter_panel.toolbar.addWidget(widget)
        self.filter_panel.rows_view.button.clicked.connect(lambda: self._set_fields_view(OUTPUT_VIEW))
        self.fields_stack.addWidget(self.filter_panel)
        self.quality_panel = QualityPanel()
        self.quality_panel.changed.connect(self._on_rules_changed)
        self.quality_panel.chosen.connect(self._refresh_rows)
        for widget in (self.btn_add_rule, self.btn_suggest, self.btn_check):
            self.quality_panel.toolbar.addWidget(widget)
        self.quality_panel.report_box.addWidget(self.btn_quality_report)
        self.quality_panel.rows_view.button.clicked.connect(self._open_rows)
        self.fields_stack.addWidget(self.quality_panel)
        self.fields_stack.addWidget(self.tbl_output)
        self.technical_panel = TechnicalPanel()
        self._technical_key = ""  # archivo que muestra la información técnica
        self.fields_stack.addWidget(self.technical_panel)
        self.clean_panel.edited.connect(self._change_clean)
        self.clean_panel.dismissed.connect(self._sync_review_button)
        self.clean_panel.original_toggled.connect(self._toggle_originals)
        self.clean_panel.values_wanted.connect(self._want_values)
        self.clean_panel.output_requested.connect(lambda: self._set_fields_view(OUTPUT_VIEW))
        self.clean_panel.table_wanted.connect(self._edit_table)
        self.rows_panel.changed.connect(self._on_drop_changed)
        self.rows_panel.chosen.connect(self._refresh_rows)
        self.rows_panel.search_requested.connect(lambda: self._run_count(True))
        self.rows_panel.save_requested.connect(self._save_removed)
        self.rows_panel.output_requested.connect(lambda: self._set_fields_view(OUTPUT_VIEW))
        self.clean_stack = QStackedWidget()
        self.clean_stack.addWidget(self.clean_panel)
        self.clean_stack.addWidget(self.rows_panel)
        self.fields_stack.addWidget(self.clean_stack)
        self.compare_panel = ComparePanel(self._fill_data_table)
        self.compare_panel.compare_requested.connect(self._run_compare)
        self.compare_panel.export_requested.connect(self._export_differences)
        self.fields_stack.addWidget(self.compare_panel)
        self.lbl_out_clean, self.lbl_out_filter = ElidedLabel(), ElidedLabel()
        for label in (self.lbl_out_clean, self.lbl_out_filter):
            label.setProperty("class", "Muted")
            r_lay.addWidget(label)
        self.tbl_stats.cellDoubleClicked.connect(lambda r, _c: self._show_charts(r))
        self.tbl_stats.verticalHeader().sectionDoubleClicked.connect(self._show_charts)
        self.tbl_stats.currentCellChanged.connect(lambda row, _c, before, _b: row != before and self._show_chart_of(row))
        r_lay.addWidget(self.fields_stack, 1)
        self._show_fields_widgets(0)
        return right_card

    def _build_convert_page(self) -> QWidget:
        page = self.convert_page = ConvertPage()
        for name in (
            "btn_out_clear", "btn_out_dir", "btn_scan_ctl", "btn_use_sep", "chk_only_changed", "chk_profile",
            "chk_receipt", "chk_save_report", "chk_values", "chk_decimal_comma", "chk_safe_formulas", "chk_skip_existing", "chk_verify", "chk_verify_full",
            "cmb_compression", "cmb_csv_compression", "cmb_csv_quoting", "cmb_csv_sep", "cmb_format",
            "lbl_estimate", "lbl_sep_check", "lbl_sep_error", "txt_csv_sep_custom", "txt_out_dir", "w_csv_check",
            "w_csv_opts", "w_csv_opts2", "w_parquet_opts", "tbl_plan",
        ):
            setattr(self, name, getattr(page, name))
        self._suggested_sep: Optional[str] = None
        self.cmb_format.currentIndexChanged.connect(self._on_format_changed)
        self.cmb_csv_sep.currentIndexChanged.connect(self._on_csv_sep_changed)
        self.txt_csv_sep_custom.textChanged.connect(self._validate_csv_sep)
        self.btn_use_sep.clicked.connect(self._apply_suggested_sep)
        self.btn_scan_ctl.clicked.connect(self._toggle_delim_scan)
        self.btn_out_dir.clicked.connect(self._pick_output_dir)
        page.sources_changed.connect(self._on_source_changed)
        page.txt_name.textChanged.connect(self._schedule_estimate)
        page.btn_to_query.clicked.connect(lambda: self.tabs.setCurrentIndex(QUERY))
        self.txt_out_dir.textChanged.connect(self._schedule_estimate)
        for combo in (self.cmb_format, self.cmb_compression, self.cmb_csv_compression, self.cmb_csv_quoting):
            combo.currentIndexChanged.connect(self._schedule_estimate)
        for box in (self.chk_skip_existing, self.chk_only_changed):
            box.toggled.connect(self._refresh_plan)
        return page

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
        t_lbl.setWordWrap(True)
        v_lbl = QLabel(initial_val)
        v_lbl.setProperty("class", "KpiValue")
        v_lbl.setWordWrap(True)
        # Los nombres de campos no tienen espacios: se abrevian, y completos quedan en la ayuda.
        s_lbl = ElidedLabel("") if icon == "limpio" else QLabel("")
        s_lbl.setProperty("class", "KpiSub")
        s_lbl.setWordWrap(icon != "limpio")
        for lbl in (t_lbl, v_lbl, s_lbl):
            lbl.setMinimumWidth(80)  # el texto pasa a otro renglón antes que ensanchar la ventana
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
        lbl_sel = QLabel("Archivo:")

        self.cmb_result_file = QComboBox()
        ayudas_qt.ignore_wheel(self.cmb_result_file)
        lbl_sel.setBuddy(self.cmb_result_file)
        self.cmb_result_file.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_result_file.setMinimumContentsLength(8)
        self.cmb_result_file.currentIndexChanged.connect(self._on_result_selected)
        self.cmb_result_file.activated.connect(self._select_item_of_result)  # solo cuando lo elige la persona

        self.btn_open_folder = QPushButton("Abrir carpeta")
        iconos.set_icon(self.btn_open_folder, "carpeta_abierta")
        self.btn_open_folder.setEnabled(False)
        self.btn_open_folder.clicked.connect(self._open_result_folder)
        self.btn_show_sql = QPushButton("Ver consulta")
        iconos.set_icon(self.btn_show_sql, "lupa")
        self.btn_show_sql.setToolTip("Muestra la consulta con la que se obtuvo este resultado.")
        self.btn_show_sql.setCheckable(True)
        self.btn_show_sql.setVisible(False)
        self.btn_show_sql.toggled.connect(self._update_result_actions)
        self.btn_export_csv = QPushButton("Guardar campos…")
        self.btn_export_csv.setToolTip("Guarda la tabla de campos en un CSV, por ejemplo para documentar los datos. No convierte el QVD.")
        iconos.set_icon(self.btn_export_csv, "exportar")
        self.btn_export_csv.setEnabled(False)
        self.btn_export_csv.clicked.connect(self._export_results_csv)

        t_lay.addWidget(lbl_sel)
        t_lay.addWidget(self.cmb_result_file, 1)
        t_lay.addWidget(self.btn_show_sql)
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
        self.txt_result_sql = QPlainTextEdit()
        self.txt_result_sql.setObjectName("SqlView")
        self.txt_result_sql.setAccessibleName("Consulta del resultado")
        self.txt_result_sql.setReadOnly(True)
        self.txt_result_sql.setTabChangesFocus(True)
        self._result_sql_colors = SqlHighlighter(self.txt_result_sql.document())
        self.txt_result_sql.setVisible(False)
        lay.addWidget(self.txt_result_sql)

        # 5 tarjetas KPI con valor + subtexto (sin recortes)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        c1, self.kpi_rows, self.kpi_rows_sub = self._build_kpi_card("Filas totales", "filas")
        c2, self.kpi_size, self.kpi_size_sub = self._build_kpi_card("Tamaño salida", "tamano")
        c3, self.kpi_verify, self.kpi_verify_sub = self._build_kpi_card("Verificación", "verificacion")
        self.lbl_verify_title = c3.findChild(QLabel, "kpi_titulo_verificacion")
        c4, self.kpi_time, self.kpi_time_sub = self._build_kpi_card("Tiempo", "tiempo")
        c5, self.kpi_clean, self.kpi_clean_sub = self._build_kpi_card("Campos limpiados", "limpio")
        for card in (c1, c2, c3, c4, c5):
            kpi_row.addWidget(card, 1)
        lay.addLayout(kpi_row)

        # Sub-tabs con CleanTabBar sin recortes
        self.res_subtabs = QTabWidget()
        self.res_subtabs.setTabBar(CleanTabBar(self.res_subtabs))
        ayudas_qt.ignore_wheel(self.res_subtabs.tabBar())

        tbl_page = QWidget()
        tp_lay = QVBoxLayout(tbl_page)
        tp_lay.setContentsMargins(0, 2, 0, 0)
        tp_lay.setSpacing(8)

        self.txt_res_filter = QLineEdit()
        self.txt_res_filter.setPlaceholderText("Filtrar campos, tipos o detalles…")
        self.txt_res_filter.setClearButtonEnabled(True)
        self.txt_res_filter.setEnabled(False)
        ayudas_qt.set_hint_color(self.txt_res_filter)
        self.txt_res_filter.textChanged.connect(self._filter_results_table)
        tp_lay.addWidget(self.txt_res_filter)
        self.lbl_results_empty = QLabel("")
        self.lbl_results_empty.setObjectName("EmptyMsg")
        self.lbl_results_empty.setVisible(False)
        tp_lay.addWidget(self.lbl_results_empty)

        self.tbl_results = QTableWidget(0, 7)
        self.tbl_results.setHorizontalHeaderLabels(
            ["Columna", "Formato en el QVD", "Valores guardados", "Tipo en la salida", "Nulos", "Tipo sugerido", "Detalle"]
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
        log_bar.setSpacing(4)
        lbl_log = ElidedLabel("Lo ejecutado en esta sesión; lo más reciente, arriba.")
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
        self.txt_log.refreshed.connect(self._update_log_buttons)
        self._update_log_buttons()
        lp_lay.addWidget(self.txt_log, 1)

        self.tbl_batch = QTableWidget(0, 8)
        self.tbl_batch.setHorizontalHeaderLabels(
            ["Archivo", "Estado", "Filas", "Tamaño salida", "Cambio", "Diferencias", "Tiempo", "Filtro"]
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
        b_hdr.moveSection(7, 1)  # al lado del nombre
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

    def start_tour(self, section: str = "") -> None:
        """Abre el recorrido guiado en una ventana de práctica. Esta ventana queda como está."""
        if self._tour is not None:
            return
        if self._is_busy():  # las dos conversiones compartirían el registro del motor
            QMessageBox.information(self, "Recorrido guiado", "Hay un proceso en curso. Cuando termine, podés abrir el recorrido.")
            return
        try:
            self._tour = recorrido.Tour(lambda: MainWindow(), section)
        except OSError as exc:
            QMessageBox.warning(self, "Recorrido guiado", f"No se pudieron crear los archivos de ejemplo.\n\nDetalle: {exc}")
            return
        self._tour_windows.append(self._tour.window)
        self._tour.window.setGeometry(self.geometry())
        self._tour.finished.connect(self._on_tour_finished)
        self._tour.start()

    def _on_tour_finished(self, clean: bool) -> None:
        tour, self._tour = self._tour, None
        self.activateWindow()
        self._say(
            "Recorrido terminado: se borraron los archivos de ejemplo." if clean
            else f"Recorrido terminado. No se pudo borrar {tour.folder}: hay un archivo abierto en otro programa."
        )

    def offer_tour(self) -> None:
        """La primera vez, pregunta si se quiere ver el recorrido. No vuelve a preguntar."""
        if self._settings is None or self._settings.value("recorrido/ofrecido", False, type=bool) or self._is_busy():
            return
        self._settings.setValue("recorrido/ofrecido", True)
        self._settings.sync()
        if self._ask_tour():
            self.start_tour()

    def _ask_tour(self) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Recorrido guiado")
        box.setText("¿Querés ver cómo se usa?")
        box.setInformativeText(
            "Un recorrido de pocos minutos muestra cada paso con archivos inventados. Podés salir cuando quieras, y volver a "
            "verlo desde Ayuda."
        )
        go = box.addButton("Ver el recorrido", QMessageBox.AcceptRole)
        later = box.addButton("Ahora no", QMessageBox.RejectRole)
        box.setDefaultButton(go)
        box.setEscapeButton(later)
        box.exec_()
        return box.clickedButton() is go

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
        stopped: list = []  # se pidió cancelar: vale aunque el resultado llegue en el mismo instante
        dlg.canceled.connect(lambda: (stopped.append(True), loop.quit()))
        if hasattr(worker, "progress"):
            def on_progress(done: int, total: int) -> None:
                if total > 0:
                    dlg.setMaximum(1000)
                    dlg.setValue(int(done * 1000 / total))
                    dlg.setLabelText(f"{label}\n{cqvd._format_size(done)} de {cqvd._format_size(total)}")
            worker.progress.connect(on_progress)
        if hasattr(worker, "status"):
            worker.status.connect(lambda text: dlg.setLabelText(f"{label}\n{text}"))
        worker.start()
        dlg.show()
        loop.exec_()
        cancelled = bool(stopped) or not result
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
            question = (
                "Esta copia no se puede actualizar sola. ¿Querés abrir la página de descarga?" if info.asset_url else
                "GitHub no acepta más consultas por ahora: se puede actualizar sola más tarde, o bajarla desde la página de descarga."
            )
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
        can_install = self._can_self_update() and bool(info.asset_url)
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
        if not self._confirm_loss("¿Actualizar ahora? El programa se cierra.", self._unsaved(self.items), "Actualizar"):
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
        self._warn_on_close = False  # ya se preguntó
        self.close()
        QApplication.quit()

    def _on_format_changed(self) -> None:
        self.convert_page.show_source()
        self._sync_convert_button()
        self._reset_status()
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
        self.lbl_sep_error.setVisible(bool(problem))
        self._set_state(self.txt_csv_sep_custom, "invalido", "true" if problem else "")
        self._sync_convert_button()
        self._reset_status()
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

    def _recover_focus(self, section: int) -> None:
        """Al cambiar de sección se ocultó el control con el foco: pasa a otro que esté a la vista."""
        target = self.query_panel.editor if section == QUERY else self.tbl_files
        (target if target.isVisible() else self.tabs.tabBar()).setFocus()

    def _pick_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Seleccionar carpeta destino")
        if folder:
            self.txt_out_dir.setText(os.path.normpath(folder))

    def _in_background(self, label: str, work: Callable[[threading.Event, list[str]], Any]) -> Any:
        """Corre `work(cancelar, avance)` en otro hilo y espera su resultado. None si la persona canceló.

        Si tarda (una carpeta de red, un disco que se despierta), muestra un aviso con Cancelar: la ventana no se congela.
        `avance` es una lista donde `work` va agregando qué está leyendo.
        """
        cancel, now, box = threading.Event(), [], {}

        def run() -> None:
            try:
                box["value"] = work(cancel, now)
            except Exception as exc:
                box["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(0.15)
        if thread.is_alive():
            dlg = QProgressDialog(label, "Cancelar", 0, 0, self)
            dlg.setWindowTitle("Leyendo archivos")
            dlg.setWindowModality(Qt.WindowModal)
            dlg.setMinimumDuration(0)
            dlg.setMinimumWidth(420)
            loop, timer = QEventLoop(), QTimer()

            def look() -> None:
                if not thread.is_alive():
                    loop.quit()
                elif now:
                    dlg.setLabelText(f"{label}\n{ayudas_qt.elided(now[-1], dlg)}")

            timer.timeout.connect(look)
            dlg.canceled.connect(lambda: (cancel.set(), loop.quit()))
            timer.start(40)
            dlg.show()
            loop.exec_()
            timer.stop()
            dlg.canceled.disconnect()  # al cerrarse también la emite, sin que nadie haya cancelado
            dlg.close()
            dlg.deleteLater()
        if cancel.is_set():
            return None  # el hilo termina solo cuando el disco responda
        if "error" in box:
            raise box["error"]
        return box["value"]

    def _add_input_paths(self, raw_paths: list[str]) -> None:
        existing_keys = {os.path.normcase(os.path.abspath(it.path)) for it in self.items}
        recursive = self.chk_recursive.isChecked()

        def read(cancel: threading.Event, now: list[str]) -> Optional[list[tuple[Path, Any]]]:
            """Cada QVD nuevo con su ficha, o con el error que dio al leerlo. None: no hay ninguno."""
            resolved = cqvd.resolve_inputs(raw_paths, recursive=recursive)
            found = []
            for p in resolved:
                key = os.path.normcase(os.path.abspath(p))
                if key in existing_keys:
                    continue
                if cancel.is_set():
                    break
                now.append(p.name)
                try:
                    hdr = cqvd.parse_qvd_header(p)
                    found.append((p, QvdFileItem(
                        path=p, header=hdr, numeric_cols=cqvd.find_numeric_fields(hdr), dual_fields=cqvd.find_dual_fields(hdr),
                    )))
                    existing_keys.add(key)
                except Exception as exc:
                    found.append((p, exc))
            return found if resolved else ()

        try:
            resolved = self._in_background("Leyendo los archivos…", read)
        except Exception as exc:
            QMessageBox.warning(self, "Entrada no válida", str(exc))
            return
        if resolved is None:
            self._show_status("Agregar archivos", "Cancelado: no se agregó ninguno.")
            return
        if resolved == ():
            QMessageBox.information(self, "Sin archivos QVD", "No se encontraron archivos .qvd en la selección.")
            return

        added = 0
        errors: list[str] = []
        for p, got in resolved:
            if isinstance(got, QvdFileItem):
                self.items.append(got)
                added += 1
            else:
                exc = got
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

    def _reload_changed(self) -> None:
        """Vuelve a leer los archivos de la lista que cambiaron en el disco, por ejemplo tras otra recarga de QlikView."""
        if self._is_busy():
            return
        known = [(it, it.path, it.stamp) for it in self.items]

        def read(cancel: threading.Event, now: list[str]) -> list[tuple[QvdFileItem, Any, Any]]:
            found = []
            for it, path, old in known:
                if cancel.is_set():
                    break
                now.append(path.name)
                stamp = _file_stamp(path)
                if stamp in (None, old):
                    continue  # si no está, cada proceso lo avisa
                try:
                    found.append((it, stamp, cqvd.parse_qvd_header(path)))
                except Exception as exc:
                    found.append((it, stamp, exc))
            return found

        reloaded, notes = [], []
        for it, stamp, got in self._in_background("Revisando si los archivos cambiaron…", read) or ():
            try:
                if isinstance(got, Exception):
                    raise got
                changes = it.reload(got, stamp)
                reloaded.append(it.path.name)
                if changes:
                    notes.append(f"{it.path.name}: {changes}.")
            except Exception as exc:  # a medio escribir o dañado: el proceso que se inicie lo explica
                # Se vuelve a intentar cada vez que se vuelve a la ventana, pero se avisa una sola.
                if it.failed_stamp != stamp:
                    self._log_message("Archivo cambiado en el disco", f"{it.path.name}: {cqvd.describe_error(exc)}", registro.ERROR)
                it.failed_stamp = stamp
        if not reloaded:
            return
        self._refresh_files_table()
        self._on_file_selection_changed()
        self._update_action_buttons()
        self._refresh_query_tables()
        self._refresh_plan()
        self._reset_status()
        self._schedule_delim_scan()
        self._schedule_estimate()
        text = f"Se volvió a leer {', '.join(reloaded[:3])}{'…' if len(reloaded) > 3 else ''}: cambió en el disco."
        text = " ".join([text, *notes])
        self._log_message("Archivo cambiado en el disco", text)
        self.lbl_stage.setText(text)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.isActiveWindow():
            QTimer.singleShot(0, self._check_disk)

    def _check_disk(self) -> None:
        """Al volver a la ventana: mira en otro hilo si algún archivo cambió, y solo entonces los vuelve a leer."""
        if self._is_busy() or not self.items or (self._disk_check is not None and self._disk_check.is_alive()):
            return
        known = [(it.path, it.stamp) for it in self.items]

        def look() -> None:
            if any(_file_stamp(path) not in (None, old) for path, old in known):
                try:
                    self.disk_changed.emit()
                except RuntimeError:  # la ventana ya se cerró
                    pass

        self._disk_check = threading.Thread(target=look, daemon=True)
        self._disk_check.start()

    @staticmethod
    def _prepared_work(items: list[QvdFileItem]) -> list[str]:
        """Lo que se cargó a mano en esos archivos y se perdería al quitarlos."""
        counts = (
            ("{n} condición(es) de filtro", sum(len(it.row_filter.conditions) for it in items)),
            ("{n} campo(s) con limpieza", sum(len(it.clean_cols) for it in items)),
            ("{n} archivo(s) con filas para quitar o marcar", sum(it.drop.active is not None for it in items)),
            ("{n} regla(s) de calidad", sum(len(it.rules) for it in items)),
            ("{n} campo(s) sin exportar o cambiado(s)", sum(len(it.excluded | set(it.renames) | set(it.duals)) for it in items)),
        )
        return [
            _plural(text.replace("condición(es)", "condición" if n == 1 else "condiciones"), n) for text, n in counts if n
        ]

    @staticmethod
    def _work_mark(it: QvdFileItem) -> str:
        return repr((it.row_filter, it.drop, it.rules, sorted(it.clean_cols), sorted(it.clean_ops.items()), sorted(it.excluded),
                     sorted(it.renames.items()), sorted(it.duals.items())))

    def _note_saved_work(self) -> None:
        self._saved_work = {str(it.path): self._work_mark(it) for it in self.items if it.included}

    def _unsaved(self, items: list[QvdFileItem]) -> list[QvdFileItem]:
        """Los que tienen algo preparado que no está en la receta."""
        return [it for it in items if self._prepared_work([it]) and self._saved_work.get(str(it.path)) != self._work_mark(it)]

    def _confirm_loss(self, question: str, items: list[QvdFileItem], button: str) -> bool:
        """Pregunta antes de descartar lo preparado. Si no hay nada cargado, sigue sin preguntar."""
        lost = self._prepared_work(items)
        return not lost or self._ask_loss(question, lost, button)

    def _ask_loss(self, question: str, lost: list[str], button: str) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Se pierde lo que preparaste")
        box.setText(question)
        box.setInformativeText(
            "Se va a perder:\n" + "\n".join(f"• {text}" for text in lost)
            + "\n\nNo se puede deshacer. Los archivos del disco no se tocan."
        )
        go = box.addButton(button, QMessageBox.DestructiveRole)
        go.setObjectName("DangerBtn")
        cancel = box.addButton("Cancelar", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec_()
        return box.clickedButton() is go

    def _ask_remove_file(self) -> None:
        it = self._current_item()
        if it is not None and self._confirm_loss(f"¿Quitar {it.path.name} de la lista?", [it], "Quitar"):
            self._remove_selected_file()

    def _ask_clear_files(self) -> None:
        if self._confirm_loss("¿Vaciar la lista?", self.items, "Vaciar lista"):
            self._clear_all_files()

    def _ask_clear_filter(self) -> None:
        """Una sola condición se vuelve a escribir enseguida: se pregunta desde dos."""
        n = len(self.filter_panel.row_filter().conditions)
        if n < 2 or self._ask_loss("¿Quitar el filtro?", [_plural("{n} condiciones", n)], "Quitar filtro"):
            self.filter_panel.clear_conditions()

    def _ask_clear_clean(self) -> None:
        it = self._current_item()
        n = len(it.clean_cols) if it is not None else 0
        if n < 2 or self._ask_loss("¿Quitar todas las limpiezas?", [_plural("{n} campos con limpieza", n)], "Quitar todas"):
            self._clear_current_file_clean_cols()

    def _remove_selected_file(self) -> None:
        row = self.tbl_files.currentRow()
        if 0 <= row < len(self.items):
            self.items.pop(row)
            self._refresh_files_table()
            if self.items:
                self.tbl_files.selectRow(min(row, len(self.items) - 1))
                self._on_file_selection_changed()  # la fila puede ser la misma, pero ahora es otro archivo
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
        if self.tabs.currentIndex() == RESULTS:
            self._show_status(**(self._outcome or {"badge": "Preparado", "text": "Todavía no se convirtió nada."}))
            return
        if self._query_status is not None and self.tabs.currentIndex() == QUERY:
            self._show_status(**self._query_status)
            return
        note = ""
        if self.items and self.tabs.currentIndex() == QUERY:
            text = _plural("{n} tabla(s) para consultar.", len(self.items))
        elif not self.items:
            text = "Agregá archivos .qvd o una carpeta (o arrastralos aquí) para comenzar."
            if self.tabs.currentIndex() == QUERY:
                text = "Para consultar, agregá archivos .qvd en la sección Archivos."
        elif self.tabs.currentIndex() == CONVERT:
            text = self._convert_problem(files=True)[0]
            if not text:
                outputs = [o for o in self._planned_outputs() if not self._is_left_out(o)]
                verb = "Se va" if len(outputs) == 1 else "Se van"
                if self.convert_page.is_base():
                    text = _plural(f"{verb} a guardar {{n}} tabla(s) en {outputs[0].path.name}.", len(outputs))
                else:
                    text = _plural(f"{verb} a escribir {{n}} archivo(s) {'de ' if self.convert_page.output_format() == 'xlsx' else ''}{cqvd.FORMAT_NAMES[self.convert_page.output_format()]}.", len(outputs))
                note = self._convert_note()
        elif not included:
            text = "Marcá al menos un archivo para convertir."
        else:
            wrong = [it for it in included if it.rows_problem]
            text = (_plural("{n} archivo(s) listo(s) para convertir.", len(included)) if not wrong
                    else f"Falta completar el filtro de {wrong[0].path.name}"
                         + (f" y de {_plural('{n} archivo(s)', len(wrong) - 1)} más." if len(wrong) > 1 else "."))
            note = _plural("{n} fila(s)", sum(it.header.no_of_records for it in included))
            note += f" · {cqvd._format_size(sum(it.header.file_size for it in included))}"
        self._show_status("Preparado", text, note)

    def _convert_note(self) -> str:
        """Filas y tamaño estimado de lo que se va a escribir."""
        outputs = [o for o in self._planned_outputs() if not self._is_left_out(o)]
        counts = [self._output_rows(o) for o in outputs]
        note = "Hay filas sin contar" if None in counts else _plural("{n} fila(s)", sum(counts))
        sizes = [size for size, _free in self._estimated or ()]
        # El de una consulta o una base se sabe recién al guardar, y el de un filtro sin contar sería el del archivo entero.
        if sizes and None not in sizes and None not in counts and not self.convert_page.is_base():
            note += f" · Salida estimada: unos {cqvd._format_size(sum(sizes))}"
        if not self._chosen("files") and any(
            it.included and (it.is_partial or it.drop.marks or it.renames or it.duals or it.clean_cols) for it in self.items
        ):
            note += " · Archivos procesados no está tildado"
        return note

    def _show_status(self, badge: str, text: str, note: str = "", metrics: str = "", state: str = "") -> None:
        """Estados posibles: Preparado, Procesando, Verificando, Completado, Con avisos, Con errores y Cancelado."""
        self.lbl_header_badge.setText(badge)
        self.lbl_stage.setText(text)
        self.lbl_note.setText(note)
        self.lbl_metrics.setText(metrics)
        self._set_state(self.lbl_stage, "estado", state)

    @staticmethod
    def _took(secs: Optional[float]) -> str:
        return f"Tiempo total: {registro.format_secs(secs)}" if secs is not None else ""

    def _show_took(self, task: Optional["registro.Task"]) -> None:
        """Cuánto tardó lo que acaba de terminar, al lado de su resultado."""
        self.lbl_metrics.setText(self._took(task.secs if task is not None else None))

    def _say(self, text: str) -> None:
        """Un mensaje que no es el cierre de un proceso: no deja a la vista el tiempo del anterior."""
        self.lbl_stage.setText(text)
        self.lbl_metrics.setText("")

    @staticmethod
    def _fill_clean_cell(cell: QTableWidgetItem, clean_list: list[str]) -> None:
        cell.setText(str(len(clean_list)) if clean_list else "—")
        cell.setToolTip("\n".join(f"{c}_LIMPIO" for c in clean_list) or "Sin limpieza")
        cell.setTextAlignment(Qt.AlignCenter)
        cell.setForeground(QColor(tema.ACTION_DARK if clean_list else tema.MUTED))
        cell.setFont(ayudas_qt.font(QFont.Bold if clean_list else QFont.Normal))

    def _refresh_files_table(self, select_last: bool = False) -> None:
        cur_row = self.tbl_files.currentRow()
        self._syncing_tables = True
        names = Counter(it.path.name.lower() for it in self.items)
        try:
            self.tbl_files.setRowCount(len(self.items))
            for r, it in enumerate(self.items):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk_item.setCheckState(Qt.Checked if it.included else Qt.Unchecked)

                is_repeated = names[it.path.name.lower()] > 1
                name_item = QTableWidgetItem(
                    f"{it.path.name}  ({it.path.parent.name})" if is_repeated else it.path.name
                )
                if it.is_partial:
                    name_item.setText(f"{name_item.text()}  · parcial")
                name_item.setFont(ayudas_qt.font(QFont.Bold))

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
        self._sync_file_marks()
        self.tbl_files.fit_flex_column()

        if select_last and self.items:
            self.tbl_files.selectRow(0)
        elif 0 <= cur_row < len(self.items):
            self.tbl_files.selectRow(cur_row)

    def _sync_file_marks(self) -> None:
        """Pone al día lo que cada archivo muestra en el panel lateral y en la sección Archivos."""
        self._syncing_tables = True
        try:
            for r, it in enumerate(self.items):
                cell = self.tbl_files.item(r, 1)
                if cell is None:
                    continue
                marks = file_marks(it)
                detail = f"{rows_text(it)} · {cqvd._format_size(it.header.file_size)}"
                cell.setData(FILE_ROLE, (cell.text().replace("  · parcial", ""), detail, marks))
                cell.setData(Qt.AccessibleDescriptionRole, ", ".join((detail, *(text for text, _colors in marks))))
                wrong = it.rows_problem
                cell.setToolTip(f"{it.path}\n\nFalta completar el filtro. {wrong}\nSe completa o se quita en Preparar salida → Filtrar." if wrong
                                else str(it.path) + ("\nSe exporta solo una parte de los campos o de las filas." if it.is_partial else ""))
                self.tbl_files.setRowHeight(r, FileDelegate.height(marks))
        finally:
            self._syncing_tables = False
        self.files_page.refresh(self.items, self.tbl_files.currentRow())

    def _include_all(self, on: bool) -> None:
        for it in self.items:
            it.included = on
        self._refresh_files_table()
        self._update_action_buttons()
        self._reset_status()
        self._schedule_delim_scan()
        self._schedule_estimate()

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
        self.files_page.select(row)
        if 0 <= row < len(self.items):
            self._refresh_fields_table(self.items[row])
        else:
            self._refresh_fields_table(None)
        self._show_result_of_item()

    def _show_result_of_item(self) -> None:
        """En Resultados, pasa al resultado del archivo elegido en la lista, si participó del último proceso."""
        it = self._current_item()
        if self.tabs.currentIndex() != RESULTS or it is None or not self.results or self._outcome is None or self._is_busy():
            return
        found = next((i for i, res in enumerate(self.results) if Path(res["qvd_path"]) == it.path), None)
        shown = self.cmb_result_file.currentIndex()
        if 0 <= shown < len(self.results) and Path(self.results[shown]["qvd_path"]) == it.path:
            found = shown  # del mismo archivo puede haber dos resultados: el procesado y el original
        if found is not None:
            self.cmb_result_file.setCurrentIndex(found)
        elif any(res.get("kind") != "query" for res in self.results):  # si solo se guardó una consulta, no confunde
            self._clear_result_detail(
                f"{it.path.name} no participó en el último proceso." + (
                    " Para ver otro resultado, elegilo arriba." if len(self.results) > 1 else
                    f" El único resultado es el de {_result_name(self.results[0])}: elegilo arriba para verlo.")
            )

    def _refresh_fields_table(self, file_item: Optional[QvdFileItem]) -> None:
        self._syncing_tables = True
        try:
            if file_item is None:
                self.lbl_fields_title.setText("Ningún archivo elegido")
                self.lbl_fields_meta.setText("Elegí un archivo en la lista de la izquierda.")
                self.tbl_fields.setRowCount(0)
                self._refresh_extra_views()
                return

            hdr = file_item.header
            self.lbl_fields_title.setText(file_item.path.name)
            self.tbl_fields.setRowCount(len(hdr.fields))
            self._update_export_button(file_item)
            distinct = {st.name: st.distinct for st in self._stats_for(file_item) or [] if not st.source}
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
                col_item.setFont(ayudas_qt.font(QFont.Bold))
                col_item.setToolTip(fh.name)
                fmt_item = QTableWidgetItem(cqvd._build_xml_fmt_label(fh))
                sym_item = QTableWidgetItem(cqvd.format_number(distinct.get(fh.name, fh.no_of_symbols)))
                sym_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                self.tbl_fields.setItem(r, 1, chk_item)
                self.tbl_fields.setItem(r, 2, col_item)
                self.tbl_fields.setItem(r, 3, fmt_item)
                self.tbl_fields.setItem(r, 4, sym_item)
                self.tbl_fields.setItem(r, 5, QTableWidgetItem())
                self.tbl_fields.setItem(r, NAME_COL, QTableWidgetItem())
                for c in range(2, NAME_COL):
                    self.tbl_fields.item(r, c).setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self._fill_generated_cell(r, file_item)
                self._paint_exported(r, fh.name not in file_item.excluded)
        finally:
            self._syncing_tables = False
        self.tbl_fields.fit_flex_column()
        self._refresh_extra_views()
        self._filter_fields_table()

    def _set_checked(self, col: int, on: bool) -> None:
        """Tilda o destilda «Exportar» (0) o «Limpiar» (1) en todos los campos elegidos."""
        it, rows = self._current_item(), self.tbl_fields.chosen_rows()
        if it is None or self._is_busy() or not rows:
            return
        names = {it.header.fields[r].name for r in rows if self.tbl_fields.item(r, col).flags() & Qt.ItemIsUserCheckable}
        if col == 0:
            it.set_exported(names, on)
        else:
            it.clean_cols = it.clean_cols | names if on else it.clean_cols - names
        self._syncing_tables = True
        try:
            for r in rows:
                cell = self.tbl_fields.item(r, col)
                if cell.flags() & Qt.ItemIsUserCheckable:
                    cell.setCheckState(Qt.Checked if on else Qt.Unchecked)
                self._paint_exported(r, it.header.fields[r].name not in it.excluded)
                self._fill_generated_cell(r, it)
            self.tbl_fields.fit_flex_column()
        finally:
            self._syncing_tables = False
        self._refresh_files_table()
        self._on_selection_edited(it)
        self._update_delim_check()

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
            file_item.set_exported({col_name}, checked)
            self._syncing_tables = True
            self._paint_exported(f_row, checked)
            self._fill_generated_cell(f_row, file_item)
            self._syncing_tables = False
            self._on_selection_edited(file_item)
            return
        if checked:
            file_item.clean_cols.add(col_name)
        else:
            file_item.set_clean(col_name, ())

        self._syncing_tables = True
        try:
            self._fill_generated_cell(f_row, file_item)
            self.tbl_fields.fit_flex_column()
            clean_cell = self.tbl_files.item(file_row, 4)
            if clean_cell is not None:
                self._fill_clean_cell(clean_cell, file_item.ordered_clean_cols)
        finally:
            self._syncing_tables = False
        self._sync_file_marks()
        self._schedule_estimate()
        self._update_delim_check()

    def _fill_generated_cell(self, row: int, it: QvdFileItem) -> None:
        fh = it.header.fields[row]
        text, blocker = it.generated_text(fh.name), it.clean_blocker(fh)
        cell = self.tbl_fields.item(row, 5)
        cell.setText(text or (f"({blocker})" if blocker else "—"))
        cell.setForeground(QColor(tema.ACTION_DARK if text else tema.MUTED))
        cell.setFont(ayudas_qt.font(QFont.Bold if text else QFont.Normal))
        tips = [text or (f"El archivo ya tiene una columna {fh.name}_LIMPIO." if blocker else "")]
        if fh.name in it.dual_fields:
            tips.append("Guarda número y texto: doble clic para elegir cuál exportar.")
        cell.setToolTip("\n".join(t for t in tips if t))
        new = it.renames.get(fh.name)
        cell = self.tbl_fields.item(row, NAME_COL)
        cell.setText(new or fh.name)
        cell.setFont(ayudas_qt.font(QFont.Bold if new else QFont.Normal))
        cell.setForeground(QColor(tema.ACTION_DARK if new else tema.MUTED))
        cell.setToolTip((f"{fh.name} → {new}\n" if new else "") + "Doble clic o F2 para cambiar el nombre.")

    def _edit_field(self, row: Optional[int] = None) -> None:
        """Cambia el nombre de un campo en la salida y, si guarda número y texto, cuál se exporta."""
        it = self._current_item()
        row = self.tbl_fields.currentRow() if row is None else row
        if it is None or not 0 <= row < len(it.header.fields) or self._is_busy():
            return
        name = it.header.fields[row].name

        has_both = name in it.dual_fields or name in it.duals
        dialog = FieldDialog(
            self, name, it.renames.get(name, name), it.duals.get(name, "texto") if has_both else None,
            lambda new, dual: it.change_problem(name, new, dual),
        )
        if dialog.exec_() == QDialog.Accepted:
            self._change_field(it, row, dialog.name(), dialog.dual())

    def _change_field(self, it: QvdFileItem, row: int, new: str, dual: str) -> None:
        it.renames, it.duals = it.changed(it.header.fields[row].name, new, dual)
        self._syncing_tables = True
        self._fill_generated_cell(row, it)
        self._syncing_tables = False
        self.tbl_fields.fit_flex_column()
        self._sync_file_marks()
        self._schedule_estimate()

    def _edit_name(self) -> None:
        """F2: edita el nombre de salida del campo seleccionado, sea cual sea la columna con el foco."""
        row = self.tbl_fields.currentRow()
        if row >= 0 and not self.tbl_fields.isRowHidden(row):
            self.tbl_fields.setCurrentCell(row, NAME_COL)
            self.tbl_fields.editItem(self.tbl_fields.item(row, NAME_COL))

    def _name_problem(self, row: int, text: str) -> str:
        it = self._current_item()
        if it is None or not 0 <= row < len(it.header.fields):
            return ""
        name = it.header.fields[row].name
        return it.change_problem(name, text.strip() or name, it.duals.get(name, "texto"))

    def _rename_field(self, row: int, text: str) -> None:
        it = self._current_item()
        if it is not None and 0 <= row < len(it.header.fields):
            name = it.header.fields[row].name
            if (text.strip() or name) != it.renames.get(name, name):
                self._change_field(it, row, text.strip() or name, it.duals.get(name, "texto"))

    def _paint_exported(self, row: int, exported: bool) -> None:
        name = self.tbl_fields.item(row, 2)
        font = name.font()
        font.setStrikeOut(not exported)
        name.setFont(font)
        name.setForeground(QColor(tema.TEXT if exported else tema.DISABLED_TEXT))

    def _update_rename_button(self) -> None:
        row = self.tbl_fields.currentRow()
        self.btn_rename.setEnabled(row >= 0 and not self.tbl_fields.isRowHidden(row) and not self._is_busy())
        chosen = len(self.tbl_fields.chosen_rows())
        for widget in self._chosen_widgets:
            widget.setVisible(chosen > 1 and self.fields_stack.currentIndex() == FIELDS_VIEW)
        self.btn_rename.setVisible(chosen < 2 and self.fields_stack.currentIndex() == FIELDS_VIEW)  # es de a un campo
        self.lbl_chosen.setText(f"{cqvd.format_number(chosen)} elegidos:")

    def _update_export_button(self, it: QvdFileItem) -> None:
        self.act_export_all.setText("Exportar todos" if it.excluded else "Exportar ninguno")

    def _toggle_export_all(self) -> None:
        it = self._current_item()
        if it is None:
            return
        it.set_exported(it.excluded or {fh.name for fh in it.header.fields}, bool(it.excluded))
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
        self._samples.clear()
        self._clean_values.clear()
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
        base = self.convert_page.is_base()
        if base:
            target, problem = self._single_target()
            if target is None:
                raise ValueError(problem)
            out["database"] = target.name
        if self._is_csv():
            out["csv_sep"] = self._resolve_selected_csv_sep()
        folder = self.txt_out_dir.text().strip().strip('"')
        return recetas.Recipe(
            name, [it.to_recipe() for it in self.items if it.included], os.path.abspath(folder) if folder else "",
            verify=self.chk_verify.isChecked(), verify_full=self.chk_verify_full.isChecked(),
            profile=self.chk_profile.isChecked(), only_changed=self.chk_only_changed.isChecked() and not base,
            receipt=self.chk_receipt.isChecked() and not base, include_values=self.chk_values.isChecked() and not base, **out,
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
        self._note_saved_work()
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
        replaced = self._unsaved([it for it in self.items if recipe.match(it.path) is not None])
        if not self._confirm_loss("¿Abrir la receta? Reemplaza lo que preparaste en sus archivos.", replaced, "Abrir receta"):
            return
        absent: list[str] = []
        for part in recipe.files:
            if any(recipe.match(it.path) is part for it in self.items):
                continue
            try:
                sources = self._in_background(
                    "Buscando los archivos de la receta…", lambda _c, _n, part=part: recetas.Recipe(recipe.name, [part]).sources()
                )
                if sources is None:
                    return
                found, lost = sources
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
        self._note_saved_work()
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
        if recipe.database:
            self.convert_page.txt_name.setText(recipe.database[: -len(".duckdb")])
        self.cmb_compression.setCurrentText(recipe.compression)
        self._select_csv_sep(cqvd.normalize_csv_delimiter(recipe.csv_sep))
        for box, on in (
            (self.chk_verify, recipe.verify), (self.chk_verify_full, recipe.verify_full), (self.chk_profile, recipe.profile),
            (self.chk_skip_existing, False), (self.chk_only_changed, recipe.only_changed), (self.chk_receipt, recipe.receipt),
            (self.chk_values, recipe.include_values),
            *((box, name in recipe.csv_extras) for box, name in zip((self.chk_decimal_comma, self.chk_safe_formulas), escritores.CSV_EXTRAS)),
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
        self.items[file_row].clean_ops.clear()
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
        for table in (self.tbl_preview, self.tbl_output):
            for c in range(table.columnCount()):
                table.setColumnHidden(c, q not in table.horizontalHeaderItem(c).text().lower())
        self.technical_panel.filter_fields(q)
        self.clean_panel.filter_fields(q)
        self._update_rename_button()  # el campo elegido pudo quedar oculto
        rows = range(self.tbl_fields.rowCount())
        self.lbl_fields_empty.setVisible(bool(rows) and all(self.tbl_fields.isRowHidden(r) for r in rows))

    # ------------------------------------------------------------------
    # Estadísticas y vista previa del archivo seleccionado
    # ------------------------------------------------------------------

    def _current_item(self) -> Optional[QvdFileItem]:
        row = self.tbl_files.currentRow()
        return self.items[row] if 0 <= row < len(self.items) else None

    def _set_fields_view(self, index: int) -> None:
        """Muestra una de las vistas del archivo elegido (`FIELDS_VIEW`, `STATS_VIEW`…)."""
        if self.view_buttons[index].isChecked():
            self._show_fields_view(index)
        else:
            self.view_buttons[index].setChecked(True)  # la señal del grupo muestra la vista

    def _show_fields_view(self, index: int) -> None:
        """Muestra una vista del archivo elegido. Si es de otra sección, pasa a esa sección."""
        section = self.tabs.currentIndex()
        if index not in SECTION_VIEWS.get(section, ()):
            section = next(k for k, views in SECTION_VIEWS.items() if index in views)
        self._section_view[section] = index
        if section != self.tabs.currentIndex():
            self.tabs.setCurrentIndex(section)  # al cambiar de sección se vuelve a llamar a esta función
            return
        self._show_fields_widgets(index)
        self._refresh_extra_views()
        self._filter_fields_table()

    def _show_fields_widgets(self, index: int) -> None:
        self.fields_stack.setCurrentIndex(index)
        for i, button in enumerate(self.view_buttons):  # con Tab se llega a la vista elegida; con las flechas, a las otras
            button.setFocusPolicy(Qt.StrongFocus if i == index else Qt.ClickFocus)
        for widget in (self.btn_rename, self.btn_more):
            widget.setVisible(index == FIELDS_VIEW)
        for widget in self._clean_widgets:
            widget.setVisible(index == CLEAN_VIEW and not self._rows_mode)
        self.clean_mode.setVisible(index == CLEAN_VIEW)
        self.rows_panel.btn_search.setVisible(index == CLEAN_VIEW and self._rows_mode)
        self._update_rename_button()
        self.btn_copy_tech.setVisible(index == TECH_VIEW)
        self.txt_field_filter.setVisible(index not in (FILTER_VIEW, QUALITY_VIEW, COMPARE_VIEW) and not (index == CLEAN_VIEW and self._rows_mode))
        self.r_spacer.changeSize(0, 0, QSizePolicy.Expanding if self.txt_field_filter.isHidden() else QSizePolicy.Fixed)
        self._r_bar.invalidate()
        self.btn_count_output.setVisible(False)  # solo si en Vista de salida falta contar
        for widget in (self.btn_calc_stats, self.btn_compare, self.btn_export_stats):
            widget.setVisible(index == STATS_VIEW)

    def _refresh_extra_views(self) -> None:
        """Actualiza la vista del archivo elegido que está a la vista."""
        index = self.fields_stack.currentIndex()
        it = self._current_item()
        if it is not None:
            self.lbl_fields_title.setText("Comparar versiones" if index == COMPARE_VIEW else it.path.name)
        if index == COMPARE_VIEW:
            self.lbl_fields_meta.setText("Se comparan todas las filas de los originales, sin filtros ni limpiezas.")
        elif it is not None:
            hdr = it.header
            first = lambda total: cqvd.format_number(min(analisis.PREVIEW_ROWS, total))  # noqa: E731
            output = "Cómo va a quedar la salida"
            if it.active_filter is None:
                output += f": primeras {first(hdr.no_of_records)} filas."
            elif it.matched is not None:
                output += f": primeras {first(len(it.matched))} {'filas que salen' if it.query_filter is None or it.drop.only_removes is not None else 'filas que cumplen el filtro'}."
            self.lbl_fields_meta.setText(
                f"{cqvd.format_number(hdr.no_of_records)} filas · {len(hdr.fields)} columnas · "
                + (
                    "Elegí qué exportar y con qué nombre.",
                    "Se calculan sobre todas las filas." + self._missing_clean_stats(it),
                    f"Datos originales: primeras {first(hdr.no_of_records)} filas.",
                    "Elegí qué filas exportar.",
                    "Se comprueban todas las filas.",
                    output,
                    "Lo que dice el encabezado del archivo.",
                    "Elegí qué filas quitar o marcar." if self._rows_mode else "Elegí qué limpiar y mirá cómo queda.",
                )[index]
            )
        self._show_output_summary()
        if index == STATS_VIEW:
            self._refresh_stats_view()
        elif index in (PREVIEW_VIEW, OUTPUT_VIEW):
            self._refresh_preview_view()
        elif index == CLEAN_VIEW:
            self._load_rows_panel() if self._rows_mode else self._load_clean_panel()
        elif index == TECH_VIEW:
            self._refresh_technical_view()
        elif index == FILTER_VIEW:
            self._load_filter_panel()
        elif index == QUALITY_VIEW:
            self._load_quality_panel()
        elif index == COMPARE_VIEW:
            self._load_compare_panel()

    def _missing_clean_stats(self, it: QvdFileItem) -> str:
        """Se eligió una limpieza después de calcular: sus estadísticas todavía no están."""
        stats = self._stats_for(it)
        missing = it.clean_cols - {s.source for s in stats} if stats else set()
        return " Volvé a calcular para sumar las columnas _LIMPIO." if missing else ""

    # ---- limpieza: filas que se quitan

    def _set_rows_mode(self, on: bool) -> None:
        """Dentro de Limpieza, los valores de los campos o las filas enteras."""
        self._rows_mode = on
        self.clean_mode.set(on)
        self.clean_stack.setCurrentWidget(self.rows_panel if on else self.clean_panel)
        self._show_fields_view(CLEAN_VIEW)

    def _load_rows_panel(self) -> None:
        it = self._current_item()
        if it is None:
            self.rows_panel.load({}, filas.RowDrop(), False, {})
            self.rows_panel.show_found(None)
            self._refresh_rows()
            return
        error, kinds = "", {}
        try:
            kinds = it.load_kinds()
        except OSError as exc:
            error = cqvd.describe_error(exc)
        arrow = {filtros.NUMERO: "double", filtros.FECHA: "date32", filtros.TEXTO: "string"}
        cleaned = {n: limpieza.kind_of(limpieza.result_type(ops, arrow[kinds.get(n, filtros.TEXTO)])) for n, ops in it.clean_specs.items()}
        self.rows_panel.load(kinds, it.drop, it.drop_clean, cleaned)
        problem = error or self.rows_panel.keep_problem() or self._filter_problem(it)
        text = problem or ("Cambiaste algo desde la última búsqueda: apretá Buscar para actualizar." if it.found is None and it.looked[1] is not None else "")
        self.rows_panel.show_found(None if problem else it.found, text, "aviso" if problem else "")
        self.rows_panel.btn_search.setEnabled(not problem and not self._is_busy())
        self._refresh_rows()

    @staticmethod
    def _filter_problem(it: QvdFileItem) -> str:
        try:
            filtros.validate(replace(it.row_filter, drop=it.drop_rules), it.kinds)
        except filtros.FilterError as exc:
            return str(exc)
        return ""

    def _on_drop_changed(self) -> None:
        it = self._current_item()
        if it is None or self._is_busy():
            return
        it.drop, it.drop_clean = self.rows_panel.rules()
        self._on_selection_edited(it)
        self._load_rows_panel()
        if it.drop.active is None or it.matched is None:
            self._reset_status()
        else:
            num = cqvd.format_number
            self._say(f"Salen {num(len(it.matched))} de {num(it.header.no_of_records)} filas.")
        # Si ya se había buscado y el archivo no es enorme, se actualiza solo.
        if it.found is None and it.looked[1] is not None and it.header.no_of_records <= QUICK_ROWS and not self._filter_problem(it):
            QTimer.singleShot(0, lambda: self._run_count(True))

    def _save_removed(self) -> None:
        """Las filas que no van a la salida, en otro archivo, con los mismos campos y limpiezas."""
        it = self._current_item()
        if self._is_busy() or it is None or it.drop.only_removes is None:
            return
        problem = it.selection_problem()
        if problem:
            QMessageBox.warning(self, "No se pueden guardar las filas", problem)
            return
        path = self.query_panel._ask_path("Guardar las filas quitadas", f"{it.path.stem}_quitadas.csv", {
            "CSV (*.csv)": ".csv", "Excel (*.xlsx)": ".xlsx", "Parquet (*.parquet)": ".parquet"})
        if path is None:
            return
        rule = replace(it.query_filter, drop=replace(it.query_filter.drop, removed=True))
        options = {"csv_sep": ";", "csv_quoting": "needed"}
        if path.suffix.lower() == ".csv":
            try:
                options = self._csv_options()
            except ValueError as exc:
                QMessageBox.warning(self, "Separador CSV inválido", str(exc))
                return

        def work(cancel: threading.Event, report: Callable[[str], None]) -> dict[str, Any]:
            with redirect_stdout(io.StringIO()):
                return cqvd.process_qvd_file(
                    it.path, path.parent, "zstd", 128, False, False, False, True, 1000, False, clean_html_cols=it.clean_specs,
                    progress_callback=lambda p: report(p["message"]), cancel_event=cancel, output_format=path.suffix.lower()[1:],
                    csv_compression="none", output_stem=path.stem, export_cols=it.export_cols, row_filter=rule, renames=dict(it.renames),
                    dual_modes=dict(it.duals), **options,
                )

        def later(text: str, state: str) -> None:  # al terminar, la ventana vuelve a cargar el panel
            QTimer.singleShot(0, lambda: self.rows_panel.set_status(text, state))

        def done(res: dict[str, Any]) -> str:
            if res["status"] != "OK":
                later("No hay filas para guardar." if res["status"] == "NO_ROWS" else "El archivo no pasó la verificación: no lo uses.", "aviso")
                return "No se guardaron las filas."
            text = f"{path.name}: {_plural('{n} fila(s)', res['no_of_records'])}, {cqvd._format_size(res['output_size_bytes'])}."
            later(f"Se guardó {text} Está en {path.parent}", "")
            return text

        self._start_compare(f"Guardando {path.name}", done, lambda error: later(error, "error"), work, "Filas quitadas")

    def _edit_table(self, name: str) -> None:
        """Abre la tabla de reemplazos de un campo; los valores se leen mientras está abierta."""
        it = self._current_item()
        if it is None or self._is_busy():
            return
        now = it.clean_specs.get(name, ())
        mine = next((op for op in now if limpieza.base(op) == "reemplazar"), "")
        before = tuple(op for op in now if limpieza.position(op) < limpieza.position("reemplazar="))
        dialog = TableDialog(self, name, mine, str(it.path.parent))
        path = it.path
        worker = QuickWorker(name, lambda ev: analisis.value_counts(path, name, before, cancel_event=ev))
        worker.finished_task.connect(lambda _tag, result, error: dialog.show_error(error) if error else result and dialog.show_values(*result),
                                     Qt.QueuedConnection)
        worker.start()
        accepted = dialog.exec_() == QDialog.Accepted
        worker.cancel_event.set()
        worker.wait()
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
        if accepted:
            row = self.clean_panel.rows()[self.clean_panel.row_of(name)]
            ops = self.clean_panel.applicable(row, dialog.operation())
            if ops is not None:
                self._change_clean({name: ops})
        dialog.deleteLater()

    # ---- limpieza

    def _load_clean_panel(self) -> None:
        it = self._current_item()
        if it is None:
            self.clean_panel.load(None, [], None, "Elegí un archivo en la lista de la izquierda.")
            return
        key = self._scan_key(it.path)
        samples = self._samples.get(key)
        if samples is None:
            self.clean_panel.load(key, [], None, "Leyendo una muestra de los campos…")
            self._start_samples(it)
        elif isinstance(samples, str):
            self.clean_panel.load(key, [], None, f"No se pudo leer el archivo: {samples}")
        else:
            rows = [
                CleanRow(
                    fh.name, it.clean_specs.get(fh.name, ()), fh.name not in it.excluded, CLEAN_BLOCKERS.get(it.clean_blocker(fh), ""),
                    it.renames.get(fh.name, ""), fh.no_of_symbols,
                )
                for fh in it.header.fields
            ]
            self.clean_panel.load(
                key, rows, samples, "" if rows else "El archivo no tiene campos.",
                {(name, ops): done for (k, name, ops), done in self._clean_values.items() if k == key},
            )
        self._sync_review_button()

    def _sync_review_button(self, busy: Optional[bool] = None) -> None:
        it = self._current_item()
        idle = it is not None and not (self._is_busy() if busy is None else busy)
        n = len(self.clean_panel.to_review()) if it is not None else 0
        self.btn_review_clean.setText(f"Revisar sugerencias ({n})…" if n else "Revisar sugerencias…")
        self.btn_review_clean.setEnabled(idle and bool(self.clean_panel.rows()))
        self.act_clear_clean.setEnabled(idle and bool(it.clean_cols))

    def _review_suggestions(self) -> None:
        it = self._current_item()
        if it is None or self._is_busy():
            return
        chosen = self.clean_panel.chosen_rows()
        dialog = ReviewDialog(self.clean_panel, it.path.name, chosen[0].name if len(chosen) == 1 else "")
        dialog.exec_()
        self._sync_review_button()
        dialog.deleteLater()

    def _clean_specs_done(self, it: QvdFileItem) -> tuple[limpieza.Specs, bool]:
        """Las limpiezas con el promedio, la moda o los límites ya calculados, y si falta alguno: en ese caso los pide."""
        key, out, missing = self._scan_key(it.path), {}, False
        for name, ops in it.clean_specs.items():
            if any(op in limpieza.CALCULATED or limpieza.base(op) == "completar" for op in ops):
                done = self._clean_values.get((key, name, ops))
                missing = missing or done is None
                if done is None:
                    self._want_values(name, ops)
                ops = done or ops
            out[name] = ops
        return out, missing

    def _want_values(self, name: str, ops: tuple[str, ...]) -> None:
        it = self._current_item()
        if it is not None:
            wanted = (self._scan_key(it.path), it.path, name, ops)
            if wanted not in self._values_wanted:
                self._values_wanted.append(wanted)
            QTimer.singleShot(0, self._start_values)

    def _start_values(self) -> None:
        """Calcula lo que haya pendiente de un archivo; lo demás espera a que termine."""
        if self._values_worker is not None or not self._values_wanted or self._closing:
            return
        key, path = self._values_wanted[0][:2]
        specs: limpieza.Specs = {}
        for wanted in list(self._values_wanted):
            if wanted[0] == key and wanted[2] not in specs:
                specs[wanted[2]] = wanted[3]
                self._values_wanted.remove(wanted)
        worker = QuickWorker((key, specs), lambda ev: analisis.resolve_file(path, specs, ev))
        worker.finished_task.connect(self._on_values_ready)
        self._values_worker = worker
        worker.start()

    def _on_values_ready(self, tag: tuple[str, limpieza.Specs], result: Optional[limpieza.Specs], error: str) -> None:
        worker, self._values_worker = self._values_worker, None
        if worker is not None:
            worker.wait()
        key, specs = tag
        if error:
            self._log_message("Limpieza", f"No se pudo calcular con qué completar los vacíos: {error}", registro.ERROR)
        for name, done in (result or {}).items():
            self._clean_values[key, name, specs[name]] = done
            self.clean_panel.set_values(key, name, specs[name], done)
        self._start_values()
        if result and self.fields_stack.currentIndex() == OUTPUT_VIEW:
            self._refresh_extra_views()
        self._sync_review_button()

    def _start_samples(self, it: QvdFileItem) -> None:
        if self._sample_worker is not None:
            return  # al terminar, se vuelve a mirar qué archivo está seleccionado
        path = it.path
        worker = QuickWorker(self._scan_key(path), lambda ev: analisis.sample_values(path, cancel_event=ev))
        worker.finished_task.connect(self._on_samples_ready)
        self._sample_worker = worker
        worker.start()

    def _on_samples_ready(self, key: str, result: Any, error: str) -> None:
        worker, self._sample_worker = self._sample_worker, None
        if worker is not None:
            worker.wait()
        if result is None and not error:
            return
        self._samples[key] = error or result
        if error:
            self._log_message("Limpieza", error, registro.ERROR)
        if self.fields_stack.currentIndex() == CLEAN_VIEW:
            self._load_clean_panel()
            self._filter_fields_table()

    def _change_clean(self, changes: dict[str, tuple[str, ...]]) -> None:
        it = self._current_item()
        if it is None or self._is_busy() or not changes:
            return
        for name, ops in changes.items():
            it.set_clean(name, ops)
        self._refresh_fields_table(it)
        self._on_selection_edited(it)

    def _toggle_originals(self, names: list[str], on: bool) -> None:
        it = self._current_item()
        if it is not None and not self._is_busy():
            it.set_exported(set(names), on)
            self._refresh_fields_table(it)
            self._on_selection_edited(it)

    def _show_output_summary(self) -> None:
        """Arriba de la vista de salida: qué limpiezas y qué filtro tiene aplicados."""
        it = self._current_item()
        shown = it is not None and self.fields_stack.currentIndex() == OUTPUT_VIEW
        for label in (self.lbl_out_clean, self.lbl_out_filter):
            label.setVisible(shown)
        if not shown:
            return
        done = [f"{it.renames.get(name, name)}_LIMPIO: {limpieza.describe(ops)}" for name, ops in self._clean_specs_done(it)[0].items()]
        self.lbl_out_clean.setText("Limpiezas: " + (" · ".join(done) or "ninguna."))
        lines: list[str] = []
        if it.active_filter is not None:
            try:
                lines = filtros.describe(it.active_filter, it.load_kinds())
            except (filtros.FilterError, OSError) as exc:
                lines = [str(exc)]
        self.lbl_out_filter.setText("Filas: " + (" · ".join(lines) or "ninguno, salen todas las filas."))

    # ---- reglas de calidad

    def _load_quality_panel(self) -> None:
        it = self._current_item()
        kinds: dict[str, str] = {}
        if it is not None:
            try:
                kinds = it.load_kinds()
            except OSError as exc:
                self._log_message("No se pudo leer el archivo", cqvd.describe_error(exc), registro.ERROR)
        wanted = list(it.rules) if it is not None and kinds else []  # también las de un campo que ya no está
        # Si ya muestra estas reglas no se rearma: la persona puede estar escribiendo en una.
        if self._rules_shown != (it, kinds) or self.quality_panel.rules() != wanted:
            self.quality_panel.load(kinds, wanted)
            self._rules_shown = (it, dict(kinds))
        self._show_quality_status()

    def _on_rules_changed(self) -> None:
        it = self._current_item()
        if it is not None:
            before = it.drop.checks
            it.rules = self.quality_panel.rules()
            if it.drop.checks != before:
                self._on_selection_edited(it)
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
        current = report is not None and [r.rule.test for r in report.results] == [r.test for r in rules]
        text, state = "", ""
        # Una regla de un campo que ya no está no impide comprobar las demás.
        blocked = any(p for p, rule in zip(problems, self.quality_panel.rules()) if rule.field in it.kinds) if it is not None else False
        if blocked:
            text, state = "Completá las reglas marcadas para poder comprobar.", "aviso"
        elif rules and not current:
            text = "Apretá Comprobar para contar las filas que no cumplen."
        missing = [r.field for r in rules if it is not None and it.kinds and r.field not in it.kinds]
        if missing:
            text = " ".join(filter(None, (text, f"Este archivo ya no tiene {', '.join(dict.fromkeys(missing))}: cambiá el campo de esas reglas o quitalas.")))
            state = "aviso"
        self.quality_panel.set_status(text, state)
        self.quality_panel.setEnabled(not busy)
        self.btn_add_rule.setEnabled(not busy and it is not None and bool(it.kinds))
        self.btn_suggest.setEnabled(not busy and it is not None)
        self.btn_check.setEnabled(not busy and bool(rules) and not blocked)
        self.btn_quality_report.setEnabled(not busy and current and bool(rules))
        self._refresh_rows()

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
        if not new:
            self._say("No hay más reglas para sugerir.")
            return
        dialog = SuggestDialog(self, it.path.name, new, it.load_kinds())
        if dialog.exec_() != QDialog.Accepted:
            self._say("No se agregó ninguna regla.")
            return
        chosen = dialog.chosen()
        it.rules = it.rules + chosen
        self._refresh_extra_views()
        self._say(_plural("Se agregaron {n} regla(s).", len(chosen)))

    def _run_quality(self) -> None:
        self._reload_changed()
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
            self._previews = {k: v for k, v in self._previews.items() if "|regla|" not in k}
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
        self._show_took(task)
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

    # ---- comparar dos versiones

    def _load_compare_panel(self) -> None:
        if self._is_busy():
            return
        it = self._current_item()
        tables: list[consultas.Table] = []
        try:
            tables = consultas.make_tables([i.header for i in self.items])
        except (OSError, ValueError) as exc:  # el archivo se movió o se dañó después de agregarlo
            self._log_message("No se pudo leer el archivo", cqvd.describe_error(exc), registro.ERROR)
        self.compare_panel.load(tables, it.path if it is not None else None)

    def _start_compare(
        self, title: str, done: Callable[[Any], str], failed: Callable[[str], None], func: Callable[..., Any], kind: str = "Comparar versiones"
    ) -> None:
        """`done` recibe el resultado, lo muestra y devuelve cómo contarlo; `failed`, el error."""
        self._show_status("Procesando", f"{title}...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setRange(0, 0)  # no se puede saber cuánto falta
        self._stop_delim_scan()
        self._compare_done, self._compare_failed = done, failed
        worker = CompareWorker(func)
        self._detect_worker = worker
        self._detect_task = self.log.begin(kind, title, [("query", title)])
        self._detect_task.start_step("query")
        self.txt_log.refresh()
        worker.progress.connect(self._on_query_progress)
        worker.finished_task.connect(self._on_compare_finished)
        self._update_action_buttons(detecting=True)
        worker.start()

    def _run_compare(self) -> None:
        self._reload_changed()
        panel = self.compare_panel
        if self._is_busy() or panel.problem():
            return
        old, new, key, fields = panel.choice()
        stamps = [self._scan_key(p) for p in (old, new)]

        def done(res: comparador.Comparison) -> str:
            self._compare_stamps = stamps
            panel.show_result(res)
            c = res.counts
            return (f"{_plural('{n} fila(s) cambiada(s)', c[comparador.CHANGED])}, {_plural('{n} nueva(s)', c[comparador.NEW])} y "
                    f"{_plural('{n} eliminada(s)', c[comparador.REMOVED])}.")

        self._start_compare(f"Comparando {old.name} con {new.name}", done, panel.show_failure,
                            lambda cancel, report: comparador.compare(old, new, key, fields, cancel, report))

    def _export_differences(self) -> None:
        panel, res = self.compare_panel, self.compare_panel.result
        if self._is_busy() or res is None:
            return
        if [self._scan_key(p) for p in (res.old, res.new)] != self._compare_stamps:
            panel.show_message("Uno de los archivos cambió en el disco desde que se comparó. Volvé a comparar.", "aviso")
            return
        dialog = ExportDialog(self)
        if dialog.exec_() != QDialog.Accepted:
            return
        whole = dialog.rb_rows.isChecked()
        kinds = {k: v for k, v in SAVE_FILTERS.items() if v != ".duckdb"}
        path = self.query_panel._ask_path("Exportar diferencias", f"{res.new.stem}_diferencias.csv", {
            k: kinds[k] for k in sorted(kinds, key=lambda k: kinds[k] != ".csv")})
        if path is None:
            return
        opts = {}
        if consultas.output_kind(path)[0] == "csv":
            try:
                opts = self._csv_options()
            except ValueError as exc:
                QMessageBox.warning(self, "Separador CSV inválido", str(exc))
                return

        def done(saved: consultas.Exported) -> str:
            text = f"{saved.path.name}: {cqvd.format_number(saved.rows)} filas, {cqvd._format_size(saved.size)}."
            notices = "".join(f"\n{n}" for n in saved.notices)
            panel.show_message(f"Se guardó {text}\nEstá en {saved.path.parent}{notices}", "aviso" if notices else "ok")
            return text

        self._start_compare(f"Exportando a {path.name}", done, lambda error: panel.show_message(error, "error"),
                            lambda cancel, report: comparador.export(res, path, whole, cancel, report, **opts))

    def _on_compare_finished(self, result: Any, error: str, cancelled: bool) -> None:
        self._release_detect_worker()
        task, self._detect_task = self._detect_task, None
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        text = ""
        if not cancelled and not error and not self._closing:
            text = self._compare_done(result)
        if task is not None:
            if error:
                task.note(error, registro.ERROR, without_values="(el detalle puede mostrar un valor de la clave)")
            elif not cancelled:
                task.end_step("query", registro.OK, text)
        self._finish_task(task, cancelled, bool(error), "Terminado sin errores")
        if self._closing:
            self.close()
            return
        self._update_action_buttons()
        self._refresh_extra_views()
        self._reset_status()
        self._show_took(task)
        if not self._delim_stopped:
            self._schedule_delim_scan()
        if self._estimated is None:
            self._schedule_estimate()
        if error:
            self._compare_failed(error)
        self.lbl_header_badge.setText("Cancelado" if cancelled else "Con errores" if error else "Completado")
        self.lbl_stage.setText("Comparación cancelada." if cancelled else "No se pudo terminar la comparación." if error else text)

    # ---- filas de ejemplo de Calidad y de Filtrar

    def _rows_request(self) -> tuple[Optional[RowsView], str, Optional[tuple[str, Any, list[str]]]]:
        """Qué filas tiene que mostrar la vista actual: dónde, por qué no hay ninguna, y (clave, filas, campos de interés)."""
        index, it = self.fields_stack.currentIndex(), self._current_item()
        if index == CLEAN_VIEW and self._rows_mode:
            view = self.rows_panel.rows_view
            rows, _states, fields = self.rows_panel.shown_rows()
            if it is None or not rows:
                return view, "", None
            return view, "", (f"{self._scan_key(it.path)}|grupo|{rows!r}", rows, fields)
        if index == FILTER_VIEW:
            view = self.filter_panel.rows_view
            if it is None or not it.row_filter.conditions:
                return view, "Sin filtro salen todas las filas. Las primeras están en Explorar, en Vista previa.", None
            if it.matched is None:
                return view, "Apretá Contar filas para ver las primeras que cumplen.", None
            if not len(it.matched):
                return view, "Ninguna fila cumple el filtro.", None
            fields = list(dict.fromkeys(c.field for c in it.row_filter.conditions))
            return view, "", (f"{self._scan_key(it.path)}|filas|{it.active_filter!r}", it.matched, fields)
        if index == QUALITY_VIEW:
            panel = self.quality_panel
            view, row = panel.rows_view, panel.current()
            res = panel.result(row)
            if row < 0:
                return view, "Elegí una regla para ver las filas que no la cumplen.", None
            if panel.state(row) == "pendiente" or res is None:
                return view, "Apretá Comprobar para ver las filas que no cumplen esta regla.", None
            if not res.failed:
                return view, "Todas las filas cumplen esta regla.", None
            return view, "", (f"{self._scan_key(it.path)}|regla|{res.rule!r}", res.rows, [res.rule.field])
        return None, "", None

    def _refresh_rows(self) -> None:
        """Muestra las filas de ejemplo de la vista actual; si no se leyeron, las pide en segundo plano."""
        view, message, request = self._rows_request()
        if view is None:
            return
        quality, dropping = view is self.quality_panel.rows_view, view is self.rows_panel.rows_view
        total = len(request[1]) if request is not None else 0
        if quality:
            res = self.quality_panel.result(self.quality_panel.current())
            view.lbl_title.setText(f"Filas que no cumplen: {res.rule.field}" if request is not None else "Filas que no cumplen")
            more = f"Ver las primeras {cqvd.format_number(total)}…" if request is not None and res.failed > total else (
                f"Ver las {cqvd.format_number(total)} filas…" if total != 1 else "Ver la fila…")
            view.button.setText(more)
            view.button.setEnabled(self._rows_open == "")
        view.button.setVisible(request is not None and not dropping)
        data = self._previews.get(request[0]) if request is not None else None
        if not isinstance(data, analisis.Preview):
            self._shown_preview.pop(view.table, None)
            if request is not None:
                message = f"No se pudieron leer las filas: {data}" if data else "Leyendo las filas…"
            view.show_message(message)
            if request is not None and not data:
                self._start_rows(request, analisis.PREVIEW_ROWS)
            return
        shown = (id(data), request[0], tuple(self.rows_panel.shown_rows()[1]) if dropping else ())
        if self._shown_preview.get(view.table) == shown:
            return
        self._shown_preview[view.table] = shown
        view.show_message("")
        self._fill_rows(view.table, data, request)
        of = res.failed if quality else total
        text = f"{cqvd.format_number(data.rows)} de {cqvd.format_number(of)} filas"
        view.lbl_count.setText(text + self._skipped_note(data))
        view.lbl_count.setToolTip(f"Tardarían mucho en leerse: {', '.join(data.skipped)}" if data.skipped else "")

    @staticmethod
    def _skipped_note(data: "analisis.Preview") -> str:
        return _plural(" · sin {n} campo(s) de texto muy grande(s)", len(data.skipped)) if data.skipped else ""

    def _fill_rows(self, table: DataTable, data: "analisis.Preview", request: tuple[str, Any, list[str]]) -> None:
        """Primero el número de fila y los campos de la regla o del filtro; después, los demás."""
        _key, rows, fields = request
        found = {name: (name, values, kind) for name, values, kind in zip(data.names, data.columns, data.types)}
        columns = [("Fila", [int(n) + 1 for n in rows[: data.rows]], "int64")]
        if self.fields_stack.currentIndex() == CLEAN_VIEW:
            columns.insert(0, ("En la salida", self.rows_panel.shown_rows()[1][: data.rows], "string"))
        columns += [found.pop(name) for name in fields if name in found]
        if self.fields_stack.currentIndex() == QUALITY_VIEW:
            rule = self.quality_panel.result(self.quality_panel.current()).rule
            columns.append(("Motivo", [calidad.reason(rule, v) for v in columns[1][1]], "string"))
        columns += found.values()
        self._fill_data_table(table, [(name, values) for name, values, _kind in columns])
        table.show_types(
            [kind for _n, _v, kind in columns], [values for _n, values, _k in columns],
            "Ordena solo las filas que se ven. No cambia la conversión.",
        )

    def _start_rows(self, request: tuple[str, Any, list[str]], limit: int, tag: str = "") -> None:
        key, rows, fields = request
        worker = self._rows_worker
        if worker is not None:
            if worker.tag != (tag or key):
                worker.cancel_event.set()  # al terminar, se vuelve a mirar qué hace falta
            return
        if self._is_busy() or self._closing:
            return
        path = self._current_item().path
        worker = QuickWorker(
            tag or key, lambda ev: analisis.preview_rows(path, limit, ev, row_numbers=rows[:limit], quick=fields)
        )
        worker.finished_task.connect(self._on_rows_ready)
        self._rows_worker = worker
        worker.start()

    def _on_rows_ready(self, tag: str, result: Optional["analisis.Preview"], error: str) -> None:
        worker, self._rows_worker = self._rows_worker, None
        if worker is not None:
            worker.wait()
        if self._closing:
            return
        opening, self._rows_open = self._rows_open == tag, ""
        if error:
            self._log_message("Filas de ejemplo", error, registro.ERROR)
        if result is not None or error:
            if not opening:
                self._previews[tag] = result if result is not None else error
            elif error:
                QMessageBox.warning(self, "No se pudieron leer las filas", error)
        self._refresh_rows()
        _view, _message, request = self._rows_request()
        if opening and result is not None and request is not None and tag == f"{request[0]}|todas":
            self._show_rows_dialog(request, result)

    def _open_rows(self) -> None:
        """Las filas que no cumplen la regla elegida, en una ventana grande."""
        _view, _message, request = self._rows_request()
        if request is None or self._is_busy():
            return
        data = self._previews.get(request[0])
        if isinstance(data, analisis.Preview) and data.rows == len(request[1]):
            self._show_rows_dialog(request, data)
        elif self._rows_worker is None:
            self._rows_open = f"{request[0]}|todas"
            self._start_rows(request, calidad.ROWS, self._rows_open)
            self.quality_panel.rows_view.button.setEnabled(False)

    def _show_rows_dialog(self, request: tuple[str, Any, list[str]], data: "analisis.Preview") -> None:
        panel, it = self.quality_panel, self._current_item()
        res = panel.result(panel.current())
        text = f"{it.path.name} · {res.rule.field} {calidad.describe(res.rule, res.kind)} · {calidad.result_text(res, it.quality.rows)}"
        if res.failed > data.rows:
            text += f". Se muestran las primeras {cqvd.format_number(data.rows)}."
        dialog = RowsDialog(self, "Filas que no cumplen la regla", text + self._skipped_note(data))
        self._fill_rows(dialog.table, data, request)
        dialog.exec_()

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
                _save_problem(out, exc),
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
        stats = self._stats_for(it)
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
        pair = [(p.path.name, self._stats_for(p)) for p in (it, other)]
        if pair[0][0] == pair[1][0]:
            pair = [(str(p.path), s[1]) for p, s in zip((it, other), pair)]
        CompareDialog(self, pair[0], pair[1], self._export_comparison).exec_()

    def _export_comparison(self, diffs: list[analisis.FieldDiff], first: str, second: str) -> None:
        name = f"{Path(first).stem}_comparado_con_{Path(second).stem}.csv"
        out = self._ask_save_path("Exportar comparación", name, "CSV para Excel (*.csv)")
        if out is not None:
            self._save_file("Comparación guardada", out, lambda p: analisis.export_diff_csv(diffs, p, first, second))

    def _refresh_technical_view(self) -> None:
        it = self._current_item()
        key = self._scan_key(it.path) if it is not None else ""
        if key and key == self._technical_key:
            return
        self._technical_key = ""
        if it is None:
            self.technical_panel.show_message("Elegí un archivo en la lista de la izquierda.")
        else:
            try:
                self.technical_panel.load(analisis.technical_info(it.path))
                self._technical_key = key
            except Exception as exc:
                self.technical_panel.show_message(f"No se pudo leer la información: {cqvd.describe_error(exc)}")
        self.btn_copy_tech.setEnabled(bool(self._technical_key))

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
            self._sync_file_marks()
            self._schedule_estimate()
            self._reset_status()
        self._show_filter_status()

    def _show_filter_status(self, error: str = "") -> None:
        """Debajo de las condiciones: qué falta corregir o cuántas filas cumplen."""
        it = self._current_item()
        rf = it.row_filter if it is not None and it.row_filter.conditions else None
        problem = error
        if rf is not None and not problem:
            try:
                filtros.validate(rf, it.kinds)
            except filtros.FilterError as exc:
                problem = str(exc)
        text, state = problem, "aviso" if problem else ""
        if rf is not None and not problem:
            if it.matched is None:
                text = "Apretá Contar filas para saber cuántas cumplen y verlas en Vista de salida."
            elif not len(it.matched):  # si hay, cuántas son ya se ve en las tarjetas
                text, state = "Ninguna fila cumple el filtro: no hay nada para exportar.", "aviso"
            elif it.drop.only_removes is not None and it.filtered > len(it.matched):
                text = f"De esas, {_plural('{n} fila(s)', it.filtered - len(it.matched))} no salen: son las que se quitan en Limpieza o en Calidad."
        self.filter_panel.set_status(text, state)
        if it is not None:
            self.filter_panel.show_counts(
                it.header.no_of_records, None if it.matched is None or problem else it.filtered, it.matched_each
            )
        self.filter_panel.set_scope(self.query_panel.use_filters())
        busy = self._is_busy()
        self.btn_count.setEnabled(not busy and rf is not None and not problem)
        self.btn_clear_filter.setEnabled(not busy and rf is not None)
        self.btn_add_condition.setEnabled(not busy and it is not None and bool(it.kinds))
        self._refresh_rows()

    def _run_count(self, look: bool = False) -> None:
        """Busca qué filas salen. `look`: también las repetidas y los atípicos, aunque no se quiten."""
        self._reload_changed()
        it = self._current_item()
        if self._is_busy() or it is None or it.active_filter is None and not look:
            return
        rule = replace(it.row_filter, drop=it.drop_rules) if look else it.active_filter
        self._show_status("Procesando", f"Buscando filas repetidas y atípicos en {it.path.name}..." if look
                          else f"Contando las filas de {it.path.name} que {'salen' if rule.drop is not None else 'cumplen el filtro'}...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setValue(0)
        self._stop_delim_scan()
        self._count_item = it
        worker = CountWorker(it.path, rule, EXAMPLES if look else 0)
        self._detect_worker = worker
        self._detect_task = self.log.begin("Filas repetidas y atípicos" if look else "Filtro de filas", it.path.name, [("count", "Búsqueda de las filas")])
        for line in filtros.describe(it.active_filter, it.kinds) if it.active_filter is not None else ():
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
        self.lbl_stage.setText(f"{label}..." if self._detect_worker.row_filter.drop is not None else f"Filtro: {label}...")
        if self._detect_task is not None:
            self._detect_task.pct = frac
            self._detect_task.start_step("count", detail=label)

    def _on_count_finished(self, rows: Optional[Any], error: Optional[Exception]) -> None:
        worker = self._detect_worker
        self._release_detect_worker()
        it, self._count_item = self._count_item, None
        task, self._detect_task = self._detect_task, None
        message = cqvd.describe_error(error) if error is not None else ""
        text = ""
        if rows is not None and it is not None:
            it.matched, it.counted = rows, (it.active_filter, worker.each, worker.found)
            if worker.examples:
                it.keep_search(worker.found)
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
        self._show_took(task)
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
            self.lbl_stage.setText(f"{'Cumplen el filtro' if it.row_filter.conditions and it.drop.only_removes is None else 'Salen'} {text}.")

    def _stats_for(self, it: Optional[QvdFileItem]) -> Optional[list["analisis.FieldStats"]]:
        """Estadísticas ya calculadas, sin las de columnas _LIMPIO cuya limpieza cambió después."""
        stats = self._stats.get(self._scan_key(it.path)) if it is not None else None
        if stats:
            specs = it.clean_specs
            stats[:] = [s for s in stats if not s.source or specs.get(s.source) == s.clean]
        return stats

    def _refresh_stats_view(self) -> None:
        it = self._current_item()
        stats = self._stats_for(it)
        self.btn_export_stats.setEnabled(bool(stats) and not self._is_busy())
        if it is None:
            self.lbl_stats_msg.setText("Elegí un archivo en la lista de la izquierda.")
        else:
            self.lbl_stats_msg.setText("Apretá Calcular para ver las estadísticas de los campos de este archivo.")
        self.lbl_stats_msg.setVisible(not stats)
        self.tbl_stats.horizontalHeader().setVisible(bool(stats))  # sin datos, los títulos solo confunden
        self.tbl_stats.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if stats else Qt.ScrollBarAlwaysOff)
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
                    cell.setForeground(QColor(tema.CAUTION))
                self.tbl_stats.setItem(r, c, cell)
        if stats:
            self._fit_data_columns(self.tbl_stats)
            row = max(0, self.tbl_stats.currentRow())
            if self.tbl_stats.currentRow() < 0:
                self.tbl_stats.selectRow(0)
            self._show_chart_of(row)
        else:
            self.chart_panel.show_field(None)

    def _show_chart_of(self, row: int) -> None:
        """El gráfico del campo elegido en la tabla de estadísticas."""
        stats = self._stats_for(self._current_item())
        self.chart_panel.show_field(stats[row] if stats and 0 <= row < len(stats) else None)

    @staticmethod
    def _fit_data_columns(table: QTableWidget, limit: int = 240) -> None:
        table.resizeColumnsToContents()
        for c in range(table.columnCount()):
            table.setColumnWidth(c, min(table.columnWidth(c) + 6, limit))

    def _run_stats(self, it: Optional[QvdFileItem] = None, then: Optional[Callable[[], None]] = None) -> None:
        """Calcula las estadísticas de `it` (el seleccionado si no se indica); `then` se llama solo si salió bien."""
        self._reload_changed()
        it = it or self._current_item()
        if self._is_busy() or it is None:
            return
        self._after_stats = then
        self._show_status("Procesando", f"Calculando estadísticas de {it.path.name}...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setValue(0)
        # Las dos tareas leen el archivo completo: la revisión del separador se pausa y sigue después.
        self._stop_delim_scan()
        worker = StatsWorker(self._scan_key(it.path), it.path, it.clean_specs)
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
            it = self._current_item()
            if it is not None and self._scan_key(it.path) == key:  # hasta acá se mostraban los que declara el QVD
                for row, st in enumerate(s for s in stats if not s.source):
                    self.tbl_fields.item(row, 4).setText(cqvd.format_number(st.distinct))
        self._update_action_buttons()
        self._refresh_extra_views()
        self._filter_fields_table()
        self._reset_status()
        self._show_took(task)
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
            out = out.with_suffix(".html") if out.suffix.lower() == ".csv" else out.with_name(out.name + ".html")
            if out.exists() and QMessageBox.question(
                self, "Reemplazar archivo", f"Ya existe {out.name}. ¿Querés reemplazarlo?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No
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
                _save_problem(out, exc),
            )
            return
        QMessageBox.information(self, "Exportado", f"Estadísticas guardadas en:\n{out}")

    def _refresh_preview_view(self) -> None:
        """Vista previa del original o de la salida, según cuál esté a la vista."""
        output = self.fields_stack.currentIndex() == OUTPUT_VIEW
        table, label = (self.tbl_output, self.lbl_output_msg) if output else (self.tbl_preview, self.lbl_preview_msg)
        it = self._current_item()
        problem = it.selection_problem() if output and it is not None else ""
        uncounted = output and it is not None and not problem and it.active_filter is not None and it.matched is None
        self.btn_count_output.setVisible(uncounted)
        self.btn_count_output.setEnabled(not self._is_busy())
        data = self._previews.get(self._preview_key(it, output)) if it is not None and not problem and not uncounted else None
        if isinstance(data, analisis.Preview):
            self._fill_preview(it, data, output)
            return
        self._shown_preview.pop(table, None)
        table.setRowCount(0)
        table.setColumnCount(0)
        label.setVisible(True)
        if it is None:
            label.setText("Elegí un archivo en la lista de la izquierda.")
        elif problem:
            label.setText(f"Todavía no se puede armar la salida. {problem}")
        elif uncounted:
            label.setText("Este archivo tiene un filtro. Apretá Contar filas para ver las primeras que cumplen." if it.row_filter.conditions
                          else "De este archivo se quitan filas. Apretá Contar filas para ver las primeras que quedan." if it.query_filter is not None
                          else f"Falta calcular {' y '.join(it.mark_columns.values())}. Apretá Contar filas para ver cómo queda.")
        elif isinstance(data, str):
            label.setText(f"No se pudo armar la vista: {data}")
        else:
            label.setText("Leyendo las primeras filas…")
            self._start_preview(it, output)

    def _preview_key(self, it: QvdFileItem, output: bool = False) -> str:
        """Lo que hace falta leer del archivo. Los nombres y la limpieza se aplican al mostrarlo."""
        key = self._scan_key(it.path)
        carry = self._carried_specs(it) if output else {}
        if not output or (it.active_filter is None and not it.exported_duals and not carry):
            return key
        return f"{key}|{it.active_filter!r}|{it.exported_duals}" + (f"|{carry!r}" if carry else "")

    def _carried_specs(self, it: QvdFileItem) -> limpieza.Specs:
        """Los campos que se completan con el valor anterior: hay que buscarlo en filas que pueden no verse."""
        if not any(limpieza.PREVIOUS in ops for ops in it.clean_specs.values()):
            return {}
        return {name: ops for name, ops in self._clean_specs_done(it)[0].items() if limpieza.PREVIOUS in ops}

    def _start_preview(self, it: QvdFileItem, output: bool) -> None:
        if self._preview_worker is not None:
            return  # al terminar, se vuelve a mirar qué archivo está seleccionado
        key, path = self._preview_key(it, output), it.path
        rows = it.matched[: analisis.PREVIEW_ROWS] if output and it.active_filter is not None else None
        numbers, carry = (it.exported_duals, self._carried_specs(it)) if output else ([], {})
        worker = QuickWorker(
            key, lambda ev: analisis.preview_rows(path, cancel_event=ev, row_numbers=rows, numbers=numbers, carry=carry)
        )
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

    def _fill_preview(self, it: QvdFileItem, data: "analisis.Preview", output: bool) -> None:
        table, label = (self.tbl_output, self.lbl_output_msg) if output else (self.tbl_preview, self.lbl_preview_msg)
        # Se llama cada vez que algo cambia en la ventana: si muestra lo mismo, no hay que perder el orden elegido.
        specs, waiting = self._clean_specs_done(it) if output else ({}, False)
        choice = (sorted(it.excluded), specs, dict(it.renames), dict(it.duals), it.drop.marks) if output else ()
        shown = self._shown_preview.get(table)
        if shown is not None and shown[0] is data and shown[1] == choice:
            return
        self._shown_preview[table] = (data, choice)
        columns = (
            analisis.output_columns(data, it.excluded, specs, it.renames, it.duals)
            if output else list(zip(data.names, data.columns, data.types))
        )
        if output and it.matched is not None and it.counted[2] is not None:
            columns += [(name, it.counted[2].marks[mark][: data.rows].tolist(), "bool") for mark, name in it.mark_columns.items()
                        if mark in it.counted[2].marks]
        label.setVisible(data.rows == 0 or waiting)
        label.setText(
            "Calculando con qué completar los vacíos…" if waiting else "Ninguna fila cumple el filtro." if output and it.active_filter is not None else "El archivo no tiene filas."
        )
        self._fill_data_table(table, [(name, values) for name, values, _kind in columns])
        table.show_types(
            [kind for _name, _values, kind in columns], [values for _name, values, _kind in columns],
            "Ordena solo las filas que se ven. No cambia la conversión.",
        )

    def _fill_data_table(self, table: QTableWidget, columns: list[tuple[str, list[Any]]]) -> None:
        """Muestra filas de datos; cada columna es (nombre, valores)."""
        table.setColumnCount(len(columns))
        table.setRowCount(len(columns[0][1]) if columns else 0)
        table.setHorizontalHeaderLabels([name for name, _values in columns])
        null_font = ayudas_qt.font()
        null_font.setItalic(True)
        for c, (name, values) in enumerate(columns):
            numeric = any(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)
            side = Qt.AlignRight if numeric else Qt.AlignLeft
            table.horizontalHeaderItem(c).setTextAlignment(side | Qt.AlignVCenter)
            table.horizontalHeaderItem(c).setToolTip(name)
            for r, v in enumerate(values):
                if v is None:
                    cell = QTableWidgetItem("nulo")
                    cell.setFont(null_font)
                    cell.setForeground(QColor(tema.DISABLED_TEXT))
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
        if self.tabs.currentIndex() != QUERY or self._is_busy():
            return
        if [t.header for t in self.query_panel.tables] != [it.header for it in self.items]:
            try:
                self.query_panel.set_tables(consultas.make_tables([it.header for it in self.items]))
            except (OSError, ValueError) as exc:  # el archivo se movió o se dañó después de agregarlo
                self.query_panel.set_tables([])
                self.query_panel.show_message(cqvd.describe_error(exc), "error")
            self._query_status = None
        self.query_panel.set_filters({
            it.header.path: FilterInfo("; ".join(filtros.describe(it.query_filter, it.kinds)), it.filtered_fields())
            for it in self.items if it.query_filter is not None
        })
        self._sync_query_result()

    # -- convertir el resultado de una consulta ---------------------------

    def _chosen(self, kind: str) -> bool:
        """Si en Convertir está tildado "files", "query" u "originals"."""
        return kind in self.convert_page.selected()

    def _uses_list(self) -> bool:
        """Si se convierten archivos marcados en la lista, con cambios o sin ellos, y no solo la consulta."""
        return self._chosen("files") or self._chosen("originals")

    def _set_source(self, *kinds: str) -> None:
        self.convert_page.set_selected(*kinds)

    def _on_source_changed(self) -> None:
        self.convert_page.show_source()
        self._sync_file_marks()
        self._show_side_panel()
        self._update_bottom_bar()
        self._schedule_delim_scan()
        self._schedule_estimate()
        self._reset_status()

    def _query_identity(self, sql: str) -> tuple:
        """Lo que define el resultado de una consulta. Si algo de esto cambia, hay que ejecutarla de nuevo."""
        use = self.query_panel.use_filters()
        return sql.strip(), use, tuple((it.path, it.query_filter if use else None) for it in self.items)

    def _query_problem(self, files: bool = False) -> str:
        """Por qué el último resultado no se puede convertir, o "" si sigue vigente. `files`: mira también el disco."""
        run = self._query_run
        if run is None:
            return "Todavía no hay un resultado: ejecutá una consulta en Consultar."
        sql, use, sources = self._query_identity(self.query_panel.editor.toPlainText())
        old_sql, old_use, old_sources = run["identity"]
        if sql != old_sql:
            return "La consulta cambió desde que se ejecutó."
        if use != old_use:
            return "Cambió la elección entre filas filtradas y originales desde que se ejecutó la consulta."
        if sources != old_sources:
            return "Cambiaron los filtros o los archivos de la lista desde que se ejecutó la consulta."
        if files and [self._scan_key(it.path) for it in self.items] != run["stamps"]:
            return "Uno de los archivos cambió en el disco desde que se ejecutó la consulta."
        return ""

    def _sync_query_result(self) -> None:
        problem = self._query_problem()
        self.query_panel.set_result(not problem, problem if self._query_run is not None else "")

    def _go_convert_query(self) -> None:
        self._set_source("query")
        self.tabs.setCurrentIndex(CONVERT)

    def _single_target(self) -> tuple[Optional[Path], str]:
        """La base, o el archivo de la consulta, o el motivo por el que ese nombre no sirve."""
        fmt, compression = self.convert_page.output_format(), self.cmb_csv_compression.currentData() or "none"
        suffix = f".{fmt}" if fmt != "csv" else next(s for s, c in consultas.CSV_SUFFIXES.items() if c == compression)
        name = self.convert_page.txt_name.text().strip()
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)].rstrip()
        if not name:
            return None, "Escribí un nombre para el archivo."
        if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith("."):
            return None, 'El nombre del archivo no puede tener < > : " / \\ | ? * ni terminar en punto.'
        raw = self.txt_out_dir.text().strip().strip('"')
        if not raw and not self.items:
            return None, "Elegí la carpeta de salida."
        first = next((it for it in self.items if it.included or not self._uses_list()), None)
        return (Path(raw) if raw else first.path.parent if first is not None else Path()) / f"{name}{suffix}", ""

    def _convert_problem(self, files: bool = False) -> tuple[str, bool]:
        """Por qué no se puede convertir lo que está tildado ("" si se puede), y si se arregla en Consultar.

        `files`: mira también si los archivos de la consulta cambiaron en el disco.
        """
        page, kinds = self.convert_page, self.convert_page.selected()
        if not kinds:
            return "Elegí qué convertir: tildá al menos una de las tres opciones.", False
        if not self.items:
            return "Todavía no hay archivos en la lista.", False
        if self._uses_list() and not any(it.included for it in self.items):
            return f"{NO_FILES} O dejá tildada solo la consulta." if "query" in kinds else NO_FILES, False
        if "query" in kinds:
            stale = self._query_problem(files=files)
            if stale:
                return f"{stale} Volvé a ejecutarla para poder convertirla." if self._query_run is not None else stale, True
        if kinds == ("files",) and all(self._is_empty(Output("files", it, "", it.path)) for it in self.items if it.included):
            return "Ninguna fila cumple el filtro: no hay nada para convertir.", False
        if self._is_csv():
            try:
                self._resolve_selected_csv_sep()
            except ValueError as exc:
                return f"Falta corregir el separador. {exc}", False
        if page.is_base() or "query" in kinds:
            problem = self._single_target()[1]
            if problem:
                return problem, False
        if page.output_format() == "xlsx":  # si alguno entra, se convierte ese y los demás se informan
            problems = [self._excel_problem(o) for o in self._planned_outputs()]
            if problems and all(problems):
                return problems[0], "query" in kinds
        if "query" in kinds and not page.is_base():
            outputs = self._planned_outputs()
            query = next(o.path for o in outputs if o.kind == "query")
            if any(o.kind != "query" and os.path.normcase(o.path) == os.path.normcase(query) for o in outputs):
                return f"Otro archivo de salida también se llama {query.name}: cambiá el nombre de la consulta.", False
        return "", False

    def _sync_convert_button(self) -> None:
        self.btn_convert.setText(f"Convertir a {cqvd.FORMAT_NAMES[self.convert_page.output_format()]}")
        self.btn_convert.setToolTip("Convertir lo que está tildado arriba (Ctrl+Enter)")
        self.btn_convert.setEnabled(not self._convert_problem()[0] and not self._is_busy())

    def _original_tables(self) -> list[consultas.Table]:
        """Las mismas tablas de Consultar. Se arman de nuevo solo si cambió la lista."""
        headers = [it.header for it in self.items]
        if [t.header for t in self._tables_cache] != headers:
            self._tables_cache = consultas.make_tables(headers)
        return self._tables_cache

    def _original_duals(self) -> dict[Path, dict[str, str]]:
        """De los campos que guardan un número y un texto, un original lleva los dos: si no, perdería datos."""
        return {t.path: {col.source: "ambos" for col in t.columns if col.number} for t in self._original_tables()}

    def _confirm_replace(self, path: Path) -> bool:
        what = "Se reemplaza la base completa, con todas sus tablas." if path.suffix == ".duckdb" else ""
        return not path.exists() or QMessageBox.question(
            self, "Salida existente", f"{path.name} ya existe. ¿Querés reemplazarlo?" + (f"\n\n{what}" if what else ""),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes

    def _convert(self) -> None:
        self.start_batch(inspect_only=False)

    # -- cuántas filas se van a convertir ----------------------------------

    def _output_rows(self, output: Output) -> Optional[int]:
        """Filas de una salida, o None si todavía no se contaron."""
        if output.kind == "query":
            run = self._query_run or {}
            return run.get("total") if run.get("more") else run.get("rows")
        it = output.item
        if output.kind == "originals" or it.query_filter is None:
            return it.header.no_of_records
        return None if it.matched is None else len(it.matched)

    def _excel_problem(self, output: Output) -> str:
        """Por qué esa salida no entra en un libro de Excel, o '' si entra o todavía no se sabe."""
        rows = self._output_rows(output)
        if output.kind == "query":
            columns = (self._query_run or {}).get("columns", 0)
        elif output.kind == "originals":
            columns = len(output.item.header.fields)
        else:
            columns = 0 if output.item.selection_problem() else output.item.output_width
        return excel.size_problem(rows or 0, columns)

    def _is_empty(self, output: Output) -> bool:
        """Si ya se sabe que el filtro no deja ninguna fila: ese archivo no se crea."""
        return output.kind == "files" and output.item.active_filter is not None and self._output_rows(output) == 0

    def _is_left_out(self, output: Output) -> bool:
        """Si ya se sabe que no se va a crear: sin filas, o demasiado grande para Excel."""
        return self._is_empty(output) or (self.convert_page.output_format() == "xlsx" and bool(self._excel_problem(output)))

    def _show_cards(self) -> None:
        """Qué se exporta y cuántas filas tiene cada opción, esté tildada o no."""
        num, cards = cqvd.format_number, self.convert_page.cards
        included = [it for it in self.items if it.included]
        if not included:
            cards["files"].set_count("Ninguno marcado en la lista", "aviso")
        else:
            counts = [self._output_rows(Output("files", it, "", it.path)) for it in included]
            if None not in counts:
                rows = _plural("{n} fila(s)", sum(counts))
            elif self._tally_target() is not None:
                rows = "contando filas…"
            else:
                rows = f"hasta {num(sum(it.header.no_of_records if n is None else n for it, n in zip(included, counts)))} filas"
            changed = any(it.is_partial or it.drop.marks or it.renames or it.duals or it.clean_cols for it in included)
            cards["files"].set_count(
                f"{_plural('{n} archivo(s)', len(included))} · {rows}" + (" · Con cambios" if changed else ""))
        run, stale = self._query_run, self._query_problem()
        if stale:
            cards["query"].set_count(stale if run is None else f"{stale} Volvé a ejecutarla.", "aviso" if self._chosen("query") else "")
        else:
            total = self._output_rows(Output("query", None, "", Path()))
            rows = _plural("{n} fila(s)", total) if total is not None else f"Más de {num(run['rows'])} filas"
            cards["query"].set_count(
                f"{rows} · {_plural('{n} columna(s)', run['columns'])}" + (" · Con filtros" if run["filtered"] else ""))
        if not included:
            cards["originals"].set_count("Ninguno marcado en la lista", "aviso")
        else:
            total = sum(it.header.no_of_records for it in included)
            cards["originals"].set_count(f"{_plural('{n} archivo(s)', len(included))} · {_plural('{n} fila(s)', total)} · Sin cambios")

    def _tally_target(self) -> Optional[tuple[str, Any]]:
        """Lo próximo que falta contar: su clave y el archivo, o None si es la consulta."""
        for it in self.items:
            if it.included and it.query_filter is not None and it.matched is None:
                key = f"{self._scan_key(it.path)}|{it.active_filter!r}"
                if key not in self._tally_failed:
                    return key, it
        run = self._query_run
        if run is not None and run["more"] and run.get("total") is None and not self._query_problem():
            key = f"{run['identity']!r}|{run['stamps']!r}"
            if key not in self._tally_failed:
                return key, None
        return None

    def _start_tally(self) -> None:
        """Cuenta en segundo plano las filas que faltan saber. Se corta si empieza otro proceso."""
        target = self._tally_target()
        if self._tally_worker is not None:
            if target is None or self._tally_worker.tag[0] != target[0]:
                self._tally_worker.cancel_event.set()
            return
        if target is None or self._is_busy() or self._closing or self.tabs.currentIndex() != CONVERT:
            return
        it = target[1]
        if it is not None:
            path, rule = it.path, it.active_filter
            found = filas.Findings()
            func = lambda cancel: (filtros.count_rows(path, rule, cancel, found=found), found)  # noqa: E731
        else:
            sql, use, _sources = self._query_run["identity"]
            paths = [i.path for i in self.items]
            rules = {i.path: i.query_filter for i in self.items if use and i.query_filter is not None}
            func = lambda cancel: consultas.count(consultas.make_tables(paths, rules), sql, cancel)  # noqa: E731
        self._tally_worker = QuickWorker(target, func)
        self._tally_worker.finished_task.connect(self._on_tally_ready)
        self._tally_worker.start()

    def _on_tally_ready(self, target: tuple[str, Any], result: Any, error: str) -> None:
        worker, self._tally_worker = self._tally_worker, None
        cancelled = worker is not None and worker.cancel_event.is_set()
        if worker is not None:
            worker.wait()
        if self._closing:
            return
        current = self._tally_target()
        if not cancelled and current is not None and current[0] == target[0]:
            if error or result is None or target[1] is not None and result[0] is None:
                self._tally_failed.add(target[0])
                self._log_message("Cantidad de filas", f"No se pudo contar: {error}")
            elif target[1] is not None:
                target[1].matched = result[0]
                target[1].counted = (target[1].active_filter, [], result[1])
                self._show_filter_status()
                self._sync_file_marks()
                self._schedule_estimate()  # el tamaño depende de las filas que cumplen
            else:
                self._query_run["total"] = int(result)
        self._refresh_plan()
        if not self._is_busy() and self.tabs.currentIndex() == CONVERT:
            self._reset_status()

    def _run_query(self, sql: str) -> None:
        self._reload_changed()
        if self._is_busy() or not self.items:
            return
        paths = [it.path for it in self.items]
        title, use = "Ejecutando la consulta", self.query_panel.use_filters()
        row_filters = {it.path: it.query_filter for it in self.items if it.query_filter is not None} if use else {}
        self._query_unfiltered = not use and any(it.query_filter is not None for it in self.items)
        self._query_status = None
        self._drop_query_run()
        self._query_started = {"identity": self._query_identity(sql), "stamps": [self._scan_key(it.path) for it in self.items]}
        self._sync_query_result()
        self._show_status("Procesando", f"{title}...")
        self._set_state(self.progress_bar, "estado", "")
        self.progress_bar.setRange(0, 0)  # no se puede saber cuánto falta
        self.query_panel.show_message(f"{title}…")
        self._fill_data_table(self.query_panel.results, [])  # que no quede a la vista el resultado anterior
        self._stop_delim_scan()
        # Las cabeceras se leen de nuevo: el archivo pudo cambiar desde que se agregó.
        worker = QueryWorker(lambda cancel, report: consultas.preview(
            consultas.make_tables(paths, row_filters), sql, cancel=cancel, progress=report, keep=True))
        self._detect_worker = worker
        self._detect_task = self.log.begin("Consulta SQL", title, [("query", title)])
        for it in self.items:
            if it.path in row_filters:
                rule = "; ".join(filtros.describe(it.active_filter, it.kinds))
                hidden = "; ".join(filtros.describe(it.active_filter, it.kinds, values=False))
                self._detect_task.note(f"Filtro de {it.path.name}: {rule}", "info",
                                       without_values=f"Filtro de {it.path.name}: {hidden}")
        if sql.strip():
            self._detect_task.note(sql.strip(), "info", without_values="(texto de la consulta oculto)")
        self._detect_task.start_step("query")
        self.txt_log.refresh()
        worker.progress.connect(self._on_query_progress)
        worker.finished_task.connect(self._on_query_finished)
        self._update_action_buttons(detecting=True)
        worker.start()

    def _drop_query_run(self) -> None:
        """Olvida el último resultado y borra lo que se había reservado de él."""
        run, self._query_run = self._query_run, None
        if run is not None and run["kept"] is not None:
            run["kept"].close()

    def _on_query_progress(self, text: str) -> None:
        if self._detect_worker is None or self._detect_worker.cancel_event.is_set():
            return
        self.lbl_stage.setText(text)
        if self._detect_task is not None:
            self._detect_task.start_step("query", detail=text)

    def _on_query_finished(self, result: Any, error: str, cancelled: bool) -> None:
        problem = getattr(self._detect_worker, "problem", None)
        self._release_detect_worker()
        task, self._detect_task = self._detect_task, None
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        num = cqvd.format_number
        if cancelled:
            text, state, badge = "Consulta cancelada.", "", "Cancelado"
        elif error:
            text, state, badge = error, "error", "Con errores"
        else:
            secs = registro.format_secs(result.seconds)
            state, badge = ("aviso", "Con avisos") if result.notices else ("ok", "Completado")
            rows = len(result.rows)
            text = (
                f"Primeras {num(rows)} filas, en {secs}. Para guardar todas, usá Elegir formato y guardar." if result.more
                else _plural("{n} fila(s)", rows) + f", en {secs}."
            )
            if result.more and result.kept is not None:
                text += (f"\nEl resultado completo, de {num(result.kept.rows)} filas, quedó reservado: se guarda sin repetir "
                         "la consulta, que podría dar algo distinto.")
            if result.filtered:
                text += f"\nCon {'el filtro' if len(result.filtered) == 1 else 'los filtros'} de {', '.join(result.filtered)}."
            elif self._query_unfiltered:
                text += "\nSin aplicar filtros: se usaron los originales completos."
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
        if result is not None:
            columns = [list(v) for v in zip(*result.rows)] or [[] for _ in result.names]
            self._fill_data_table(self.query_panel.results, list(zip(result.names, columns)))
            self.query_panel.show_result(result.types, columns, result.more)
            self._fit_data_columns(self.query_panel.results)
            self._query_run = {
                **self._query_started, "rows": len(result.rows), "more": result.more, "columns": len(result.names),
                "filtered": result.filtered, "kept": result.kept,
                "total": result.kept.rows if result.kept is not None else None,
            }
        self.query_panel.show_message(text, state)
        if error:
            self.query_panel.show_problem(problem)
        self._sync_query_result()
        closing = "Consulta cancelada." if cancelled else "La consulta no se pudo completar." if error else "Consulta terminada."
        secs = result.seconds if result is not None else task.secs if task is not None else None  # el mismo que dice el resultado
        self._query_status = {"badge": badge, "text": closing, "state": state if state == "error" else "", "metrics": self._took(secs)}
        self._update_action_buttons()
        self._refresh_extra_views()
        self._reset_status()
        if not self._delim_stopped:
            self._schedule_delim_scan()
        self._schedule_estimate()

    # ------------------------------------------------------------------
    # Tamaño estimado de la salida y espacio libre
    # ------------------------------------------------------------------

    def _csv_extras(self) -> tuple[str, ...]:
        boxes = zip(escritores.CSV_EXTRAS, (self.chk_decimal_comma, self.chk_safe_formulas))
        return tuple(name for name, box in boxes if box.isChecked())

    def _csv_options(self) -> dict[str, Any]:
        """Para guardar un CSV con las opciones de Convertir. Lanza ValueError si el separador no sirve."""
        return {"csv_sep": self._resolve_selected_csv_sep(), "csv_quoting": self.cmb_csv_quoting.currentData() or "needed",
                "csv_extras": self._csv_extras()}

    def _output_settings(self) -> dict[str, Any]:
        """Opciones que cambian el tamaño de la salida."""
        try:
            sep = self._resolve_selected_csv_sep() if self._is_csv() else ";"
        except ValueError:
            sep = ";"
        return {
            "output_format": self.convert_page.output_format(),
            "compression": self.cmb_compression.currentText(),
            "csv_sep": sep,
            "csv_compression": self.cmb_csv_compression.currentData() or "none",
            "csv_quoting": self.cmb_csv_quoting.currentData() or "needed",
            "csv_extras": self._csv_extras() if self._is_csv() else (),
        }

    def _planned_outputs(self) -> list[Output]:
        """Lo que escribiría una conversión, en el orden en que se hace."""
        kinds = self.convert_page.selected()
        marked = [it for it in self.items if it.included]
        included, originals = (marked if kind in kinds else [] for kind in ("files", "originals"))
        # Si va el mismo archivo de las dos formas, el nombre dice cuál es el original.
        suffix = "_original" if "files" in kinds else ""
        # Sin cambios, las dos serían lo mismo: va una sola, la original, que además conserva el número y el texto.
        once = [bool(originals) and it.is_untouched for it in included]
        originals = [it for it in originals if not (included and it.is_untouched)]
        outputs: list[Output] = []
        target = self._single_target()[0]
        if self.convert_page.is_base():
            if target is None:
                return []
            taken: set[str] = set()
            for kind, items, end in (("files", included, ""), ("originals", originals, suffix)):
                names = consultas.table_names((it.path for it in items), end, taken)
                singles = once if kind == "files" else [False] * len(items)
                outputs += [Output("originals" if s else kind, it, name, target, s) for it, name, s in zip(items, names, singles)]
            if "query" in kinds:
                outputs.append(Output("query", None, consultas._unique(consultas.RESULT_TABLE, taken), target))
            return outputs
        raw = self.txt_out_dir.text().strip().strip('"')
        folder = Path(raw) if raw else None
        fmt, compression = self.convert_page.output_format(), self.cmb_csv_compression.currentData() or "none"

        def place(it: QvdFileItem, stem: str) -> Path:
            return cqvd.resolve_output_path(it.path, folder or it.path.parent, fmt, compression, output_stem=stem)

        stems = cqvd.assign_output_stems([it.path for it in included], folder, [it.is_partial for it in included])
        outputs = [Output("originals" if s else "files", it, stem, place(it, stem), s) for it, stem, s in zip(included, stems, once)]
        used = {os.path.normcase(o.path) for o in outputs}
        for it, base in zip(originals, cqvd.assign_output_stems([it.path for it in originals], folder)):
            stem, n = base + suffix, 2
            while os.path.normcase(place(it, stem)) in used:
                stem, n = f"{base}{suffix}_{n}", n + 1
            outputs.append(Output("originals", it, stem, place(it, stem)))
            used.add(os.path.normcase(outputs[-1].path))
        if "query" in kinds and target is not None:
            outputs.append(Output("query", None, target.stem, target))
        return outputs

    def _refresh_plan(self) -> None:
        """Tarjetas y tabla de Convertir con lo que se va a escribir. Se arma solo cuando está a la vista."""
        self._sync_convert_button()
        if self.tabs.currentIndex() != CONVERT:
            return
        self._show_cards()
        base, fmt = self.convert_page.is_base(), self.convert_page.output_format()
        problem, to_query = self._convert_problem(files=True)
        columns = {t.path: len(t.columns) for t in self._original_tables()} if self._chosen("originals") else {}
        rows = []
        in_base = "Reemplaza la base anterior" if self._existing is not None and self._existing[0][0] else "Tabla nueva"
        for i, o in enumerate(self._planned_outputs()):
            note, state = (in_base, "") if base else self._plan_note(i)
            too_big = self._excel_problem(o) if fmt == "xlsx" else ""
            if too_big:
                wide = "columnas" in too_big
                note = f"No entra en Excel: pasa las {cqvd.format_number(excel.MAX_COLUMNS if wide else excel.MAX_ROWS)} {'columnas' if wide else 'filas'}"
                state = "error"
            elif fmt == "xlsx" and (self._output_rows(o) or 0) >= excel.HEAVY_ROWS:
                note += " · Son muchas filas para Excel: puede tardar en abrirse"
            size = self._estimated[i][0] if self._estimated is not None and not base and not self._is_left_out(o) else None
            name, count = o.stem if base else o.path.name, self._output_rows(o)
            if o.kind == "query":
                run = self._query_run
                if to_query or run is None:
                    continue  # el resultado no corresponde a lo que se guardaría
                rows.append(PlanRow(
                    "el resultado de la consulta", str(o.path), name,
                    count if count is not None else f"Más de {cqvd.format_number(run['rows'])}", run["columns"], None, note, state,
                    "Consulta",
                ))
                continue
            it = o.item
            if o.kind == "originals":
                if o.single:
                    note = f"{note} · Sin cambios: va una sola vez"
                rows.append(PlanRow(str(it.path), str(o.path), name, count, columns[it.path], size, note, state, "Original"))
                continue
            wrong = it.selection_problem()
            if wrong:
                note, state = f"Falta corregir: {wrong}", "error"
            elif it.active_filter is not None and count == 0:
                note, state = "Ninguna fila cumple el filtro: no se crea", "aviso"
            elif it.new_fields:
                note, state = f"{note} · {it.new_fields_note()}", "aviso"
            width = None if wrong else it.output_width
            rows.append(PlanRow(str(it.path), str(o.path), name, count, width, size, note, state, "Procesado"))
        target = self._single_target()[0] if base else None
        exists = " (ya existe)" if self._existing is not None and self._existing[0][0] else ""
        self.convert_page.show_plan(rows, problem, to_query, f"{target.name}{exists}" if target is not None else "")
        self._start_tally()

    def _plan_note(self, index: int) -> tuple[str, str]:
        """Qué va a pasar con una salida según lo que hay en el disco y las opciones elegidas."""
        if self._existing is None:
            return "Revisando la carpeta…" if self._estimate_pending() else "—", ""
        exists, receipt = self._existing[index]
        if not exists:
            return "Archivo nuevo", ""
        if self.convert_page.selected() == ("query",):
            return "Ya existe: se pregunta antes de reemplazar", "aviso"  # las casillas de abajo no valen para una consulta
        if self.chk_skip_existing.isChecked():
            return "Ya existe: se omite", "aviso"
        if self.chk_only_changed.isChecked() and receipt:
            return "Ya existe: se actualiza solo si cambió", ""
        return "Ya existe: se pregunta antes de reemplazar", "aviso"

    def _estimate_pending(self) -> bool:
        return self._estimate_timer.isActive() or self._estimate_worker is not None

    def _schedule_estimate(self) -> None:
        self._estimate_seq += 1
        self._estimated = self._existing = None
        if self._estimate_worker is not None:
            self._estimate_worker.cancel_event.set()
        if self._planned_outputs():
            self._estimate_timer.start()
        else:
            self._estimate_timer.stop()
        self._show_estimate()

    def _start_estimate(self) -> None:
        if self._estimate_worker is not None:
            self._estimate_timer.start()  # el anterior ya está cancelado: se espera a que termine
            return
        if self._is_busy() or self._closing:
            return
        if self.convert_page.is_base():
            target = self._single_target()[0]
            if target is None:
                return
            self._estimate_worker = QuickWorker(
                self._estimate_seq,
                lambda _ev: [(0, analisis.free_space(target.parent), (os.path.exists(target), False))],
            )
            self._estimate_worker.finished_task.connect(self._on_estimate_ready)
            self._estimate_worker.start()
            return
        settings = self._output_settings()
        duals = self._original_duals() if self._chosen("originals") else {}
        targets = [
            (o.path, o.stem, None if o.kind == "query" else "" if self._is_left_out(o) else o.item.path,
             {"clean_cols": {}, "export_cols": None, "row_numbers": None, "dual_modes": duals[o.item.path]}
             if o.kind == "originals" else
             {"clean_cols": o.item.clean_specs, "export_cols": o.item.export_cols, "dual_modes": dict(o.item.duals),
              "row_numbers": o.item.matched if o.item.query_filter is not None else None, "marks": len(o.item.drop.marks)}
             if o.kind == "files" else {})
            for o in self._planned_outputs()
        ]
        if not targets:
            return

        def task(ev: threading.Event) -> Optional[list[tuple[Optional[int], Optional[tuple[str, int]], tuple[bool, bool]]]]:
            # El disco también se consulta aquí: una carpeta de red caída trabaría la ventana.
            sizes = []
            for out, stem, path, selection in targets:
                size = None if path is None else 0  # el de una consulta se sabe recién al guardarla
                if path:
                    size = analisis.estimate_output_size(path, cancel_event=ev, **selection, **settings)
                    if size is None:
                        return None
                found = os.path.exists(out), constancia.find(out, stem) is not None
                sizes.append((size, analisis.free_space(out.parent), found))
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
        if sizes is not None:
            self._estimated = [(size, free) for size, free, _found in sizes]
            self._existing = [found for _size, _free, found in sizes]
        if error:
            self._log_message("Tamaño estimado", error)
        self._show_estimate(failed=bool(error))

    def _space_check(self) -> list[tuple[str, int, int]]:
        """Por unidad de destino: nombre, bytes estimados y bytes libres."""
        drives: dict[str, list[int]] = {}
        for size, info in self._estimated or ():
            if info is not None:
                drives.setdefault(info[0], [0, info[1]])[0] += size or 0
        return [(name, need, free) for name, (need, free) in drives.items()]

    def _show_estimate(self, failed: bool = False) -> None:
        state = ""
        kinds = self.convert_page.selected()
        if not self._planned_outputs():
            text = ""
        elif self.convert_page.is_base() or kinds == ("query",):
            text = "El tamaño se sabe recién al guardar."
            for name, _need, free in self._space_check():
                text += f" · Libres en {name} {cqvd._format_size(free)}"
        elif self._estimated is None:
            text = "No se pudo estimar el tamaño de la salida." if failed else "Estimando el tamaño de la salida…"
        else:
            text = f"Salida estimada: unos {cqvd._format_size(sum(size or 0 for size, _free in self._estimated))}"
            if "query" in kinds:
                text += " sin contar la consulta"
            if "files" in kinds and any(it.included and it.query_filter is not None and it.matched is None for it in self.items):
                text += " sin descontar el filtro"
            for name, need, free in self._space_check():
                text += f" · Libres en {name} {cqvd._format_size(free)}"
                if need > free:
                    state = "aviso"
            if state:
                text += " · Puede no alcanzar el espacio."
        self.lbl_estimate.setText(text)
        self._set_state(self.lbl_estimate, "estado", state)
        self._refresh_plan()
        if self.tabs.currentIndex() == CONVERT and not self._is_busy() and not self._convert_problem(files=True)[0]:
            self.lbl_note.setText(self._convert_note())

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

    def _run_autodetect(self, only_current: bool = False) -> None:
        if self._is_busy():
            return
        current = self._current_item()
        targets = [it.path for it in self.items if (it is current if only_current else it.included)]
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
                for name in detected_map.get(os.path.normcase(os.path.abspath(it.path)), ()):
                    ops = it.clean_specs.get(name, ())
                    if "html" not in ops:  # lo que ya se había elegido para ese campo se conserva
                        it.set_clean(name, limpieza.normalize([*ops, "html"]))
                        added += 1

        self._release_detect_worker()
        task, self._detect_task = self._detect_task, None
        self._finish_task(task, cancelled, bool(errors), "Terminado sin errores")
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
        self._show_took(task)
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
        return self.convert_page.output_format() == "csv"

    def _delim_targets(self) -> list[tuple[str, Path]]:
        return [(self._scan_key(it.path), it.path) for it in self._delim_items()]

    def _delim_items(self) -> list[QvdFileItem]:
        """Los archivos que irían a un CSV. El resultado de una consulta no se puede revisar antes de guardarlo."""
        return [it for it in self.items if it.included] if self._uses_list() else []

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
            or isinstance(self._detect_worker, (StatsWorker, CountWorker, QualityWorker, CompareWorker))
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
        whole = self._chosen("originals")
        for (key, path), it in zip(targets, self._delim_items()):
            if key not in self._delim_scans:
                pending = True
            elif self._delim_scans[key] is None:
                failed.append(path.name)
            else:
                scan, skip = self._delim_scans[key], set() if whole else it.excluded - it.clean_cols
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
        """Hasta que la ventana recibe el resultado: el hilo termina un instante antes, y empezar otra cosa ahí lo pisaría."""
        return self._worker is not None or self._detect_worker is not None

    def _update_action_buttons(self, detecting: bool = False) -> None:
        running_batch = self._worker is not None and self._worker.isRunning()
        busy = running_batch or detecting
        focused = self.focusWidget()
        has_included = any(it.included for it in self.items)

        self._sync_convert_button()
        if busy:
            self.btn_convert.setEnabled(False)
            if self._tally_worker is not None:
                self._tally_worker.cancel_event.set()
        self.btn_inspect.setEnabled(not busy and has_included)
        self.btn_clean_more.setEnabled(not busy and bool(self.items))
        self.act_detect_all.setEnabled(has_included)
        self.btn_cancel.setEnabled(busy)
        self.txt_field_filter.setEnabled(bool(self.items))
        self.query_panel.set_busy(busy)
        self._sync_file_marks()
        self._update_bottom_bar(busy)
        for w_ctrl in (
            self.btn_add_files,
            self.btn_add_folder,
            self.btn_remove_file,
            self.btn_clear_files,
            self.btn_out_dir,
            self.btn_out_clear,
            *(card.check for card in self.convert_page.cards.values()),
            self.convert_page.txt_name,
            self.convert_page.btn_to_query,
            self.cmb_format,
            self.cmb_compression,
            self.cmb_csv_sep,
            self.txt_csv_sep_custom,
            self.cmb_csv_compression,
            self.cmb_csv_quoting,
            self.act_update,
            self.update_notice,
            self.btn_use_sep,
            self.btn_scan_ctl,
            self.chk_recursive,
            self.btn_more,
            self.filter_panel,
            self.clean_panel,
            self.clean_panel.scope,
            self.clean_mode,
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
            self.chk_values,
            self.chk_decimal_comma,
            self.chk_safe_formulas,
            self.btn_recipes,
            self.files_page,
        ):
            w_ctrl.setEnabled(not busy)
        self.chk_verify_full.setEnabled(not busy and self.chk_verify.isChecked())
        for button in (self.btn_remove_file, self.btn_clear_files):
            button.setEnabled(not busy and bool(self.items))
        self.btn_rename.setEnabled(not busy and self.tbl_fields.currentRow() >= 0)
        it = self._current_item()
        self.btn_calc_stats.setEnabled(not busy and it is not None)
        self.btn_compare.setEnabled(not busy and it is not None)
        self._show_filter_status()
        self._show_quality_status(busy)
        self.compare_panel.set_busy(busy)
        self._sync_review_button(busy)
        if busy:
            for btn in (self.btn_count, self.btn_count_output, self.btn_clear_filter, self.btn_add_condition):
                btn.setEnabled(False)
        self.btn_export_stats.setEnabled(not busy and it is not None and bool(self._stats_for(it)))
        if not busy:
            self._refresh_query_tables()  # se pudo entrar a Consultar mientras corría otro proceso
        # Al bloquear los controles, Qt pasa el foco a otro: se devuelve al terminar, si la persona no lo movió.
        if busy and self._focus_moved is None and focused is not None:
            self._focus_moved = (focused, self.focusWidget())
        elif not busy and self._focus_moved is not None:
            before, after = self._focus_moved
            self._focus_moved = None
            if focused in (None, after) and before.isVisible() and before.isEnabled():
                before.setFocus()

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
            "¿Querés cancelarlo y salir?\n\nLas salidas del archivo en curso no se guardarán."
            + ("\nTambién se pierde lo que preparaste y no está en una receta." if self._unsaved(self.items) else ""),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def _stop_quick_workers(self) -> None:
        """Vista previa y estimación solo leen y terminan enseguida: al salir se cancelan y se las espera."""
        self._estimate_timer.stop()
        for worker in (self._preview_worker, self._rows_worker, self._sample_worker, self._values_worker, self._estimate_worker, self._tally_worker):
            if worker is not None:
                worker.cancel_event.set()
                worker.wait()

    def closeEvent(self, event) -> None:
        if not self._is_busy():
            if self._warn_on_close and not self._closing and not self._confirm_loss(
                "¿Cerrar sin guardar la receta?", self._unsaved(self.items), "Cerrar"
            ):
                event.ignore()
                return
            self._save_settings()
            self._stop_quick_workers()
            self._drop_query_run()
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
                    self._drop_query_run()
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
        self._reload_changed()
        if self._is_busy():
            return
        kinds = ("files",) if inspect_only else self.convert_page.selected()
        included = [it for it in self.items if it.included and "files" in kinds]
        if not included and kinds == ("files",):
            QMessageBox.information(self, "Sin archivos", "Marcá al menos un archivo .qvd para procesar.")
            return
        for it in included if not inspect_only else ():
            problem = it.selection_problem()
            if problem:
                self.tbl_files.selectRow(self.items.index(it))
                self._set_fields_view(0 if "«Exportar»" in problem else FILTER_VIEW)
                QMessageBox.warning(self, "Falta corregir la selección", f"{it.path.name}: {problem}")
                return
        problem = "" if inspect_only else self._convert_problem(files=True)[0]
        if problem:
            self._schedule_estimate()  # muestra el motivo en la página
            QMessageBox.warning(self, "No se puede convertir", problem)
            return

        output_format = self.convert_page.output_format()
        base = self.convert_page.is_base() and not inspect_only
        # Inspeccionar no escribe: el nombre es solo una referencia.
        planned = self._planned_outputs() if not inspect_only else [Output("files", it, it.path.stem, it.path) for it in included]
        target = planned[0].path if base else None
        alone = base or kinds == ("query",)  # una sola salida: alcanza con preguntar si se reemplaza
        if alone and not self._confirm_replace(planned[0].path):
            return
        csv_sep = ";"
        try:
            # El separador solo importa al escribir CSV.
            if output_format == "csv" and not inspect_only:
                csv_sep = self._resolve_selected_csv_sep()
        except ValueError as exc:
            QMessageBox.warning(self, "Separador CSV inválido", str(exc))
            return
        if output_format == "csv" and not inspect_only:
            if kinds != ("query",):
                csv_sep = self._confirm_delimiter(csv_sep)
            if csv_sep is None:
                return
        if not inspect_only and not self._confirm_space():
            return

        raw_out = self.txt_out_dir.text().strip().strip('"')
        out_dir = Path(raw_out) if raw_out else None
        csv_compression = self.cmb_csv_compression.currentData() or "none"
        both = "files" in kinds and "originals" in kinds
        duals = self._original_duals() if "originals" in kinds else {}
        tasks = [self._batch_task_of(o, both, duals) for o in planned]

        skip_existing = self.chk_skip_existing.isChecked() and not alone
        if not inspect_only and not skip_existing and not alone:
            # Con «solo si cambió», se actualiza sin preguntar lo que generó este programa y tiene su constancia.
            known = self.chk_only_changed.isChecked()
            existing = [
                o.path for o in planned
                if os.path.exists(o.path) and not (known and constancia.find(o.path, o.stem) is not None)
            ]
            if existing:
                choice = self._ask_existing_outputs(existing)
                if choice == "cancel":
                    return
                skip_existing = choice == "skip"

        options = {
            "output_dir": out_dir,
            "output_format": output_format,
            "database": target if base else None,
            "compression": self.cmb_compression.currentText(),
            "csv_sep": csv_sep,
            "csv_compression": csv_compression,
            "csv_quoting": self.cmb_csv_quoting.currentData() or "needed",
            "csv_extras": self._csv_extras(),
            "include_values": self.chk_values.isChecked(),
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
        whole = sum(it.header.file_size for it in self.items)
        raw_weights = [max(1.0, float(whole if o.item is None else o.item.header.file_size)) for o in planned]
        total_w = sum(raw_weights)
        self._current_weights = [w / total_w for w in raw_weights]
        self._current_file_pct = 0.0
        self._current_file_idx = 0
        self._current_rows_done = 0

        self._clear_results()
        self.progress_bar.setValue(0)
        if kinds == ("query",):
            self.progress_bar.setRange(0, 0)  # no se puede saber cuánto falta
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
        for o in planned if not base else ():
            if (o.kind == "files" or o.single) and o.stem not in (o.item.path.stem, o.item.path.stem + cqvd.PARTIAL_SUFFIX):
                self._log_message("Nombre repetido en el lote", f"{o.item.path} se guardará como '{o.stem}'.")

    def _batch_task_of(self, output: Output, both: bool, duals: dict[Path, dict[str, str]]) -> dict[str, Any]:
        """Lo que el lote necesita para escribir una salida. `both`: van procesados y originales, y hay que distinguirlos."""
        it = output.item
        if it is None:
            sql, use, _sources = self._query_run["identity"]
            rules = {i.path: i.query_filter for i in self.items if i.query_filter is not None}
            return {
                "kind": "query", "label": QUERY_LABEL, "path": Path(QUERY_LABEL), "table": output.stem, "target": output.path,
                "clean_cols": {}, "sql": sql, "paths": [i.path for i in self.items], "row_filters": rules if use else {},
                "filters": {t.name: filtros.summary(i.query_filter, i.load_kinds())
                            for t, i in zip(self._original_tables(), self.items) if use and i.query_filter is not None},
                "unfiltered": bool(rules) and not use, "kept": self._query_run["kept"], "notes": [
                    (f"Filtro de {i.path.name}: {'; '.join(filtros.describe(i.query_filter, i.kinds))}",
                     f"Filtro de {i.path.name}: {'; '.join(filtros.describe(i.query_filter, i.kinds, values=False))}")
                    for i in self.items if use and i.query_filter is not None
                ] + [(sql, "(texto de la consulta oculto)")],
            }
        common = {"kind": output.kind, "path": it.path, "output_stem": output.stem, "table": output.stem, "kinds": dict(it.kinds)}
        if output.kind == "originals":
            return {**common, "label": f"{it.path.name} (original)" if both and not output.single else it.path.name, "clean_cols": {},
                    "filters": {}, "export_cols": None, "row_filter": None, "renames": {}, "duals": duals[it.path]}
        return {**common, "label": it.path.name, "clean_cols": it.clean_specs, "export_cols": it.export_cols,
                "filters": {"": filtros.summary(it.active_filter, it.load_kinds())} if it.active_filter is not None else {},
                "row_filter": it.active_filter, "renames": dict(it.renames), "duals": dict(it.duals)}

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
                else "Cancelando la comparación..."
                if isinstance(self._detect_worker, CompareWorker)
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
        parts = [f"Transcurrido: {registro.format_secs(elapsed)}"]
        if 0.02 <= overall < 0.999 and elapsed >= 1.5:
            eta = elapsed * (1.0 - overall) / overall
            parts.append(f"Restan ~{registro.format_secs(max(1.0, eta))}")
        if self._current_rows_done > 0 and elapsed >= 0.5:
            speed = self._current_rows_done / elapsed
            if speed >= 1000:
                parts.append(f"{cqvd.format_number(speed)} filas/s")
        self.lbl_metrics.setText("  ·  ".join(parts))

    def _on_worker_file_finished(self, idx: int, res: dict[str, Any]) -> None:
        self._finish_file_task(res)
        self._add_result(res)

    def _add_result(self, res: dict[str, Any]) -> None:
        self.results.append(res)
        name = _result_name(res)
        status = res.get("status", "OK")
        tag = STATUS_TEXT.get(status, STATUS_TEXT["ERROR"])[0]
        if status == "OK" and res.get("inspect_only"):
            tag = "Inspeccionado"
        elif status in ("OK", "VERIFY_FAIL"):
            tag += f" · {str(res.get('output_format', 'parquet')).upper()}"
        self.cmb_result_file.addItem(f"{name}  [{tag}]", len(self.results) - 1)

    def _on_worker_batch_finished(self, results: list[dict[str, Any]], elapsed: float) -> None:
        self._elapsed_timer.stop()
        self.progress_bar.setRange(0, 1000)
        self.last_batch_elapsed = elapsed
        try:
            self._settle_results(results, elapsed)
        finally:
            self._release_worker()  # aunque algo falle al mostrarlos, la ventana no queda ocupada
        if self._closing:
            self.close()
            return
        self._update_action_buttons()
        self._schedule_delim_scan()
        self._schedule_estimate()

        if self.results:
            self._fill_batch_table()
            self._on_result_selected(self.cmb_result_file.currentIndex())
            it = self._current_item()
            if it is None or not any(Path(r["qvd_path"]) == it.path for r in self.results):
                # El archivo elegido no participó: la lista pasa al del resultado que se muestra.
                self._select_item_of_result(self.cmb_result_file.currentIndex())
            self.tabs.setCurrentIndex(RESULTS)
        self._reset_status()

    def _settle_results(self, results: list[dict[str, Any]], elapsed: float) -> None:
        """Completa los resultados con lo que no llegó a empezar y arma el resumen del proceso."""
        if self._worker is not None and self._worker.options["database"] is not None:
            self._settle_database(results)
        shown = {r.get("task") for r in self.results}
        for res in results:
            if res.get("task") not in shown:
                self._on_worker_file_finished(res.get("task", 0), res)
        cancelled = any(r.get("status") == "CANCELLED" for r in results)
        has_err = any(r.get("status") not in ("OK", "SKIPPED", "CANCELLED", "NO_ROWS", base_duckdb.NOT_SAVED) for r in results)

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
            "metrics": self._took(elapsed),
            "state": "error" if has_err else "",
        }

    @staticmethod
    def _describe_outputs(results: list[dict[str, Any]]) -> str:
        """Indica dónde quedaron los archivos generados."""
        if all(r.get("inspect_only") for r in results):
            return "Solo se inspeccionó: no se escribieron archivos."
        written = [r for r in results if r.get("status") in ("OK", "VERIFY_FAIL")]
        base = next((r for r in written if r.get("database_table")), None)
        if base is not None:
            return f"Guardado en {base['output_path']} · {cqvd._format_size(base['database_size_bytes'])}"
        if any(r.get("output_format") == "duckdb" for r in results):
            return "La base no se guardó. Si ya existía, quedó como estaba."
        folders = {str(Path(r["output_path"]).parent) for r in written}
        if not folders:
            return "No se guardaron archivos nuevos."
        if len(folders) == 1:
            return f"Guardado en {folders.pop()}"
        return f"Guardado en {len(folders)} carpetas, junto a cada .qvd"

    def _settle_database(self, results: list[dict[str, Any]]) -> None:
        """La base se guarda al final: recién ahí se sabe cómo quedó cada archivo."""
        shown = {r["task"] for r in self.results}
        self.results = [r for r in results if r["task"] in shown or r.get("status") == "ERROR"]
        self.cmb_result_file.clear()
        for i, res in enumerate(self.results):
            tag = STATUS_TEXT.get(res["status"], STATUS_TEXT["ERROR"])[0] + (" · DUCKDB" if res["status"] == "OK" else "")
            self.cmb_result_file.addItem(f"{_result_name(res)}  [{tag}]", i)
        saved = next((r for r in results if r.get("status") == "OK"), None)
        path = self._worker.options["database"]
        if saved is not None:
            n = sum(r.get("status") == "OK" for r in results)
            self._log_message(
                "Base DuckDB guardada", f"{path} · {_plural('{n} tabla(s)', n)} · {cqvd._format_size(saved['database_size_bytes'])}", registro.OK
            )
        else:
            why = next((r["user_message"] for r in results if r.get("status") == "ERROR" and r.get("user_message")), "")
            self._log_message("Base DuckDB sin guardar", f"{path}{': ' + why if why else ''}")

    def _fill_batch_table(self) -> None:
        """Una fila por archivo. Se muestra solo si el lote tiene más de uno."""
        several = len(self.results) > 1
        self.res_subtabs.setTabVisible(0, several)
        self.res_subtabs.setCurrentIndex(0 if several else 1)
        self.tbl_batch.blockSignals(True)
        self.tbl_batch.setRowCount(len(self.results))
        with ayudas_qt.filling(self.tbl_batch):
            self._fill_batch_rows()
        with_filter = any(r.get("kind") == "query" or _result_filters(r) for r in self.results)
        head = self.tbl_batch.horizontalHeader()
        self.tbl_batch.setColumnHidden(7, not with_filter)
        # El filtro puede ser largo: ocupa lo que queda libre, y el nombre se lee entero.
        head.setSectionResizeMode(0, QHeaderView.Interactive if with_filter else QHeaderView.Stretch)
        if with_filter:
            head.setSectionResizeMode(7, QHeaderView.Stretch)
            self.tbl_batch.resizeColumnToContents(0)
            self.tbl_batch.setColumnWidth(0, min(self.tbl_batch.columnWidth(0), 280))
        self.tbl_batch.selectRow(max(0, self.cmb_result_file.currentIndex()))
        self.tbl_batch.blockSignals(False)

    def _fill_batch_rows(self) -> None:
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
                _result_name(res),
                label,
                "—" if rows is None else cqvd.format_number(rows),
                "—" if out_sz is None else cqvd._format_size(out_sz),
                change,
                f"{cqvd.format_number(ver['mismatches'])} ({_level(ver)})" if ver else "—",
                registro.format_secs(float(res.get("elapsed_seconds", 0.0))),
                "; ".join(f"{table}: {text}" if table else text for table, text in _result_filters(res).items()) or "Sin filtro",
            ]
            for c, txt in enumerate(vals):
                cell = QTableWidgetItem(txt)
                cell.setToolTip(str(res["qvd_path"]) if c == 0 and res.get("kind") != "query" else txt)
                if 2 <= c < 7:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 0:
                    cell.setFont(ayudas_qt.font(QFont.Bold))
                elif c == 1 and status in ("ERROR", "PERMISSION_ERROR", "VERIFY_FAIL"):
                    cell.setForeground(QColor(tema.CRITICAL))
                elif c == 1 and label == "Convertido con avisos":
                    cell.setForeground(QColor(tema.CAUTION))
                self.tbl_batch.setItem(r, c, cell)

    def _on_batch_row_selected(self) -> None:
        row = self.tbl_batch.currentRow()
        if 0 <= row < self.cmb_result_file.count():
            self.cmb_result_file.setCurrentIndex(row)
            self._select_item_of_result(row)

    def _select_item_of_result(self, index: int) -> None:
        """Marca en la lista el archivo del resultado elegido, para que las dos partes digan lo mismo."""
        if self._is_busy() or not 0 <= index < len(self.results):
            return
        path = Path(self.results[index]["qvd_path"])
        row = next((r for r, it in enumerate(self.items) if it.path == path), None)
        if row is not None and row != self.tbl_files.currentRow():
            self.tbl_files.selectRow(row)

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

    def _update_log_buttons(self) -> None:
        for btn in (self.btn_log_copy, self.btn_log_tech, self.btn_log_save):
            btn.setEnabled(bool(self.log.tasks))
        self.btn_log_clear.setEnabled(any(t.state != registro.RUNNING for t in self.log.tasks))

    def _copy_log(self) -> None:
        if not self.log.tasks:
            return
        QApplication.clipboard().setText(self._log_text())
        self._flash_button(self.btn_log_copy, "✓ Copiado")

    def _copy_technical_log(self) -> None:
        if not self.log.tasks:
            return
        QApplication.clipboard().setText(self._log_full_text())
        self._flash_button(self.btn_log_tech, "✓ Copiado")

    def _save_log(self) -> None:
        if not self.log.tasks:
            return
        name = f"ConversorQVD_registro_{time.strftime('%Y%m%d-%H%M%S')}.txt"
        out_path, _ = QFileDialog.getSaveFileName(self, "Guardar registro", name, "Texto (*.txt)")
        if not out_path:
            return
        try:
            with escritores.saving(Path(out_path), encoding="utf-8-sig") as fp:
                fp.write(self._log_full_text())
        except OSError as exc:
            QMessageBox.warning(self, "No se pudo guardar", _save_problem(out_path, exc))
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
        job = self._worker.tasks[idx] if self._worker is not None else {}
        if job.get("kind") == "query":
            title = "Conversión"
            sub = f"a {cqvd.FORMAT_NAMES[opts.get('output_format', 'parquet')]}"
            steps = [("query", "Consulta y escritura")]
            if opts.get("output_format") == "duckdb":
                steps.append(("database", "Tabla en la base"))
        elif opts.get("inspect_only"):
            title, sub = "Inspección", ""
        else:
            title = "Conversión"
            if self._worker is not None and self._worker.tasks[idx].get("row_filter") is not None:
                steps.append(("filter", "Filtro de filas"))
            if opts.get("output_format") == "duckdb":
                sub, write = "a DuckDB", "Escritura del Parquet temporal"
            elif opts.get("output_format") == "csv":
                comp = opts.get("csv_compression", "none")
                sub = "a CSV" + ("" if comp == "none" else f" en {comp.upper()}")
                write = "Escritura del CSV" + ("" if comp == "none" else f" y compresión {comp.upper()}")
            elif opts.get("output_format") == "xlsx":
                sub, write = "a Excel", "Escritura del libro de Excel"
            else:
                comp = opts.get("compression", "none")
                sub, write = f"a Parquet ({comp})", "Escritura del Parquet"
            if clean:
                steps.append(("clean", "Limpieza"))
            steps.append(("write", write))
            if not opts.get("skip_verify"):
                steps.append(("verify", "Verificación contra el QVD"))
            if not opts.get("skip_profile"):
                steps.append(("profile", "Tipos y nulos"))
            if opts.get("output_format") == "duckdb":
                steps.append(("database", "Tabla en la base"))
            elif opts.get("save_receipt") or opts.get("only_changed"):
                steps.append(("receipt", "Constancia"))
        where = f" · archivo {idx + 1} de {total}" if total > 1 else ""
        self._batch_task = self.log.begin(title, f"{fname} {sub}".rstrip() + where, steps)
        self._batch_task.batch = self._batch_no
        self._batch_task.start_step("query" if job.get("kind") == "query" else "read")
        for line, hidden in job.get("notes", ()):
            self._batch_task.note(line, "info", without_values=hidden)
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
        if stage == "query":
            task.start_step("query", detail=str(payload.get("message", "")))
        elif stage == "symbols":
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
        elif stage == "database":
            self._close_write_steps(task)
            task.start_step("database", detail=str(payload.get("message", "")).split(": ", 1)[-1])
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
        for text in res.get("header_notices", ()):
            task.note(text)
        if res.get("excluded_columns"):
            task.note(f"Campos que no se exportan: {', '.join(res['excluded_columns'])}", "info")
        if res.get("renamed_columns"):
            task.note("Campos renombrados: " + ", ".join(f"{a} → {b}" for a, b in res["renamed_columns"].items()), "info")
        if res.get("kind") == "query" and status == "OK":
            size = res.get("output_size_bytes")
            task.end_step("query", registro.OK, f"{cqvd.format_number(res['no_of_records'])} filas"
                          + (f" · {cqvd._format_size(size)}" if size is not None else ""))
            for notice in res["query_notices"]:
                task.note(notice)
        if res.get("database_table"):
            task.end_step("database", registro.OK, res["database_table"])
        if res.get("database_renamed"):
            task.note("Campos con otro nombre en la base, porque DuckDB no distingue mayúsculas: "
                      + ", ".join(f"{a} → {b}" for a, b in res["database_renamed"].items()), "info")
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
                    task.note(f"No se limpió {', '.join(skipped)}: la limpieza no sirve para su tipo o ya existe su versión _LIMPIO.")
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
        elif status == base_duckdb.NOT_SAVED:
            state = "aviso"
            parts.append("Este archivo se convirtió bien, pero la base no se guardó porque el lote no terminó o falló otro "
                         "archivo. Si la base ya existía, quedó como estaba.")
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
        rules = _result_filters(res)
        if rules:
            parts += [f"Con el filtro de {table}: {text}." if table else f"Con filtro: {text}." for table, text in rules.items()]
        elif res.get("query_unfiltered"):
            parts.append("Sin aplicar filtros: se usaron los originales completos.")
        elif res.get("kind") == "query" and status == "OK":
            parts.append("Sin filtros: ninguna de las tablas que usa la consulta tiene uno.")
        if res.get("query_notices"):
            state = state or "aviso"
            parts += res["query_notices"]
        skipped = res.get("clean_html_skipped") or []
        if skipped:
            state = state or "aviso"
            parts.append(
                f"No se limpió: {', '.join(skipped)}. "
                "La limpieza no sirve para el tipo de la columna, o ya existe su versión _LIMPIO."
            )
        if res.get("dual_text_columns"):
            state = state or "aviso"
            parts.append(cqvd.describe_dual_text(res["dual_text_columns"]) + " Para conservarlo, usá «Cambiar campo…».")
        if res.get("dual_only_text"):
            state = state or "aviso"
            parts.append(cqvd.describe_only_text(res["dual_only_text"]))
        if res.get("clean_not_converted"):
            state = state or "aviso"
            parts.append(cqvd.describe_not_converted(res["clean_not_converted"]))
        if res.get("header_notices"):
            state = state or "aviso"
            parts += res["header_notices"]
        if res.get("excel_changes"):
            state = state or "aviso"
            parts += excel.describe_changes(res["excel_changes"])
        if res.get("bad_dates"):
            state = state or "aviso"
            parts.append(cqvd.describe_bad_dates(res["bad_dates"]))
        if status == "OK" and res.get("database_table") and res.get("output_path"):  # hasta el final no hay base
            parts.append(f"Es la tabla «{res['database_table']}» de {Path(res['output_path']).name}.")
        if res.get("database_renamed"):
            parts.append("DuckDB no distingue mayúsculas: " + ", ".join(
                f"«{a}» se llama «{b}»" for a, b in res["database_renamed"].items()) + ".")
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
        self._update_result_actions()
        rows = int(res.get("no_of_records", 0))
        qvd_sz = int(res.get("qvd_size_bytes", 0))
        out_sz = res.get("output_size_bytes", res.get("parquet_size_bytes"))
        elapsed_f = float(res.get("elapsed_seconds", 0.0))
        clean_cols = res.get("clean_html_columns") or []
        fmt = cqvd.FORMAT_NAMES.get(str(res.get("output_format", "parquet")), "Parquet")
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
        elif out_sz is not None:
            self.kpi_size.setText(cqvd._format_size(int(out_sz)))
            self.kpi_size_sub.setText(fmt)
            self.kpi_size_sub.setToolTip("")
        elif res.get("database_size_bytes") and res.get("status") == "OK":
            self.kpi_size.setText("—")
            self.kpi_size_sub.setText(f"Toda la base: {cqvd._format_size(res['database_size_bytes'])}")
            self.kpi_size_sub.setToolTip("Las tablas comparten un solo archivo: no hay un tamaño por tabla.")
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
                f"color: {tema.POSITIVE_TEXT if ok_v else tema.CRITICAL};"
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
            self.kpi_verify.setStyleSheet(f"color: {tema.MUTED};")
            self.kpi_verify_sub.setText("Sin escritura de archivo")
        else:
            st = res.get("status", "—")
            no_source = st == "OK" and res.get("kind") == "query"
            self.kpi_verify.setText("No aplica" if no_source else "Sin verificar" if st == "OK" else STATUS_TEXT.get(st, STATUS_TEXT["ERROR"])[0])
            self.kpi_verify.setStyleSheet(
                f"color: {tema.CRITICAL if st in ('ERROR', 'PERMISSION_ERROR') else tema.MUTED};"
            )
            self.kpi_verify_sub.setText("Una consulta no tiene un QVD para comparar" if res.get("kind") == "query" else "")

        self.kpi_time.setText(registro.format_secs(elapsed_f))
        self.kpi_time_sub.setText(f"Lote total: {registro.format_secs(self.last_batch_elapsed)}")

        if clean_cols:
            self.kpi_clean.setText(_plural("{n} campo(s)", len(clean_cols)))
            self.kpi_clean_sub.setText(", ".join(f"{c}_LIMPIO" for c in clean_cols))
        else:
            self.kpi_clean.setText("Ninguno")
            self.kpi_clean_sub.setText("Sin limpieza")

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
                    cell.setFont(ayudas_qt.font(QFont.Bold))
                    if is_derived:
                        cell.setForeground(QColor(tema.ACTION_DARK))
                elif c_idx == 5:
                    if is_optimal:
                        cell.setForeground(QColor(tema.ACTION))
                    elif is_suggest:
                        cell.setForeground(QColor(tema.CAUTION))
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
        if not self.results:
            text = "Todavía no hay resultados. Acá se ve el de cada archivo después de convertir."
        elif not rows:
            text = "No hay tabla de campos para este resultado." if self._current_result() else "Ningún resultado elegido."
        elif all(self.tbl_results.isRowHidden(r) for r in rows):
            text = "Ningún campo coincide con el filtro."
        else:
            text = ""
        self.lbl_results_empty.setText(text)
        self.lbl_results_empty.setVisible(bool(text))

    def _current_result(self) -> dict[str, Any]:
        idx = self.cmb_result_file.currentIndex()
        return self.results[idx] if 0 <= idx < len(self.results) else {}

    @staticmethod
    def _result_path(res: dict[str, Any]) -> Optional[Path]:
        """El archivo guardado, o None si el resultado no tiene ninguna: el motor informa la ruta aunque no escriba."""
        out_p = res.get("output_path") or res.get("parquet_path")
        if not out_p or res.get("inspect_only") or res.get("status") not in ("OK", "VERIFY_FAIL", "SKIPPED"):
            return None
        return Path(out_p)

    def _update_result_actions(self) -> None:
        """Ofrece solo lo que tiene el resultado elegido."""
        res = self._current_result()
        path = self._result_path(res)
        self.btn_open_folder.setEnabled(path is not None)
        self.btn_open_folder.setToolTip("" if path is None else f"Abre la carpeta con el archivo seleccionado:\n{path}")
        # Si la salida ya estaba y no se tocó, no se sabe con qué consulta se hizo.
        sql = res.get("sql", "") if res.get("status") != "SKIPPED" else ""
        self.cmb_result_file.setEnabled(self.cmb_result_file.count() > 0)
        shown = bool(sql) and self.btn_show_sql.isChecked()
        self.btn_show_sql.setVisible(bool(sql))
        if self.txt_result_sql.toPlainText() != sql:
            self.txt_result_sql.setPlainText(sql)
        self.txt_result_sql.setVisible(shown)
        self.txt_result_sql.ensurePolished()  # la letra la pone el tema: antes de mostrarse, la medida es otra
        lines = min(max(sql.count("\n") + 1, 3), 9)
        self.txt_result_sql.setFixedHeight(lines * self.txt_result_sql.fontMetrics().lineSpacing() + 36)
        for widget in (self.btn_export_csv, self.txt_res_filter):
            widget.setEnabled(bool(res.get("profiles")))

    def _open_result_folder(self) -> None:
        path = self._result_path(self._current_result())
        if path is not None and not ayudas_qt.show_in_folder(path):
            QMessageBox.warning(self, "No se encontró la carpeta", f"Ya no existe o no se puede abrir:\n{path.parent}")

    def _export_results_csv(self) -> None:
        idx = self.cmb_result_file.currentIndex()
        if not (0 <= idx < len(self.results)):
            return
        res = self.results[idx]
        profiles = res.get("profiles") or []
        if not profiles:
            QMessageBox.information(self, "Sin datos", "Este resultado no tiene tabla de campos para exportar.")
            return
        default_name = f"{Path(_result_name(res)).stem}_campos.csv"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar tabla de campos a CSV",
            default_name,
            "CSV UTF-8 (*.csv)",
        )
        if not out_path:
            return
        try:
            with escritores.saving(Path(out_path), newline="", encoding="utf-8-sig") as fp:
                writer = csv.writer(fp, delimiter=";")  # Excel en español espera punto y coma
                writer.writerow(
                    ["Columna", "Formato en el QVD", "Valores guardados", "Tipo en la salida", "Total filas", "Nulos", "Recomendación", "Notas"]
                )
                for p in profiles:
                    writer.writerow(
                        [
                            analisis.safe_cell(p.get("name", "")),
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
                _save_problem(out_path, exc),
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
    win._set_fields_view(STATS_VIEW)
    win._run_stats()
    win._set_fields_view(PREVIEW_VIEW)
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
        win._set_fields_view(STATS_VIEW)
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
    win._set_fields_view(FIELDS_VIEW)

    with tempfile.TemporaryDirectory() as tmp_out:
        win.txt_out_dir.setText(tmp_out)

        # Consulta SQL: cuenta las filas
        win.tabs.setCurrentWidget(win.query_panel)
        table = consultas.ident(win.query_panel.tables[0].name)
        sql = f"SELECT count(*) AS FILAS FROM {table}"
        win._run_query(sql)
        deadline = time.time() + 60
        while time.time() < deadline and win._detect_worker is not None:
            QApplication.processEvents()
            time.sleep(0.02)
        counted = win.query_panel.results.item(0, 0)
        if counted is None or counted.text() != str(item.header.no_of_records):
            print(f"[SMOKE FAIL] La consulta SQL falló: {win.query_panel.lbl_status.text()}", file=sys.stderr)
            return 1
        win.tabs.setCurrentIndex(CONVERT)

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
        win.tabs.setCurrentIndex(CONVERT)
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


def _result_filters(res: dict[str, Any]) -> dict[str, str]:
    """Filtros de filas aplicados, por tabla en una consulta y con clave "" en un archivo."""
    if res.get("inspect_only") or (res.get("status") == "SKIPPED" and res.get("skip_reason") != "unchanged"):
        return {}  # no se escribió nada con ese filtro
    rules = res.get("filters") or {}
    # Una consulta puede no usar todas las tablas de la lista: el motor dice cuáles filtró.
    return {t: text for t, text in rules.items() if t in res["query_filtered"]} if "query_filtered" in res else rules


def _result_name(res: dict[str, Any]) -> str:
    """Cómo se nombra en Resultados: el archivo, «(original)» si hace falta distinguirlo, o la consulta."""
    return res.get("label") or Path(res["qvd_path"]).name


def _has_warning(res: dict[str, Any]) -> bool:
    """Se convirtió, pero hay algo para revisar."""
    return any(res.get(k) for k in ("clean_html_skipped", "dual_text_columns", "dual_only_text", "clean_not_converted", "bad_dates", "excel_changes", "header_notices", "receipt_error", "query_notices"))


def _level(ver: dict[str, Any]) -> str:
    """Nivel de verificación, siempre a la vista: «muestra» o «todas las filas»."""
    return str(ver.get("level") or cqvd.verification_level(ver))


def _offer_left_behind(win: QWidget, backup: Path) -> None:
    """Ofrece recuperar los archivos propios que una actualización vieja dejó solo en la copia anterior."""
    items = actualizacion.left_behind(backup)
    if not items:
        return
    names = "\n".join(f"• {p.name}" for p in items[:8]) + (f"\n… y {len(items) - 8} más" if len(items) > 8 else "")
    answer = QMessageBox.question(
        win, "Archivos tuyos en la copia anterior",
        f"La carpeta del programa tenía archivos que no son de ConversorQVD, y quedaron solo en la copia anterior:\n\n{names}"
        "\n\n¿Querés devolverlos a la carpeta del programa?",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
    )
    if answer != QMessageBox.Yes:
        return
    failed = actualizacion.bring_back(items)
    if failed:
        QMessageBox.warning(
            win, "Actualización",
            "No se pudieron mover:\n\n" + "\n".join(f"• {p.name}" for p in failed[:8]) + f"\n\nSiguen en:\n{backup}",
        )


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
        if backup:
            _offer_left_behind(win, Path(backup))
    else:
        QMessageBox.warning(
            win,
            "Actualización",
            f"No se pudo actualizar a la versión {result.get('version', '')}: {result.get('detail', '')}\n\n"
            f"Seguís con la versión {cqvd.__version__}. Detalle en {result.get('log', '')}.",
        )


def _declare_identity() -> None:
    """Le da a Windows un nombre propio para la barra de tareas, antes de crear la ventana.

    Sin él, la barra identifica al programa por la ruta del .exe y puede mostrar un ícono genérico que le quedó guardado,
    por ejemplo si se abre justo después de actualizarse. Con él, usa el ícono de la ventana.
    """
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


def main(argv: Optional[list[str]] = None) -> int:
    multiprocessing.freeze_support()
    _ensure_safe_std_streams()

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--smoke-test", type=Path, default=None)
    parser.add_argument("--dump-screenshots", type=Path, default=None)
    ns, remaining = parser.parse_known_args(argv)

    _declare_identity()
    # Con una escala de 125, 150 o 175 % la ventana crece en esa medida. Redondeada, no crecía nada o crecía el doble.
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication([sys.argv[0]] + remaining)
    app.setApplicationName("ConversorQVD")
    ayudas_qt.use_spanish(app)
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

    def greet() -> None:
        if update is not None:
            _show_update_result(win, update)
        if not remaining:  # si se abrió con archivos, se vino a trabajar
            win.offer_tour()

    QTimer.singleShot(400, greet)
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
