"""Run the 12 data quality checks on a SQLite database."""
import math
import re
import sqlite3
from collections import Counter
from datetime import date
from fractions import Fraction
from pathlib import Path

# rule id: (name, dimension, default weight)
RULES = {
    "DQ001": ("Null or empty required field", "Completeness", 3),
    "DQ002": ("Placeholder value", "Completeness", 1),
    "DQ003": ("Exact duplicate key", "Uniqueness", 3),
    "DQ004": ("Near duplicate key", "Uniqueness", 2),
    "DQ005": ("Orphan record", "Consistency", 3),
    "DQ006": ("Parent without children", "Consistency", 1),
    "DQ007": ("Invalid code", "Validity", 2),
    "DQ008": ("Format violation", "Validity", 2),
    "DQ009": ("Out of range", "Validity", 2),
    "DQ010": ("Date order", "Consistency", 2),
    "DQ011": ("Mixed storage types", "Validity", 2),
    "DQ012": ("Stale table", "Timeliness", 1),
}
OPTIONAL_WEIGHT = 1
PLACEHOLDERS = {"N/A", "NA", "NULL", "NONE", "TBD", "UNKNOWN", "-", "?"}
STOP_TOKENS = {"inc", "incorporated", "llc", "ltd", "limited", "corp",
               "corporation", "co", "company"}
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


class RuleError(Exception):
    """Bad file, unknown name, or bad rule. The CLI maps it to exit code 2."""


def connect_ro(path):
    """Open the database read-only."""
    p = Path(path)
    if not p.is_file():
        raise RuleError(f"database not found: {path}")
    return sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)


def parse_date(value):
    """Return a date for a strict YYYY-MM-DD string, else None."""
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def normalize(value):
    """Casefold, turn punctuation into spaces, drop company suffixes."""
    text = re.sub(r"[^\w\s]", " ", str(value).casefold())
    return " ".join(t for t in text.split() if t not in STOP_TOKENS)


def _sort_key(v):
    return (v is not None, type(v).__name__, v if v is not None else 0)


def _sample(v):
    return v if isinstance(v, (int, str)) else str(v)


def _to_number(v):
    if isinstance(v, (int, float)):
        x = float(v)
    elif isinstance(v, str):
        try:
            x = float(v.strip())
        except ValueError:
            return None
    else:
        return None
    return x if math.isfinite(x) else None


class Profiler:
    def __init__(self, conn, rules, as_of, max_null_rate=Fraction("0.20")):
        self.conn = conn
        self.rules = rules
        self.as_of = as_of
        self.max_null = Fraction(max_null_rate)
        self.checks = []
        self.cols = {}
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'")]
        for t in names:
            self.cols[t] = {r[0] for r in conn.execute(
                "SELECT name FROM pragma_table_info(?)", (t,))}
        self.weights = {}
        for k, w in (rules.get("weights") or {}).items():
            if isinstance(w, bool) or not isinstance(w, int) or w <= 0:
                raise RuleError(f"weight for {k} must be a positive integer")
            self.weights[k] = w

    # name checks
    def table(self, name):
        if not isinstance(name, str) or '"' in name:
            raise RuleError(f"invalid table name: {name!r}")
        if name not in self.cols:
            raise RuleError(f"unknown table: {name}")
        return '"' + name + '"'

    def col(self, table, name):
        qt = self.table(table)
        if not isinstance(name, str) or '"' in name:
            raise RuleError(f"invalid column name: {name!r}")
        if name not in self.cols[table]:
            raise RuleError(f"unknown column: {table}.{name}")
        return qt, '"' + name + '"'

    def id_expr(self, table):
        pk = (self.rules["tables"].get(table) or {}).get("pk")
        return self.col(table, pk)[1] if pk else "rowid"

    def fetch(self, table, columns):
        """Return rows as (id, value, ...) tuples. Names are checked first."""
        qcols = [self.col(table, c)[1] for c in columns]
        sel = ", ".join(qcols)
        sql = f"SELECT {self.id_expr(table)}, {sel} FROM {self.table(table)}"
        return self.conn.execute(sql).fetchall()

    def weight(self, rule, default=None):
        return self.weights.get(rule, RULES[rule][2] if default is None else default)

    def add(self, rule, key, table, weight, rows, bad_ids):
        if rows == 0:
            return  # a check with N = 0 is not counted
        failing = len(bad_ids)
        self.checks.append({
            "key": key, "rule": rule, "table": table, "weight": weight,
            "rows": rows, "failing": failing,
            "score": Fraction(100 * (rows - failing), rows),
            "samples": [_sample(v) for v in sorted(bad_ids, key=_sort_key)[:5]],
        })

    def run(self):
        tables = self.rules.get("tables")
        if not isinstance(tables, dict):
            raise RuleError("rules file needs a 'tables' object")
        for t, cfg in tables.items():
            self.table(t)
            self.run_table(t, cfg or {})
        for rel in self.rules.get("relations", []):
            self.run_relation(rel)
        for d in self.rules.get("date_order", []):
            self.run_date_order(d)
        return self.checks

    def run_table(self, t, cfg):
        for c in cfg.get("required", []):
            self.nulls(t, c, False)
        for c in cfg.get("optional", []):
            self.nulls(t, c, True)
        for c in cfg.get("text_columns", []):
            self.placeholder(t, c)
        if cfg.get("duplicate_key"):
            self.duplicates(t, cfg["duplicate_key"])
        for c, codes in cfg.get("codes", {}).items():
            self.codes(t, c, codes)
        for c, pattern in cfg.get("formats", {}).items():
            self.format(t, c, pattern)
        for c, bounds in cfg.get("ranges", {}).items():
            self.range(t, c, bounds)
        for c in cfg.get("mixed_types", []):
            self.mixed(t, c)
        if cfg.get("freshness"):
            self.stale(t, cfg["freshness"])

    # DQ001
    def nulls(self, t, c, optional):
        rows = self.fetch(t, [c])
        bad = [r[0] for r in rows if r[1] is None
               or (isinstance(r[1], str) and not r[1].strip())]
        if optional:
            if rows and Fraction(len(bad), len(rows)) <= self.max_null:
                bad = []
            w = self.weights.get("DQ001.optional", OPTIONAL_WEIGHT)
        else:
            w = self.weight("DQ001")
        self.add("DQ001", f"DQ001:{t}.{c}", t, w, len(rows), bad)

    # DQ002
    def placeholder(self, t, c):
        rows = [r for r in self.fetch(t, [c]) if r[1] is not None]
        bad = [r[0] for r in rows if str(r[1]).strip().upper() in PLACEHOLDERS]
        self.add("DQ002", f"DQ002:{t}.{c}", t, self.weight("DQ002"), len(rows), bad)

    # DQ003 and DQ004
    def duplicates(self, t, key_cols):
        rows = self.fetch(t, key_cols)
        total = len(rows)
        rows = [r for r in rows if None not in r[1:]]
        name = f"{t}.{'+'.join(key_cols)}"
        exact, near = {}, {}
        for r in rows:
            exact.setdefault(r[1:], []).append(r[0])
            near.setdefault(tuple(normalize(v) for v in r[1:]), []).append((r[0], r[1:]))
        bad3 = [i for ids in exact.values() for i in sorted(ids, key=_sort_key)[1:]]
        bad4 = []
        for grp in near.values():
            if len({raw for _, raw in grp}) >= 2:
                bad4 += sorted((i for i, _ in grp), key=_sort_key)[1:]
        self.add("DQ003", f"DQ003:{name}", t, self.weight("DQ003"), total, bad3)
        self.add("DQ004", f"DQ004:{name}", t, self.weight("DQ004"), total, bad4)

    # DQ005 and DQ006
    def split_ref(self, ref):
        parts = ref.split(".", 1) if isinstance(ref, str) else []
        if len(parts) != 2:
            raise RuleError(f"reference must look like table.column: {ref!r}")
        self.col(*parts)
        return parts

    def run_relation(self, rel):
        ct, cc = self.split_ref(rel.get("child"))
        pt, pc = self.split_ref(rel.get("parent"))
        parents = self.fetch(pt, [pc])
        parent_vals = {r[1] for r in parents if r[1] is not None}
        children = [r for r in self.fetch(ct, [cc]) if r[1] is not None]
        bad = [r[0] for r in children if r[1] not in parent_vals]
        self.add("DQ005", f"DQ005:{ct}.{cc}", ct, self.weight("DQ005"), len(children), bad)
        if rel.get("expect_children"):
            child_vals = {r[1] for r in children}
            bad = [r[0] for r in parents if r[1] not in child_vals]
            self.add("DQ006", f"DQ006:{pt}.{pc}", pt, self.weight("DQ006"), len(parents), bad)

    # DQ007
    def codes(self, t, c, codes):
        if isinstance(codes, dict):
            ct, cc = self.col(codes.get("table"), codes.get("column"))
            allowed = {r[0] for r in self.conn.execute(f"SELECT {cc} FROM {ct}")}
        elif isinstance(codes, list):
            allowed = set(codes)
        else:
            raise RuleError(f"codes for {t}.{c} must be a list or a table reference")
        rows = [r for r in self.fetch(t, [c]) if r[1] is not None]
        bad = [r[0] for r in rows
               if not (isinstance(r[1], str) and not r[1].strip()) and r[1] not in allowed]
        self.add("DQ007", f"DQ007:{t}.{c}", t, self.weight("DQ007"), len(rows), bad)

    # DQ008
    def format(self, t, c, pattern):
        if pattern == "@date":
            ok = lambda v: parse_date(str(v)) is not None
        else:
            try:
                rx = re.compile(pattern)
            except (re.error, TypeError) as e:
                raise RuleError(f"bad regex for {t}.{c}: {e}")
            ok = lambda v: rx.fullmatch(str(v)) is not None
        rows = [r for r in self.fetch(t, [c]) if r[1] is not None]
        bad = [r[0] for r in rows if not ok(r[1])]
        self.add("DQ008", f"DQ008:{t}.{c}", t, self.weight("DQ008"), len(rows), bad)

    # DQ009
    def range(self, t, c, bounds):
        lo, hi = bounds.get("min"), bounds.get("max")
        for b in (lo, hi):
            if b is not None and (isinstance(b, bool) or not isinstance(b, (int, float))):
                raise RuleError(f"range bounds for {t}.{c} must be numbers")
        nums = [(r[0], _to_number(r[1])) for r in self.fetch(t, [c])]
        nums = [(i, x) for i, x in nums if x is not None]
        bad = [i for i, x in nums
               if (lo is not None and x < lo) or (hi is not None and x > hi)]
        self.add("DQ009", f"DQ009:{t}.{c}", t, self.weight("DQ009"), len(nums), bad)

    # DQ010
    def run_date_order(self, d):
        t, a, b = d.get("table"), d.get("first"), d.get("second")
        pairs = [(r[0], parse_date(r[1]), parse_date(r[2])) for r in self.fetch(t, [a, b])]
        pairs = [p for p in pairs if p[1] and p[2]]
        bad = [i for i, x, y in pairs if x > y]
        self.add("DQ010", f"DQ010:{t}.{a}<={b}", t, self.weight("DQ010"), len(pairs), bad)

    # DQ011
    def mixed(self, t, c):
        qt, qc = self.col(t, c)
        sql = f"SELECT {self.id_expr(t)}, typeof({qc}) FROM {qt}"
        rows = [(i, "numeric" if k in ("integer", "real") else k)
                for i, k in self.conn.execute(sql) if k != "null"]
        counts = Counter(k for _, k in rows)
        bad = []
        if counts:
            dominant = min(counts, key=lambda k: (-counts[k], k))
            bad = [i for i, k in rows if k != dominant]
        self.add("DQ011", f"DQ011:{t}.{c}", t, self.weight("DQ011"), len(rows), bad)

    # DQ012
    def stale(self, t, cfg):
        c, limit = cfg.get("column"), cfg.get("max_age_days")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise RuleError(f"freshness for {t} needs an integer max_age_days")
        dates = []
        for r in self.fetch(t, [c]):
            m = re.match(r"(\d{4}-\d{2}-\d{2})(?:[ T]|$)", r[1]) if isinstance(r[1], str) else None
            d = parse_date(m.group(1)) if m else None
            if d:
                dates.append(d)
        stale = not dates or (self.as_of - max(dates)).days > limit
        self.add("DQ012", f"DQ012:{t}.{c}", t, self.weight("DQ012"), 1, [0] if stale else [])
        if stale:
            self.checks[-1]["samples"] = []  # no failing row to show
