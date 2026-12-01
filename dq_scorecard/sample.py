"""Build a synthetic database with exact planted defects."""
import json
import random
import sqlite3
from datetime import date, timedelta
from itertools import cycle
from pathlib import Path

AS_OF = "2026-06-30"
SCHEMA = """
CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, customer_name TEXT, email TEXT,
  phone TEXT, city TEXT, country_code TEXT, postal_code TEXT, credit_limit, updated_at TEXT);
CREATE TABLE items(item_id INTEGER PRIMARY KEY, sku TEXT, description TEXT, uom TEXT, unit_cost REAL);
CREATE TABLE orders(order_id INTEGER PRIMARY KEY, customer_id INTEGER, order_date TEXT,
  ship_date TEXT, status TEXT);
CREATE TABLE order_lines(line_id INTEGER PRIMARY KEY, order_id INTEGER, item_id INTEGER, qty INTEGER);
CREATE TABLE price_list(price_id INTEGER PRIMARY KEY, item_id INTEGER, price REAL, effective_date TEXT);
CREATE TABLE uom_codes(code TEXT PRIMARY KEY, description TEXT);
"""
# The spec lists base counts. The first run scored 96.3, above the 70 to 95 demo band.
# SCALE multiplies each planted count except the four FIXED ones. No formula or weight changes.
SCALE = 3
UOM = ["EA", "CS", "BX", "PK", "KG", "LB"]


class Pool:
    """Hand out distinct row indexes in random order."""

    def __init__(self, rng, n):
        self.left = rng.sample(range(n), n)

    def take(self, k):
        got, self.left = self.left[:k], self.left[k:]
        return got


def rules():
    return {
        "as_of": AS_OF,
        "tables": {
            "customers": {
                "pk": "customer_id", "required": ["customer_name"],
                "optional": ["email", "phone"], "text_columns": ["city"],
                "duplicate_key": ["customer_name", "postal_code"],
                "codes": {"country_code": ["US", "CA", "MX"]},
                "formats": {"postal_code": r"^\d{5}(-\d{4})?$",
                            "email": r"^[^@\s]+@[^@\s]+\.[a-z]+$"},
                "ranges": {"credit_limit": {"min": 0}},
                "mixed_types": ["credit_limit"],
                "freshness": {"column": "updated_at", "max_age_days": 30}},
            "items": {
                "pk": "item_id", "duplicate_key": ["sku"],
                "codes": {"uom": {"table": "uom_codes", "column": "code"}},
                "ranges": {"unit_cost": {"min": 0.01}}},
            "orders": {
                "pk": "order_id", "required": ["order_date"],
                "codes": {"status": ["OPEN", "SHIPPED", "CLOSED", "CANCELLED"]},
                "formats": {"order_date": "@date"}},
            "order_lines": {"pk": "line_id", "ranges": {"qty": {"min": 1}}},
            "price_list": {"pk": "price_id",
                           "freshness": {"column": "effective_date", "max_age_days": 90}},
        },
        "relations": [
            {"child": "orders.customer_id", "parent": "customers.customer_id", "expect_children": False},
            {"child": "order_lines.order_id", "parent": "orders.order_id", "expect_children": False},
            {"child": "order_lines.item_id", "parent": "items.item_id", "expect_children": True},
            {"child": "price_list.item_id", "parent": "items.item_id", "expect_children": False},
        ],
        "date_order": [{"table": "orders", "first": "order_date", "second": "ship_date"}],
        "weights": {},
    }


S = SCALE


def build_customers(rng):
    n = 500
    ids = range(1, n + 1)
    rows = [{"id": i, "name": f"Demo Customer {i:04d} Supply", "email": f"user{i:04d}@example.test",
             "phone": f"+1-555-{i:04d}", "city": f"Demo City {i % 50}",
             "country": ["US", "CA", "MX"][i % 3], "postal": str(10000 + i),
             "credit": 1000 * (1 + i % 9) if i % 2 else 1000.5 * (1 + i % 9),
             "updated": (date(2026, 6, 28) - timedelta(days=i % 60)).isoformat()} for i in ids]
    p = Pool(rng, n)
    for r in p.take(6 * S):
        rows[r]["name"] = None
    for r in p.take(140):
        rows[r]["email"] = None
    for r in p.take(25):
        rows[r]["phone"] = None
    for r, v in zip(p.take(17 * S), ["UNKNOWN"] * (12 * S) + ["TBD"] * (5 * S)):
        rows[r]["city"] = v
    for keep, dup in zip(p.take(8 * S), p.take(8 * S)):  # exact duplicates
        rows[dup]["name"], rows[dup]["postal"] = rows[keep]["name"], rows[keep]["postal"]
    for k, (a, b) in enumerate(zip(p.take(10 * S), p.take(10 * S))):  # near duplicates
        rows[a]["name"] = f"Vendor{k:02d} Supply Inc."
        rows[b]["name"] = f"VENDOR{k:02d} SUPPLY, INC"
        rows[b]["postal"] = rows[a]["postal"]
    for r, v in zip(p.take(9 * S), ["XX"] * (3 * S) + ["USA"] * (3 * S) + ["U.S."] * (3 * S)):
        rows[r]["country"] = v
    for r, v in zip(p.take(14 * S), cycle(["ABCDE", "1234", "123456", "1000-1234"])):
        rows[r]["postal"] = v
    for r, v in zip(p.take(11 * S), cycle(["user.example.test", "user@@example.test", "no email"])):
        rows[r]["email"] = v
    for r in p.take(5 * S):
        rows[r]["credit"] = -100
    for r in p.take(4 * S):
        rows[r]["credit"] = "N/A"
    return [(r["id"], r["name"], r["email"], r["phone"], r["city"], r["country"], r["postal"],
             r["credit"], r["updated"]) for r in rows]


def build_items(rng):
    n = 300
    rows = [{"id": i, "sku": f"DEMO-SKU-{i:04d}", "desc": f"Demo item {i}", "uom": UOM[i % 6],
             "cost": round(1 + (i % 50) * 0.37, 2)} for i in range(1, n + 1)]
    p = Pool(rng, n)
    for keep, dup in zip(p.take(5 * S), p.take(5 * S)):
        rows[dup]["sku"] = rows[keep]["sku"]
    for r, v in zip(p.take(12 * S), ["EACH"] * (7 * S) + ["PCS"] * (5 * S)):
        rows[r]["uom"] = v
    for r, v in zip(p.take(6 * S), [0.0] * (3 * S) + [-1.5] * (3 * S)):
        rows[r]["cost"] = v
    return [(r["id"], r["sku"], r["desc"], r["uom"], r["cost"]) for r in rows], \
        set(rng.sample(range(1, n + 1), 40))  # items with no order line


def build_orders(rng):
    n = 1200
    rows = []
    for i in range(1, n + 1):
        d = date(2026, 1, 1) + timedelta(days=i % 150)
        rows.append({"id": i, "cust": 1 + (i * 7) % 500, "od": d.isoformat(),
                     "sd": (d + timedelta(days=1 + i % 5)).isoformat(),
                     "status": ["OPEN", "SHIPPED", "CLOSED", "CANCELLED"][i % 4]})
    p = Pool(rng, n)
    for r, v in zip(p.take(7 * S), ["2026-13-45"] * (3 * S) + ["03/04/2026"] * (4 * S)):
        rows[r]["od"] = v
    for r in p.take(13 * S):
        d = date.fromisoformat(rows[r]["od"])
        rows[r]["sd"] = (d - timedelta(days=1 + r % 5)).isoformat()
    for k, r in enumerate(p.take(21 * S)):
        rows[r]["cust"] = 900000 + k
    return [(r["id"], r["cust"], r["od"], r["sd"], r["status"]) for r in rows]


def build_lines(rng, no_line_items):
    n = 3000
    used = [i for i in range(1, 301) if i not in no_line_items]
    rows = [[i, 1 + (i * 13) % 1200, used[i - 1] if i <= len(used) else rng.choice(used),
             1 + i % 20] for i in range(1, n + 1)]
    # orphan rows come after the first pass, so each used item keeps a line
    for k, r in enumerate(rng.sample(range(len(used), n), 30 * S)):
        rows[r][2] = 800000 + k
    for r, v in zip(rng.sample(range(n), 18 * S), [0] * (9 * S) + [-1] * (9 * S)):
        rows[r][3] = v
    return [tuple(r) for r in rows]


def build_prices():
    return [(i + 1, i + 1, round(5 + (i % 40) * 0.5, 2),
             (date(2026, 2, 28) - timedelta(days=i % 200)).isoformat()) for i in range(300)]


def planted():
    fixed = {"DQ001:customers.email": 140, "DQ001:customers.phone": 0,
             "DQ006:items.item_id": 40, "DQ012:price_list.effective_date": 1}
    failing = {
        "DQ001:customers.customer_name": 6, "DQ001:customers.email": 140,
        "DQ001:customers.phone": 0, "DQ002:customers.city": 17,
        "DQ003:customers.customer_name+postal_code": 8,
        "DQ004:customers.customer_name+postal_code": 10,
        "DQ007:customers.country_code": 9, "DQ008:customers.postal_code": 14,
        "DQ008:customers.email": 11, "DQ009:customers.credit_limit": 5,
        "DQ011:customers.credit_limit": 4, "DQ012:customers.updated_at": 0,
        "DQ003:items.sku": 5, "DQ004:items.sku": 0, "DQ007:items.uom": 12,
        "DQ009:items.unit_cost": 6,
        "DQ001:orders.order_date": 0, "DQ007:orders.status": 0, "DQ008:orders.order_date": 7,
        "DQ010:orders.order_date<=ship_date": 13,
        "DQ009:order_lines.qty": 18,
        "DQ012:price_list.effective_date": 1,
        "DQ005:orders.customer_id": 21, "DQ005:order_lines.order_id": 0,
        "DQ005:order_lines.item_id": 30, "DQ006:items.item_id": 40,
        "DQ005:price_list.item_id": 0,
    }
    failing = {k: v if k in fixed else v * S for k, v in failing.items()}
    controls = [k for k, v in failing.items() if v == 0]
    return {"failing": failing, "controls": controls}


def generate(out_dir, seed=7):
    """Write sample.db, rules.json and planted.json. Return the paths."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    db = out / "sample.db"
    db.unlink(missing_ok=True)
    rng = random.Random(seed)
    customers = build_customers(rng)
    items, no_line = build_items(rng)
    orders = build_orders(rng)
    lines = build_lines(rng, no_line)
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA)
    for table, data in [("customers", customers), ("items", items), ("orders", orders),
                        ("order_lines", lines), ("price_list", build_prices()),
                        ("uom_codes", [(c, f"Demo unit {c}") for c in UOM])]:
        marks = ",".join("?" * len(data[0]))
        conn.executemany(f"INSERT INTO {table} VALUES ({marks})", data)
    conn.commit()
    conn.close()  # close before the caller reads the file
    for name, obj in (("rules.json", rules()), ("planted.json", planted())):
        (out / name).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8", newline="\n")
    return db, out / "rules.json", out / "planted.json"
