"""Load a folder of CSV files into an in-memory SQLite database."""
import csv
import re
import sqlite3
from pathlib import Path

from .engine import RuleError

NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
INT_RE = re.compile(r"-?\d+")
REAL_RE = re.compile(r"-?\d+\.\d+")
INT_MAX = 2 ** 63 - 1


def convert(field):
    """Empty field is NULL. Integer and decimal text become numbers."""
    if field == "":
        return None
    if INT_RE.fullmatch(field) and abs(int(field)) <= INT_MAX:
        return int(field)
    if REAL_RE.fullmatch(field):
        return float(field)
    return field


def load(folder):
    """Return an in-memory connection with one table per CSV file."""
    root = Path(folder)
    if not root.is_dir():
        raise RuleError(f"CSV folder not found: {folder}")
    files = sorted(p for p in root.glob("*.csv") if p.is_file())
    if not files:
        raise RuleError(f"no CSV files in {folder}")
    conn = sqlite3.connect(":memory:")
    try:
        for path in files:
            load_file(conn, path)
    except (OSError, UnicodeDecodeError, csv.Error, sqlite3.Error) as e:
        conn.close()
        raise RuleError(f"cannot load CSV: {e}")
    except RuleError:
        conn.close()
        raise
    return conn


def load_file(conn, path):
    if not NAME_RE.fullmatch(path.stem):
        raise RuleError(f"bad table name from file name: {path.name}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:  # read only
        rows = (r for r in csv.reader(f) if r)  # skip blank lines
        header = next(rows, None)
        if header is None:
            raise RuleError(f"{path.name}: no header line")
        for h in header:
            if not NAME_RE.fullmatch(h):
                raise RuleError(f"{path.name}: bad column name {h!r}")
        if len({h.casefold() for h in header}) != len(header):
            raise RuleError(f"{path.name}: duplicate column name")
        # untyped columns keep the Python type of each value
        conn.execute(f'CREATE TABLE "{path.stem}" ({", ".join(chr(34) + h + chr(34) for h in header)})')
        marks = ",".join("?" * len(header))
        data = []
        for n, r in enumerate(rows, 2):
            if len(r) != len(header):
                raise RuleError(f"{path.name}: row {n} has {len(r)} fields, header has {len(header)}")
            data.append([convert(v) for v in r])
        conn.executemany(f'INSERT INTO "{path.stem}" VALUES ({marks})', data)
