"""Write one self-contained HTML report: inline CSS, inline SVG, no script."""
from fractions import Fraction
from html import escape as esc

from .scoring import grade, round1

CSS = """
body{font-family:Arial,Helvetica,sans-serif;margin:2em auto;max-width:900px;color:#222}
h1{margin-bottom:0}.sub{color:#555}
.big{font-size:2.4em;font-weight:bold}
table{border-collapse:collapse;width:100%;margin:.5em 0 1.5em}
th,td{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left;vertical-align:top}
td.n,th.n{text-align:right}
code{background:#f3f3f3;padding:0 3px}
summary{cursor:pointer;margin:.5em 0}
"""
COLORS = {"A": "#2e7d32", "B": "#689f38", "C": "#f9a825", "D": "#ef6c00", "F": "#c62828"}


def bar(score):
    """An inline SVG bar, 300 pixels for 100 points."""
    width = round1(Fraction(str(score)) * 3)
    color = COLORS[grade(score)]
    return (f'<svg width="300" height="14" role="img" aria-label="score {esc(str(score))}">'
            f'<rect width="300" height="14" fill="#e0e0e0"/>'
            f'<rect width="{width}" height="14" fill="{color}"/></svg>')


def _rows(pairs):
    return "".join(f"<tr><td>{esc(str(k))}</td><td>{bar(v)}</td>"
                   f'<td class="n">{esc(str(v))}</td></tr>' for k, v in pairs)


def render(card):
    failing = [c for c in card["checks"] if c["failing"] > 0]
    passing = [c for c in card["checks"] if c["failing"] == 0]
    out = [f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
           f"<title>ERP data quality scorecard</title><style>{CSS}</style></head><body>",
           "<h1>ERP data quality scorecard</h1>",
           f'<p class="sub">As of {esc(card["as_of"])}. All sample data is synthetic.</p>',
           f'<p><span class="big" style="color:{COLORS[card["grade"]]}">{esc(str(card["overall"]))}</span>'
           f' / 100 &nbsp; Grade <b>{esc(card["grade"])}</b></p>',
           "<h2>Dimensions</h2><table>", _rows(card["dimensions"].items()), "</table>",
           "<h2>Tables</h2><table>", _rows(card["tables"].items()), "</table>",
           f"<h2>Failing checks ({len(failing)})</h2>"]
    if failing:
        out.append('<table><tr><th>Check</th><th class="n">Weight</th><th class="n">Failing</th>'
                   '<th class="n">Score</th><th>Sample keys</th></tr>')
        for c in failing:
            samples = ", ".join(esc(str(s)) for s in c["samples"])
            out.append(f'<tr><td><code>{esc(c["key"])}</code></td><td class="n">{c["weight"]}</td>'
                       f'<td class="n">{c["failing"]} of {c["rows"]}</td>'
                       f'<td class="n">{esc(str(c["score"]))}</td><td>{samples}</td></tr>')
        out.append("</table>")
    else:
        out.append("<p>No check failed.</p>")
    out.append(f"<details><summary>Passing checks ({len(passing)})</summary><ul>")
    for c in passing:
        out.append(f'<li><code>{esc(c["key"])}</code> ({c["rows"]} rows)</li>')
    out.append("</ul></details></body></html>")
    return "\n".join(out)
