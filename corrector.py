"""Corrector de consultas: dice qué está mal, dónde, y propone el texto corregido.

DuckDB informa el error en inglés y no siempre en el lugar justo: en «SELECT * FORM VENTAS» señala VENTAS. Acá se prueban
correcciones y solo se propone la que hace avanzar la consulta. Nunca se cambia el texto sin que lo pida el usuario.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterator, Optional

import duckdb

WINDOW = frozenset(
    "row_number rank dense_rank rank_dense percent_rank cume_dist ntile lag lead first_value last_value nth_value".split()
)
_ORDERED = WINDOW - {"first_value", "last_value", "nth_value"}
WORDS = (
    "SELECT FROM WHERE GROUP BY ORDER HAVING LIMIT OFFSET JOIN LEFT RIGHT FULL INNER OUTER CROSS ON USING AS AND OR NOT IN "
    "IS NULL LIKE ILIKE BETWEEN CASE WHEN THEN ELSE END DISTINCT UNION ALL WITH CAST TRY_CAST QUALIFY OVER PARTITION EXCEPT "
    "INTERSECT EXISTS ASC DESC ROWS PRECEDING FOLLOWING UNBOUNDED CURRENT ROW"
).split()
# Funciones de otros motores y de Excel, con lo que hay que escribir en DuckDB.
OTHER_NAMES = {
    "isnull": "coalesce", "nvl": "coalesce", "ifnull": "coalesce", "len": "length", "getdate": "now", "sysdate": "now",
    "ucase": "upper", "lcase": "lower", "promedio": "avg", "average": "avg",
    "suma": "sum", "contar": "count", "minimo": "min", "maximo": "max", "stdev": "stddev", "redondear": "round",
}
TYPES = "VARCHAR INTEGER BIGINT DOUBLE DATE TIMESTAMP BOOLEAN TIME".split()
OTHER_TYPES = {
    "numero": "DOUBLE", "number": "DOUBLE", "decimales": "DOUBLE", "entero": "BIGINT", "texto": "VARCHAR", "fecha": "DATE",
    "varchar2": "VARCHAR", "nvarchar": "VARCHAR", "money": "DOUBLE", "datetime2": "TIMESTAMP",
}
_TOKEN = re.compile(
    r"--[^\n]*|/\*.*?(?:\*/|\Z)|\$(\w*)\$.*?\$\1\$|[eE]'(?:[^'\\]|\\.|'')*(?:'|\Z)|'(?:[^']|'')*(?:'|\Z)|\"(?:[^\"]|\"\")*(?:\"|\Z)|[^\W\d]\w*|\d+(?:\.\d+)?|\S", re.S
)
_CLAUSES = {"from", "where", "group", "order", "having", "limit", "union", "qualify", "join", "on"}


@dataclass(frozen=True)
class Problem:
    message: str
    start: int = -1  # lugar en el texto; -1 si no se sabe
    end: int = -1
    fixed: str = ""  # la consulta corregida, o vacío si no hay una corrección segura


@dataclass(frozen=True)
class Token:
    text: str
    start: int
    end: int

    @property
    def low(self) -> str:
        return self.text.casefold()

    @property
    def word(self) -> bool:
        return (self.text[0].isalpha() or self.text[0] == "_") and "'" not in self.text


def tokens(sql: str) -> list[Token]:
    """Palabras y signos, sin los comentarios. Un texto o un nombre entre comillas es una sola pieza."""
    return [Token(m[0], m.start(), m.end()) for m in _TOKEN.finditer(sql) if not m[0].startswith(("--", "/*"))]


def parse_error(con: duckdb.DuckDBPyConnection, sql: str) -> Optional[str]:
    """Error de escritura, o None. Solo analiza el texto: no ejecuta nada."""
    try:
        con.extract_statements(sql)
    except duckdb.Error as exc:
        return str(exc)
    return None


def _incomplete(con: duckdb.DuckDBPyConnection, sql: str, error: str) -> bool:
    """Si a la consulta le falta algo al final. DuckDB 1 lo dice; DuckDB 2 señala la última palabra, como si estuviera mal.

    Con una palabra más al final, el error desaparece o pasa a esa palabra: lo anterior estaba bien.
    """
    if "end of input" in error:
        return True
    toks = tokens(sql)
    if not toks or f'near "{toks[-1].text}"' not in error:
        return False
    longer = parse_error(con, sql + "\nzz_fin")
    return longer is None or 'near "zz_fin"' in longer


def _close_paren(toks: list[Token], i: int) -> int:
    """Posición del paréntesis que cierra al de `i`, o -1."""
    depth = 0
    for k in range(i, len(toks)):
        depth += {"(": 1, ")": -1}.get(toks[k].text, 0)
        if depth == 0:
            return k
    return -1


def _replace(sql: str, start: int, end: int, text: str) -> str:
    return sql[:start] + text + sql[end:]


def without_over(sql: str) -> Optional[Problem]:
    """Una función de ventana sin OVER. Se mira en el texto: el error de DuckDB no lo explica."""
    toks = tokens(sql)
    for i, t in enumerate(toks[:-1]):
        if t.low not in WINDOW or toks[i + 1].text != "(" or (i and toks[i - 1].text == "."):
            continue
        close = _close_paren(toks, i + 1)
        if close < 0:
            continue
        k = close + 1
        while k < len(toks) and toks[k].low in ("filter", "ignore", "respect", "nulls"):
            if toks[k].low == "filter" and k + 1 < len(toks) and toks[k + 1].text == "(":
                k = _close_paren(toks, k + 1)
                if k < 0:
                    break
            k += 1
        if k < 0 or (k < len(toks) and toks[k].low == "over"):
            continue
        name = t.text.upper()
        example = f"{name}(…) OVER (PARTITION BY campo ORDER BY campo)"
        fixed = ""
        if k < len(toks) and toks[k].text == "(":  # está la ventana y falta la palabra
            fixed = _replace(sql, toks[k].start, toks[k].start, "OVER ")
        elif k + 1 < len(toks) and toks[k].word and toks[k + 1].text == "(" and _near(toks[k].text, ["OVER"], 0.7):
            fixed = _replace(sql, toks[k].start, toks[k].end, "OVER")
        elif t.low not in _ORDERED:
            fixed = _replace(sql, toks[close].end, toks[close].end, " OVER ()")
        need = " Con ORDER BY decís en qué orden se numeran o se recorren las filas." if t.low in _ORDERED else ""
        return Problem(f"{name} es una función de ventana: necesita OVER. Por ejemplo: {example}.{need}", t.start, t.end, fixed)
    return None


def _near(word: str, options: Any, cutoff: float = 0.7) -> list[str]:
    known = {o.casefold(): o for o in options}
    return [known[n] for n in difflib.get_close_matches(word.casefold(), known, n=2, cutoff=cutoff)]


def _candidates(sql: str, toks: list[Token], at: int, names: set[str]) -> Iterator[tuple[str, int, int, str]]:
    """Correcciones posibles cerca de la pieza `at`: mensaje, lugar y texto nuevo."""
    # Una palabra de SQL mal escrita, en el lugar que señala DuckDB o en las anteriores.
    for i in (at, at - 1, at - 2, at + 1):
        if not 0 <= i < len(toks) or not toks[i].word or toks[i].low in names or toks[i].text.upper() in WORDS:
            continue
        t = toks[i]
        for good in _near(t.text, WORDS):
            yield f"«{t.text}» parece mal escrito: ¿quisiste decir {good}?", t.start, t.end, _replace(sql, t.start, t.end, good)
    here = toks[at] if at < len(toks) else None
    before = toks[at - 1] if 0 < at <= len(toks) else None
    if here and before and before.low in ("order", "group", "partition"):
        word = before.text.upper()
        yield f"Falta BY después de {word}.", before.start, before.end, _replace(sql, before.end, before.end, " BY")
    if here and before and before.low == "top" and here.text.isdigit():
        after = toks[at + 1].start if at + 1 < len(toks) else here.end
        # El LIMIT va al final de ese mismo SELECT: antes del paréntesis, si es una subconsulta.
        depth, stop = 0, len(toks)
        for k in range(at, len(toks)):
            depth += {"(": 1, ")": -1}.get(toks[k].text, 0)
            if depth < 0 or depth == 0 and toks[k].text == ";":
                stop = k
                break
        level, own = 0, []
        for t in toks[at:stop]:
            level += {"(": 1, ")": -1}.get(t.text, 0)
            own += [t.low] if level == 0 else []
        if not {"union", "intersect", "except", "limit"} & set(own):
            end = toks[stop - 1].end
            yield (f"DuckDB no usa TOP: la cantidad de filas va al final, con LIMIT {here.text}.", before.start, here.end,
                   _replace(_replace(sql, end, end, f"\nLIMIT {here.text}"), before.start, after, ""))
    # «CAST(campo, tipo)» y «OVER PARTITION BY campo» sin paréntesis.
    if here and here.text == ",":
        opened = max((k for k in range(at) if toks[k].text == "(" and _close_paren(toks, k) > at), default=-1)
        if opened > 0 and toks[opened - 1].low in ("cast", "try_cast"):
            yield ("En CAST el tipo va después de AS: CAST(campo AS DOUBLE).", here.start, here.end,
                   _replace(sql, here.start, here.end, " AS"))
    for k in range(max(0, at - 3), min(at + 1, len(toks) - 1)):
        if toks[k].low == "over" and toks[k + 1].text != "(":
            stop = next((j for j in range(k + 1, len(toks)) if toks[j].low in ("from", ",", ")", "as")), len(toks))
            for j in range(stop, k + 1, -1):
                last = toks[j - 1].end
                fixed = _replace(_replace(sql, last, last, ")"), toks[k + 1].start, toks[k + 1].start, "(")
                yield "Lo que sigue a OVER va entre paréntesis.", toks[k].start, last, fixed
    if here and before and here.text != ",":
        yield (f"Falta una coma antes de «{here.text}».", before.start, here.end, _replace(sql, before.end, before.end, ","))
    if here and here.text in (")", ","):
        yield f"Sobra «{here.text}».", here.start, here.end, _replace(sql, here.start, here.end, "")
    if before and before.text in ",(" and here and here.low in _CLAUSES:
        yield f"Sobra «{before.text}» antes de {here.text.upper()}.", before.start, before.end, _replace(sql, before.start, before.end, "")
    # Cláusulas que no se cierran.
    place = here.start if here else len(sql.rstrip())
    if sum(t.low == "case" for t in toks) > sum(t.low == "end" for t in toks):
        yield ("Falta END para cerrar CASE.", _start_of(toks, "case"), place, _replace(sql, place, place, " END ").rstrip())
    if _unclosed(toks) >= 0:
        op = toks[_unclosed(toks)]
        yield "Falta cerrar un paréntesis.", op.start, op.end, _replace(sql, place, place, ") ").rstrip()


def _start_of(toks: list[Token], word: str) -> int:
    return next(t.start for t in reversed(toks) if t.low == word)


def _unclosed(toks: list[Token]) -> int:
    opened: list[int] = []
    for i, t in enumerate(toks):
        if t.text == "(":
            opened.append(i)
        elif t.text == ")" and opened:
            opened.pop()
    return opened[-1] if opened else -1


def _clause_order(toks: list[Token], at: int) -> str:
    """Una cláusula escrita después de otra que tiene que ir más adelante."""
    order = ["where", "group", "having", "qualify", "order", "limit"]
    if at >= len(toks) or toks[at].low not in order:
        return ""
    depth, late = 0, ""
    for t in reversed(toks[:at]):
        depth += {")": 1, "(": -1}.get(t.text, 0)
        if depth < 0 or t.low == "select" and depth == 0:
            break
        if depth == 0 and t.low in order and order.index(t.low) > order.index(toks[at].low):
            late = t.low
    names = {"group": "GROUP BY", "order": "ORDER BY"}
    if not late:
        return ""
    here = names.get(toks[at].low, toks[at].text.upper())
    return f"{here} va antes de {names.get(late, late.upper())}. El orden es: WHERE, GROUP BY, HAVING, QUALIFY, ORDER BY y LIMIT."


def explain_syntax(con: duckdb.DuckDBPyConnection, sql: str, error: str, names: set[str]) -> Problem:
    """Error de escritura: el lugar y, si una sola corrección lo resuelve, el texto corregido."""
    missing = without_over(sql)
    if missing and missing.fixed and parse_error(con, missing.fixed) is None:
        return missing
    toks = tokens(sql)
    first = error.split("\nLINE")[0]
    if "unterminated" in first:
        single = "identifier" not in first
        quote = "'" if single else '"'
        bad = next((t for t in reversed(toks) if t.text[0] == quote and (len(t.text) == 1 or t.text[-1] != quote)), toks[-1])
        what = "un texto: va entre comillas simples" if single else "un nombre: va entre comillas dobles"
        return Problem(f"Falta cerrar {what}.", bad.start, bad.end)
    if "syntax error" not in first:  # escrito bien, pero DuckDB no lo admite
        return Problem(f"DuckDB no admite esta consulta: {re.sub(r'^[A-Za-z ]*Error: ', '', first).strip()}")
    found = re.search(r'at or near "(.*)"', first, re.S)
    at = len(toks)
    if found and not _incomplete(con, sql, error):
        # DuckDB corta el renglón al mostrarlo; el lugar sale de comparar con el error que da la consulta cortada ahí.
        same = [i for i, t in enumerate(toks) if t.text == found[1]]
        at = next((i for i in same if _fails_at(con, sql, toks, i)), same[0] if same else len(toks))
    order = _clause_order(toks, at)
    if order:
        return Problem(order, toks[at].start, toks[at].end)
    if len(toks) < 400:
        for message, start, end, fixed in _candidates(sql, toks, at, names):
            if fixed != sql and parse_error(con, fixed) is None:
                return Problem(message, start, end, fixed)
    if at < len(toks):
        t = toks[at]
        return Problem(f"La consulta tiene un error de escritura cerca de «{t.text}».", t.start, t.end)
    joins = sum(t.low == "join" for t in toks)
    free = sum(t.low in ("on", "using", "cross", "natural", "positional") for t in toks)
    if joins > free:
        return Problem("Falta decir por qué campo se cruzan las tablas: agregá ON a.CAMPO = b.CAMPO, o USING (CAMPO).",
                       *next((t.start, t.end) for t in reversed(toks) if t.low == "join"))
    end = len(sql.rstrip())
    last = toks[-1] if toks else Token("", max(0, end - 1), end)
    return Problem(f"La consulta está incompleta: falta algo después de «{last.text}».", last.start, last.end)


def _fails_at(con: duckdb.DuckDBPyConnection, sql: str, toks: list[Token], i: int) -> bool:
    """Si el texto hasta la pieza `i` ya tiene el error, y hasta la anterior solo está incompleto."""
    upto, before = sql[: toks[i].end], sql[: toks[i].start]
    cut = parse_error(con, upto)
    if cut is None or _incomplete(con, upto, cut):
        return False
    rest = parse_error(con, before)
    return rest is None or _incomplete(con, before, rest)


def _find(sql: str, name: str, call: bool = False, table: bool = False) -> tuple[int, int]:
    """Primer lugar donde está `name`, con o sin comillas dobles; `call`: seguido de paréntesis; `table`: en FROM o JOIN."""
    toks = tokens(sql)
    for i, t in enumerate(toks):
        if table and (i == 0 or toks[i - 1].low not in ("from", "join")):
            continue
        text = t.text[1:-1].replace('""', '"') if t.text[0] == '"' and len(t.text) > 1 else t.text
        if text.casefold() == name.casefold() and (not call or (i + 1 < len(toks) and toks[i + 1].text == "(")):
            return t.start, t.end
    return _find(sql, name, call) if table else (-1, -1)


def _swap(sql: str, name: str, new: str, call: bool = False, table: bool = False) -> str:
    start, end = _find(sql, name, call, table)
    return _replace(sql, start, end, new) if start >= 0 else ""


def _swap_charindex(sql: str) -> str:
    """`charindex(buscado, texto)` como `instr(texto, buscado)`; "" si no tiene exactamente dos valores."""
    toks = tokens(sql)
    start, _end = _find(sql, "charindex", True)
    i = next((k for k, t in enumerate(toks) if t.start == start), -1)
    close = _close_paren(toks, i + 1) if i >= 0 else -1
    if close < 0:
        return ""
    depth, commas = 0, []
    for k in range(i + 1, close + 1):
        depth += {"(": 1, ")": -1, "[": 1, "]": -1}.get(toks[k].text, 0)
        if toks[k].text == "," and depth == 1:
            commas.append(k)
    if len(commas) != 1:
        return ""
    comma = commas[0]
    wanted, text = sql[toks[i + 1].end : toks[comma].start].strip(), sql[toks[comma].end : toks[close].start].strip()
    return _replace(sql, start, toks[close].end, f"instr({text}, {wanted})")


def explain_binding(
    sql: str, error: str, tables: dict[str, list[str]], functions: Callable[[], list[str]], ident: Callable[[str], str]
) -> Optional[Problem]:
    """Tablas, campos, funciones y tipos que no existen, y agregados mal ubicados. None si es otro error.

    `tables`: columnas de cada tabla. `functions`: nombres de todas las funciones, que solo se piden si hacen falta.
    """
    first = re.sub(r"^[\w ]*Error: ", "", error).strip()

    def build(message: str, name: str, new: str = "", call: bool = False, table: bool = False) -> Problem:
        return Problem(message, *_find(sql, name, call, table), _swap(sql, name, new, call, table) if new else "")

    def options(near: list[str]) -> str:
        return f" ¿Quisiste escribir {' o '.join(near)}?" if near else ""

    if "Window functions are not supported" in first:  # DuckDB 1 dice, en cambio, que la función no existe
        missing = without_over(sql)
        if missing:
            return missing
    if "not implemented" in first:
        return Problem(f"DuckDB no admite esta consulta: {first.splitlines()[0]}")
    m = re.search(r"Table with name (.+?) does not exist", first)
    if m:
        near = _near(m[1], tables, 0.6)
        return build(f"No hay ninguna tabla «{m[1]}». Las tablas son: {', '.join(tables)}.{options(near)}", m[1],
                     ident(near[0]) if near else "", table=True)
    m = re.search(r"Function with name \"?([^\s\"]+)\"? does not exist", first)
    if m:
        name = m[1]
        if name.casefold() in WINDOW:
            return without_over(sql) or build(f"{name.upper()} es una función de ventana: necesita OVER (…).", name, call=True)
        if name.casefold() == "charindex":  # recibe lo mismo que instr, pero al revés
            return build("No existe la función «charindex». En DuckDB es instr(texto, buscado): primero va el texto donde se "
                         "busca.", name, call=True) if not (fixed := _swap_charindex(sql)) else Problem(
                "No existe la función «charindex». En DuckDB es instr, con el orden cambiado: instr(texto, buscado).",
                *_find(sql, name, True), fixed)
        if name.casefold() == "to_char":  # el formato también se escribe distinto: no alcanza con cambiar el nombre
            return build("No existe la función «to_char». En DuckDB es strftime, y el formato se escribe de otra manera: "
                         "strftime(campo, '%d/%m/%Y').", name, call=True)
        good = OTHER_NAMES.get(name.casefold())
        near = [good] if good else _near(name, sorted({*functions(), *WINDOW}), 0.72)
        return build(f"No existe la función «{name}».{options(near)}", name, near[0] if near else "", True)
    m = re.search(r"Type with name \"?([^\s\"]+)\"? does not exist", first)
    if m:
        good = OTHER_TYPES.get(m[1].casefold())
        near = [good] if good else _near(m[1], TYPES, 0.6)
        return build(f"No existe el tipo «{m[1]}». Los más usados son {', '.join(TYPES[:6])}.{options(near)}", m[1],
                     near[0] if near else "")
    m = (re.search(r'Referenced column "([^"]+)" not found', first)
         or re.search(r'does not have a column named "([^"]+)"', first))
    if m:
        name = m[1]
        used = {t.text.strip('"').casefold() for t in tokens(sql)}
        chosen = [cs for t, cs in tables.items() if t.casefold() in used] or list(tables.values())
        near = _near(name, [c for cs in chosen for c in cs], 0.6)
        problem = build(f"No existe el campo «{name}» en las tablas de la consulta.{options(near)}", name,
                        ident(near[0]) if near else "")
        if not near and problem.start >= 0:
            # Del otro lado de una comparación, suele ser un texto escrito sin comillas simples.
            before = sql[: problem.start].rstrip()
            if before.endswith(("=", "<", ">", "(", ",")) or re.search(r"\blike\Z", before, re.I):
                text = "'" + name.replace("'", "''") + "'"
                if not before.endswith(("(", ",")) or re.search(r"\bin\s*\([^()]*\Z", before, re.I):
                    return Problem(f"No existe el campo «{name}». Si es un texto, va entre comillas simples: {text}.",
                                   problem.start, problem.end, _replace(sql, problem.start, problem.end, text))
        return problem
    m = re.search(r'Referenced table "([^"]+)" not found', first)
    if m:
        return build(f"La consulta usa «{m[1]}», pero esa tabla no está en el FROM.", m[1])
    m = re.search(r'Ambiguous reference to column name "([^"]+)"', first)
    if m:
        return build(f"«{m[1]}» está en más de una tabla: escribí también la tabla, por ejemplo TABLA.{m[1]}.", m[1])
    m = re.search(r'column "([^"]+)" must appear in the GROUP BY', first)
    if m:
        fixed = ""
        toks = tokens(sql)
        if not {"group", "union", "with", "(select"} & {t.low for t in toks} and sum(t.low == "select" for t in toks) == 1:
            stop = next((t for i, t in enumerate(toks) if (t.low in ("having", "window", "qualify", "order", "limit", "offset", ";")
                         or t.low == "using" and toks[i + 1 : i + 2] and toks[i + 1].low == "sample")
                         and not _inside(toks, t)), None)
            place = stop.start if stop else len(sql.rstrip())
            fixed = sql[:place].rstrip() + "\nGROUP BY ALL" + ("\n" + sql[place:] if stop else "")
        return Problem(f"Falta agrupar por «{m[1]}»: agregá GROUP BY ALL. Si querés conservar todas las filas, "
                       "poné OVER () después de la función.", *_find(sql, m[1]), fixed)
    if "WHERE clause cannot contain aggregates" in first:
        return Problem("WHERE no admite sum, count y otras funciones que agrupan: esa condición va en HAVING, después de "
                       "GROUP BY.", *_find(sql, "where"))
    if "WHERE clause cannot contain window" in first:
        return Problem("WHERE no admite funciones de ventana: esa condición va en QUALIFY, después de WHERE y GROUP BY.",
                       *_find(sql, "where"))
    m = re.search(r"name and argument types '(.+?)\((.*?)\)'", first)
    if m:
        operator = not re.match(r"\w", m[1])
        what = f"La operación «{m[1]}»" if operator else f"La función «{m[1]}»"
        spot = (-1, -1) if operator else _find(sql, m[1], True)
        if "VARCHAR" in m[2]:
            return Problem(f"{what} necesita números y recibe texto. Convertilo con TRY_CAST(campo AS DOUBLE): "
                           "lo que no sea un número queda vacío.", *spot)
        return Problem(f"{what} no admite esos valores ({m[2].replace('_LITERAL', '')}): revisá cuántos son y de qué tipo.", *spot)
    m = re.search(r"Cannot compare values of type (\w+).*? and type (\w+)", first)
    if m:
        pair = " y ".join(p.replace("_LITERAL", "") for p in m.groups())
        return Problem(f"Se comparan valores de distinto tipo ({pair}). Si el campo es texto, escribí el valor entre comillas "
                       "simples o convertí el campo con TRY_CAST(campo AS DOUBLE).")
    return None


def _equals_null(sql: str) -> Optional[Problem]:
    """«campo = NULL» no da error, pero nunca se cumple."""
    toks = tokens(sql)
    where = next((i for i, t in enumerate(toks) if t.low in ("where", "having", "qualify")), len(toks))
    for i in range(where + 1, len(toks)):
        if toks[i].low != "null" or toks[i - 1].text not in "=>":
            continue
        first = i - 1
        while toks[first - 1].text in "=!<>":
            first -= 1
        if toks[first - 1].text == ":":  # «parámetro := NULL» no compara
            continue
        operator = sql[toks[first].start : toks[i - 1].end]
        good = {"=": "IS NULL", "==": "IS NULL", "<>": "IS NOT NULL", "!=": "IS NOT NULL"}.get(operator)
        if good:
            # Dentro de un NOT, o seguido de IS, el cambio daría otras filas: se avisa, sin proponerlo.
            risky = any(t.low == "not" for t in toks[where:first]) or i + 1 < len(toks) and toks[i + 1].low == "is"
            if risky:
                return Problem(f"Comparar con «{operator} NULL» nunca se cumple: revisá si querés usar {good}.",
                               toks[first].start, toks[i].end)
            return Problem(f"Comparar con «{operator} NULL» nunca se cumple: usá {good}.", toks[first].start, toks[i].end,
                           _replace(sql, toks[first].start, toks[i].end, (" " if sql[toks[first].start - 1] != " " else "") + good))
    return None


def _inside(toks: list[Token], token: Token) -> bool:
    depth = 0
    for t in toks:
        if t is token:
            return depth > 0
        depth += {"(": 1, ")": -1}.get(t.text, 0)
    return False


# ----------------------------------------------------------------------------
# Revisión mientras se escribe
# ----------------------------------------------------------------------------

_SQL_TYPES = {"int64": "BIGINT", "double": "DOUBLE", "date32": "DATE", "timestamp": "TIMESTAMP"}


class Checker:
    """Revisa consultas sobre tablas vacías con los mismos campos: no abre los QVD ni lee sus datos."""

    def __init__(self, tables: list[Any], ident: Callable[[str], str]) -> None:
        self.columns = {t.name: [c.name for c in t.columns] for t in tables if t.columns}
        self._empty = {t.name.casefold(): t.name for t in tables if not t.columns}
        self._ident = ident
        self._con = duckdb.connect(config={"threads": 1, "memory_limit": "256MB"})
        for t in tables:
            fields = ", ".join(f"{ident(c.name)} {_SQL_TYPES.get(c.type, 'VARCHAR')}" for c in t.columns)
            if fields:
                self._con.execute(f"CREATE TABLE {ident(t.name)} ({fields})")
        for option in ("autoinstall_known_extensions=false", "autoload_known_extensions=false",
                       "python_enable_replacements=false", "enable_external_access=false", "lock_configuration=true"):
            self._con.execute(f"SET {option}")
        self._functions: list[str] = []

    def close(self) -> None:
        self._con.close()

    def functions(self) -> list[str]:
        if not self._functions:
            rows = self._con.execute("SELECT DISTINCT function_name FROM duckdb_functions()").fetchall()
            self._functions = [n for (n,) in rows if re.match(r"[a-z]\w*\Z", n) and not n.startswith("pragma")]
        return self._functions

    def syntax(self, sql: str, error: str) -> Problem:
        names = {n.casefold() for n in [*self.columns, *(c for cs in self.columns.values() for c in cs)]}
        return explain_syntax(self._con, sql, error, names)

    def explain(self, sql: str, error: str) -> Optional[Problem]:
        """El problema que corresponde a un error de DuckDB, o None si no es uno de los conocidos."""
        if parse_error(self._con, sql) is not None:
            return self.syntax(sql, parse_error(self._con, sql) or error)
        return self._binding(sql, error)

    def _binding(self, sql: str, error: str) -> Optional[Problem]:
        m = re.search(r"Table with name (.+?) does not exist", error)
        if m and m[1].casefold() in self._empty:
            return Problem(f"La tabla «{self._empty[m[1].casefold()]}» no tiene campos.", *_find(sql, m[1], table=True))
        problem = explain_binding(sql, error, self.columns, self.functions, self._ident)
        if problem and problem.fixed and parse_error(self._con, problem.fixed) is not None:
            return replace(problem, fixed="")
        return problem

    def check(self, sql: str) -> Optional[Problem]:
        """Problema que se ve sin leer los datos, o None. Los tipos son probables: sus errores no se adelantan."""
        if not tokens(sql):
            return None
        error = parse_error(self._con, sql)
        if error is not None:
            return self.syntax(sql, error)
        found = self._con.extract_statements(sql)
        if len(found) != 1 or found[0].type != duckdb.StatementType.SELECT:
            return None
        try:
            self._con.execute("EXPLAIN " + found[0].query)
        except duckdb.Error as exc:
            text = str(exc)
            if "argument types" in text or "Cannot compare" in text:
                return None
            return self._binding(sql, text)
        return _equals_null(sql)
