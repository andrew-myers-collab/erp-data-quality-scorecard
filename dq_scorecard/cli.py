"""Command line interface. Exit codes: 0 ok, 1 below --fail-under, 2 error."""
import argparse
import json
import sqlite3
import sys
from datetime import date
from fractions import Fraction
from pathlib import Path

from . import csv_input, report, sample, scoring, suggest
from .engine import ALL_RULES, RULES, Profiler, RuleError, connect_ro, parse_date

TOP = 5


def profile(db, rules_path, as_of=None, max_null_rate="0.20", csv_dir=None):
    """Return the scorecard dict for a database (or a CSV folder) and a rule file."""
    if (db is None) == (csv_dir is None):
        raise RuleError("give exactly one of --db and --csv-dir")
    try:
        rules = json.loads(Path(rules_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RuleError(f"cannot read rules file: {e}")
    if not isinstance(rules, dict):
        raise RuleError("rules file must hold a JSON object")
    text = as_of or rules.get("as_of")
    day = date.today() if text is None else parse_date(text)
    if day is None:
        raise RuleError(f"as-of date must be YYYY-MM-DD: {text!r}")
    try:
        max_null = Fraction(str(max_null_rate))
    except ValueError:
        raise RuleError(f"bad --max-null-rate: {max_null_rate}")
    if not 0 <= max_null <= 1:
        raise RuleError("--max-null-rate must be between 0 and 1")
    conn = connect_ro(db) if csv_dir is None else csv_input.load(csv_dir)
    try:
        checks = Profiler(conn, rules, day, max_null).run()
    except (TypeError, AttributeError, KeyError) as e:
        raise RuleError(f"bad rules file structure: {e!r}")
    finally:
        conn.close()
    return scoring.build(checks, day)


def summary(card):
    lines = [f"As of: {card['as_of']}",
             f"Overall score: {card['overall']}  Grade: {card['grade']}", "Dimensions:"]
    lines += [f"  {d}: {s}" for d, s in card["dimensions"].items()]
    lines.append(f"Worst {TOP} checks (by weight x points lost):")
    for c in card["checks"][:TOP]:
        lines.append(f"  {c['key']}  {c['failing']} of {c['rows']} failing  score {c['score']}")
    return "\n".join(lines)


def write_outputs(card, html_path, json_path):
    Path(html_path).write_text(report.render(card), encoding="utf-8")
    Path(json_path).write_text(scoring.to_json(card) + "\n", encoding="utf-8")


def cmd_profile(a):
    card = profile(a.db, a.rules, a.as_of, a.max_null_rate, a.csv_dir)
    write_outputs(card, a.out, a.json)
    print(summary(card))
    print(f"HTML report: {a.out}\nJSON file: {a.json}")
    if a.fail_under is not None:
        try:
            limit = Fraction(a.fail_under)
        except ValueError:
            raise RuleError(f"bad --fail-under: {a.fail_under}")
        if Fraction(str(card["overall"])) < limit:
            print(f"FAIL: overall {card['overall']} is below {a.fail_under}")
            return 1
    return 0


def cmd_generate(a):
    db, rules, planted = sample.generate(a.out, a.seed)
    print(f"Wrote {db}\nWrote {rules}\nWrote {planted}")
    return 0


def cmd_suggest(a):
    rules = suggest.suggest(a.db)
    print("DRAFT: review every rule before use", file=sys.stderr)
    text = suggest.to_text(rules)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0


def cmd_list(a):
    print(f"{'ID':<7}{'Name':<32}{'Dimension':<14}Weight")
    for rid, (name, dim, weight) in (ALL_RULES if a.all else RULES).items():
        print(f"{rid:<7}{name:<32}{dim:<14}{weight}")
    print("Note: DQ001 optional columns use weight 1.")
    return 0


def cmd_demo(_):
    out = Path("demo_out")
    db, rules, _planted = sample.generate(out, 7)
    conn = connect_ro(db)
    print(f"Database: {db.resolve()}")
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall():
        count = conn.execute('SELECT COUNT(*) FROM "%s"' % name.replace('"', '""')).fetchone()[0]
        print(f"  {name}: {count} rows")
    conn.close()
    card = profile(db, rules)
    write_outputs(card, out / "report.html", out / "scorecard.json")
    print(summary(card))
    print(f"HTML report: {(out / 'report.html').resolve()}")
    return 0


def parser():
    p = argparse.ArgumentParser(prog="dq_scorecard", description="ERP data quality scorecard")
    sub = p.add_subparsers(dest="command", required=True)
    g = sub.add_parser("generate-sample", help="write a synthetic database and rule file")
    g.add_argument("--out", required=True)
    g.add_argument("--seed", type=int, default=7)
    g.set_defaults(func=cmd_generate)
    ls = sub.add_parser("list-rules", help="print the rule catalog")
    ls.add_argument("--all", action="store_true", help="include rules that need a new rule-file key")
    ls.set_defaults(func=cmd_list)
    sg = sub.add_parser("suggest-rules", help="draft a rule file from a database")
    sg.add_argument("--db", required=True)
    sg.add_argument("--out")
    sg.set_defaults(func=cmd_suggest)
    r = sub.add_parser("profile", help="score a database")
    r.add_argument("--db")
    r.add_argument("--csv-dir")
    r.add_argument("--rules", required=True)
    r.add_argument("--as-of")
    r.add_argument("--max-null-rate", default="0.20")
    r.add_argument("--fail-under")
    r.add_argument("--out", default="report.html")
    r.add_argument("--json", default="scorecard.json")
    r.set_defaults(func=cmd_profile)
    sub.add_parser("demo", help="generate a sample and profile it").set_defaults(func=cmd_demo)
    return p


def main(argv=None):
    try:
        args = parser().parse_args(argv)
    except SystemExit as e:  # argparse exits 2 on a usage error
        return e.code if isinstance(e.code, int) else 2
    try:
        return args.func(args)
    except (RuleError, sqlite3.Error, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
