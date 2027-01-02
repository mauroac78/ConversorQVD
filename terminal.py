"""Lo que la línea de comandos hace solo cuando hay alguien mirando: mostrar el avance y detenerse con Ctrl+C.

El avance es un renglón que se reescribe. Si la salida va a un archivo, a otro programa o al registro de una tarea
programada, no se muestra.
"""

from __future__ import annotations

import shutil
import signal
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

CANCELLED_CODE = 130  # el que usan los programas de consola al detenerse con Ctrl+C
QUIET_SECONDS = 1.0  # un archivo que termina antes no muestra avance
REFRESH_SECONDS = 0.3

stop = threading.Event()  # se pidió detener


def check() -> None:
    """Corta si se pidió detener y quien recibió el pedido no pudo avisarlo."""
    if stop.is_set():
        raise KeyboardInterrupt


@contextmanager
def ctrl_c() -> Iterator[None]:
    """El primer Ctrl+C corta; los siguientes no interrumpen la limpieza de los temporales."""
    stop.clear()

    def pressed(_signum: int, _frame: Any) -> None:
        if not stop.is_set():
            stop.set()
            raise KeyboardInterrupt

    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGINT, pressed)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def ignore_ctrl_c() -> None:
    """Para los procesos auxiliares: Windows les manda el Ctrl+C también a ellos, y quien los detiene es el principal."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def duration(seconds: float) -> str:
    seconds = max(1, round(seconds))
    if seconds < 90:
        return f"{seconds} s"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 90 else f"{minutes // 60} h {minutes % 60} min"


class Live:
    """El renglón de avance."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._width = 0  # lo que hay escrito en el renglón
        self._shown = 0.0
        self._file: tuple[str, float] = ("", 0.0)
        self._stage: tuple[Any, float, int] = (None, 0.0, 0)

    def clear(self) -> None:
        if self._width:
            self._stream.write("\r" + " " * self._width + "\r")
            self._width = 0

    def show(self, text: str) -> None:
        room = max(20, shutil.get_terminal_size().columns - 1)
        text = text if len(text) <= room else text[: room - 1] + "…"
        self._stream.write("\r" + text.ljust(self._width))
        self._stream.flush()
        self._width = len(text)
        self._shown = time.monotonic()

    def text(self, text: str) -> None:
        """Avance de una consulta o de una base."""
        if time.monotonic() - self._shown >= REFRESH_SECONDS:
            self.show(text)

    def event(self, info: dict[str, Any]) -> None:
        """Avance del motor. Con la cantidad de filas, calcula cuánto falta para terminar esa etapa."""
        now = time.monotonic()
        if info["file"] != self._file[0] or info["stage"] in ("done", "cancelled"):
            self._file = (info["file"], now)
            self._stage = (None, now, 0)
        done, total = info.get("rows_done"), info.get("total_rows")
        if info["stage"] != self._stage[0]:
            self._stage = (info["stage"], now, done or 0)
        elif done is not None and now - self._shown < REFRESH_SECONDS:
            return
        if now - self._file[1] < QUIET_SECONDS or info["stage"] in ("done", "cancelled"):
            return
        text = info["message"]
        if done and total:
            _stage, since, first = self._stage
            text += f" · {done * 100 // total} %"
            if first < done < total and now - since >= 2:
                text += f" · faltan unos {duration((now - since) * (total - done) / (done - first))}"
        self.show(text)


class _Clearing:
    """Borra el renglón de avance antes de escribir cualquier otra cosa."""

    def __init__(self, stream: Any, line: Live) -> None:
        self._stream, self._line = stream, line

    def write(self, text: str) -> int:
        self._line.clear()
        return self._stream.write(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


_live: Optional[Live] = None


@contextmanager
def live() -> Iterator[None]:
    """Muestra el avance mientras dure, si la salida es una pantalla."""
    global _live
    out, err = sys.stdout, sys.stderr
    if out is None or not out.isatty():
        yield
        return
    _live = Live(out)
    sys.stdout, sys.stderr = _Clearing(out, _live), _Clearing(err, _live)
    try:
        yield
    finally:
        _live.clear()
        sys.stdout, sys.stderr, _live = out, err, None


def on_event() -> Optional[Callable[[dict[str, Any]], None]]:
    return _live.event if _live is not None else None


def on_text(text: str) -> None:
    if _live is not None:
        _live.text(text)
