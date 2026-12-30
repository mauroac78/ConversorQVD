"""Sección Convertir: formato, destino, verificación e informes, y qué se va a escribir."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Union

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import ayudas_qt
import conversor_qvd as cqvd
import iconos
import tema
from ayudas_qt import ElidedLabel


DEFAULT_NAMES = ("consulta", "datos")
QUERY_INFO = (
    "Se guarda el resultado completo, no solo las filas que se ven en Consultar. Para eso, la consulta se ejecuta "
    "otra vez: si usa valores al azar o la hora actual, puede dar algo distinto.\n\n"
    "Los campos, nombres y limpiezas de Preparar salida no se aplican. La verificación contra el QVD, el reporte y "
    "la constancia son solo para los archivos incluidos."
)
ORIGINALS_INFO = (
    "Una base con todos los archivos de la lista, también los que no están marcados. Cada uno es una tabla con todas sus "
    "filas y campos.\n\nNo se aplica nada de Preparar salida: ni campos, ni nombres, ni filtros, ni limpiezas."
)
BASE_INFO = (
    "Una sola base, con una tabla por archivo. Si un archivo falla, no se guarda: la base anterior queda como estaba. "
    "Mientras se arma, hace falta lugar para los datos dos veces."
)
NO_FILES = "Todavía no hay archivos incluidos. Marcá al menos uno en la lista de la izquierda."


@dataclass
class PlanRow:
    """Un archivo que se va a escribir. Lo que todavía no se sabe es None: nunca se muestra como cero."""

    source: str  # QVD de origen
    target: str  # ruta completa de la salida
    name: str
    rows: Union[int, str, None]  # un texto cuando solo se sabe en parte
    columns: Optional[int]
    size: Optional[int]  # bytes estimados
    note: str  # qué va a pasar con ese archivo
    state: str = ""  # "aviso" o "error"


class PlanTable(QTableWidget):
    """Qué se va a escribir: una fila por archivo de salida."""

    HEADERS = ("Archivo de salida", "Filas", "Columnas", "Tamaño estimado", "Qué va a pasar")
    COLORS = {"": tema.TEXT, "aviso": tema.CAUTION, "error": tema.CRITICAL}
    MAX_ROWS = 8  # con más archivos, la tabla se desplaza

    def __init__(self) -> None:
        super().__init__(0, len(self.HEADERS))
        self.setObjectName("tbl_plan")
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setWordWrap(False)
        self.setTabKeyNavigation(False)  # Tab sigue al próximo control; las celdas se recorren con las flechas
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(28)
        head = self.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeToContents)
        head.setStretchLastSection(True)
        for c in range(len(self.HEADERS)):
            self.horizontalHeaderItem(c).setTextAlignment((Qt.AlignRight if c in (1, 2, 3) else Qt.AlignLeft) | Qt.AlignVCenter)

    def load(self, rows: list[PlanRow]) -> None:
        self.setRowCount(len(rows))
        for r, row in enumerate(rows):
            texts = (
                row.name,
                "Sin contar" if row.rows is None else row.rows if isinstance(row.rows, str) else cqvd.format_number(row.rows),
                "—" if row.columns is None else str(row.columns),
                "—" if row.size is None else cqvd._format_size(row.size),
                row.note,
            )
            for c, text in enumerate(texts):
                cell = QTableWidgetItem(text)
                cell.setToolTip(f"Desde: {row.source}\nSe guarda en: {row.target}" if c == 0 else text)
                if c in (1, 2, 3):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 0:
                    cell.setFont(ayudas_qt.font(QFont.Bold))
                elif c == 4:
                    cell.setForeground(QColor(self.COLORS[row.state]))
                self.setItem(r, c, cell)
        shown = min(max(len(rows), 1), self.MAX_ROWS)
        bar = self.horizontalScrollBar().sizeHint().height()  # siempre reservado, para que la altura no salte
        self.setFixedHeight(self.horizontalHeader().sizeHint().height() + 28 * shown + bar + 4)


class ColumnsPage(QFrame):
    """Página con tarjetas una al lado de la otra; en ventanas angostas, una debajo de la otra."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.setProperty("class", "Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        label = QLabel(title)
        label.setProperty("class", "PageTitle")
        self._title_row = QHBoxLayout()
        self._title_row.setSpacing(8)
        self._title_row.addWidget(label, 1)
        lay.addLayout(self._title_row)
        self._columns = QHBoxLayout()
        self._columns.setSpacing(12)
        lay.addLayout(self._columns)
        lay.addStretch(1)

    def add_card(self, title: str, icon: str) -> QVBoxLayout:
        card = QFrame()
        card.setProperty("class", "Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(9)
        head = QHBoxLayout()
        head.setSpacing(8)
        picture, label = QLabel(), QLabel(title)
        picture.setPixmap(iconos.pixmap(icon, tema.ACTION, 20, self.devicePixelRatioF()))
        label.setProperty("class", "CardTitle")
        head.addWidget(picture)
        head.addWidget(label, 1)
        lay.addLayout(head)
        inner = QVBoxLayout()
        inner.setSpacing(9)
        lay.addLayout(inner)
        lay.addStretch(1)
        self._columns.addWidget(card, 1)
        return inner

    def add_footer(self, widget: QWidget) -> None:
        self.layout().insertWidget(self.layout().count() - 1, widget)

    def set_columns(self, count: int) -> None:
        for row in (self._title_row, self._columns):
            row.setDirection(QHBoxLayout.LeftToRight if count > 1 else QHBoxLayout.TopToBottom)


class ConvertPage(ColumnsPage):
    """Las opciones de la conversión. La ventana conecta las señales y llena la tabla `plan`."""

    def __init__(self) -> None:
        super().__init__("Convertir")
        o_lay = self.add_card("Formato y destino", "destino")

        def field(label: QLabel, *widgets: QWidget) -> QHBoxLayout:
            """Un renglón del formulario: las etiquetas tienen el mismo ancho, para que los controles queden alineados."""
            label.setMinimumWidth(125)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            row.addWidget(label)
            for widget in widgets:
                row.addWidget(widget)
            row.addStretch(1)
            return row

        lbl_source = QLabel("Qué convertir:")
        self.cmb_source = QComboBox()
        lbl_source.setBuddy(self.cmb_source)
        self.cmb_source.setAccessibleName("Qué convertir")
        self.cmb_source.addItem("Archivos incluidos", "files")
        self.cmb_source.addItem("Resultado de la consulta", "query")
        self.cmb_source.addItem("Originales, a DuckDB", "originals")

        lbl_fmt = QLabel("Formato:")
        self.cmb_format = QComboBox()
        lbl_fmt.setBuddy(self.cmb_format)
        self.cmb_format.setMinimumContentsLength(22)
        self.cmb_format.addItem("Parquet (.parquet)", "parquet")
        self.cmb_format.addItem("CSV (.csv / comprimido)", "csv")
        self.cmb_format.addItem("Base DuckDB (.duckdb)", "duckdb")
        self.lbl_format = lbl_fmt
        choices = QWidget()  # deciden qué opciones se ven, así que van antes que ellas
        choices.setObjectName("InlineOpts")
        row = QHBoxLayout(choices)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for widget in (lbl_source, self.cmb_source, lbl_fmt, self.cmb_format):
            row.addWidget(widget)
        row.addStretch(1)
        self._title_row.addWidget(choices)

        lbl_pq_comp = QLabel("Compresión:")
        self.cmb_compression = QComboBox()
        lbl_pq_comp.setBuddy(self.cmb_compression)
        self.cmb_compression.addItems(list(cqvd.VALID_COMPRESSIONS))
        self.cmb_compression.setCurrentText("zstd")
        self.w_parquet_opts = QWidget()
        self.w_parquet_opts.setObjectName("InlineOpts")
        self.w_parquet_opts.setLayout(field(lbl_pq_comp, self.cmb_compression))

        lbl_sep = QLabel("Separador:")
        self.cmb_csv_sep = QComboBox()
        lbl_sep.setBuddy(self.cmb_csv_sep)
        self.cmb_csv_sep.setMinimumContentsLength(14)
        self.cmb_csv_sep.addItem("Punto y coma (;)", ";")
        self.cmb_csv_sep.addItem("Coma (,)", ",")
        self.cmb_csv_sep.addItem("Tabulador (TAB)", "TAB")
        self.cmb_csv_sep.addItem("Pipe (|)", "|")
        self.cmb_csv_sep.addItem("Otro…", "__custom__")

        self.txt_csv_sep_custom = QLineEdit()
        self.txt_csv_sep_custom.setMaxLength(2)
        self.txt_csv_sep_custom.setFixedWidth(40)
        self.txt_csv_sep_custom.setVisible(False)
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

        self.w_csv_opts = QWidget()
        self.w_csv_opts.setObjectName("InlineOpts")
        sep_lay = field(lbl_sep, self.cmb_csv_sep, self.txt_csv_sep_custom)
        sep_lay.insertWidget(sep_lay.count() - 1, self.lbl_sep_error, 100)
        self.w_csv_opts.setLayout(sep_lay)
        self.w_csv_opts2 = QWidget()
        self.w_csv_opts2.setObjectName("InlineOpts")
        csv_lay2 = QVBoxLayout(self.w_csv_opts2)
        csv_lay2.setContentsMargins(0, 0, 0, 0)
        csv_lay2.setSpacing(8)
        csv_lay2.addLayout(field(lbl_ccomp, self.cmb_csv_compression))
        csv_lay2.addLayout(field(lbl_quote, self.cmb_csv_quoting))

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
        self.btn_scan_ctl = QPushButton("Detener revisión")
        self.btn_scan_ctl.setObjectName("GhostBtn")
        check_lay.addWidget(self.lbl_sep_check, 1)
        check_lay.addWidget(self.btn_use_sep, 0, Qt.AlignTop)
        check_lay.addWidget(self.btn_scan_ctl, 0, Qt.AlignTop)

        lbl_name = QLabel("Nombre del archivo:")
        self.txt_name = QLineEdit("consulta")
        lbl_name.setBuddy(self.txt_name)
        self.txt_name.setAccessibleName("Nombre del archivo de salida")
        self.txt_name.setMinimumWidth(230)
        self.w_name = QWidget()
        self.w_name.setObjectName("InlineOpts")
        self.w_name.setLayout(field(lbl_name, self.txt_name))

        for widget in (self.w_name, self.w_parquet_opts, self.w_csv_opts, self.w_csv_opts2):
            o_lay.addWidget(widget)
        for combo in (self.cmb_source, self.cmb_format, self.cmb_compression, self.cmb_csv_sep, self.cmb_csv_compression, self.cmb_csv_quoting):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
            combo.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            ayudas_qt.ignore_wheel(combo)

        lbl_out = QLabel("Carpeta de salida:")
        self.txt_out_dir = QLineEdit()
        lbl_out.setBuddy(self.txt_out_dir)
        self.txt_out_dir.setPlaceholderText("Misma carpeta de cada .qvd (opcional)")
        ayudas_qt.set_hint_color(self.txt_out_dir)
        self.btn_out_dir = QPushButton("Elegir…")
        self.btn_out_clear = QPushButton("Misma carpeta")
        self.btn_out_clear.clicked.connect(lambda: self.txt_out_dir.clear())
        out_row = QHBoxLayout()
        out_row.setSpacing(8)
        out_row.addWidget(lbl_out, 1)
        out_row.addWidget(self.btn_out_dir)
        out_row.addWidget(self.btn_out_clear)
        o_lay.addLayout(out_row)
        o_lay.addWidget(self.txt_out_dir)

        v_lay = self.add_card("Verificación e informes", "escudo")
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
        self.w_existing = QWidget()
        self.w_existing.setObjectName("InlineOpts")
        existing = QHBoxLayout(self.w_existing)
        existing.setContentsMargins(0, 0, 0, 0)
        existing.setSpacing(16)
        existing.addWidget(self.chk_skip_existing)
        existing.addWidget(self.chk_only_changed)
        existing.addStretch(1)
        o_lay.addWidget(self.w_existing)
        for box in (self.chk_verify, self.chk_verify_full, self.chk_profile, self.chk_save_report, self.chk_receipt):
            v_lay.addWidget(box)
        self.lbl_query_info = QLabel("")
        self.lbl_query_info.setProperty("class", "Muted")
        self.lbl_query_info.setWordWrap(True)
        v_lay.addWidget(self.lbl_query_info)

        # Tamaño estimado de la salida y espacio disponible
        self.lbl_estimate = ElidedLabel("")
        self.lbl_estimate.setProperty("class", "Muted")
        self.lbl_estimate.setToolTip(
            "Se calcula con una muestra de filas de cada archivo: puede diferir del tamaño final alrededor de un 25 %."
        )
        self.lbl_base_info = QLabel(BASE_INFO)
        self.lbl_base_info.setProperty("class", "Muted")
        self.lbl_base_info.setWordWrap(True)
        v_lay.addWidget(self.lbl_base_info)
        lbl_plan = QLabel("Qué se va a escribir")
        lbl_plan.setProperty("class", "CardTitle")
        self.tbl_plan = PlanTable()
        self.lbl_plan_empty = QLabel(NO_FILES)
        self.lbl_plan_empty.setProperty("class", "Muted")
        self.lbl_plan_empty.setWordWrap(True)
        v_lay.addWidget(self.lbl_estimate)
        self.btn_to_query = QPushButton("Ir a Consultar")
        self.lbl_done = QLabel("")
        self.lbl_done.setObjectName("lbl_query_status")  # mismos colores que el resultado en Consultar
        self.lbl_done.setTextFormat(Qt.PlainText)
        self.lbl_done.setWordWrap(True)
        self.lbl_done.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.btn_open_done = QPushButton("Abrir carpeta")
        self.w_done = QWidget()
        self.w_done.setObjectName("InlineOpts")
        done_lay = QHBoxLayout(self.w_done)
        done_lay.setContentsMargins(0, 0, 0, 0)
        done_lay.addWidget(self.lbl_done, 1)
        done_lay.addWidget(self.btn_open_done, 0, Qt.AlignTop)
        to_query = QWidget()
        to_query.setObjectName("InlineOpts")
        to_lay = QHBoxLayout(to_query)
        to_lay.setContentsMargins(0, 0, 0, 0)
        to_lay.addWidget(self.btn_to_query)
        to_lay.addStretch(1)
        for widget in (self.w_csv_check, lbl_plan, self.tbl_plan, self.lbl_plan_empty, to_query, self.w_done):
            self.add_footer(widget)
        self.show_done("")
        self.show_source()
        self.show_plan([])

    def from_query(self) -> bool:
        return self.cmb_source.currentData() == "query"

    def from_originals(self) -> bool:
        return self.cmb_source.currentData() == "originals"

    def output_format(self) -> str:
        return "duckdb" if self.from_originals() else self.cmb_format.currentData() or "parquet"

    def one_file(self) -> bool:
        """Si todo va a un único archivo, que lleva el nombre escrito en la página."""
        return self.cmb_source.currentData() != "files" or self.output_format() == "duckdb"

    def show_source(self) -> None:
        """Deja a la vista solo las opciones que valen para lo que se va a convertir y su formato."""
        files, one, fmt = self.cmb_source.currentData() == "files", self.one_file(), self.output_format()
        if self.txt_name.text() in DEFAULT_NAMES:
            self.txt_name.setText(DEFAULT_NAMES[0 if self.from_query() else 1])
        self.lbl_query_info.setText(QUERY_INFO if self.from_query() else ORIGINALS_INFO)
        for widget, visible in (
            (self.lbl_format, not self.from_originals()), (self.cmb_format, not self.from_originals()),
            (self.w_name, one), (self.w_parquet_opts, fmt == "parquet"), (self.w_csv_opts, fmt == "csv"),
            (self.w_csv_opts2, fmt == "csv"), (self.lbl_query_info, not files), (self.lbl_base_info, files and one),
            (self.chk_verify, files), (self.chk_verify_full, files), (self.chk_profile, files),
            (self.w_existing, not one), (self.chk_save_report, not one), (self.chk_receipt, not one),
        ):
            widget.setVisible(visible)
        self.txt_out_dir.setPlaceholderText(
            "Carpeta del primer archivo de la lista (opcional)" if one else "Misma carpeta de cada .qvd (opcional)"
        )
        self.btn_out_clear.setText("Quitar" if one else "Misma carpeta")

    def show_done(self, text: str, state: str = "", folder: bool = False) -> None:
        """Cómo terminó la última conversión de una consulta."""
        self.w_done.setVisible(bool(text))
        self.lbl_done.setText(text)
        self.lbl_done.setProperty("estado", state)
        self.lbl_done.style().unpolish(self.lbl_done)
        self.lbl_done.style().polish(self.lbl_done)
        self.btn_open_done.setVisible(folder)

    def show_plan(self, rows: list[PlanRow], problem: str = "", to_query: bool = False, base: str = "") -> None:
        """`problem`: por qué no hay nada para escribir. `to_query`: si se arregla en Consultar. `base`: cada renglón es
        una tabla de esa base, y no un archivo."""
        self.tbl_plan.horizontalHeaderItem(0).setText(f"Tabla en {base}" if base else PlanTable.HEADERS[0])
        self.lbl_plan_empty.setText(problem or NO_FILES)
        self.btn_to_query.setVisible(to_query)
        self.tbl_plan.setVisible(bool(rows))
        self.lbl_plan_empty.setVisible(not rows)
        self.tbl_plan.load(rows)
