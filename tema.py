"""Colores, medidas y hoja de estilos de la ventana. Es el único lugar donde se escriben.

El registro usa sus propios colores, de consola (`registro.py`), y los informes HTML llevan los suyos.
"""

from __future__ import annotations

import re

# Barra superior
SHELL, SHELL_TEXT, SHELL_IDLE, SHELL_HOVER, SHELL_EDGE = "#093F35", "#FFFFFF", "#D7EAE4", "#20584C", "#6F9A8E"
SHELL_DISABLED, MINT = "#8FB3A8", "#8BE9C6"

# Superficies y texto
CANVAS, PANEL, BORDER, CONTROL_EDGE = "#F1F5F4", "#FFFFFF", "#DBE4E1", "#758B83"
TEXT, MUTED = "#192E2B", "#556862"
HEADING, HEADING_TEXT = "#F2F6F5", "#435569"
TAB_IDLE, HOVER, PRESSED = "#E6EDEA", "#F0F8F5", "#DBF4E6"
DISABLED, DISABLED_TEXT = "#F2F4F3", "#697873"

# Acciones, selección y foco
ACTION, ACTION_DARK, ACTION_TEXT = "#087653", "#086436", "#FFFFFF"
SELECTED, SELECTED_TEXT, SELECTED_EDGE = "#EAF8F1", "#08583C", "#4C9F7C"
FOCUS, FOCUS_DARK = ACTION, "#92FFD2"
FOCUS_ACTION = "#04160F"  # borde de un botón verde: se tiene que ver contra el botón y contra el fondo blanco

# Estados. El color acompaña siempre a un texto o un símbolo.
POSITIVE, POSITIVE_TEXT = "#E7F6EE", "#087653"
CAUTION_SOFT, CAUTION = "#FFF3DF", "#8A5400"
FILTERED = "#C2570C"  # tablas y campos con un filtro de filas
CRITICAL_SOFT, CRITICAL, CRITICAL_EDGE = "#FFF0EE", "#982E29", "#B8736D"
PROGRESS, PROGRESS_WARNING, PROGRESS_ERROR = "#7FCBA6", "#E8C07A", "#E3A39E"
NOTICE, NOTICE_TEXT, NOTICE_HOVER, NOTICE_ARROW, NOTICE_DISABLED = "#FFE3A6", "#4A2C00", "#FFF1CF", "#FFD98A", "#C9D8CF"

# Tipos de dato: fondo y texto de la etiqueta
TYPE_COLORS = {
    "numero": ("#F1EDFF", "#63489D"), "texto": ("#E1F5FB", "#096185"), "fecha": ("#E7F1FF", "#235FA2"),
    "fecha_hora": ("#E7F1FF", "#235FA2"), "hora": ("#E7F1FF", "#235FA2"), "logico": (POSITIVE, POSITIVE_TEXT),
}
NEUTRAL = ("#EFF3F5", "#52636B")
# Acciones de Limpieza, por categoría: fondo y trazo del ícono
ACTION_COLORS = {
    "caracteres": ("#E1F5FB", "#096185"), "letras": ("#F1EDFF", "#63489D"), "reemplazar": (CAUTION_SOFT, CAUTION),
    "tipo": (POSITIVE, POSITIVE_TEXT), "numeros": ("#E7F1FF", "#235FA2"), "vacios": ("#FCEAF3", "#97205F"),
}

# Consultas y gráficos
SQL, SQL_TEXT, SQL_KEYWORD, SQL_LITERAL = "#F7FAF9", "#18372D", "#1953A0", "#904521"
GRAPH, GRAPH_HOVER, GRAPH_TAIL = "#17945B", "#076539", "#6E9883"
LOG, LOG_TEXT = "#101512", "#E4EAE7"

# Tipografía, en puntos, y medidas
FONT = "Segoe UI"
PT, PT_SMALL, PT_GROUP, PT_TITLE, PT_BRAND, PT_NAV, PT_EDITOR = 9.5, 9, 11, 14, 14, 10, 10.5
RADIUS, RADIUS_PANEL = "6px", "10px"


def stylesheet(arrow: str, check: str) -> str:
    """Hoja de estilos de la aplicación. `arrow` y `check` son las rutas de la flecha y la tilde."""
    values = {**globals(), "FLECHA": arrow, "TILDE": check}
    for kind in ("texto", "numero", "fecha", "logico"):
        values[f"TYPE_{kind.upper()}_SOFT"], values[f"TYPE_{kind.upper()}"] = TYPE_COLORS[kind]
    return re.sub(r"@([A-Z_]+)@", lambda m: str(values[m[1]]), _QSS)


_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: @CANVAS@;
    color: @TEXT@;
    font-family: "@FONT@", sans-serif;
    font-size: @PT@pt;
}
QFrame#HeaderCard {
    background-color: @SHELL@;
    border: none;
}
QFrame#HeaderCard QLabel {
    background: transparent;
    color: @SHELL_TEXT@;
}
QPushButton#UpdateNotice {
    margin-left: 28px;
    margin-bottom: 6px;
    padding: 1px 10px;
    background-color: @NOTICE@;
    color: @NOTICE_TEXT@;
    border: 2px solid @NOTICE@;
    border-radius: 9px;
    font-weight: 600;
}
QPushButton#UpdateNotice:hover {
    background-color: @NOTICE_HOVER@;
}
QPushButton#UpdateNotice:focus {
    background-color: @NOTICE_TEXT@;
    color: @NOTICE@;
}
QPushButton#UpdateNotice:disabled {
    background-color: @NOTICE_DISABLED@;
    border-color: @NOTICE_DISABLED@;
    color: @TEXT@;
}
QTabBar#NavBar {
    background-color: @SHELL@;
    font-size: @PT_NAV@pt;
}
QTabBar#NavBar::tab {
    background-color: @SHELL@;
    color: @SHELL_IDLE@;
    border: 2px solid @SHELL@;
    border-bottom: 3px solid @SHELL@;
    border-radius: 0;
    padding: 0;
    margin: 0;
}
QTabBar#NavBar[amplio="true"]::tab {
    padding: 0 14px;
}
QTabBar#NavBar::tab:selected {
    background-color: @SHELL_HOVER@;
    color: @SHELL_TEXT@;
    border-color: @SHELL_HOVER@;
    border-bottom-color: @MINT@;
}
QTabBar#NavBar::tab:hover:!selected {
    background-color: @SHELL_HOVER@;
    color: @SHELL_TEXT@;
}
QTabBar#NavBar::tab:focus {
    border-color: @FOCUS_DARK@;
}
QFrame#Footer {
    background-color: @PANEL@;
    border: none;
    border-top: 1px solid @BORDER@;
}
QFrame#Footer QLabel {
    background-color: transparent;
}
QFrame#Footer QLabel#StatusBadge {
    background-color: @POSITIVE@;
    color: @SELECTED_TEXT@;
    border-radius: @RADIUS@;
    padding: 2px 8px;
    font-size: @PT_SMALL@pt;
    font-weight: 600;
}
QFrame#DropHint {
    background-color: @SELECTED@;
    border: 1px dashed @SELECTED_EDGE@;
    border-radius: @RADIUS_PANEL@;
}
QFrame.Card, QFrame.KpiCard {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
    border-radius: @RADIUS_PANEL@;
}
QFrame.Card QLabel, QFrame.Card QCheckBox, QFrame.KpiCard QLabel, QWidget#InlineOpts, QFrame.Card QSplitter {
    background-color: transparent;
}
QFrame#SourceCard {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
    border-radius: @RADIUS_PANEL@;
}
QFrame#SourceCard:hover {
    border-color: @ACTION@;
}
QFrame#SourceCard[elegida="true"] {
    background-color: @SELECTED@;
    border-color: @ACTION@;
}
QFrame#SourceCard QCheckBox, QFrame#SourceCard QLabel {
    background-color: transparent;
}
QFrame#SourceCard QCheckBox {
    font-size: @PT_GROUP@pt;
    font-weight: 600;
}
QLabel#SourceCount {
    font-weight: 600;
}
QLabel#SourceCount[estado="aviso"], QLabel#PlanProblem[estado="aviso"] {
    color: @CAUTION@;
}
QLabel.CardTitle {
    font-size: @PT_GROUP@pt;
    font-weight: 600;
}
QLabel.PageTitle {
    font-size: @PT_TITLE@pt;
    font-weight: 600;
}
QLabel.Muted, QLabel.KpiTitle, QLabel.KpiSub {
    color: @MUTED@;
    font-size: @PT_SMALL@pt;
}
QLabel.KpiValue {
    font-size: @PT_TITLE@pt;
    font-weight: 600;
}
QTabWidget::pane {
    border: none;
    background: transparent;
    margin-top: 6px;
}
QTabBar::tab {
    background-color: @TAB_IDLE@;
    color: @MUTED@;
    border: 1px solid @BORDER@;
    border-top-left-radius: @RADIUS@;
    border-top-right-radius: @RADIUS@;
    padding: 6px 14px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: @PANEL@;
    color: @TEXT@;
    border-top: 3px solid @ACTION@;
}
QTabBar::tab:hover:!selected {
    background-color: @HOVER@;
    color: @TEXT@;
}
QTabBar::tab:focus {
    border: 2px solid @FOCUS@;
}
QPushButton {
    background-color: @PANEL@;
    color: @TEXT@;
    border: 1px solid @CONTROL_EDGE@;
    border-radius: @RADIUS@;
    padding: 4px 11px;
}
QPushButton:hover {
    background-color: @HOVER@;
    border-color: @ACTION@;
}
QPushButton:pressed {
    background-color: @PRESSED@;
}
QPushButton:focus {
    border: 2px solid @FOCUS@;
    padding: 3px 10px;
}
QPushButton#AccentBtn {
    color: @ACTION_DARK@;
    border-color: @ACTION@;
}
QFrame#ViewTabs {
    background-color: transparent;
    border: none;
    border-bottom: 1px solid @BORDER@;
}
QRadioButton#ViewTab {
    spacing: 0;
    background-color: transparent;
    color: @TEXT@;
    border: 2px solid transparent;
    border-bottom: 3px solid transparent;
    border-radius: 0;
    padding: 4px 8px;
    font-weight: 600;
}
QRadioButton#ViewTab::indicator {
    width: 0;
    height: 0;
}
QRadioButton#ViewTab:hover {
    background-color: @HOVER@;
}
QRadioButton#ViewTab:checked {
    color: @ACTION_DARK@;
    border-bottom-color: @ACTION@;
}
QRadioButton#ViewTab:focus {
    border-color: @FOCUS@;
}
QRadioButton#ViewTab:disabled {
    color: @DISABLED_TEXT@;
}
QLabel#OriginBadge {
    background-color: @HEADING@;
    color: @MUTED@;
    border-radius: @RADIUS@;
    padding: 2px 8px;
    font-size: @PT_SMALL@pt;
    font-weight: 600;
}
QToolButton#SideToggle {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 0;
}
QToolButton#SideToggle:hover {
    background-color: @SELECTED@;
    border-color: @ACTION@;
}
QToolButton#SideToggle:focus {
    border: 2px solid @FOCUS@;
}
QTextEdit#txt_log {
    background-color: @LOG@;
    color: @LOG_TEXT@;
    border: 1px solid @LOG@;
    border-radius: @RADIUS@;
    padding: 10px 14px;
    font-family: "Cascadia Mono", Consolas, monospace;
    font-size: 9.5pt;
    selection-background-color: @ACTION@;
    selection-color: @ACTION_TEXT@;
}
QLabel#lbl_estimate[estado="aviso"] {
    color: @CRITICAL@;
    font-weight: 600;
}
QPushButton#PrimaryBtn {
    background-color: @ACTION@;
    color: @ACTION_TEXT@;
    border-color: @ACTION@;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: @ACTION_DARK@;
    border-color: @ACTION_DARK@;
}
QPushButton#PrimaryBtn:focus {
    border: 2px solid @FOCUS_ACTION@;
}
QPushButton#PrimaryBtn:hover:focus {
    background-color: @ACTION@;
}
QPushButton:checked {
    background-color: @SELECTED@;
    color: @SELECTED_TEXT@;
    border-color: @ACTION@;
}
QPushButton#DangerBtn {
    color: @CRITICAL@;
    border-color: @CRITICAL_EDGE@;
}
QPushButton#DangerBtn:hover {
    background-color: @CRITICAL_SOFT@;
    border-color: @CRITICAL@;
}
QPushButton#HelpBtn {
    background-color: transparent;
    color: @SHELL_IDLE@;
    border-color: transparent;
}
QPushButton#HelpBtn:hover {
    background-color: @SHELL_HOVER@;
    color: @SHELL_TEXT@;
}
QPushButton#HelpBtn:focus {
    border-color: @FOCUS_DARK@;
    color: @SHELL_TEXT@;
}
QPushButton:disabled, QPushButton#AccentBtn:disabled, QPushButton#PrimaryBtn:disabled, QPushButton#DangerBtn:disabled {
    font-weight: 400;
    background-color: @DISABLED@;
    color: @DISABLED_TEXT@;
    border-color: @BORDER@;
}
QPushButton#HelpBtn:disabled {
    background-color: transparent;
    color: @SHELL_DISABLED@;
    border-color: @SHELL_HOVER@;
}
QLineEdit, QComboBox {
    background-color: @PANEL@;
    color: @TEXT@;
    border: 1px solid @CONTROL_EDGE@;
    border-radius: @RADIUS@;
    padding: 3px 8px;
    min-height: 22px;
    selection-background-color: @ACTION@;
    selection-color: @PANEL@;
}
QLineEdit:focus, QComboBox:focus {
    border: 2px solid @FOCUS@;
    padding: 2px 7px;
}
QLineEdit:disabled, QComboBox:disabled {
    background-color: @DISABLED@;
    color: @DISABLED_TEXT@;
    border-color: @BORDER@;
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
    background-color: @PANEL@;
    color: @TEXT@;
    border: 1px solid @CONTROL_EDGE@;
    selection-background-color: @SELECTED@;
    selection-color: @SELECTED_TEXT@;
    outline: 0;
}
QComboBox QAbstractItemView::item {
    background-color: @PANEL@;
    min-height: 24px;
    padding: 2px 8px;
}
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {
    background-color: @SELECTED@;
    color: @TEXT@;
}
QPushButton#HelpBtn::menu-indicator {
    image: none;
    width: 0;
}
QPushButton::menu-indicator {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    right: 6px;
}
QPushButton#MenuBtn {
    padding-right: 26px;
}
QMenu {
    background: @PANEL@;
    border: 1px solid @BORDER@;
    padding: 4px;
}
QMenu::item {
    padding: 6px 18px;
}
QMenu::item:selected {
    background: @SELECTED@;
    color: @TEXT@;
}
QMenu::item:disabled {
    color: @DISABLED_TEXT@;
}
QMenu::separator {
    height: 1px;
    background: @BORDER@;
    margin: 4px 8px;
}
QCheckBox {
    spacing: 7px;
}
QCheckBox:focus {
    color: @FOCUS@;
    text-decoration: underline;
}
QCheckBox::indicator:focus {
    border: 2px solid @FOCUS_ACTION@;
    width: 12px;
    height: 12px;
}
QCheckBox:disabled {
    color: @DISABLED_TEXT@;
}
QCheckBox::indicator, QTableWidget::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid @CONTROL_EDGE@;
    border-radius: 3px;
    background-color: @PANEL@;
}
QCheckBox::indicator:checked, QTableWidget::indicator:checked {
    background-color: @ACTION@;
    border-color: @ACTION@;
    image: url("@TILDE@");
}
QCheckBox::indicator:disabled, QTableWidget::indicator:disabled {
    background-color: @DISABLED@;
    border-color: @BORDER@;
}
QCheckBox::indicator:checked:disabled, QTableWidget::indicator:checked:disabled {
    background-color: @DISABLED_TEXT@;
    border-color: @DISABLED_TEXT@;
}
QTableWidget {
    background-color: @PANEL@;
    alternate-background-color: @PANEL@;
    border: 1px solid @BORDER@;
    gridline-color: @BORDER@;
    selection-background-color: @SELECTED@;
    selection-color: @SELECTED_TEXT@;
}
QTableWidget:focus {
    border-color: @FOCUS@;
}
QTableWidget::item {
    padding: 1px 3px;
}
QTableWidget::item:selected {
    background-color: @SELECTED@;
    color: @SELECTED_TEXT@;
    border-top: 1px solid @SELECTED_EDGE@;
    border-bottom: 1px solid @SELECTED_EDGE@;
}
QHeaderView {
    background-color: @HEADING@;
}
QTableCornerButton::section {
    background-color: @HEADING@;
    border: none;
}
QHeaderView::section {
    background-color: @HEADING@;
    color: @HEADING_TEXT@;
    font-weight: 600;
    border: none;
    border-right: 1px solid @BORDER@;
    border-bottom: 1px solid @BORDER@;
    padding: 4px 6px;
}
QHeaderView::section:vertical {
    color: @MUTED@;
    font-weight: 400;
    border-bottom: 1px solid @BORDER@;
    padding: 1px 6px;
}
QProgressBar {
    background-color: @TAB_IDLE@;
    color: @TEXT@;
    border: none;
    text-align: center;
    border-radius: @RADIUS@;
    font-size: @PT_SMALL@pt;
}
QProgressBar::chunk {
    border-radius: @RADIUS@;
    background-color: @PROGRESS@;
}
QLabel#StageMsg {
    font-weight: 600;
}
QLabel#StageMsg[estado="error"] {
    color: @CRITICAL@;
}
QProgressBar[estado="error"]::chunk {
    background-color: @PROGRESS_ERROR@;
}
QProgressBar[estado="aviso"]::chunk {
    background-color: @PROGRESS_WARNING@;
}
QLabel#HeaderVersion {
    font-size: @PT_SMALL@pt;
}
QLabel#FieldError {
    color: @CRITICAL@;
    background-color: transparent;
}
QTableWidget QLineEdit {
    border-radius: 0;
    padding: 0 4px;
}
QLineEdit[invalido="true"] {
    border: 2px solid @CRITICAL@;
    padding: 2px 7px;
}
QTreeWidget, QPlainTextEdit#SqlEditor, QPlainTextEdit#SqlView {
    background-color: @PANEL@;
    color: @TEXT@;
    border: 1px solid @BORDER@;
    border-radius: @RADIUS@;
    selection-background-color: @SELECTED@;
    selection-color: @SELECTED_TEXT@;
}
QPlainTextEdit#SqlEditor, QPlainTextEdit#SqlView {
    background-color: @SQL@;
    color: @SQL_TEXT@;
    border-color: @CONTROL_EDGE@;
}
QTreeWidget::item {
    padding: 2px;
}
QTreeWidget::item:selected {
    background-color: @SELECTED@;
    color: @SELECTED_TEXT@;
    border-top: 1px solid @SELECTED_EDGE@;
    border-bottom: 1px solid @SELECTED_EDGE@;
}
QPlainTextEdit#SqlEditor, QPlainTextEdit#SqlView {
    font-family: "Cascadia Mono", Consolas, monospace;
    font-size: @PT_EDITOR@pt;
    padding: 6px;
}
QTreeWidget:focus, QPlainTextEdit#SqlEditor:focus, QPlainTextEdit#SqlView:focus {
    border-color: @FOCUS@;
}
QLabel#lbl_query_status[estado="ok"] {
    color: @ACTION@;
    font-weight: 600;
}
QLabel#lbl_query_hint, QLabel#lbl_query_status[estado="aviso"] {
    color: @CAUTION@;
}
QLabel#lbl_query_status[estado="error"] {
    color: @CRITICAL@;
}
QScrollArea#BodyScroll {
    border: none;
}
QScrollArea#FilterScroll {
    background-color: @PANEL@;
}
QStackedWidget#FieldsStack, QWidget#FilterPanel, QWidget#FilterCombine {
    background-color: transparent;
}
QScrollArea#FilterScroll {
    border: 1px solid @BORDER@;
}
QLabel#lbl_filter_status[estado="ok"] {
    color: @ACTION@;
    font-weight: 600;
}
QLabel#lbl_filter_status[estado="aviso"] {
    color: @CAUTION@;
}
QLabel#lbl_filter_status[estado="error"] {
    color: @CRITICAL@;
}
QPushButton#SegmentBtn {
    background-color: @PANEL@;
    color: @TEXT@;
    border: 1px solid @CONTROL_EDGE@;
    border-radius: 0;
    padding: 4px 8px;
    font-weight: 400;
}
QPushButton#SegmentBtn[lugar="primero"] {
    border-top-left-radius: @RADIUS@;
    border-bottom-left-radius: @RADIUS@;
}
QPushButton#SegmentBtn[lugar="medio"] {
    border-left: none;
}
QPushButton#SegmentBtn[lugar="ultimo"] {
    border-left: none;
    border-top-right-radius: @RADIUS@;
    border-bottom-right-radius: @RADIUS@;
}
QPushButton#SegmentBtn:hover {
    background-color: @HOVER@;
}
QPushButton#SegmentBtn:checked {
    background-color: @SELECTED@;
    color: @SELECTED_TEXT@;
    font-weight: 600;
}
QPushButton#SegmentBtn:focus {
    border: 2px solid @FOCUS@;
    padding: 3px 7px;
}
QPushButton#SegmentBtn:disabled {
    color: @DISABLED_TEXT@;
}
QFrame#StepCard {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
    border-radius: @RADIUS@;
}
QFrame#StepCard QLabel, QPushButton#OptionCard QLabel {
    background-color: transparent;
}
QLabel#StepTitle {
    font-weight: 600;
}
QFrame#StepCard QLabel#StepNumber {
    min-width: 20px;
    max-width: 20px;
    min-height: 20px;
    max-height: 20px;
    background-color: @POSITIVE@;
    color: @POSITIVE_TEXT@;
    border-radius: 5px;
    font-size: @PT_SMALL@pt;
    font-weight: 600;
}
QToolButton#StepRemove {
    background-color: transparent;
    color: @MUTED@;
    border: 1px solid transparent;
    border-radius: @RADIUS@;
    padding: 1px 5px;
}
QToolButton#StepEdit {
    background-color: transparent;
    color: @ACTION@;
    border: 1px solid transparent;
    border-radius: @RADIUS@;
    padding: 1px 5px;
}
QToolButton#StepEdit:hover {
    background-color: @SELECTED@;
}
QToolButton#StepEdit:focus {
    border-color: @FOCUS@;
}
QToolButton#StepRemove:hover {
    background-color: @CRITICAL_SOFT@;
    color: @CRITICAL@;
}
QToolButton#StepRemove:focus {
    border-color: @FOCUS@;
}
QPushButton#OptionCard {
    background-color: @PANEL@;
    border: 1px solid @CONTROL_EDGE@;
    border-radius: @RADIUS@;
    padding: 0;
    text-align: left;
}
QPushButton#OptionCard:hover {
    background-color: @HOVER@;
}
QPushButton#OptionCard:checked {
    background-color: @SELECTED@;
    border: 2px solid @ACTION@;
}
QPushButton#OptionCard:focus {
    border: 2px solid @FOCUS@;
}
QLabel#WarnBox {
    background-color: @CAUTION_SOFT@;
    color: @CAUTION@;
    border-radius: @RADIUS@;
    padding: 6px 10px;
}
QLabel#TypePill {
    border-radius: 5px;
    padding: 1px 6px;
    font-size: @PT_SMALL@pt;
    font-weight: 600;
}
QLabel#TypePill[clase="texto"] {
    background-color: @TYPE_TEXTO_SOFT@;
    color: @TYPE_TEXTO@;
}
QLabel#TypePill[clase="numero"] {
    background-color: @TYPE_NUMERO_SOFT@;
    color: @TYPE_NUMERO@;
}
QLabel#TypePill[clase="logico"] {
    background-color: @TYPE_LOGICO_SOFT@;
    color: @TYPE_LOGICO@;
}
QLabel#TypePill[clase="fecha"] {
    background-color: @TYPE_FECHA_SOFT@;
    color: @TYPE_FECHA@;
}
QListWidget#ReviewList {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
}
QListWidget#ReviewList::item:selected {
    background-color: transparent;
}
QFrame#CalendarPopup {
    background-color: @PANEL@;
    border: 1px solid @CONTROL_EDGE@;
}
QPushButton#CalendarArrow {
    min-width: 26px;
    max-width: 26px;
    padding: 2px 0;
    font-size: @PT_TITLE@pt;
}
QCalendarWidget QAbstractItemView {
    background-color: @PANEL@;
    color: @TEXT@;
    selection-background-color: @ACTION@;
    selection-color: @ACTION_TEXT@;
    outline: none;
    border: none;
}
QCalendarWidget QAbstractItemView:disabled {
    color: @DISABLED_TEXT@;
}
QPushButton#IndicatorCard {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
    border-radius: @RADIUS_PANEL@;
    padding: 0;
}
QPushButton#IndicatorCard[fija="true"]:hover, QPushButton#IndicatorCard[fija="true"]:pressed {
    background-color: @PANEL@;
    border-color: @BORDER@;
}
QPushButton#IndicatorCard:hover:checked, QPushButton#IndicatorCard:checked {
    background-color: @SELECTED@;
    border-color: @SELECTED_EDGE@;
}
QPushButton#IndicatorCard:focus {
    border: 2px solid @FOCUS@;
}
QPushButton#FieldBar {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 0;
}
QPushButton#FieldBar:hover {
    background-color: @HOVER@;
}
QPushButton#FieldBar:checked {
    background-color: @SELECTED@;
    border-color: @SELECTED_EDGE@;
}
QPushButton#FieldBar:focus {
    border: 2px solid @FOCUS@;
}
QPushButton#IndicatorCard QLabel {
    background-color: transparent;
}
QLabel#IndicatorValue {
    font-size: @PT_TITLE@pt;
    font-weight: 600;
}
QLabel#IndicatorValue[tono="ok"], QLabel#FormulaState[tono="ok"] {
    color: @ACTION@;
}
QLabel#IndicatorValue[tono="error"], QLabel#FormulaState[tono="error"] {
    color: @CRITICAL@;
}
QLabel#IndicatorValue[tono="aviso"], QLabel#EditorProblem {
    color: @CAUTION@;
}
QLabel#IndicatorValue[tono="dato"] {
    color: @SQL_KEYWORD@;
}
QLabel#FormulaState, QLabel#ScopeValue[aplica="si"] {
    font-weight: 600;
}
QLabel#ScopeValue {
    color: @MUTED@;
}
QLabel#ScopeValue[aplica="si"] {
    color: @ACTION@;
}
QLabel#ExplainBox {
    background-color: @SELECTED@;
    color: @SELECTED_TEXT@;
    border-radius: @RADIUS@;
    padding: 6px 10px;
}
QWidget#ChartPage QLabel#EffectBox {
    background-color: @HEADING@;
    border-radius: @RADIUS@;
    padding: 6px 8px;
}
QWidget#ChartPage QLabel#EffectBox[estado="aviso"] {
    background-color: @CAUTION_SOFT@;
    color: @CAUTION@;
}
QFrame#TourBubble {
    background-color: @SELECTED@;
    border: 2px solid @ACTION@;
    border-radius: @RADIUS_PANEL@;
}
QFrame#TourBubble[tipo="atencion"] {
    background-color: @NOTICE@;
    border-color: @CAUTION@;
}
QFrame#TourBubble[tipo="cuidado"] {
    background-color: @CRITICAL_SOFT@;
    border-color: @CRITICAL@;
}
QFrame#TourBubble QLabel {
    background-color: transparent;
}
QLabel#TourKind {
    color: @ACTION@;
    font-weight: 600;
}
QFrame#TourBubble[tipo="atencion"] QLabel#TourKind {
    color: @NOTICE_TEXT@;
}
QFrame#TourBubble[tipo="cuidado"] QLabel#TourKind {
    color: @CRITICAL@;
}
QLabel#TourPlace {
    color: @MUTED@;
    font-size: @PT_SMALL@pt;
}
QLabel#TourTitle {
    font-size: @PT_GROUP@pt;
    font-weight: 600;
}
QFrame#CardLine {
    background-color: @BORDER@;
    border: none;
}
QSplitter#FilterPanel {
    background-color: transparent;
}
QScrollArea#ChartScroll {
    background-color: transparent;
    border: none;
}
QWidget#ChartPage {
    background-color: @PANEL@;
}
QWidget#ChartPage QLabel {
    background-color: transparent;
}
QWidget#ChartPage QLabel[estado="aviso"] {
    color: @CAUTION@;
}
QListWidget#FieldList {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
    outline: none;
}
QListWidget#FieldList:focus, QTextBrowser:focus {
    border: 1px solid @FOCUS@;
}
QListWidget#FieldList::item {
    padding: 4px;
    color: @TEXT@;
}
QListWidget#FieldList::item:selected {
    background-color: @SELECTED@;
    color: @SELECTED_TEXT@;
    border-left: 3px solid @ACTION@;
}
QLabel#ChartTitle {
    color: @ACTION_DARK@;
    font-size: @PT_TITLE@pt;
    font-weight: 600;
}
QLabel#EmptyMsg {
    color: @MUTED@;
    background-color: transparent;
    padding: 2px 4px;
}
QLabel#ResultMsg {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
    border-left: 4px solid @MUTED@;
    border-radius: @RADIUS@;
    padding: 7px 10px;
}
QLabel#lbl_sep_check {
    background-color: @PANEL@;
    border: 1px solid @BORDER@;
    border-left: 4px solid @MUTED@;
    border-radius: @RADIUS@;
    padding: 5px 9px;
}
QLabel#lbl_sep_check[estado="ok"] {
    border-left-color: @GRAPH@;
}
QLabel#lbl_sep_check[estado="aviso"] {
    border-left-color: @CAUTION@;
}
QLabel#ResultMsg[estado="error"] {
    border-left-color: @CRITICAL@;
}
QLabel#ResultMsg[estado="aviso"] {
    border-left-color: @CAUTION@;
}
QTextBrowser {
    background-color: @PANEL@;
    color: @TEXT@;
    border: 1px solid @BORDER@;
    border-radius: @RADIUS@;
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
    background-color: @CONTROL_EDGE@;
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
    background-color: @PANEL@;
    color: @TEXT@;
    border: 1px solid @CONTROL_EDGE@;
}
"""
