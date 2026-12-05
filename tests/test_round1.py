import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from dq_scorecard import cli, csv_input, sample, suggest
from dq_scorecard.engine import RuleError, levenshtein

from .helpers2 import cli_run, make, make_db, profile_args, run, tables, write_rules


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def csv_dir(self, files):
        folder = self.dir / "csv"
        folder.mkdir(exist_ok=True)
        for name, text in files.items():
            (folder / name).write_bytes(text.encode("utf-8"))  # exact bytes, no CRLF change
        return folder


class CsvFolderTests(TempCase):
    FILES = {
        "customers.csv": "customer_id,name\n1,Acme Demo\n2,Beta Demo\n3,\n",
        "orders.csv": "order_id,customer_id,total\n10,1,5.5\n11,2,7\n12,9,3\n",
        "order_lines.csv": "line_id,order_id,qty\n1,10,2\n2,11,1\n",
    }
    RULES = {"tables": {"customers": {"pk": "customer_id", "required": ["name"]},
                        "orders": {"pk": "order_id"}, "order_lines": {"pk": "line_id"}},
             "relations": [{"child": "orders.customer_id", "parent": "customers.customer_id"}]}

    def test_three_file_folder_profiles(self):
        folder = self.csv_dir(self.FILES)
        card = cli.profile(None, write_rules(self.dir, self.RULES), "2026-06-30", csv_dir=folder)
        got = {c["key"]: (c["rows"], c["failing"]) for c in card["checks"]}
        self.assertEqual(got, {"DQ001:customers.name": (3, 1), "DQ005:orders.customer_id": (3, 1)})
        code, out, _ = cli_run(profile_args(self.dir, self.RULES, "--csv-dir", str(folder)))
        self.assertEqual(code, 0)
        self.assertIn("Overall score", out)

    def test_type_rules_match_sqlite_storage(self):
        folder = self.csv_dir({"t.csv": "id,v\n1,1\n2,2.5\n3,x\n4,\n5,007\n6,-4\n7,1.\n"})
        rules = tables(mixed_types=["v"])
        card = cli.profile(None, write_rules(self.dir, rules), "2026-06-30", csv_dir=folder)
        got = next(c for c in card["checks"] if c["key"] == "DQ011:t.v")
        # same values as SQLite stores them: 007 is an integer, "1." stays text
        want = run(make(["1", "2.5", "'x'", "NULL", "7", "-4", "'1.'"]), rules)["DQ011:t.v"]
        self.assertEqual((got["rows"], got["failing"], got["samples"]),
                         (want["rows"], want["failing"], want["samples"]))
        self.assertEqual(got["failing"], 2)
        conn = csv_input.load(folder)
        kinds = [r[0] for r in conn.execute("SELECT typeof(v) FROM t ORDER BY id")]
        conn.close()
        self.assertEqual(kinds, ["integer", "real", "text", "null", "integer", "integer", "text"])

    def test_bad_header_or_name_exits_2(self):
        folder = self.csv_dir({"t.csv": "id,bad col\n1,2\n"})
        self.assertEqual(cli_run(profile_args(self.dir, tables(), "--csv-dir", str(folder)))[0], 2)
        (folder / "t.csv").write_bytes(b"id,v\n1,2\n")
        (folder / "9bad.csv").write_bytes(b"id,v\n1,2\n")  # file stem breaks the name rule
        self.assertEqual(cli_run(profile_args(self.dir, tables(), "--csv-dir", str(folder)))[0], 2)

    def test_db_with_csv_dir_exits_2(self):
        folder = self.csv_dir({"t.csv": "id,v\n1,2\n"})
        db = make_db(self.dir, make(["1"]))
        args = profile_args(self.dir, tables(required=["v"]), "--db", str(db))
        self.assertEqual(cli_run(args)[0], 0)
        self.assertEqual(cli_run(args + ["--csv-dir", str(folder)])[0], 2)
        neither = profile_args(self.dir, tables(required=["v"]))
        self.assertEqual(cli_run(neither)[0], 2)

    def test_csv_files_unchanged(self):
        folder = self.csv_dir(self.FILES)
        digest = lambda: {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
        before = digest()
        cli_run(profile_args(self.dir, self.RULES, "--csv-dir", str(folder)))
        self.assertEqual(digest(), before)
        self.assertEqual(sorted(before), sorted(self.FILES))

    def test_empty_folder_exits_2(self):
        folder = self.csv_dir({})
        self.assertEqual(cli_run(profile_args(self.dir, tables(), "--csv-dir", str(folder)))[0], 2)
        (folder / "notes.txt").write_text("x")  # only .csv files count
        self.assertEqual(cli_run(profile_args(self.dir, tables(), "--csv-dir", str(folder)))[0], 2)


class SuggestTests(TempCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp0 = tempfile.TemporaryDirectory()
        cls.db, _, _ = sample.generate(cls.tmp0.name, 7)
        cls.draft = suggest.suggest(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.tmp0.cleanup()

    def test_pk_for_each_table(self):
        pks = {t: c["pk"] for t, c in self.draft["tables"].items()}
        self.assertEqual(pks, {"customers": "customer_id", "items": "item_id",
                               "order_lines": "line_id", "orders": "order_id",
                               "price_list": "price_id", "uom_codes": "code"})

    def test_relation_found(self):
        rel = {"child": "orders.customer_id", "parent": "customers.customer_id",
               "expect_children": False}
        self.assertIn(rel, self.draft["relations"])
        self.assertEqual(len(self.draft["relations"]), 4)

    def test_rare_code_left_out(self):
        values = ["'AA'"] * 100 + ["'BB'"] * 99 + ["'XX'"]  # XX is 0.5 percent of rows
        db = make_db(self.dir, make(values))
        draft = suggest.suggest(db)
        self.assertEqual(draft["tables"]["t"]["codes"], {"v": ["AA", "BB"]})

    def test_output_is_deterministic_and_sorted(self):
        a, b = self.dir / "a.json", self.dir / "b.json"
        for path in (a, b):
            code, _, err = cli_run(["suggest-rules", "--db", str(self.db), "--out", str(path)])
            self.assertEqual(code, 0)
            self.assertIn("DRAFT: review every rule before use", err)
        self.assertEqual(a.read_bytes(), b.read_bytes())
        data = json.loads(a.read_text(encoding="utf-8"))
        self.assertEqual(a.read_text(encoding="utf-8"), json.dumps(data, indent=2, sort_keys=True) + "\n")

    def test_profile_accepts_output(self):
        out = self.dir / "draft.json"
        cli_run(["suggest-rules", "--db", str(self.db), "--out", str(out)])
        code, _, _ = cli_run(["profile", "--db", str(self.db), "--rules", str(out),
                              "--out", str(self.dir / "o.html"), "--json", str(self.dir / "o.json")])
        self.assertIn(code, (0, 1))
        self.assertEqual(cli_run(["suggest-rules", "--db", str(self.dir / "none.db")])[0], 2)
        bad = self.dir / "bad.db"
        bad.write_bytes(b"this is not a database" * 50)
        self.assertEqual(cli_run(["suggest-rules", "--db", str(bad)])[0], 2)

    def test_empty_table_gives_no_rules(self):
        sql = make(["'a'", "'b'"]) + "CREATE TABLE e(id INTEGER PRIMARY KEY, v);"
        draft = suggest.suggest(make_db(self.dir, sql))
        self.assertIn("t", draft["tables"])
        self.assertNotIn("e", draft["tables"])


class SimilarKeyTests(TempCase):
    def fire(self, names, distance=2):
        values = [f"'{n}'" for n in names]
        rules = tables(similar_key={"columns": ["v"], "max_distance": distance})
        return run(make(values), rules)["DQ013:t.v"]

    def test_close_pair_fires(self):
        c = self.fire(["Acme Suply", "Acme Supply", "Zed Parts"])
        self.assertEqual((c["rows"], c["failing"], c["samples"], c["weight"]), (3, 1, [2], 1))

    def test_distance_three_does_not_fire(self):
        names = ["Acme Supply", "Acme Sup"]  # distance 3 after normalizing
        self.assertEqual(self.fire(names)["failing"], 0)
        self.assertEqual(self.fire(names, 3)["failing"], 1)

    def test_exact_normalized_pair_does_not_fire(self):
        self.assertEqual(self.fire(["Acme Inc", "ACME, INC."])["failing"], 0)

    def test_blocks_keep_bcme_apart(self):
        self.assertEqual(self.fire(["Acme Supply", "Bcme Supply"])["failing"], 0)

    def test_levenshtein_hand_pairs(self):
        self.assertEqual(levenshtein("kitten", "sitting"), 3)
        self.assertEqual(levenshtein("flaw", "lawn"), 2)
        self.assertEqual(levenshtein("", "abc"), 3)
        self.assertEqual(levenshtein("abc", "abc"), 0)
        self.assertEqual(levenshtein("kitten", "sitting", 1), 2)  # stops once past the limit

    def test_big_block_exits_2(self):
        sql = "CREATE TABLE t(id INTEGER PRIMARY KEY, v); " + \
            "".join(f"INSERT INTO t VALUES({i}, 'Acme{i}');" for i in range(2001))
        db = make_db(self.dir, sql)
        rules = tables(similar_key={"columns": ["v"], "max_distance": 1})
        code, _, err = cli_run(profile_args(self.dir, rules, "--db", str(db)))
        self.assertEqual(code, 2)
        self.assertIn("'acm'", err)

    def test_chain_forms_one_cluster_and_old_rules_hidden(self):
        c = self.fire(["Acme Supply", "Acme Suply", "Acme Sply"], 1)  # a-b and b-c link
        self.assertEqual(c["failing"], 2)
        plain = cli_run(["list-rules"])[1]
        full = cli_run(["list-rules", "--all"])[1]
        self.assertEqual(len(re.findall(r"^DQ\d{3}\b", plain, re.M)), 12)
        self.assertEqual(len(re.findall(r"^DQ\d{3}\b", full, re.M)), 13)
        self.assertIn("DQ013", full)
        self.assertNotIn("DQ013", plain)

    def test_bad_similar_key_exits_2(self):
        for bad in ({"columns": ["v"]}, {"columns": [], "max_distance": 1},
                    {"columns": ["nope"], "max_distance": 1}):
            with self.assertRaises(RuleError):
                run(make(["'a'"]), tables(similar_key=bad))


class DateFormatTests(TempCase):
    FORMATS = ["%Y-%m-%d", "%m/%d/%Y"]

    def date_fail(self, value, formats):
        rules = tables(formats={"v": "@date"})
        if formats is not None:
            rules["date_formats"] = formats
        return run(make([f"'{value}'"]), rules)["DQ008:t.v"]["failing"]

    def test_second_format_passes(self):
        self.assertEqual(self.date_fail("03/04/2026", self.FORMATS), 0)
        self.assertEqual(self.date_fail("2026-03-04", self.FORMATS), 0)

    def test_fails_without_it(self):
        self.assertEqual(self.date_fail("03/04/2026", None), 1)
        self.assertEqual(self.date_fail("03/04/2026", ["%Y-%m-%d"]), 1)
        self.assertEqual(self.date_fail("2026-1-1", ["%Y-%m-%d"]), 1)  # ISO stays strict

    def test_order_decides_ambiguous_value(self):
        sql = "CREATE TABLE t(id INTEGER PRIMARY KEY, a, b); INSERT INTO t VALUES(1,'03/04/2026','10/03/2026');"

        def failing(formats):
            rules = {"tables": {}, "date_formats": formats,
                     "date_order": [{"table": "t", "first": "a", "second": "b"}]}
            return run(sql, rules)["DQ010:t.a<=b"]["failing"]

        self.assertEqual(failing(["%m/%d/%Y", "%d/%m/%Y"]), 0)  # 4 Mar before 3 Oct
        self.assertEqual(failing(["%d/%m/%Y", "%m/%d/%Y"]), 1)  # 3 Apr after 10 Mar

    def test_bad_format_exits_2(self):
        db = make_db(self.dir, make(["'x'"]))
        for bad in (["%Q"], ["%d/%m"], [], "%Y-%m-%d", [5]):
            rules = {**tables(required=["v"]), "date_formats": bad}
            self.assertEqual(cli_run(profile_args(self.dir, rules, "--db", str(db)))[0], 2, bad)

    def test_freshness_uses_formats_and_iso_time(self):
        fresh = {"column": "v", "max_age_days": 30}
        rules = {**tables(freshness=fresh), "date_formats": self.FORMATS}
        self.assertEqual(run(make(["'06/20/2026'"]), rules)["DQ012:t.v"]["failing"], 0)
        self.assertEqual(run(make(["'2026-06-20T10:00:00'"]), rules)["DQ012:t.v"]["failing"], 0)
        self.assertEqual(run(make(["'05/01/2026'"]), rules)["DQ012:t.v"]["failing"], 1)

    def test_default_format_list_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            db, rules, _ = sample.generate(d, 7)
            base = json.loads(Path(rules).read_text(encoding="utf-8"))
            same = {**base, "date_formats": ["%Y-%m-%d"]}
            a = cli.profile(db, rules)
            b = cli.profile(db, write_rules(d, same, "same.json"))
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
