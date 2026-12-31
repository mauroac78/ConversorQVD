"""Convierte un lote de QVD a una sola base DuckDB, con una tabla por archivo.

Cada archivo pasa primero por el motor de siempre, que aplica campos, nombres, filtros y limpiezas y lo verifica contra
el QVD. Lo que escribe, un Parquet temporal, se copia a su tabla y se comprueba. La base nueva reemplaza a la anterior
solo si ningún archivo falló: una base a la que le falta una tabla parecería completa.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterator

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

import consultas
import conversor_qvd as cqvd

Result = dict[str, Any]
Convert = Callable[[int, Path], Result]  # convierte el archivo i a Parquet en esa carpeta; los errores van en el resultado
NOT_SAVED = "NOT_SAVED"  # el archivo se convirtió bien, pero la base no se guardó


def _explain(exc: BaseException) -> str:
    if isinstance(exc, consultas.QueryError):
        return str(exc)
    if isinstance(exc, duckdb.Error):
        return consultas.explain_error(exc).replace("pudo resolver la consulta", "pudo guardar los datos")
    return cqvd.describe_error(exc)


class _Discard(Exception):
    """No hay que reemplazar la base."""


def _load(out: consultas._DuckWriter, table: str, source: Path, check: Callable[[], None], progress: Callable[[float, str], None]) -> dict[str, str]:
    """Copia un Parquet a una tabla. Devuelve los campos que cambiaron de nombre: en DuckDB, A y a son el mismo."""
    with pq.ParquetFile(source) as file:
        taken: set[str] = set()
        names = [consultas._unique(n, taken) for n in file.schema_arrow.names]
        schema = pa.schema([pa.field(n, f.type) for n, f in zip(names, file.schema_arrow)])
        total = file.metadata.num_rows

        def batches() -> Iterator[pa.RecordBatch]:
            done = 0
            for batch in file.iter_batches(batch_size=100_000):
                check()
                yield pa.RecordBatch.from_arrays(batch.columns, schema=schema)
                done += batch.num_rows
                progress(done / max(1, total), f"Guardando en la base: {cqvd.format_number(done)} de {cqvd.format_number(total)} filas")
            check()

        rows = out.write(table, schema, batches())
        if rows != total:
            raise consultas.QueryError(f"{table}: se guardaron {rows} filas de {total}.")
        return {a: b for a, b in zip(file.schema_arrow.names, names) if a != b}


def build(
    path: Path, tables: list[str], convert: Convert, finished: Callable[[int, Result], None],
    cancelled: Callable[[], bool], progress: Callable[[int, float, str], None] = lambda _i, _f, _t: None,
) -> list[Result]:
    """Convierte cada archivo y arma la base. Si alguno falla, la base anterior queda como estaba.

    `finished` recibe el resultado de cada archivo al terminar. El estado definitivo es el de la lista que se devuelve:
    si la base no se guardó, los que habían salido bien quedan como `NOT_SAVED`.
    """
    results: list[Result] = []
    problem = ""

    def check() -> None:
        if cancelled():
            raise cqvd.ConversionCancelledError("Conversión cancelada.")

    def one(i: int, out: consultas._DuckWriter, work: Path) -> Result:
        res = convert(i, work)
        res["output_format"] = "duckdb"
        source = Path(res.pop("output_path", "") or "")
        res.pop("parquet_path", None)
        res.pop("output_size_bytes", None)  # el del Parquet temporal; la base tiene un único tamaño
        res.pop("parquet_size_bytes", None)
        status = res.get("status")
        if status == "VERIFY_FAIL":
            res.update(status="ERROR", error="VERIFY_FAIL",
                       user_message="La verificación encontró diferencias con el QVD.")
        elif status == "OK":
            try:
                renamed = _load(out, tables[i], source, check, lambda f, text: progress(i, f, text))
                res["database_table"] = tables[i]
                if renamed:
                    res["database_renamed"] = renamed
            except cqvd.ConversionCancelledError as exc:
                res.update(status="CANCELLED", error=str(exc))
            except (duckdb.Error, pa.ArrowException, consultas.QueryError, OSError, MemoryError) as exc:
                res.update(status="ERROR", error=f"{type(exc).__name__}: {exc}", user_message=_explain(exc))
        if source.name:
            try:
                source.unlink(missing_ok=True)
            except OSError:  # por ejemplo, el antivirus lo está mirando: se borra al final, con toda la carpeta temporal
                pass
        return res

    try:
        with consultas._replacing(path, []) as partial, consultas._temp_folder(path.parent) as work:
            out = consultas._DuckWriter(partial)
            try:
                for i in range(len(tables)):
                    if cancelled():
                        break
                    results.append(one(i, out, work))
                    finished(i, results[-1])
            finally:
                out.close()
            good = {"OK", "NO_ROWS"}
            if len(results) < len(tables) or any(r["status"] not in good for r in results):
                raise _Discard
            if all(r["status"] == "NO_ROWS" for r in results):
                raise _Discard
    except _Discard:
        pass
    except (duckdb.Error, OSError, consultas.QueryError, MemoryError) as exc:
        problem = _explain(exc)
    else:
        size = path.stat().st_size
        for res in results:
            if res["status"] == "OK":
                res.update(output_path=str(path), database_size_bytes=size)
        return results
    for res in results:
        if res["status"] == "OK":
            res["status"] = NOT_SAVED
            res.pop("database_table", None)
            res.pop("database_renamed", None)
            if problem:
                res.update(status="ERROR", error=problem, user_message=f"No se pudo guardar la base. {problem}")
    return results if not problem else results + [
        {"status": "ERROR", "output_format": "duckdb", "error": problem, "user_message": f"No se pudo guardar la base. {problem}"}
        for _ in range(len(tables) - len(results))
    ]
