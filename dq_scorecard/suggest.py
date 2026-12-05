"""Draft a rule file from a SQLite database. A person must review the draft."""
import json
from fractions import Fraction

from .engine import ISO, connect_ro, parse_with

DATE_SHARE = Fraction(95, 100)
OPTIONAL_MAX = Fraction(1, 2)
CODE_MIN_ROWS = 50
CODE_MAX_DISTINCT = 12
CODE_MIN_SHARE = Fraction(1, 100)


def blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def suggest(db):
    """Return the draft rule dict for a database file."""
    conn = connect_ro(db)
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        data = {}
        for t in names:
            if '"' in t:
                continue
            cols = [r[0] for r in conn.execute("SELECT name FROM pragma_table_info(?)", (t,))
                    if '"' not in r[0]]
            if not cols:
                continue
            qs = ", ".join('"' + c + '"' for c in cols)
            rows = conn.execute(f'SELECT {qs} FROM "{t}"').fetchall()
            if rows:
                data[t] = (cols, rows)
    finally:
        conn.close()
    tables, pks = {}, {}
    for t, (cols, rows) in data.items():
        cfg = table_rules(cols, rows)
        if cfg:
            tables[t] = cfg
        if "pk" in cfg:
            pks[t] = cfg["pk"]
    rels = []
    for t in sorted(tables):
        for c in data[t][0]:
            if c.lower().endswith("_id") and c != pks.get(t):
                for p in sorted(pks):
                    if p != t and pks[p] == c:
                        rels.append({"child": f"{t}.{c}", "parent": f"{p}.{c}", "expect_children": False})
    out = {"tables": tables}
    if rels:
        out["relations"] = rels
    return out


def table_rules(cols, rows):
    n = len(rows)
    cfg = {}
    values = {c: [r[i] for r in rows] for i, c in enumerate(cols)}
    nulls = {c: sum(1 for v in vs if blank(v)) for c, vs in values.items()}
    unique = [c for c in cols if nulls[c] == 0 and len(set(values[c])) == n]
    if unique:
        cfg["pk"] = next((c for c in unique if c.lower().endswith("_id")), unique[0])
    required = [c for c in cols if nulls[c] == 0]
    optional = [c for c in cols if 0 < nulls[c] and Fraction(nulls[c], n) <= OPTIONAL_MAX]
    if required:
        cfg["required"] = required
    if optional:
        cfg["optional"] = optional
    formats, codes = {}, {}
    for c in cols:
        vals = [v for v in values[c] if v is not None]
        if not vals or not all(isinstance(v, str) for v in vals):
            continue  # only text columns
        ok = sum(1 for v in vals if parse_with(v, [ISO]) is not None)
        if Fraction(ok, len(vals)) >= DATE_SHARE:
            formats[c] = "@date"
            continue
        counts = {}
        for v in vals:
            if v.strip():
                counts[v] = counts.get(v, 0) + 1
        if 2 <= len(counts) <= CODE_MAX_DISTINCT and n >= CODE_MIN_ROWS and c != cfg.get("pk"):
            keep = sorted(v for v, k in counts.items() if Fraction(k, n) >= CODE_MIN_SHARE)
            if keep:
                codes[c] = keep
    if formats:
        cfg["formats"] = formats
    if codes:
        cfg["codes"] = codes
    return cfg


def to_text(rules):
    return json.dumps(rules, indent=2, sort_keys=True) + "\n"
