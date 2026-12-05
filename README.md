# erp-data-quality-scorecard

[![ci](https://github.com/andrew-myers-collab/erp-data-quality-scorecard/actions/workflows/ci.yml/badge.svg)](https://github.com/andrew-myers-collab/erp-data-quality-scorecard/actions/workflows/ci.yml)

ERP master and transaction data decay through duplicates, orphan rows, invalid codes, and empty fields, and nobody can say how bad it is. This tool profiles a SQLite database, or a folder of CSV files, against a JSON rule file. It computes a weighted score from 0 to 100 per check, table, and dimension. It writes one self-contained HTML report and one JSON file. It uses Python 3 and the standard library only.

## Quick start

```
python -m dq_scorecard demo
```

The demo writes a synthetic database to `./demo_out`, profiles it, and prints the summary. Open `demo_out/report.html` in a browser. To run the steps by hand:

```
python -m dq_scorecard generate-sample --out sample_out
python -m dq_scorecard profile --db sample_out/sample.db --rules sample_out/rules.json --fail-under 90
python -m unittest discover -s tests -t .
```

To draft a rule file from a database (after `demo` has written `demo_out/sample.db`):

```
python -m dq_scorecard suggest-rules --db demo_out/sample.db --out draft_rules.json
```

Commands: `generate-sample`, `list-rules`, `profile`, `suggest-rules`, `demo`. Exit codes: 0 ok, 1 overall score below `--fail-under`, 2 error (bad file, unknown table or column, bad regex, bad date format).

### CSV folder input

`profile --csv-dir DIR --rules FILE` replaces `--db`. Give exactly one of the two, or the tool exits 2. Each `DIR/*.csv` (not recursive) becomes a table named after the file stem. The tool loads the tables into an in-memory SQLite database and never writes to the CSV files.

- The files must be UTF-8 with a header line. A file stem and every header name must match `^[A-Za-z_][A-Za-z0-9_]{0,63}$`, or the tool exits 2. A row with a wrong field count exits 2.
- An empty field is NULL. A field that matches `^-?\d+$` is stored as INTEGER (text if it is too large for 64 bits). A field that matches `^-?\d+\.\d+$` is stored as REAL. All other fields are TEXT. Rules such as DQ011 see these storage classes.
- A folder with no `.csv` file exits 2.

### Draft rule file

`suggest-rules --db FILE [--out rules.json]` reads a database and writes a draft rule file with sorted keys (to stdout without `--out`). It prints `DRAFT: review every rule before use` on stderr. The tool measures data against the rules. A person must check each draft rule. Blank text counts as empty.

- `pk`: the first column (table order) with no empty value and all values unique. A name that ends in `_id` wins.
- `required`: columns with no empty value. `optional`: columns with an empty rate above 0 and up to 50 percent.
- `formats` with `@date`: text columns where 95 percent or more of the non-null values are `YYYY-MM-DD` dates.
- `codes`: text columns with 2 to 12 distinct values in a table of 50 or more rows. Values seen in less than 1 percent of the rows are left out.
- `relations`: a column `X_id` that has the name of the `pk` of another table. `expect_children` is false.
- A table with no rows gets no rules. A table with rows but no rule is also left out.

## Sample output

Real output of `python -m dq_scorecard demo` (the database path line is shortened):

```
Database: <project>\demo_out\sample.db
  customers: 500 rows
  items: 300 rows
  order_lines: 3000 rows
  orders: 1200 rows
  price_list: 300 rows
  uom_codes: 6 rows
As of: 2026-06-30
Overall score: 94.0  Grade: B
Dimensions:
  Completeness: 94.6
  Consistency: 97.0
  Timeliness: 50.0
  Uniqueness: 95.9
  Validity: 95.0
Worst 5 checks (by weight x points lost):
  DQ012:price_list.effective_date  1 of 1 failing  score 0.0
  DQ001:customers.email  140 of 500 failing  score 72.0
  DQ007:items.uom  36 of 300 failing  score 88.0
  DQ008:customers.email  33 of 360 failing  score 90.8
  DQ008:customers.postal_code  42 of 500 failing  score 91.6
```

The HTML report is one page. The header shows the overall score, the grade, and the as-of date. Below it are horizontal bars for each dimension and each table, built from inline SVG and colored by grade. A table lists the failing checks, worst first, with the failing row count, the score, and up to five sample keys. The passing checks sit in a collapsed list. The page has no script, no font, no image, and no external link.

## Rule catalog

| ID | Test | Dimension | Weight |
|---|---|---|---|
| DQ001 | Required value is NULL or empty. Optional columns fire only above `--max-null-rate` (weight 1). | Completeness | 3 |
| DQ002 | Text value is a placeholder (N/A, NA, NULL, NONE, TBD, UNKNOWN, -, ?). | Completeness | 1 |
| DQ003 | Rows share the same raw duplicate key. NULL keys are skipped. | Uniqueness | 3 |
| DQ004 | Rows share the same normalized key but have different raw keys. | Uniqueness | 2 |
| DQ005 | Child value is not NULL and has no parent row. | Consistency | 3 |
| DQ006 | Parent row has no child (only if `expect_children` is true). | Consistency | 1 |
| DQ007 | Value is not in the code list (case-sensitive). | Validity | 2 |
| DQ008 | Value does not match the regex, or is not a valid `YYYY-MM-DD` date. | Validity | 2 |
| DQ009 | Numeric value is below `min` or above `max`. | Validity | 2 |
| DQ010 | First date is later than second date. | Consistency | 2 |
| DQ011 | Value storage class differs from the dominant class (`typeof()`). | Validity | 2 |
| DQ012 | Newest date is older than `max_age_days` before the as-of date. | Timeliness | 1 |
| DQ013 | Rows have similar, not equal, normalized keys (edit distance 1 to `max_distance`). Runs only with `similar_key`. | Uniqueness | 1 |

`list-rules` shows the 12 base rules. `list-rules --all` also shows DQ013.

Dimension names follow the DAMA UK 2013 paper "The Six Primary Dimensions for Data Quality Assessment". DQ004 removes the tokens inc, incorporated, llc, ltd, limited, corp, corporation, co, and company after it folds case and turns punctuation into spaces.

## Scoring formula

Each check has `N` (rows it applies to) and `f` (failing rows). Check score = `100 * (1 - f / N)`. A check with `N = 0` is not counted. Table, dimension, and overall scores are weighted averages: `sum(weight * score) / sum(weight)`. The code uses `fractions.Fraction`, so it uses no float. Results round half up to one decimal. The grade uses the rounded overall score: A at 95 or more, B at 85, C at 70, D at 50, else F. `--fail-under` compares to the same rounded score.

Worked example. Three checks: weight 3 with 1 of 10 rows failing (score 90), weight 1 with 2 of 4 failing (score 50), weight 2 with 0 of 5 failing (score 100).

```
overall = (3*90 + 1*50 + 2*100) / (3 + 1 + 2) = 520 / 6 = 86.666...  ->  86.7  grade B
```

## Rule file reference

All keys are optional except `tables`. A full example is the `rules.json` that `generate-sample` writes.

- `as_of`: date `YYYY-MM-DD`. The `--as-of` option overrides it. With neither, the tool uses today.
- `tables.<name>`: `pk`, `required`, `optional`, `text_columns`, `duplicate_key`, `similar_key`, `codes`, `formats`, `ranges`, `mixed_types`, `freshness`.
- `codes`: a column maps to a list, or to `{"table": "...", "column": "..."}`.
- `formats`: a column maps to a regex (`re.fullmatch` on the text of the value) or to `"@date"`.
- `ranges`: a column maps to `{"min": n, "max": n}`. Text that is not a number is skipped (DQ011 covers it).
- `freshness`: `{"column": "...", "max_age_days": n}`. A table with no valid date counts as stale.
- `relations`: list of `{"child": "table.column", "parent": "table.column", "expect_children": bool}`. One entry gives DQ005 and, if `expect_children` is true, DQ006.
- `date_order`: list of `{"table", "first", "second"}`.
- `date_formats`: list of `datetime.strptime` formats, default `["%Y-%m-%d"]`. `@date`, DQ010, and DQ012 try the formats in list order, and the first match wins. A format must hold a year, a month, and a day. A bad format exits 2. The format `%Y-%m-%d` stays strict (two-digit month and day). DQ012 still accepts a time after an ISO date.
- `weights`: rule ID to a positive integer, for example `{"DQ005": 5}`. Use the key `DQ001.optional` for optional columns.

- `similar_key`: `{"columns": [...], "max_distance": 2}`. The tool normalizes each key as DQ004 does and joins the columns with one space. It groups keys by their first 3 characters. In a group, keys with a Levenshtein distance from 1 to `max_distance` join one cluster (a chain a-b, b-c is one cluster). Distance 0 belongs to DQ003 and DQ004. `f` = rows in clusters minus the number of clusters. `N` = rows with no NULL key column. A group of more than 2000 rows exits 2 and names the group prefix.

Check keys have the form `<rule>:<table>.<columns joined by +>`. Relations use the child (`DQ005:orders.customer_id`). DQ006 uses the parent (`DQ006:items.item_id`). Date order uses `DQ010:orders.order_date<=ship_date`. A table without `pk` reports SQLite rowids as sample keys.

`scorecard.json` holds `as_of`, `overall`, `grade`, `dimensions`, `tables`, and `checks` (worst first, each with `key`, `rule`, `table`, `weight`, `rows`, `failing`, `score`, `samples`). Checks with `N = 0` are not listed.

## Design notes

- The check logic is in `dq_scorecard/engine.py`, the scoring in `scoring.py`, the HTML in `report.py`, the data generator in `sample.py`, and the commands in `cli.py`.
- The generator uses `random.Random(seed)`. The same seed gives the same bytes. `planted.json` lists the exact failing count of every check and the control checks that must stay at 0. A test compares it to the profile result.
- Demo calibration: the base counts in the spec gave a demo score of 96.3, above the 70 to 95 band. The generator now multiplies each planted count by `SCALE = 3` (in `sample.py`). Four counts stay fixed: customer email NULL 140, customer phone NULL 25 (control), items with no order line 40, and the stale price list. No formula and no weight changed. With `SCALE = 1` the planted counts are the spec base counts.

## Safety notes

The tool never writes to the database. It opens it with SQLite read-only URI mode (`mode=ro`). It checks every table and column name from the rule file against `sqlite_master` and `pragma_table_info`, rejects a name that holds a double quote, and quotes each name. It passes values as parameters. The tool measures data against the rules you write. It does not make any system compliant.

## Limits

- SQLite files and CSV folders only. No other database engine (they need drivers).
- `suggest-rules` gives a draft only. It does not fix data.
- Fuzzy duplicate search (DQ013) compares keys inside groups with the same first 3 characters. A typo in those characters is not found.
- No trend history and no charts that need JavaScript.
- The tool reads the rows of a checked table into memory. It suits extracts of up to a few million rows.
- Date formats must hold a year, a month, and a day. The default is `YYYY-MM-DD`.
- CSV input reads the files into memory. Column types follow the field text only.

All data is synthetic.

## License

MIT. See [LICENSE](LICENSE).
