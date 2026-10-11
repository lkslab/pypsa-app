"""Read-only ad hoc SQL over a record, for the agent's `query_network` tool.

`check_readonly` is a friendly first filter a submitted query must clear
before it ever reaches DuckDB: one statement, one of
SELECT/WITH/DESCRIBE/SHOW, no word from `DENIED_WORDS` outside a string
literal. It is not the enforcement boundary - DuckDB's replacement scans
treat a bare string literal as a file path (`SELECT * FROM '/etc/passwd'`),
so no keyword allowlist can be airtight against reading the filesystem.
`query_record` supplies the real boundary: every view the record can serve
is created up front on a fresh connection, then that connection is locked to
the record's own directory (`allowed_directories`, `enable_external_access`,
`lock_configuration`), so a query that slips past the guard still cannot
reach a file outside the record. `allowed_directories` grants read *and*
write to that directory, not read-only - an in-record write (`COPY ... TO`
under the record path, an in-memory `ATTACH`/`CREATE`) is still possible on a
locked-down connection, so keeping those out is squarely `DENIED_WORDS`' job,
not the lockdown's.
"""

from __future__ import annotations

import re
import threading
from typing import TYPE_CHECKING, TypedDict

import duckdb

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from pathlib import Path

# A result page beyond this size is truncated, not paged - the model rewrites
# the query (a narrower filter, an aggregate) instead of asking for page two.
QUERY_ROW_CAP = 200
# A query still running after this many seconds is interrupted rather than
# left to tie up the calling turn.
QUERY_TIMEOUT_S = 10
# Matches `AgentNetworkQuery.sql`'s max_length, so the schema's own 422 and
# this guard's ever agree on what "too long to even parse" means.
QUERY_SQL_MAX_CHARS = 4000

# Keywords that reach anything other than a lookup: writes, catalog
# mutation, attaching another database, or reading a file straight off disk
# instead of through the record's own views. `load`/`import`/`export`/`set`
# are deliberately absent - each is only dangerous as a leading statement
# keyword, which the first-keyword allowlist below already excludes, and all
# four are otherwise ordinary column aliases over a PyPSA record (`AS load`,
# `AS import`, ...). The connection-level lockdown in `query_record` is what
# actually stops file access. This list is the guard that produces a
# friendly 422 instead of a raw DuckDB permission error for the common cases.
DENIED_WORDS = frozenset(
    {
        "copy",
        "attach",
        "detach",
        "install",
        "pragma",
        "create",
        "insert",
        "update",
        "delete",
        "drop",
        "alter",
        "call",
        "reset",
        "read_parquet",
        "parquet_scan",
        "read_csv",
        "read_csv_auto",
        "read_json",
        "read_json_auto",
        "read_text",
        "read_blob",
        "glob",
        "getenv",
        "sniff_csv",
        "httpfs",
    }
)

_READONLY_KEYWORDS = frozenset({"SELECT", "WITH", "DESCRIBE", "SHOW"})
_BARE_KEYWORDS = frozenset({"DESCRIBE", "SHOW"})
_FIRST_WORD_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)")
_DENIED_WORD_RE = {word: re.compile(rf"\b{re.escape(word)}\b") for word in DENIED_WORDS}


class QueryError(DomainError):
    """A submitted query failed the read-only guard, or DuckDB itself refused it."""

    status_code = 422


class QueryResult(TypedDict):
    """One query's answer, JSON-safe and ready for `AgentNetworkQueryResponse`."""

    columns: list[str]
    rows: list[list[object]]
    row_count: int
    truncated: bool
    views: list[str]


def check_readonly(sql: str) -> str:
    """Guard `sql` against anything but a read-only lookup, and return it trimmed.

    Strips `--` and `/* */` comments first (never inside a `'...'` string
    literal or a `"..."` quoted identifier, so either survives intact), then
    rejects, in order: an empty statement; more than one statement (a `;`
    anywhere but a trailing one, which is dropped); a first keyword outside
    SELECT/WITH/DESCRIBE/SHOW; and any `DENIED_WORDS` match outside a quoted
    run - one found only inside a string or identifier passes the guard (the
    connection-level lockdown in `query_record` is the actual boundary, not
    this word scan).
    """
    body = _strip_comments(sql).strip()
    if body.endswith(";"):
        body = body[:-1].rstrip()
    if not body:
        msg = "Query is empty"
        raise QueryError(msg)

    masked = _mask_strings(body)
    if ";" in masked:
        msg = "Query must be a single statement: found an extra ';'"
        raise QueryError(msg)

    keyword = _first_word(body)
    if keyword not in _READONLY_KEYWORDS:
        allowed = ", ".join(sorted(_READONLY_KEYWORDS))
        shown = keyword or body[:20]
        msg = f"Query must start with one of {allowed}, not '{shown}'"
        raise QueryError(msg)

    lowered = masked.lower()
    for word in sorted(DENIED_WORDS):
        if _DENIED_WORD_RE[word].search(lowered):
            msg = f"Query contains a denied keyword: '{word}'"
            raise QueryError(msg)

    return body


def query_record(record_path: Path, sql: str) -> QueryResult:
    """Run `sql` (read-only, `check_readonly`-guarded) against the record at
    `record_path`, on a fresh connection opened just for this call.

    Every view the record can serve is created up front (`RecordSQL.materialize_views`),
    so an "unknown view" error names one the caller can already see in
    `views`. The connection is then locked to the record's own directory -
    `allowed_directories`, `enable_external_access`, `lock_configuration` -
    so a query the guard failed to catch still cannot read a file outside
    the record; the views created just above keep resolving, since they were
    bound before the lock. SELECT/WITH statements are wrapped in an outer
    `LIMIT` so the row cap applies to any shape they take; DESCRIBE/SHOW run
    bare. A timer interrupts the connection past `QUERY_TIMEOUT_S`; any
    DuckDB failure - bad SQL, an unknown view, a lockdown refusal, the
    interrupt - reaches the caller as `QueryError(str(exc))`, DuckDB's own
    message (its "did you mean ..." text included) being the model's hint to
    retry.
    """
    statement = check_readonly(sql)
    keyword = _first_word(statement)
    wrapped = (
        statement
        if keyword in _BARE_KEYWORDS
        # `statement` is the caller's SQL, already passed through
        # `check_readonly` above - this wrapper is the guard's whole point,
        # not a place to parameterize it away.
        else f"SELECT * FROM ({statement}) AS q LIMIT {QUERY_ROW_CAP + 1}"  # noqa: S608
    )

    with record_sql(record_path) as rsql:
        views = rsql.materialize_views()
        con = rsql.con
        con.execute("SET allowed_directories = ?", [[str(record_path)]])
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
        timer = threading.Timer(QUERY_TIMEOUT_S, con.interrupt)
        timer.start()
        try:
            cursor = con.execute(wrapped)
            columns = [col[0] for col in cursor.description or []]
            rows = cursor.fetchall()
        except duckdb.InterruptException as exc:
            msg = f"Query exceeded {QUERY_TIMEOUT_S} s"
            raise QueryError(msg) from exc
        except duckdb.CatalogException as exc:
            # Name the component views, so a guessed table name is one retry.
            static = ", ".join(view for view in views if view.startswith("static_"))
            msg = (
                f"{exc}\nComponent views: {static} (SHOW TABLES lists all {len(views)})"
            )
            raise QueryError(msg) from exc
        except duckdb.Error as exc:
            raise QueryError(str(exc)) from exc
        finally:
            timer.cancel()

    truncated = len(rows) > QUERY_ROW_CAP
    kept = rows[:QUERY_ROW_CAP] if truncated else rows
    cleaned_rows: list[list[object]] = [
        [clean_float(value) if isinstance(value, float) else value for value in row]
        for row in kept
    ]
    return {
        "columns": columns,
        "rows": cleaned_rows,
        "row_count": len(cleaned_rows),
        "truncated": truncated,
        "views": views,
    }


def _first_word(sql: str) -> str:
    """`sql`'s leading identifier, upper-cased. Empty when there is none."""
    match = _FIRST_WORD_RE.match(sql)
    return match.group(1).upper() if match else ""


def _strip_comments(sql: str) -> str:
    """`sql` with every `--` and `/* */` comment removed, quoted runs intact.

    A `'...'` string literal (with `''` as its escaped quote) or a `"..."`
    quoted identifier (with `""` as its escaped quote) is copied through
    unexamined, so a comment marker inside either survives as ordinary text.
    """
    out: list[str] = []
    i = 0
    n = len(sql)
    quote: str | None = None
    while i < n:
        ch = sql[i]
        if quote is not None:
            out.append(ch)
            if ch == quote:
                if i + 1 < n and sql[i + 1] == quote:
                    out.append(sql[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "-" and sql[i + 1 : i + 2] == "-":
            newline = sql.find("\n", i)
            if newline == -1:
                break
            out.append("\n")
            i = newline + 1
            continue
        if ch == "/" and sql[i + 1 : i + 2] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _mask_strings(sql: str) -> str:
    """`sql` with every quoted run's content blanked out, length preserved.

    Covers both `'...'` string literals and `"..."` quoted identifiers (each
    with its own doubled-quote escape), so a `'` inside a quoted identifier
    cannot desynchronise the scan the way tracking only `'...'` would. Used
    to scan for a stray `;` or a denied keyword without tripping on one that
    only appears inside quoted text.
    """
    out: list[str] = []
    i = 0
    n = len(sql)
    quote: str | None = None
    while i < n:
        ch = sql[i]
        if quote is not None:
            if ch == quote:
                if i + 1 < n and sql[i + 1] == quote:
                    out.append("  ")
                    i += 2
                    continue
                quote = None
                out.append(" ")
                i += 1
                continue
            out.append(" ")
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)
