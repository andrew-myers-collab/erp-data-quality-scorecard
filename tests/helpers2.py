"""Shared helpers for the round tests."""
import contextlib
import io
import json
import sqlite3
from datetime import date
from fractions import Fraction
from pathlib import Path

from dq_scorecard import cli
from dq_scorecard.engine import Profiler

AS_OF = date(2026, 6, 30)


def run(sql, rules, as_of=AS_OF):
    """Profile a tiny in-memory database. Return {key: check}."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(sql)
    try:
        checks = Profiler(conn, rules, as_of, Fraction("0.20")).run()
    finally:
        conn.close()
    return {c["key"]: c for c in checks}


def tables(**cfg):
    return {"tables": {"t": {"pk": "id", **cfg}}}


def make(values, col="v"):
    """SQL that creates table t(id, v) with the given SQL literals."""
    rows = ";".join(f"INSERT INTO t VALUES({i}, {v})" for i, v in enumerate(values, 1))
    return f"CREATE TABLE t(id INTEGER PRIMARY KEY, {col}); {rows};"


def cli_run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def make_db(folder, sql, name="t.db"):
    """Write a SQLite file from SQL. Return its path."""
    path = Path(folder) / name
    conn = sqlite3.connect(path)
    conn.executescript(sql)
    conn.commit()
    conn.close()
    return path


def write_rules(folder, rules, name="r.json"):
    path = Path(folder) / name
    path.write_text(json.dumps(rules), encoding="utf-8")
    return path


def profile_args(folder, rules, *source):
    """CLI args for profile. source is ('--db', path) or ('--csv-dir', path)."""
    return ["profile", *source, "--rules", str(write_rules(folder, rules)),
            "--out", str(Path(folder) / "o.html"), "--json", str(Path(folder) / "o.json")]
