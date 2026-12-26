"""Text-to-SQL guard: one read-only SELECT over four tables, with a LIMIT (docs/adr/0029).

This is one layer. The ClickHouse user it runs as can only SELECT from these tables, under a
read-only settings profile, so a query that slipped past the parser still cannot write or scan
without bound.
"""

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

DATABASE = "sentinel"
ALLOWED_TABLES = ("alerts_scored", "incidents_open", "raw_flows", "raw_logs")
MAX_LIMIT = 200
# Only the functions listed here may appear. Typed sqlglot nodes are listed by their `sql_name()`
# (upper case), every other function by the name as written, in lower case.
_CONVERSIONS = (
    *(f"toint{n}" for n in (8, 16, 32, 64, 128, 256)),
    *(f"touint{n}" for n in (8, 16, 32, 64, 128, 256)),
    *(f"todecimal{n}" for n in (32, 64, 128, 256)),
    "tofloat32", "tofloat64", "todate", "todate32", "todatetime", "todatetime64",
    "toipv4", "toipv6", "touuid",
)  # fmt: skip
_TYPED = {
    # operators that sqlglot models as functions
    "AND", "OR", "CASE", "IF", "EXISTS", "COLLATE", "ARRAY", "STRUCT",
    # aggregates
    "COUNT", "COUNT_IF", "MIN", "MAX", "SUM", "AVG", "APPROX_DISTINCT", "APPROX_QUANTILE",
    "QUANTILE", "ANY_VALUE", "ARG_MIN", "ARG_MAX",
    # date and time
    "CURRENT_DATE", "DATEDIFF", "DATE_ADD", "DATE_SUB", "DATE_TRUNC", "TIMESTAMP_ADD",
    "TIMESTAMP_SUB", "TIMESTAMP_TRUNC", "TIME_TO_STR", "EXTRACT",
    # string search and slicing
    "STR_POSITION", "REGEXP_LIKE", "REGEXP_SPLIT", "SPLIT", "STARTS_WITH", "ENDS_WITH",
    "SUBSTRING", "LEFT", "RIGHT", "LOWER", "UPPER", "TRIM", "LENGTH",
    # conditionals, null handling, casts and rounding
    "COALESCE", "NULLIF", "GREATEST", "LEAST", "CAST", "TRY_CAST", "CAST_TO_STR_TYPE", "TYPEOF",
    "ROUND", "ABS", "FLOOR", "CEIL", "TRUNC",
    # arrays
    "ARRAY_CONTAINS", "ARRAY_DISTINCT", "EXPLODE", "FILTER", "TRANSFORM",
}  # fmt: skip
_WRITTEN = {
    # date and time
    "now", "now64", "today", "yesterday", "age", "totime", "totimezone", "timeslot",
    "tostartofsecond", "tostartofminute", "tostartoffiveminute", "tostartoffiveminutes",
    "tostartoftenminutes", "tostartoffifteenminutes", "tostartofhour", "tostartofday",
    "tostartofweek", "tostartofmonth", "tostartofquarter", "tostartofyear", "tostartofinterval",
    "tomonday", "toyear", "toquarter", "tomonth", "todayofmonth", "todayofweek", "todayofyear",
    "tohour", "tominute", "tosecond", "toyyyymm", "toyyyymmdd", "toyyyymmddhhmmss",
    "tounixtimestamp", "tounixtimestamp64milli", "tounixtimestamp64micro",
    "fromunixtimestamp", "fromunixtimestamp64milli",
    "parsedatetimebesteffort", "parsedatetimebesteffortornull", "parsedatetimebesteffortorzero",
    "parsedatetime64besteffort", "parsedatetime64besteffortornull",
    *(f"{verb}{unit}" for verb in ("add", "subtract")
      for unit in ("seconds", "minutes", "hours", "days", "weeks", "months", "years")),
    *(f"tointerval{unit}" for unit in ("second", "minute", "hour", "day", "week", "month")),
    # string search and slicing
    "positioncaseinsensitive", "positionutf8", "positioncaseinsensitiveutf8", "multisearchany",
    "multisearchanycaseinsensitive", "multimatchany", "extract", "extractall", "mid",
    "splitbychar", "lowerutf8", "upperutf8", "lengthutf8", "empty", "notempty", "hastoken",
    "hastokencaseinsensitive", "countsubstrings", "countsubstringscaseinsensitive",
    # conditionals and null handling
    "multiif", "isnull", "isnotnull", "assumenotnull", "tonullable",
    # casts and conversions
    "tostring", "tofixedstring", "tobool", "tolowcardinality", "accuratecast",
    "accuratecastornull", "accuratecastordefault", "roundbankers",
    *(f"{name}{suffix}" for name in _CONVERSIONS
      for suffix in ("", "ornull", "orzero", "ordefault")),
    # arrays and addresses
    "arraylength", "hasany", "hasall", "isipv4string", "isipv6string", "isipaddressinrange",
    "isipv4mappedipv6", "ipv4cidrtorange", "ipv6cidrtorange", "ipv4numtostring",
    "ipv4stringtonum", "ipv6numtostring", "ipv6stringtonum",
}  # fmt: skip
ALLOWED_FUNCTIONS = frozenset(_TYPED | _WRITTEN)
# Aggregates sqlglot does not model: these names and these families, with or without `If`.
_AGGREGATES = frozenset(
    {"count", "countdistinct", "min", "max", "sum", "avg", "median", "argmin", "argmax", "topk",
     "topkweighted", "grouparray", "groupuniqarray"}
)  # fmt: skip
_AGGREGATE_FAMILIES = ("uniq", "quantile", "any")


@dataclass(frozen=True)
class GuardResult:
    ok: bool
    sql_to_run: str = ""
    reasons: list[str] = field(default_factory=list)


def _refused_function(node: exp.Func) -> str:
    """The function's name if it is not listed, else an empty string."""
    if isinstance(node, exp.AnonymousAggFunc | exp.ParameterizedAgg):
        written = str(node.this)
        name = written.removesuffix("If").lower()
        listed = name in _AGGREGATES or name.startswith(_AGGREGATE_FAMILIES)
        return "" if listed else written.lower()
    name = node.name.lower() if isinstance(node, exp.Anonymous) else node.sql_name()
    return "" if name in ALLOWED_FUNCTIONS else name.lower()


def _refused_functions(tree: exp.Expr) -> list[str]:
    return sorted({name for node in tree.find_all(exp.Func) if (name := _refused_function(node))})


def _check_tables(tree: exp.Expr, ctes: Set[str]) -> tuple[list[str], set[str]]:
    reasons: list[str] = []
    used: set[str] = set()
    for source in [*tree.find_all(exp.From), *tree.find_all(exp.Join)]:
        if isinstance(source, exp.Join) and source.args.get("kind") == "ARRAY":
            continue  # ARRAY JOIN names a column, not a table
        target = source.this.this if isinstance(source.this, exp.Final) else source.this
        if not isinstance(target, exp.Table | exp.Subquery):
            text = target.sql(dialect="clickhouse")
            reasons.append(f"only tables and subqueries may follow FROM or JOIN: {text}")
    array_joined = {id(j.this) for j in tree.find_all(exp.Join) if j.args.get("kind") == "ARRAY"}
    for table in tree.find_all(exp.Table):
        if id(table) in array_joined:
            continue
        if not isinstance(table.this, exp.Identifier):
            reasons.append(f"table functions are not allowed: {table.sql(dialect='clickhouse')}")
            continue
        database, name = table.db, table.name
        if table.catalog or (database and database != DATABASE):
            reasons.append(f"database not allowed: {table.sql(dialect='clickhouse')}")
        elif name in ctes and not database:
            continue
        elif name not in ALLOWED_TABLES:
            reasons.append(f"table not allowed: {name}")
        else:
            used.add(name)
    return reasons, used


def _check_columns(tree: exp.Expr, columns: Mapping[str, Set[str]], used: Set[str]) -> list[str]:
    known = {c for t in used for c in columns.get(t, set())}
    aliases: dict[str, list[exp.Expr]] = {}
    for alias in tree.find_all(exp.Alias):
        aliases.setdefault(alias.alias, []).append(alias)
    other = {i.name for a in tree.find_all(exp.TableAlias) for i in a.columns}
    other |= {i.name for lam in tree.find_all(exp.Lambda) for i in lam.expressions}
    unknown = set()
    for column in tree.find_all(exp.Column):
        name = column.name
        if isinstance(column.this, exp.Star) or name in known or name in other:
            continue
        # An alias makes its name usable elsewhere, not inside the expression it names.
        parents: list[exp.Expr] = []
        node: exp.Expr | None = column
        while node is not None:
            parents.append(node)
            node = node.parent
        if any(all(alias is not p for p in parents) for alias in aliases.get(name, [])):
            continue
        unknown.add(column.sql(dialect="clickhouse"))
    return [f"unknown column: {name}" for name in sorted(unknown)]


def _enforce_limit(select: exp.Select) -> list[str]:
    limit = select.args.get("limit")
    if limit is None:
        select.limit(MAX_LIMIT, copy=False)
        return []
    if not isinstance(limit, exp.Limit) or limit.args.get("expressions"):
        return ["only a plain LIMIT is allowed (no LIMIT ... BY, no FETCH)"]
    value = limit.expression
    if not (isinstance(value, exp.Literal) and value.is_int and int(value.this) <= MAX_LIMIT):
        limit.set("expression", exp.Literal.number(MAX_LIMIT))
    return []


def check(sql: str, columns: Mapping[str, Set[str]]) -> GuardResult:
    """Whether `sql` may run, and the text to run. `columns`: allowed table -> column names."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="clickhouse") if s is not None]
    except (SqlglotError, RecursionError) as error:
        return GuardResult(False, reasons=[f"could not parse: {str(error).splitlines()[0]}"])
    if len(statements) != 1:
        return GuardResult(False, reasons=["exactly one statement is allowed"])
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        return GuardResult(False, reasons=["only a SELECT is allowed"])

    reasons: list[str] = []
    if tree.find(exp.SetOperation):
        reasons.append("UNION, INTERSECT and EXCEPT are not allowed")
    if tree.find(exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Command):
        reasons.append("only a SELECT is allowed")
    for node in tree.find_all(exp.Select):
        for arg, clause in (("settings", "SETTINGS"), ("format", "FORMAT"), ("into", "INTO")):
            if node.args.get(arg):
                reasons.append(f"{clause} is not allowed")
    if functions := _refused_functions(tree):
        reasons.append(f"functions not allowed: {', '.join(functions)}")
    # Both can return more rows than the limit says, at any level.
    for options in tree.find_all(exp.LimitOptions):
        if options.args.get("with_ties") or options.args.get("percent"):
            reasons.append("LIMIT ... WITH TIES and PERCENT are not allowed")
    ctes = {cte.alias for cte in tree.find_all(exp.CTE)}
    table_reasons, used = _check_tables(tree, ctes)
    reasons += table_reasons
    if not used and not table_reasons:
        reasons.append("the query reads none of the allowed tables")
    reasons += _check_columns(tree, columns, used)
    reasons += _enforce_limit(tree)
    if reasons:
        return GuardResult(False, reasons=sorted(set(reasons)))
    return GuardResult(True, sql_to_run=tree.sql(dialect="clickhouse"))
