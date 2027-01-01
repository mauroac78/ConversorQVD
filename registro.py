"""Registro de ejecución: las tareas de la sesión, con sus pasos, tiempos, avisos y errores.

No depende de Qt. La ventana crea tareas, avanza sus pasos y muestra `to_html()`; `to_text()` sirve para copiar.
"""

from __future__ import annotations

import datetime
import html
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Optional

PENDING, RUNNING, OK, WARN, ERROR, CANCELLED = "pendiente", "en curso", "ok", "aviso", "error", "cancelado"
MARKS = {PENDING: " ", RUNNING: "●", OK: "✓", WARN: "!", ERROR: "×", CANCELLED: "–"}

BACKGROUND, TEXT, DIM, GREEN, RED, AMBER, TRACK = (
    "#101512", "#E4EAE7", "#8A968F", "#5FC48D", "#FF7B72", "#E3B341", "#3A4741",
)
RULE_COLOR = "#5C6B63"
COLORS = {PENDING: DIM, RUNNING: GREEN, OK: GREEN, WARN: AMBER, ERROR: RED, CANCELLED: AMBER}

MAX_TASKS = 60
BAR_WIDTH = 40
LABEL_WIDTH = 37      # ancho común de los pasos, para que los tiempos queden en la misma columna
RULE = "─" * 92


def format_secs(secs: float) -> str:
    """Duración corta: 0,3 s · 42 s · 1 min 17 s · 2 h 05 min."""
    if secs < 0.05:
        return "menos de 0,1 s"
    if secs < 9.95:
        return f"{secs:.1f} s".replace(".", ",")
    total = int(round(secs))
    if total < 60:
        return f"{total} s"
    if total < 3600:
        return f"{total // 60} min {total % 60:02d} s"
    return f"{total // 3600} h {total % 3600 // 60:02d} min"


HIDDEN = "(oculto)"
_LISTED = re.compile(r"\b(valores|símbolos|rango)=\[.*\]")
_CLEANING = re.compile(r"(vacíos con|el resto) «.*»|(atípicos (?:vacíos|al límite)) \(entre [^()]*\)")
_DIFF = re.compile(r"^(\s*\[DIFF\] Fila \d+, col .*?': ).*")
_FILTER = re.compile(r"^(Filtro de [^:]+: ).*")
_ERROR_LINE = re.compile(r"^\[ERROR|^Detalle técnico|(Error|Exception|ArrowInvalid)\b.*:")
# Errores que pueden citar datos o la consulta: los de DuckDB, los de PyArrow y los que explica la aplicación.
_DATA_ERROR = re.compile(
    r"\b(?:QueryError|ArrowInvalid|UnicodeDecodeError|ValueError|OverflowError"
    r"|(?:Conversion|InvalidInput|OutOfRange|Binder|Parser|Syntax|Catalog|InvalidType|TypeMismatch|Constraint|Internal|Data)"
    r"(?:Exception|Error))\b|DuckDB no pudo resolver|Could not convert|\bwith value\b"
    r"|\b(?:Conversion|Invalid Input|Out of Range|Binder|Parser|Syntax|Catalog|Invalid Type|Type Mismatch|Mismatch Type|Constraint"
    r"|Internal|Data) Error:"
)
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"")
# Lo que sigue a «value» en los mensajes de DuckDB, con o sin comillas, hasta que sigue la oración.
_VALUE = re.compile(r"\bvalue\s+(?!(?:is|of|for|to|in|out|was|cannot|can't)\b).+?(?=\s+(?:can't|cannot|can not|could|is|to|because|for|in|as|with)\b|$)")
_WHEN = re.compile(r"(?<![\w.-])(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})(?:[T ]\d{1,2}:\d{2}[\d:.]*Z?)?")
_NUMBER = re.compile(r"(?<![\w.,-])-?\d[\d.,]*(?!\w)")
_SQL_LINE = re.compile(r"^(\s*LINE \d+: ).+")


def _hide_quoted(line: str) -> str:
    """Los mensajes citan entre «» el valor que no se pudo interpretar (un separador es un solo símbolo)."""
    return re.sub(r"(?<=El texto )«[^»]*»|«(?:[^»]{2,}|\w)»", HIDDEN, line)


def hide_values(text: str) -> str:
    """Quita de los mensajes del motor los valores de los datos; conserva archivos, campos, cantidades y tiempos."""
    out = []
    for line in text.split("\n"):
        line = _LISTED.sub(rf"\1={HIDDEN}", line)
        line = _CLEANING.sub(lambda m: f"{m[1] or m[2]} {HIDDEN}", line)
        line = _DIFF.sub(rf"\1{HIDDEN}", line)
        line = _FILTER.sub(rf"\1{HIDDEN}", line)
        if _ERROR_LINE.search(line):
            line = _hide_quoted(line)
        found = _DATA_ERROR.search(line)
        if found:  # lo que está antes dice de qué archivo es el error
            message = _hide_quoted(line[found.start() :])
            for pattern, new in ((_VALUE, f"value {HIDDEN}"), (_QUOTED, HIDDEN), (_WHEN, HIDDEN), (_NUMBER, HIDDEN)):
                message = pattern.sub(new, message)
            line = line[: found.start()] + message
        line = _SQL_LINE.sub(rf"\1{HIDDEN}", line)
        out.append(line)
    return "\n".join(out)


@dataclass
class Step:
    key: str
    label: str
    state: str = PENDING
    detail: str = ""
    secs: Optional[float] = None
    started: float = 0.0

    def elapsed(self) -> Optional[float]:
        if self.secs is None and self.state == RUNNING:
            return time.perf_counter() - self.started
        return self.secs


@dataclass
class Task:
    title: str
    subtitle: str = ""
    steps: list[Step] = field(default_factory=list)
    state: str = RUNNING
    when: datetime.datetime = field(default_factory=datetime.datetime.now)
    started: float = field(default_factory=time.perf_counter)
    secs: Optional[float] = None
    pct: Optional[float] = None
    notes: list[tuple[str, str]] = field(default_factory=list)   # (estado o DIM, texto)
    summary: str = ""
    without_values: dict[str, str] = field(default_factory=dict)  # nota con valores -> la misma, sin ellos
    batch: Optional[int] = None     # lote de conversión al que pertenece

    def step(self, key: str) -> Optional[Step]:
        return next((s for s in self.steps if s.key == key), None)

    def start_step(self, *keys: str, detail: Optional[str] = None) -> None:
        """Pone en curso los pasos `keys` y da por terminados los que estaban en curso."""
        now = time.perf_counter()
        for s in self.steps:
            if s.key in keys:
                if s.state == PENDING:
                    s.state, s.started = RUNNING, now
                if detail is not None:
                    s.detail = detail
            elif s.state == RUNNING:
                self.end_step(s.key)

    def end_step(self, key: str, state: str = OK, detail: str = "", secs: Optional[float] = None) -> None:
        s = self.step(key)
        if s is None:
            return
        if secs is not None:
            s.secs = secs
        elif s.secs is None and s.state == RUNNING:
            s.secs = time.perf_counter() - s.started
        s.state, s.detail = state, detail

    def note(self, text: str, state: str = WARN, without_values: Optional[str] = None) -> None:
        """Agrega una nota. `without_values` es la versión que se copia cuando se ocultan los valores."""
        if without_values is not None:
            self.without_values[text] = without_values
        if (state, text) not in self.notes:
            self.notes.append((state, text))

    def finish(self, state: str = OK, summary: str = "") -> None:
        for s in self.steps:
            if s.state == RUNNING:
                self.end_step(s.key, state if state in (ERROR, CANCELLED) else OK, s.detail if state == ERROR else "")
        if state in (OK, WARN):
            self.steps = [s for s in self.steps if s.state != PENDING]
        self.state, self.summary, self.pct = state, summary, None
        self.secs = time.perf_counter() - self.started


class Log:
    """Tareas de la sesión, en orden, y las líneas técnicas del motor."""

    def __init__(self) -> None:
        self.tasks: deque[Task] = deque(maxlen=MAX_TASKS)
        self.technical: deque[str] = deque(maxlen=5000)

    def begin(self, title: str, subtitle: str = "", steps: Iterable[tuple[str, str]] = ()) -> Task:
        task = Task(title, subtitle, [Step(k, label) for k, label in steps])
        self.tasks.append(task)
        self.technical.append(f"--- {task.when:%d/%m/%Y %H:%M:%S} · {title} {subtitle}".rstrip())
        return task

    def message(self, title: str, text: str, state: str = WARN) -> Task:
        """Un aviso o error suelto, sin pasos."""
        task = self.begin(title)
        task.note(text, state)
        task.finish(state)
        task.secs = None
        self.technical.append(text)
        return task

    def clear(self) -> None:
        """Borra lo terminado; lo que está en curso sigue."""
        running = [t for t in self.tasks if t.state == RUNNING]
        self.tasks.clear()
        self.tasks.extend(running)
        self.technical.clear()

    @property
    def running(self) -> bool:
        return any(t.state == RUNNING for t in self.tasks)

    # ---- presentación, de la tarea más reciente a la más vieja: cada línea es una lista de tramos (texto, color, negrita)

    def _lines(self, task: Task, hide: bool = False) -> list[list[tuple[str, str, bool]]]:
        lines = [[(task.title, GREEN, True), (f"  {task.when:%d/%m/%Y %H:%M:%S}", DIM, False)]]
        if task.subtitle:
            lines.append([(task.subtitle, TEXT, False)])
        width = max(LABEL_WIDTH, max((len(s.label) for s in task.steps), default=0) + 3)
        for s in task.steps:
            secs = s.elapsed()
            took = format_secs(secs) if secs is not None else ""
            line = [(f"{MARKS[s.state]} ", COLORS[s.state], True)]
            if s.state == ERROR:
                line.append((s.label.ljust(width), RED, True))
            else:
                line.append((s.label.ljust(width), DIM if s.state == PENDING else TEXT, s.state == RUNNING))
            line.append((took.ljust(16) if s.detail else took, DIM, False))
            if s.detail:
                line.append((s.detail, {ERROR: RED, WARN: AMBER}.get(s.state, TEXT if s.state == RUNNING else DIM), False))
            lines.append(line)
        if task.state == RUNNING and task.pct is not None:
            full = int(round(BAR_WIDTH * max(0.0, min(1.0, task.pct))))
            lines.append([("▄" * full, GREEN, False), ("▄" * (BAR_WIDTH - full), TRACK, False),
                          (f"  {int(task.pct * 100)} %", TEXT, False)])
            spent = time.perf_counter() - task.started
            text = f"Van {format_secs(spent)}"
            if 0.03 <= task.pct < 1 and spent >= 2:
                text = f"Quedan unos {format_secs(spent * (1 - task.pct) / task.pct)} · van {format_secs(spent)}"
            lines.append([(text, TEXT, False)])
        for state, text in task.notes:
            if hide:
                text = task.without_values.get(text) or hide_values(_hide_quoted(text) if state == ERROR else text)
            mark = f"{MARKS[state]} " if state in MARKS else "  "
            color = COLORS.get(state, DIM)
            lines.extend([(mark if i == 0 else "  ", color, True), (part, color, False)]
                         for i, part in enumerate(text.splitlines() or [""]))
        if task.state != RUNNING and (task.summary or (task.steps and task.secs is not None)):
            total = f"Tiempo total: {format_secs(task.secs)}" if task.secs is not None and task.steps else ""
            text = " · ".join(p for p in (task.summary, total) if p)
            lines.append([(text, COLORS[task.state] if task.state != OK else TEXT, task.state == ERROR)])
        return lines

    def _all_lines(self, hide: bool = False) -> list[list[tuple[str, str, bool]]]:
        """Todas las tareas. Una línea separa cada corrida: la conversión y lo que se hizo para prepararla."""
        out: list[list[tuple[str, str, bool]]] = []
        batch = None
        for i, task in enumerate(reversed(self.tasks)):
            if i:
                out.append([])
                if task.batch is not None and task.batch != batch:
                    out.extend([[(RULE, RULE_COLOR, False)], []])
            batch = task.batch if task.batch is not None else batch
            out.extend(self._lines(task, hide))
        return out

    def to_text(self, hide: bool = False) -> str:
        return "\n".join("".join(t for t, _c, _b in line).rstrip() for line in self._all_lines(hide))

    def to_html(self) -> str:
        def span(text: str, color: str, bold: bool) -> str:
            weight = "font-weight:600;" if bold else ""
            return f'<span style="color:{color};{weight}">{html.escape(text)}</span>'

        rows = ["".join(span(*part) for part in line) for line in self._all_lines()]
        if not rows:
            rows = [span("Todavía no se ejecutó ninguna tarea.", DIM, False)]
        return f'<div style="white-space:pre-wrap;">{"<br>".join(rows)}</div>'

    def technical_text(self, hide: bool = False) -> str:
        text = "\n".join(self.technical)
        return hide_values(text) if hide else text
