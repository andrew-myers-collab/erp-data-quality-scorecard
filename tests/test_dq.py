import contextlib
import io
import json
import re
import sqlite3
import tempfile
import unittest
from datetime import date
from fractions import Fraction
from pathlib import Path

from dq_scorecard import cli, report, sample, scoring
from dq_scorecard.engine import Profiler, RuleError, connect_ro, normalize

AS_OF = date(2026, 6, 30)


def run(sql, rules, max_null="0.20", as_of=AS_OF):
    """Profile a tiny in-memory database. Return {key: check}."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(sql)
    checks = Profiler(conn, rules, as_of, Fraction(max_null)).run()
    conn.close()
    return {c["key"]: c for c in checks}


def one(sql, rules, key, **kw):
    return run(sql, rules, **kw)[key]


def tables(**cfg):
    return {"tables": {"t": {"pk": "id", **cfg}}}


def make(values, col="v"):
    """Create table t(id, v) with the given values."""
    rows = ";".join(f"INSERT INTO t VALUES({i}, {v})" for i, v in enumerate(values, 1))
    return f"CREATE TABLE t(id INTEGER PRIMARY KEY, {col}); {rows};"


def cli_run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class RuleTests(unittest.TestCase):
    def test_dq001_null_vs_empty(self):
        c = one(make(["NULL", "''", "'  '", "'x'"]), tables(required=["v"]), "DQ001:t.v")
        self.assertEqual((c["rows"], c["failing"], c["samples"]), (4, 3, [1, 2, 3]))

    def test_dq001_zero_is_not_empty(self):
        c = one(make(["0", "'x'"]), tables(required=["v"]), "DQ001:t.v")
        self.assertEqual(c["failing"], 0)

    def test_dq002_placeholder(self):
        sql = make(["'n/a'", "' tbd '", "'-'", "'?'", "'Austin'", "NULL"])
        c = one(sql, tables(text_columns=["v"]), "DQ002:t.v")
        self.assertEqual((c["rows"], c["failing"]), (5, 4))

    def test_dq003_null_key_skipped(self):
        sql = make(["'a'", "'a'", "'a'", "NULL", "NULL", "'b'"])
        c = one(sql, tables(duplicate_key=["v"]), "DQ003:t.v")
        self.assertEqual((c["rows"], c["failing"], c["samples"]), (6, 2, [2, 3]))

    def test_dq003_case_is_raw(self):
        c = one(make(["'A'", "'a'"]), tables(duplicate_key=["v"]), "DQ003:t.v")
        self.assertEqual(c["failing"], 0)

    def test_dq004_needs_two_raw_keys(self):
        r = run(make(["'Acme Inc.'", "'Acme Inc.'", "'ACME, INC'", "'Zed LLC'", "'Zed LLC'"]),
                tables(duplicate_key=["v"]))
        self.assertEqual(r["DQ003:t.v"]["failing"], 2)
        self.assertEqual(r["DQ004:t.v"]["failing"], 2)  # 3 rows, 2 distinct raw; Zed pair excluded

    def test_dq004_exact_pair_alone_does_not_fire(self):
        r = run(make(["'Zed LLC'", "'Zed LLC'"]), tables(duplicate_key=["v"]))
        self.assertEqual(r["DQ004:t.v"]["failing"], 0)

    def test_dq005_null_child_not_orphan(self):
        sql = ("CREATE TABLE p(id INTEGER PRIMARY KEY); INSERT INTO p VALUES(1),(2);"
               "CREATE TABLE c(id INTEGER PRIMARY KEY, pid); "
               "INSERT INTO c VALUES(1,1),(2,NULL),(3,9),(4,2);")
        rules = {"tables": {}, "relations": [{"child": "c.pid", "parent": "p.id"}]}
        c = one(sql, rules, "DQ005:c.pid")
        self.assertEqual((c["rows"], c["failing"], c["samples"]), (3, 1, [3]))

    def test_dq006_parent_without_children(self):
        sql = ("CREATE TABLE p(id INTEGER PRIMARY KEY); INSERT INTO p VALUES(1),(2),(3);"
               "CREATE TABLE c(id INTEGER PRIMARY KEY, pid); INSERT INTO c VALUES(1,1);")
        rel = {"child": "c.pid", "parent": "p.id", "expect_children": True}
        r = run(sql, {"tables": {}, "relations": [rel]})
        self.assertEqual((r["DQ006:p.id"]["rows"], r["DQ006:p.id"]["failing"]), (3, 2))
        rel["expect_children"] = False
        self.assertNotIn("DQ006:p.id", run(sql, {"tables": {}, "relations": [rel]}))

    def test_dq007_codes_list_and_table(self):
        sql = make(["'EA'", "'ea'", "'XX'", "''", "NULL"]) + \
            "CREATE TABLE u(code); INSERT INTO u VALUES('EA'),('CS');"
        c = one(sql, tables(codes={"v": ["EA", "CS"]}), "DQ007:t.v")
        self.assertEqual((c["rows"], c["failing"]), (4, 2))  # 'ea' and 'XX'
        c = one(sql, tables(codes={"v": {"table": "u", "column": "code"}}), "DQ007:t.v")
        self.assertEqual(c["failing"], 2)

    def test_dq008_regex_and_date(self):
        sql = make(["'12345'", "'1234'", "'12345-6789'", "'123456'"])
        c = one(sql, tables(formats={"v": r"^\d{5}(-\d{4})?$"}), "DQ008:t.v")
        self.assertEqual(c["failing"], 2)
        sql = make(["'2026-02-28'", "'2026-02-30'", "'03/04/2026'", "'2026-1-1'"])
        c = one(sql, tables(formats={"v": "@date"}), "DQ008:t.v")
        self.assertEqual(c["failing"], 3)

    def test_dq009_range_skips_text(self):
        sql = make(["-1", "0", "5", "11", "'abc'", "'7'", "NULL"])
        c = one(sql, tables(ranges={"v": {"min": 0, "max": 10}}), "DQ009:t.v")
        self.assertEqual((c["rows"], c["failing"], c["samples"]), (5, 2, [1, 4]))

    def test_dq010_date_order(self):
        sql = ("CREATE TABLE t(id INTEGER PRIMARY KEY, a, b); INSERT INTO t VALUES"
               "(1,'2026-01-02','2026-01-01'),(2,'2026-01-01','2026-01-01'),"
               "(3,'bad','2026-01-01'),(4,'2026-01-01',NULL);")
        c = one(sql, {"tables": {}, "date_order": [{"table": "t", "first": "a", "second": "b"}]},
                "DQ010:t.a<=b")
        self.assertEqual((c["rows"], c["failing"], c["samples"]), (2, 1, [1]))

    def test_dq011_integer_and_real_one_class(self):
        c = one(make(["1", "2.5", "3", "'x'", "NULL"]), tables(mixed_types=["v"]), "DQ011:t.v")
        self.assertEqual((c["rows"], c["failing"], c["samples"]), (4, 1, [4]))

    def test_dq011_tie_goes_alphabetical(self):
        c = one(make(["1", "'x'"]), tables(mixed_types=["v"]), "DQ011:t.v")
        self.assertEqual(c["samples"], [2])  # numeric sorts before text, so text fails

    def test_dq012_stale(self):
        fresh = {"v": {"column": "v", "max_age_days": 30}}
        sql = make(["'2026-06-01'", "'garbage'"])
        self.assertEqual(one(sql, tables(freshness=fresh["v"]), "DQ012:t.v")["failing"], 0)
        sql = make(["'2026-05-30'"])
        c = one(sql, tables(freshness=fresh["v"]), "DQ012:t.v")
        self.assertEqual((c["rows"], c["failing"]), (1, 1))


class NormalizeTests(unittest.TestCase):
    def test_suffix_removed(self):
        self.assertEqual(normalize("Acme Supply Inc."), "acme supply")
        self.assertEqual(normalize("Acme Corporation Ltd"), "acme")

    def test_punctuation(self):
        self.assertEqual(normalize("A.B.-C,  D"), "a b c d")

    def test_case(self):
        self.assertEqual(normalize("ACME"), normalize("acme"))


class OptionalTests(unittest.TestCase):
    def test_rate_boundary(self):
        def check(nulls):
            vals = ["NULL"] * nulls + ["'x'"] * (1000 - nulls)
            return one(make(vals), tables(optional=["v"]), "DQ001:t.v")
        self.assertEqual(check(200)["failing"], 0)  # 20.0 percent
        self.assertEqual(check(201)["failing"], 201)  # 20.1 percent

    def test_optional_weight_is_one(self):
        self.assertEqual(one(make(["NULL"]), tables(optional=["v"]), "DQ001:t.v")["weight"], 1)


class ScoringTests(unittest.TestCase):
    def fixture(self):
        # three checks: (weight, rows, failing) = (3, 10, 1), (1, 4, 2), (2, 5, 0)
        def chk(key, rule, table, w, n, f):
            return {"key": key, "rule": rule, "table": table, "weight": w, "rows": n,
                    "failing": f, "score": Fraction(100 * (n - f), n), "samples": []}
        return [chk("a", "DQ001", "t1", 3, 10, 1), chk("b", "DQ002", "t1", 1, 4, 2),
                chk("c", "DQ003", "t2", 2, 5, 0)]

    def test_check_score(self):
        self.assertEqual(self.fixture()[0]["score"], 90)

    def test_zero_rows_not_counted(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY, v);")
        p = Profiler(conn, tables(required=["v"]), AS_OF)
        self.assertEqual(p.run(), [])
        conn.close()

    def test_weight_override(self):
        rules = {**tables(required=["v"]), "weights": {"DQ001": 7}}
        self.assertEqual(one(make(["NULL"]), rules, "DQ001:t.v")["weight"], 7)

    def test_table_dimension_overall_by_hand(self):
        card = scoring.build(self.fixture(), AS_OF)
        # t1: (3*90 + 1*50) / 4 = 80 ; t2: 100 ; dimensions: Completeness (270+50)/4 = 80
        # overall: (270 + 50 + 200) / 6 = 86.666... -> 86.7
        self.assertEqual(card["tables"], {"t1": "80.0", "t2": "100.0"})
        self.assertEqual(card["dimensions"]["Completeness"], "80.0")
        self.assertEqual(card["dimensions"]["Uniqueness"], "100.0")
        self.assertEqual(card["overall"], "86.7")
        self.assertEqual(card["grade"], "B")

    def test_round_half_up(self):
        self.assertEqual(scoring.round1(Fraction(1005, 100)), "10.1")
        self.assertEqual(scoring.round1(Fraction(1004, 100)), "10.0")
        self.assertEqual(scoring.round1(Fraction(8995, 100)), "90.0")

    def test_grade_boundaries(self):
        got = [scoring.grade(s) for s in ("95.0", "94.9", "85.0", "84.9", "70.0", "69.9", "50.0", "49.9")]
        self.assertEqual(got, ["A", "B", "B", "C", "C", "D", "D", "F"])

    def test_no_checks_is_error(self):
        with self.assertRaises(RuleError):
            scoring.build([], AS_OF)


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "t.db"
        conn = sqlite3.connect(self.db)
        conn.executescript(make(["'a'", "NULL"]))
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def code(self, rules):
        path = self.dir / "r.json"
        path.write_text(json.dumps(rules), encoding="utf-8")
        return cli_run(["profile", "--db", str(self.db), "--rules", str(path),
                        "--out", str(self.dir / "o.html"), "--json", str(self.dir / "o.json")])[0]

    def test_ok_baseline(self):
        self.assertEqual(self.code(tables(required=["v"])), 0)

    def test_unknown_table_exits_2(self):
        self.assertEqual(self.code({"tables": {"nope": {"required": ["v"]}}}), 2)

    def test_unknown_column_exits_2(self):
        self.assertEqual(self.code(tables(required=["nope"])), 2)

    def test_quote_in_name_rejected(self):
        self.assertEqual(self.code(tables(required=['v" FROM t; --'])), 2)
        self.assertEqual(self.code({"tables": {'t"': {}}}), 2)

    def test_database_is_read_only(self):
        conn = connect_ro(self.db)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("INSERT INTO t VALUES(99, 'x')")
        conn.close()

    def test_missing_database_exits_2(self):
        rules = self.dir / "r.json"
        rules.write_text(json.dumps(tables(required=["v"])), encoding="utf-8")
        code = cli_run(["profile", "--db", str(self.dir / "none.db"), "--rules", str(rules)])[0]
        self.assertEqual(code, 2)


class SampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.db, cls.rules, cls.planted = sample.generate(cls.dir / "a", 7)
        cls.card = cli.profile(cls.db, cls.rules)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_same_seed_same_bytes(self):
        db2, rules2, planted2 = sample.generate(self.dir / "b", 7)
        for a, b in ((self.db, db2), (self.rules, rules2), (self.planted, planted2)):
            self.assertEqual(a.read_bytes(), b.read_bytes())

    def test_planted_counts_match(self):
        want = json.loads(self.planted.read_text())["failing"]
        got = {c["key"]: c["failing"] for c in self.card["checks"]}
        self.assertEqual(got, want)

    def test_controls_do_not_fire(self):
        controls = json.loads(self.planted.read_text())["controls"]
        self.assertGreaterEqual(len(controls), 7)
        got = {c["key"]: c["failing"] for c in self.card["checks"]}
        for key in controls:
            self.assertEqual(got[key], 0, key)

    def test_demo_score_band(self):
        self.assertTrue(70 <= Fraction(str(self.card["overall"])) <= 95)

    def test_row_counts(self):
        conn = connect_ro(self.db)
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("customers", "items", "orders", "order_lines", "price_list", "uom_codes")}
        conn.close()
        self.assertEqual(counts, {"customers": 500, "items": 300, "orders": 1200,
                                  "order_lines": 3000, "price_list": 300, "uom_codes": 6})


class ReportTests(unittest.TestCase):
    def test_html_is_offline_and_escaped(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript("CREATE TABLE t(id TEXT PRIMARY KEY, v); INSERT INTO t VALUES('<b>k</b>', NULL);")
        checks = Profiler(conn, tables(required=["v"]), AS_OF).run()
        conn.close()
        html = report.render(scoring.build(checks, AS_OF))
        self.assertNotIn("http", html)
        self.assertNotIn("<script", html.lower())
        self.assertIn("&lt;b&gt;k&lt;/b&gt;", html)
        self.assertNotIn("<b>k</b>", html)

    def test_sample_report_has_no_external_reference(self):
        with tempfile.TemporaryDirectory() as d:
            db, rules, _ = sample.generate(d, 7)
            html = report.render(cli.profile(db, rules))
        for bad in ("http", "<script", "<link", "src=", "url("):
            self.assertNotIn(bad, html)
        self.assertIn("<svg", html)

    def test_json_matches_summary(self):
        with tempfile.TemporaryDirectory() as d:
            db, rules, _ = sample.generate(d, 7)
            code, out, _ = cli_run(["profile", "--db", str(db), "--rules", str(rules),
                                    "--out", f"{d}/r.html", "--json", f"{d}/s.json"])
            data = json.loads(Path(d, "s.json").read_text())
            shown = re.search(r"Overall score: (\S+)", out).group(1)
            self.assertEqual(code, 0)
            self.assertEqual(str(data["overall"]), shown)
            self.assertEqual(set(data), {"as_of", "overall", "grade", "dimensions", "tables", "checks"})
            self.assertEqual(set(data["checks"][0]),
                             {"key", "rule", "table", "weight", "rows", "failing", "score", "samples"})


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.db, cls.rules, _ = sample.generate(cls.dir, 7)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def profile(self, *extra, rules=None):
        return cli_run(["profile", "--db", str(self.db), "--rules", str(rules or self.rules),
                        "--out", str(self.dir / "r.html"), "--json", str(self.dir / "s.json"), *extra])

    def test_fail_under(self):
        self.assertEqual(self.profile("--fail-under", "99")[0], 1)
        self.assertEqual(self.profile("--fail-under", "50")[0], 0)

    def test_as_of_override_changes_timeliness(self):
        _, out, _ = self.profile("--as-of", "2026-06-30")
        _, out2, _ = self.profile("--as-of", "2026-01-01")
        self.assertNotEqual(out, out2)

    def test_bad_as_of_exits_2(self):
        self.assertEqual(self.profile("--as-of", "30/06/2026")[0], 2)

    def test_bad_regex_exits_2(self):
        rules = json.loads(self.rules.read_text())
        rules["tables"]["customers"]["formats"]["postal_code"] = "(["
        path = self.dir / "bad.json"
        path.write_text(json.dumps(rules))
        self.assertEqual(self.profile(rules=path)[0], 2)

    def test_list_rules_shows_12(self):
        code, out, _ = cli_run(["list-rules"])
        ids = re.findall(r"^DQ\d{3}\b", out, re.M)
        self.assertEqual((code, len(ids), len(set(ids))), (0, 12, 12))

    def test_generate_sample_command(self):
        code, _, _ = cli_run(["generate-sample", "--out", str(self.dir / "gen"), "--seed", "3"])
        self.assertEqual(code, 0)
        self.assertTrue((self.dir / "gen" / "planted.json").is_file())


if __name__ == "__main__":
    unittest.main()
