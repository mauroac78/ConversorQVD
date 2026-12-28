"""ConversorQVD-consola.exe: la línea de comandos del portable, para usar sin Python o desde una tarea programada."""

import io
import multiprocessing
import sys

import conversor_qvd

if __name__ == "__main__":
    multiprocessing.freeze_support()
    for stream in (sys.stdout, sys.stderr):
        # Si la salida va a un archivo o a otro programa, siempre en UTF-8: con la página de códigos se perderían tildes.
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(conversor_qvd.main())
