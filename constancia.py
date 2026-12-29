"""Constancia de conversión: qué QVD se convirtió, cómo y con qué resultado.

Es un archivo JSON junto a la salida. También permite saber si un QVD cambió desde la última conversión, sin guardar
ese estado en otro lado: si se borra la constancia, el archivo se vuelve a convertir.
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


def path_for(output_dir: Path, stem: str) -> Path:
    return output_dir / f"{stem}{SUFFIX}"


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


def is_current(path: Path, source: os.stat_result, output: Path, request: dict[str, Any], levels: list[str], level: str) -> bool:
    """True si la salida existente ya es la que se obtendría: mismo QVD, mismo pedido y verificación suficiente.

    Compara tamaño y fecha del QVD, y tamaño de la salida. `levels` ordena los niveles de verificación de menor a mayor.
    """
    data = read(path)
    try:
        return (
            data is not None
            and data["origen"]["bytes"] == source.st_size
            and data["origen"]["modificado_ns"] == source.st_mtime_ns
            and data["salida"]["bytes"] == output.stat().st_size
            and data["salida"]["archivo"] == output.name
            # Se compara como quedó guardado: en JSON las tuplas son listas.
            and data["pedido"] == json.loads(json.dumps(request))
            and data["verificacion"]["estado"] != "FAIL"
            and levels.index(data["verificacion"]["nivel"]) >= levels.index(level)
        )
    except (KeyError, TypeError, ValueError, OSError):
        return False


def write(path: Path, data: dict[str, Any]) -> None:
    """Escribe la constancia entera o nada: una a medio escribir no puede reemplazar a la anterior."""
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps({"constancia": 1, "generada": now, **data}, indent=2, ensure_ascii=False), encoding="utf-8")
        escritores.replace_file(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def local_time(stat: os.stat_result) -> str:
    return datetime.datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
