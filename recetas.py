"""Recetas: la configuración de una conversión, guardada en un archivo para repetirla igual.

Una receta es un JSON con las opciones de salida y, por cada QVD, los campos, el filtro, la limpieza de HTML y los
cambios de nombre. El nombre de un QVD puede llevar comodines, como `VENTAS_*.qvd`.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Optional

import calidad
import conversor_qvd as cqvd
import escritores
import filas
import filtros
import limpieza

SUFFIX = ".receta.json"
VERSION = 1
DUAL_MODES = cqvd.DUAL_MODES


class RecipeError(cqvd.SelectionError):
    """Receta que no se puede leer o no sirve para un archivo. El mensaje ya está escrito para la persona."""


@dataclass
class FileRecipe:
    """Qué hacer con un QVD."""

    name: str  # nombre del QVD; admite comodines
    path: str = ""  # de dónde se leyó al guardar: un QVD o, con comodines, una carpeta
    fields: list[str] = field(default_factory=list)  # campos que tenía al guardar
    export: Optional[list[str]] = None  # None: todos
    clean: list[str] = field(default_factory=list)  # campos que se limpian
    row_filter: Optional[filtros.RowFilter] = None
    renames: dict[str, str] = field(default_factory=dict)
    duals: dict[str, str] = field(default_factory=dict)
    rules: list[calidad.Rule] = field(default_factory=list)  # se comprueban aparte; las que llevan `action` también quitan o marcan filas
    clean_ops: dict[str, tuple[str, ...]] = field(default_factory=dict)  # los de `clean` que no son solo quitar HTML

    @property
    def is_partial(self) -> bool:
        return self.export is not None or self.row_filter is not None and self.row_filter.rows_only is not None

    def missing_fields(self, names: Iterable[str]) -> list[str]:
        """Campos que la receta necesita y el archivo no tiene. Si exporta todos, necesita todos los que había."""
        needed = [*(self.fields if self.export is None else self.export), *self.clean, *self.renames, *self.duals]
        if self.row_filter is not None:
            needed += self.row_filter.fields(())
        have = set(names)
        return [n for n in dict.fromkeys(needed) if n not in have]

    def new_fields(self, names: Iterable[str]) -> list[str]:
        return [n for n in names if n not in self.fields] if self.fields else []

    def check(self, header: cqvd.QvdHeader) -> None:
        missing = self.missing_fields(fh.name for fh in header.fields)
        if missing:
            raise RecipeError(
                f"Al archivo le {'falta el campo' if len(missing) == 1 else 'faltan los campos'} {', '.join(missing)}, "
                "que la receta necesita. No se convirtió."
            )

    def engine_options(self) -> dict[str, Any]:
        """Argumentos para `process_qvd_file`."""
        return {
            "export_cols": self.export,
            "clean_html_cols": {c: self.clean_ops.get(c, limpieza.HTML) for c in self.clean},
            "row_filter": self.row_filter,
            "renames": dict(self.renames),
            "dual_modes": dict(self.duals),
        }


@dataclass
class Recipe:
    name: str
    files: list[FileRecipe] = field(default_factory=list)
    output_dir: str = ""  # vacío: junto a cada QVD
    output_format: str = "parquet"
    compression: str = "zstd"
    csv_sep: str = ";"
    csv_compression: str = "none"
    csv_quoting: str = "needed"
    csv_extras: tuple[str, ...] = ()  # de escritores.CSV_EXTRAS
    verify: bool = True
    verify_full: bool = False
    profile: bool = True
    only_changed: bool = False
    receipt: bool = False
    include_values: bool = False  # valores de los datos en el registro, el reporte y la constancia
    database: str = ""  # nombre de la base, si el formato es DuckDB

    def match(self, qvd: Path) -> Optional[FileRecipe]:
        """Parte de la receta para un QVD: primero por su ruta, después por nombre y al final por comodín."""
        full, name = os.path.normcase(os.path.abspath(qvd)), qvd.name.lower()
        same_name = [f for f in self.files if f.name.lower() == name]
        for f in same_name:
            if f.path and os.path.normcase(os.path.abspath(f.path)) == full:
                return f
        if same_name:
            return same_name[0]
        return next((f for f in self.files if fnmatch.fnmatchcase(name, f.name.lower())), None)

    def sources(self) -> tuple[list[Path], list[str]]:
        """QVD que indica la receta y, aparte, lo que no se encontró."""
        found: dict[str, Path] = {}
        missing: list[str] = []
        for f in self.files:
            if not f.path:
                raise RecipeError(f"La receta no dice dónde está {f.name}: indicá la carpeta o el archivo.")
            base = Path(f.path)
            if base.is_dir():
                hits = [p for p in cqvd.resolve_inputs([f.path]) if fnmatch.fnmatchcase(p.name.lower(), f.name.lower())]
            else:
                hits = [base] if base.is_file() else []
            if not hits:
                missing.append(str(base / f.name) if base.is_dir() else f.path)
            for p in hits:
                found.setdefault(os.path.normcase(os.path.abspath(p)), p)
        return list(found.values()), missing


# ============================================================================
# Lectura y escritura
# ============================================================================


def to_dict(recipe: Recipe) -> dict[str, Any]:
    files = []
    keys = {es: en for es, en in _OUTPUT_KEYS.items() if en not in _OPTIONAL or getattr(recipe, en)}
    for f in recipe.files:
        item: dict[str, Any] = {"archivo": f.name, "ruta": f.path, "campos": f.fields}
        item["exportar"] = "todos" if f.export is None else f.export
        only_html = [c for c in f.clean if c not in f.clean_ops]
        if only_html:
            item["limpiar_html"] = only_html
        if len(only_html) < len(f.clean):
            item["limpieza"] = {c: [_op_to_json(op) for op in f.clean_ops[c]] for c in f.clean if c in f.clean_ops}
        if f.row_filter is not None and f.row_filter.drop is not None and (drop := replace(f.row_filter.drop, checks=()).active) is not None:
            item["quitar_filas"] = _drop_to_dict(drop)  # lo que hacen las reglas va en cada una, en «calidad»
        if f.row_filter is not None and f.row_filter.conditions:
            item["filtro"] = {
                "condiciones": [
                    {"campo": c.field, "operador": c.op, "valor": c.value, "valor2": c.value2, "exacta": c.exact}
                    for c in f.row_filter.conditions
                ],
                "combinar": f.row_filter.mode,
                "formula": f.row_filter.formula,
            }
        if f.renames:
            item["renombrar"] = f.renames
        if f.duals:
            item["numero_o_texto"] = f.duals
        if f.rules:
            item["calidad"] = [calidad.to_dict(r) for r in f.rules]
        files.append(item)
    out = {k: v for k, v in asdict(recipe).items() if k not in ("name", "files")}
    return {
        "receta": recipe.name, "version": VERSION, "salida": {es: out[en] for es, en in keys.items()},
        "archivos": files,
    }


def _op_to_json(op: str) -> Any:
    """Una limpieza. La tabla de reemplazos va como datos, para que se pueda leer y corregir."""
    if not op.startswith("reemplazar="):
        return op
    table, rest = limpieza.replacements(op)
    return {"reemplazar": table} if rest is None else {"reemplazar": table, "resto": rest}


def _op_from_json(data: Any, where: str) -> str:
    if isinstance(data, str):
        return data
    if not isinstance(data, dict) or not isinstance(data.get("reemplazar"), dict):
        raise RecipeError(f"«limpieza» tiene que indicar una lista de limpiezas para {where}.")
    _reject_unknown(data, ("reemplazar", "resto"), f"la limpieza de {where}")
    return limpieza.replacing({str(k): v for k, v in data["reemplazar"].items()}, data.get("resto"))


def _drop_to_dict(drop: filas.RowDrop) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if drop.duplicates or drop.mark_duplicates:
        out["repetidas"] = {"campos": list(drop.keys) or "todos", "queda": drop.keep, **({"segun": drop.by} if drop.by else {})}
    if drop.drop_outliers or drop.mark_outliers:
        out["atipicos"] = list(drop.outliers)
    only_mark = [name for name, on in (("repetidas", drop.mark_duplicates), ("atipicos", drop.mark_outliers)) if on]
    if only_mark:  # en vez de quitarlas, se agrega una columna
        out["marcar"] = only_mark
    out["valores_limpios"] = bool(drop.clean)
    return out


def _drop_from_dict(data: Any, where: str, clean: limpieza.Specs) -> filas.RowDrop:
    _reject_unknown(data, ("repetidas", "atipicos", "marcar", "valores_limpios"), f"«quitar_filas» de {where}")
    repeated = _typed(data, "repetidas", dict, {})
    _reject_unknown(repeated, ("campos", "queda", "segun"), f"«repetidas» de {where}")
    keys = () if repeated.get("campos", "todos") == "todos" else tuple(_names(repeated, "campos"))
    outliers = tuple(_names(data, "atipicos"))
    only_mark = _names(data, "marcar")
    if wrong := [n for n in only_mark if n not in ("repetidas", "atipicos") or not data.get(n)]:
        raise RecipeError(f"«marcar» de {where} no reconoce {', '.join(wrong)}: puede llevar «repetidas» y «atipicos», si también están.")
    drop = filas.RowDrop(
        bool(repeated) and "repetidas" not in only_mark, keys, _typed(repeated, "queda", str, filas.FIRST), _typed(repeated, "segun", str, ""), bool(outliers) and "atipicos" not in only_mark, outliers,
        tuple(clean.items()) if _typed(data, "valores_limpios", bool, False) else (),
        mark_duplicates="repetidas" in only_mark, mark_outliers="atipicos" in only_mark,
    )
    wrong = filas.problem(drop, drop.fields(()))
    if wrong or drop.active is None or repeated and repeated.get("campos") == []:
        raise RecipeError(wrong or f"«quitar_filas» de {where} está incompleto.")
    return drop.active


_OUTPUT_KEYS = {
    "carpeta": "output_dir", "formato": "output_format", "compresion_parquet": "compression", "separador": "csv_sep",
    "compresion_csv": "csv_compression", "comillas": "csv_quoting", "verificar": "verify",
    "verificar_todas_las_filas": "verify_full", "perfilar": "profile", "solo_si_cambio": "only_changed",
    "constancia": "receipt", "base": "database", "opciones_csv": "csv_extras", "incluir_valores": "include_values",
}
_OPTIONAL = ("database", "csv_extras", "include_values")  # se escriben solo si se usan: las versiones anteriores no las conocen
_CHOICES = {
    "formato": (*cqvd.VALID_FORMATS, cqvd.DATABASE), "compresion_parquet": cqvd.VALID_COMPRESSIONS,
    "compresion_csv": cqvd.VALID_CSV_COMPRESSIONS, "comillas": cqvd.VALID_CSV_QUOTING,
}


def _typed(data: dict[str, Any], key: str, kind: type, default: Any) -> Any:
    value = data.get(key, default)
    if not isinstance(value, kind):
        raise RecipeError(f"El dato «{key}» no tiene el formato esperado.")
    return value


def _reject_unknown(data: dict[str, Any], known: Iterable[str], where: str) -> None:
    # Un dato mal escrito a mano no puede ignorarse: cambiaría qué se exporta sin aviso.
    unknown = [k for k in data if k not in set(known)]
    if unknown:
        raise RecipeError(f"No se reconoce {', '.join(f'«{k}»' for k in unknown)} en {where}.")


def _names(data: dict[str, Any], key: str) -> list[str]:
    values = _typed(data, key, list, [])
    if not all(isinstance(v, str) for v in values):
        raise RecipeError(f"«{key}» tiene que ser una lista de nombres de campos.")
    return list(values)


def _text_map(data: dict[str, Any], key: str) -> dict[str, str]:
    values = _typed(data, key, dict, {})
    if not all(isinstance(v, str) for v in values.values()):
        raise RecipeError(f"«{key}» tiene que indicar un texto por campo.")
    return dict(values)


def _file_from_dict(data: Any) -> FileRecipe:
    if not isinstance(data, dict) or not isinstance(data.get("archivo"), str) or not data["archivo"].strip():
        raise RecipeError("Falta el nombre de un archivo.")
    _reject_unknown(
        data, ("archivo", "ruta", "campos", "exportar", "limpiar_html", "limpieza", "filtro", "quitar_filas", "renombrar", "numero_o_texto",
         "calidad"),
        data["archivo"],
    )
    export = None if data.get("exportar", "todos") == "todos" else _names(data, "exportar")
    row_filter = None
    if data.get("filtro") is not None:
        raw = _typed(data, "filtro", dict, {})
        _reject_unknown(raw, ("condiciones", "combinar", "formula"), f"el filtro de {data['archivo']}")
        conditions = []
        for c in _typed(raw, "condiciones", list, []):
            if not isinstance(c, dict) or not all(isinstance(c.get(k), str) for k in ("campo", "operador")):
                raise RecipeError(f"Hay una condición mal escrita en el filtro de {data['archivo']}.")
            _reject_unknown(c, ("campo", "operador", "valor", "valor2", "exacta"), f"el filtro de {data['archivo']}")
            conditions.append(filtros.Condition(
                c["campo"], c["operador"], _typed(c, "valor", str, ""), _typed(c, "valor2", str, ""),
                _typed(c, "exacta", bool, False),
            ))
        mode = _typed(raw, "combinar", str, "all")
        if not conditions or mode not in ("all", "any", "formula"):
            raise RecipeError(f"El filtro de {data['archivo']} está incompleto.")
        known = {op for ops in filtros.OPERATORS.values() for op, _text in ops}
        for c in conditions:
            if c.op not in known:
                raise RecipeError(f"No se reconoce el operador «{c.op}» en el filtro de {data['archivo']}.")
        row_filter = filtros.RowFilter(tuple(conditions), mode, _typed(raw, "formula", str, ""))
    duals = _text_map(data, "numero_o_texto")
    if not set(duals.values()) <= set(DUAL_MODES):
        raise RecipeError(f"«numero_o_texto» admite {', '.join(DUAL_MODES)}.")
    try:
        rules = [calidad.from_dict(r) for r in _typed(data, "calidad", list, [])]
    except RecipeError:
        raise
    except ValueError as exc:
        raise RecipeError(str(exc)) from None
    clean = _names(data, "limpiar_html")
    clean_ops: dict[str, tuple[str, ...]] = {}
    for name, ops in _typed(data, "limpieza", dict, {}).items():
        if not isinstance(ops, list) or not ops:
            raise RecipeError(f"«limpieza» tiene que indicar una lista de limpiezas para {name}.")
        if name in clean:
            raise RecipeError(f"{name} está a la vez en «limpiar_html» y en «limpieza».")
        try:
            clean_ops[name] = limpieza.normalize([_op_from_json(op, name) for op in ops])
        except RecipeError:
            raise
        except ValueError as exc:
            raise RecipeError(str(exc)) from None
    if data.get("quitar_filas") is not None:
        drop = _drop_from_dict(_typed(data, "quitar_filas", dict, {}), data["archivo"], {**dict.fromkeys(clean, limpieza.HTML), **clean_ops})
        row_filter = replace(row_filter or filtros.RowFilter(), drop=drop)
    if acting := tuple(rule for rule in rules if rule.action):
        row_filter = row_filter or filtros.RowFilter()
        row_filter = replace(row_filter, drop=replace(row_filter.drop or filas.RowDrop(), checks=acting))
    return FileRecipe(
        data["archivo"].strip(), _typed(data, "ruta", str, ""), _names(data, "campos"), export, [*clean, *clean_ops],
        row_filter, _text_map(data, "renombrar"), {k: v for k, v in duals.items() if v != "texto"},
        rules, {name: ops for name, ops in clean_ops.items() if ops != limpieza.HTML},
    )


def from_dict(data: Any) -> Recipe:
    if not isinstance(data, dict) or "receta" not in data or not isinstance(data.get("archivos"), list):
        raise RecipeError("El archivo no es una receta de ConversorQVD.")
    if data.get("version") != VERSION:
        raise RecipeError("La receta es de otra versión de ConversorQVD: actualizá el programa.")
    _reject_unknown(data, ("receta", "version", "salida", "archivos"), "la receta")
    out = _typed(data, "salida", dict, {})
    _reject_unknown(out, _OUTPUT_KEYS, "«salida»")
    defaults = Recipe("")
    options = {}
    for es, en in _OUTPUT_KEYS.items():
        if en == "csv_extras":
            options[en] = tuple(n for n in cqvd.escritores.CSV_EXTRAS if n in _names(out, es))
            if len(options[en]) != len(set(_names(out, es))):
                raise RecipeError(f"«{es}» admite {', '.join(cqvd.escritores.CSV_EXTRAS)}.")
            continue
        base = getattr(defaults, en)
        options[en] = _typed(out, es, type(base), base)
        if es in _CHOICES and options[en] not in _CHOICES[es]:
            raise RecipeError(f"«{es}» admite {', '.join(_CHOICES[es])}.")
    if options["output_format"] == cqvd.DATABASE:
        name = options["database"]
        if not name.lower().endswith(".duckdb") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
            raise RecipeError("«base» tiene que ser el nombre de un archivo terminado en .duckdb, sin carpeta.")
    elif options["database"]:
        raise RecipeError("«base» se usa solo con el formato duckdb.")
    try:
        cqvd.normalize_csv_delimiter(options["csv_sep"])
    except ValueError as exc:
        raise RecipeError(str(exc)) from None
    files = [_file_from_dict(f) for f in data["archivos"]]
    if not files:
        raise RecipeError("La receta no tiene ningún archivo.")
    return Recipe(str(data["receta"]), files, **options)


def load(path: Path) -> Recipe:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise RecipeError(f"No existe la receta {path}.") from None
    except OSError as exc:
        raise RecipeError(f"No se pudo leer la receta: {exc.strerror or exc}.") from None
    except ValueError:
        raise RecipeError(f"{Path(path).name} no es una receta o está mal escrita.") from None
    try:
        return from_dict(data)
    except RecipeError as exc:
        raise RecipeError(f"{Path(path).name}: {exc}") from None


def save(recipe: Recipe, path: Path) -> None:
    with escritores.saving(path) as fp:
        fp.write(json.dumps(to_dict(recipe), indent=2, ensure_ascii=False))
