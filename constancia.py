"""Constancia de conversión: qué QVD se convirtió, cómo y con qué resultado.

Es un archivo JSON junto a la salida. También permite saber si un QVD cambió desde la última conversión, sin guardar
ese estado en otro lado: si se borra la constancia, el archivo se vuelve a convertir.

Hay una por salida: `VENTAS.parquet.constancia.json` y `VENTAS.csv.constancia.json`. Hasta la 1.5.0 había una sola por
nombre, `VENTAS.constancia.json`; se sigue leyendo si describe esa salida.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Optional

import escritores

SUFFIX = ".constancia.json"
_BLOCK = 8 * 1024 * 1024


def path_for(output: Path) -> Path:
    return output.with_name(output.name + SUFFIX)


def _old_path(output: Path, stem: str) -> Path:
    return output.with_name(stem + SUFFIX)


def find(output: Path, stem: str) -> Optional[Path]:
    """La constancia de esa salida, o None. Una anterior a la 1.6.0 vale solo si es de este mismo archivo."""
    if path_for(output).exists():
        return path_for(output)
    old = read(_old_path(output, stem))
    made = old.get("salida") if old is not None else None
    return _old_path(output, stem) if isinstance(made, dict) and made.get("archivo") == output.name else None


def sha256(path: Path, on_block: Callable[[float], None] = lambda _f: None) -> str:
    """Huella del archivo. `on_block` recibe el avance (0 a 1) y puede lanzar una excepción para cancelar."""
    digest = hashlib.sha256()
    total, done = max(1, path.stat().st_size), 0
    with path.open("rb") as fp:
        while block := fp.read(_BLOCK):
            digest.update(block)
            done += len(block)
            on_block(min(1.0, done / total))
    return digest.hexdigest()


def read(path: Path) -> Optional[dict[str, Any]]:
    """Contenido de la constancia, o None si no existe o no se puede interpretar."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_current(
    path: Optional[Path], source: Path, output: Path, request: dict[str, Any], levels: list[str], level: str,
    on_block: Callable[[float], None] = lambda _f: None,
) -> bool:
    """True si la salida existente ya es la que se obtendría: mismo QVD, mismo pedido y verificación suficiente.

    Tamaño y fecha descartan rápido lo que cambió, pero no alcanzan para decir que es igual: otro QVD con el mismo nombre
    puede coincidir. Por eso, al final, se comparan las huellas del QVD y de la salida, que obliga a leerlos enteros.
    `levels` ordena los niveles de verificación de menor a mayor; `on_block` es el de `sha256`.
    """
    data = read(path) if path is not None else None
    try:
        stat = source.stat()
        return (
            data is not None
            and data["origen"]["bytes"] == stat.st_size
            and data["origen"]["modificado_ns"] == stat.st_mtime_ns
            and data["salida"]["bytes"] == output.stat().st_size
            and data["salida"]["archivo"] == output.name
            # Se compara como quedó guardado: en JSON las tuplas son listas.
            and data["pedido"] == json.loads(json.dumps(request))
            and data["verificacion"]["estado"] != "FAIL"
            and levels.index(data["verificacion"]["nivel"]) >= levels.index(level)
            and data["origen"]["sha256"] == sha256(source, on_block)
            and data["salida"]["sha256"] == sha256(output, on_block)
        )
    except (KeyError, TypeError, ValueError, OSError):
        return False


def write(output: Path, stem: str, data: dict[str, Any]) -> Path:
    """Escribe la constancia entera o nada: una a medio escribir no puede reemplazar a la anterior."""
    path, old = path_for(output), find(output, stem)
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps({"constancia": 1, "generada": now, **data}, indent=2, ensure_ascii=False), encoding="utf-8")
        escritores.replace_file(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    if old is not None and old != path:
        try:
            old.unlink(missing_ok=True)  # la de una versión anterior, de esta misma salida: quedaría desactualizada
        except OSError:
            pass  # ya no se usa: la nueva tiene prioridad
    return path


def local_time(stat: os.stat_result) -> str:
    return datetime.datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
