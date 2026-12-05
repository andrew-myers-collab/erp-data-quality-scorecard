"""Exact scoring with Fraction. No float."""
import json
import re
from fractions import Fraction

from .engine import ALL_RULES, RuleError

GRADES = [(95, "A"), (85, "B"), (70, "C"), (50, "D")]


class Num(str):
    """A score written as a bare JSON number, such as 92.4."""


def round1(x):
    """Round a Fraction half up to one decimal. Return a Num like '92.4'."""
    n = (Fraction(x) * 10 + Fraction(1, 2)).__floor__()
    return Num(f"{n // 10}.{n % 10}")


def grade(score):
    """Grade a score (Fraction or str). Boundaries are inclusive."""
    s = Fraction(str(score))
    return next((g for lo, g in GRADES if s >= lo), "F")


def weighted(checks):
    return sum(c["weight"] * c["score"] for c in checks) / sum(c["weight"] for c in checks)


def impact(check):
    return check["weight"] * (100 - check["score"])


def build(checks, as_of):
    """Build the scorecard dict from the checks."""
    if not checks:
        raise RuleError("no countable checks: enable at least one rule on a table with rows")
    ordered = sorted(checks, key=lambda c: (-impact(c), c["key"]))
    dims, tables = {}, {}
    for c in ordered:
        dims.setdefault(ALL_RULES[c["rule"]][1], []).append(c)
        tables.setdefault(c["table"], []).append(c)
    overall = round1(weighted(checks))
    return {
        "as_of": as_of.isoformat(),
        "overall": overall,
        "grade": grade(overall),
        "dimensions": {d: round1(weighted(cs)) for d, cs in sorted(dims.items())},
        "tables": {t: round1(weighted(cs)) for t, cs in sorted(tables.items())},
        "checks": [{**c, "score": round1(c["score"])} for c in ordered],
    }


def to_json(card):
    """Write the scorecard as JSON. Num values become bare JSON numbers."""
    def mark(o):
        if isinstance(o, Num):
            return "@@NUM@@" + str(o)
        if isinstance(o, dict):
            return {k: mark(v) for k, v in o.items()}
        if isinstance(o, list):
            return [mark(v) for v in o]
        return o

    text = json.dumps(mark(card), indent=2)
    return re.sub(r'"@@NUM@@(-?\d+\.\d)"', lambda m: m.group(1), text)
