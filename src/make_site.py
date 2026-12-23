#!/usr/bin/env python3
"""Build the PowerTradingLab site.

Reads data/v1/* and data/status.xml (heartbeat and version only), plus the
hand-written pages in content/. Writes plain HTML into --out. Standard library
only, no JavaScript, deterministic: the same inputs give byte-identical output.

    python3 src/make_site.py --out _site
"""
import argparse
import csv
import hashlib
import html
import json
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONTENT = ROOT / "content"
SRC = ROOT / "src"

SITE_URL = "https://powertradinglab.org"
DATA_PATH = "benchmarks/data/"          # where data/ is mirrored on the site
EMAIL = "chuchueva@powertradinglab.org"
GITHUB = "https://github.com/chuchueva"
NEWSLETTER = "https://www.linkedin.com/newsletters/chuchueva-on-power-trading-7515317551866916864/"
DESCRIPTION = "Irina Chuchueva's Open Research Platform: European Power Trading Benchmarks"
NOT_COPIED = {"og.svg", "og.png"}   # everything else in src/img goes to /img; og.png goes to the root

VALUES = [
    ("extractable_value", "Extractable"),
    ("trailing_bias_value", "Trailing bias"),
    ("passive_da_buy_value", "Passive DA buy"),
    ("passive_da_sell_value", "Passive DA sell"),
    ("adverse_value", "Adverse"),
]
UNIT = "EUR per 1 MW of trading quantity for each 15-minute interval, summed over the delivery day"

NAV = [
    ("about/", "About"),
    ("benchmarks/", "Benchmarks"),
    ("portfolio/", "Portfolio"),
    ("docs/", "Docs"),
    ("news/", "News"),
    ("contact/", "Contact"),
]


# The stylesheet address changes whenever its content does, so browsers and the
# Cloudflare cache never serve an old style.css with new pages. Deterministic.
CSS_VERSION = hashlib.sha256((SRC / "style.css").read_bytes()).hexdigest()[:10]


REPORT = "chuchueva_2026_europe_power_trade_opportunities_2020_2026_eng.pdf"   # content/ -> /docs/
# The server's schedule (SITE.md). The decision run is tied to Central European time
# (methodology 4: 11:40 all year, i.e. 09:40 UTC in summer, 10:40 UTC in winter).
RUN_TIMES = (("11:40", "Europe/Brussels"), ("14:00", "UTC"))


class BuildError(Exception):
    pass


# ---------------------------------------------------------------- reading

def esc(s):
    return html.escape(str(s), quote=True)


def read_csv(name):
    path = DATA / "v1" / name
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_status():
    root = ET.parse(DATA / "status.xml").getroot()
    ver = root.find("version")
    areas = {}
    for a in root.findall("area"):
        src = a.find("source")
        areas[a.get("code")] = dict(src.attrib) if src is not None else {}
    return {
        "generated_ts": root.findtext("generated_ts") or "",
        "schema": ver.get("schema"),
        "methodology": ver.get("methodology"),
        "areas": areas,
    }


def verify_files(index):
    """The server pushes data/ as one unit; a half-pushed set must not build."""
    for f in index["files"]:
        path = DATA / "v1" / f["name"]
        if not path.exists():
            raise BuildError(f"index.json lists {f['name']}, which is missing")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != f["sha256"]:
            raise BuildError(f"sha256 of {f['name']} does not match index.json")


# ---------------------------------------------------------------- formatting

def num(x):
    return f"{float(x):,.2f}".replace("-", "−")


def ts(x):
    return f"{x[:10]} {x[11:16]} UTC" if x else "not stated"


def full_ptu(tzname, day):
    tz = ZoneInfo(tzname)
    d = date.fromisoformat(day)
    n = d + timedelta(days=1)
    a = datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc)
    b = datetime(n.year, n.month, n.day, tzinfo=tz).astimezone(timezone.utc)
    return int((b - a).total_seconds() // 900)


def reason_text(code):
    parts = code.split(":")
    kind = parts[0]
    day = parts[1] if len(parts) > 1 else ""
    leg = f" ({parts[2]} leg)" if len(parts) > 2 and parts[2] else ""
    known = {
        "input_incomplete": f"the input for {day}{leg} was incomplete",
        "hour_incomplete": f"some hours of the input for {day}{leg} were incomplete",
    }
    text = known.get(kind, "of reason code")
    return f"{text} (<code>{esc(code)}</code>)"


def forecast_statement(r):
    ptu, n = int(r["ptu"]), int(r["ptu_no_action"])
    why = r.get("skip_reason", "")
    if n == 0:
        return ""   # a decision on every interval is the default; nothing to say
    if why and n == ptu:
        return f"Forecast declined: no decision on any of the {ptu} 15-minute intervals because {reason_text(why)}."
    if why:
        return f"Partly declined: {n} of {ptu} 15-minute intervals without a decision because {reason_text(why)}."
    if n == ptu:
        return f"The signal did not form on any of the {ptu} 15-minute intervals; nothing was refused."
    return f"The signal did not form on {n} of {ptu} 15-minute intervals; nothing was refused."


def score_statements(r, tzname):
    out = []
    ptu = int(r["ptu"])
    pwa = int(r["ptu_with_action"] or 0)
    full = full_ptu(tzname, r["delivery_day"])
    if ptu < full:
        out.append(f"The source published {ptu} of {full} 15-minute intervals; the day is scored on the {ptu} that exist.")
    if pwa == 0:
        out.append("No decision was issued for this day, so there is no trailing-bias result. "
                   "The four market values are scored regardless.")
    elif pwa < ptu:
        out.append(f"A decision covered {pwa} of {ptu} 15-minute intervals; trailing bias is a sum over those {pwa}.")
    return out


# ---------------------------------------------------------------- markdown

def md(text, rel):
    """A small markdown subset: # headings, paragraphs, - lists, ``` blocks,
    `code`, - and 1. lists, **bold**, *italic*, [text](url), ![alt](url){width=N}, and
    blocks "::: name" ... ":::" -> <div class="name">. "::: side" whose first
    line is an image puts the image left and the rest to its right. A url starting with / is made
    relative, so the pages work under any base path."""

    def inline(s):
        s = esc(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![\w*])\*([^*]+)\*(?![\w*])", r"<em>\1</em>", s)

        def image(m):
            url = m.group(2)
            if url.startswith("/"):
                url = rel(url[1:])
            width = f' width="{m.group(3)}"' if m.group(3) else ""
            return f'<img src="{url}" alt="{m.group(1)}"{width}>'
        s = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)(?:\{width=(\d+)\})?", image, s)

        def link(m):
            url = m.group(2)
            if url.startswith("/"):
                url = rel(url[1:])
            return f'<a href="{url}">{m.group(1)}</a>'
        return re.sub(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)", link, s)

    blocks = []

    def block(m):
        name, inner = m.group(1), m.group(2)
        lines = inner.strip("\n").splitlines()
        if name == "side" and lines and lines[0].startswith("!["):
            w = re.search(r"\{width=(\d+)\}", lines[0])
            style = f' style="grid-template-columns: {w.group(1)}px 1fr"' if w else ""
            body = (f'<div class="side"{style}><div class="side-media">{md(lines[0], rel)}</div>'
                    f'<div class="side-text">{md(chr(10).join(lines[1:]), rel)}</div></div>')
        else:
            body = f'<div class="{esc(name)}">{md(inner, rel)}</div>'
        blocks.append(body)
        return f"\x00{len(blocks) - 1}\x00"

    text = re.sub(r"^:::\s*([\w-]+)\s*\n(.*?)\n:::\s*$", block, text, flags=re.S | re.M)

    out, para, items, code = [], [], [], None
    kind = ["ul"]

    def flush():
        if para:
            out.append("<p>" + inline(" ".join(para)) + "</p>")
            para.clear()
        if items:
            tag = kind[0]
            out.append(f"<{tag}>" + "".join(f"<li>{inline(i)}</li>" for i in items) + f"</{tag}>")
            items.clear()

    for line in text.splitlines():
        if code is not None:
            if line.startswith("```"):
                out.append("<pre><code>" + esc("\n".join(code)) + "</code></pre>")
                code = None
            else:
                code.append(line)
            continue
        if m := re.fullmatch(r"\x00(\d+)\x00", line.strip()):
            flush()
            out.append(blocks[int(m.group(1))])
        elif line.startswith("```"):
            flush()
            code = []
        elif not line.strip():
            flush()
        elif m := re.match(r"(#{1,4})\s+(.*)", line):
            flush()
            lvl = len(m.group(1))
            slug = re.sub(r"[^a-z0-9]+", "-", re.sub(r"<[^>]+>|&\w+;", "", m.group(2).lower())).strip("-")
            out.append(f'<h{lvl} id="{slug}">{inline(m.group(2))}</h{lvl}>')
        elif line.startswith("- ") or re.match(r"\d+\.\s", line):
            new = "ul" if line.startswith("- ") else "ol"
            if para or (items and kind[0] != new):
                flush()
            kind[0] = new
            items.append(line[2:] if new == "ul" else re.sub(r"^\d+\.\s+", "", line))
        elif items and line.startswith("  "):
            items[-1] += " " + line.strip()
        else:
            if items:
                flush()
            para.append(line.strip())
    flush()
    return "\n".join(out)


def content(name):
    path = CONTENT / name
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ---------------------------------------------------------------- news

def read_news():
    entries, cur = [], None
    for line in content("news.md").splitlines():
        m = re.match(r"##\s+(\d{4}-\d{2}-\d{2})\s*$", line)
        if m:
            cur = {"date": m.group(1), "versions": {}, "lines": []}
            entries.append(cur)
        elif cur is not None and line.lower().startswith("versions:"):
            for k, v in re.findall(r"(schema|methodology)\s+(\d+)", line.lower()):
                cur["versions"][k] = v
        elif cur is not None:
            cur["lines"].append(line)
    # newest first; same date keeps file order
    order = sorted(range(len(entries)), key=lambda i: (entries[i]["date"], -i), reverse=True)
    return [entries[i] for i in order]


def check_versions(news, status):
    announced = {"schema": set(), "methodology": set()}
    for e in news:
        for k, v in e["versions"].items():
            announced[k].add(v)
    missing = [f"{k} {status[k]}" for k in ("schema", "methodology")
               if status[k] not in announced[k]]
    if missing:
        raise BuildError(
            "status.xml declares " + " and ".join(missing) +
            ", but no entry in content/news.md announces it. Add an entry with a line "
            f"'versions: schema {status['schema']}, methodology {status['methodology']}'.")


# ---------------------------------------------------------------- layout

class Ctx:
    pass


def layout(ctx, path, title, body):
    depth = path.count("/")

    def rel(target):
        return ("../" * depth + target) or "./"

    current = ' aria-current="page"'
    nav = "".join(
        f'<a href="{rel(u)}"{current if path == u else ""}>{n}</a>' for u, n in NAV
        if u != "portfolio/" or getattr(ctx, "portfolio", None))
    full_title = f"{title} — PowerTradingLab" if title else "PowerTradingLab"
    logo = f'<img src="{rel("img/logo.svg")}" alt="PowerTradingLab" width="584" height="88">'
    # the home page does not link to itself
    brand = f'<span class="brand">{logo}</span>' if path == "" else f'<a class="brand" href="{rel("")}">{logo}</a>'
    st = ctx.status
    footer = (
        f'<p>Schema {esc(st["schema"])} · Methodology {esc(st["methodology"])} · '
        f'Last run {utc_time(st["generated_ts"])}, next run {utc_time(next_run(st["generated_ts"]))}</p>'
        '<p>Derived from data published on the ENTSO-E Transparency Platform; imbalance prices '
        'reused under CC-BY 4.0. No day-ahead or imbalance prices are republished.</p>'
        f'<p><a href="mailto:{EMAIL}">{EMAIL}</a> · <a href="{NEWSLETTER}">Chuchueva on Power Trading</a> · <a href="{GITHUB}">GitHub</a> · '
        f'<a href="{rel("chuchueva/")}">Irina Chuchueva</a></p>')
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(full_title)}</title>
<meta name="description" content="{esc(DESCRIPTION)}">
<link rel="canonical" href="{SITE_URL}/{path}">
<link rel="icon" href="{rel('img/mark.svg')}" type="image/svg+xml">
<link rel="apple-touch-icon" href="{rel('img/apple-touch-icon.png')}">
<meta property="og:image" content="{SITE_URL}/og.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:title" content="{esc(full_title)}">
<meta property="og:description" content="{esc(DESCRIPTION)}">
<meta property="og:url" content="{SITE_URL}/{path}">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="{rel('style.css')}?v={CSS_VERSION}">
</head>
<body>
<header><div class="wrap">{brand}<nav>{nav}</nav></div></header>
<main class="wrap">
{body(rel)}
</main>
<footer><div class="wrap">{footer}</div></footer>
{LOCAL_TIME_JS}
</body>
</html>
"""


def data_link(rel, source_file, label):
    return f'<a href="{rel(DATA_PATH + source_file)}">{label}</a>'


# ---------------------------------------------------------------- tables

def not_comparable(r, colspan=1):
    return (f'<td class="muted" colspan="{colspan}">Methodology {esc(r["methodology_version"])}: '
            'not comparable, not shown</td>')


def value_cells(r):
    cells = []
    for key, _ in VALUES:
        v = r[key]
        if v == "":
            cells.append('<td class="muted">no decision</td>')
        else:
            sign = "pos" if float(v) > 0 else "neg" if float(v) < 0 else ""
            cells.append(f'<td class="n {sign}">{num(v)}</td>')
    return "".join(cells)


# Display names. zones.json may carry its own "name", which wins; otherwise this
# table; otherwise the code alone.
ZONE_NAMES = {
    "AL": "Albania", "DE_LU": "Germany–Luxembourg", "AT": "Austria", "BE": "Belgium", "BG": "Bulgaria", "CH": "Switzerland",
    "CZ": "Czechia", "DE-LU": "Germany–Luxembourg", "DK1": "Denmark West",
    "DK2": "Denmark East", "EE": "Estonia", "ES": "Spain", "FI": "Finland",
    "FR": "France", "GR": "Greece", "HR": "Croatia", "HU": "Hungary",
    "IT-North": "Italy North", "LT": "Lithuania", "LV": "Latvia", "NL": "Netherlands",
    "NO1": "Norway 1", "NO2": "Norway 2", "NO3": "Norway 3", "NO4": "Norway 4",
    "NO5": "Norway 5", "PL": "Poland", "PT": "Portugal", "RO": "Romania",
    "RS": "Serbia", "SE1": "Sweden 1", "SE2": "Sweden 2", "SE3": "Sweden 3",
    "SE4": "Sweden 4", "SI": "Slovenia", "SK": "Slovakia",
}


def zone_name(ctx, z):
    name = ctx.zones.get(z, {}).get("name") or ZONE_NAMES.get(z)
    return f"{esc(name)} ({z})" if name else z


def latest_scores_table(ctx, rel):
    head = "".join(f'<th class="n">{lbl}</th>' for _, lbl in VALUES)
    rows, notes = [], []
    for z in ctx.zone_codes:
        r = ctx.latest_score.get(z)
        if r is None:
            rows.append(f'<tr><th>{z}</th>'
                        f'<td colspan="9" class="muted">No scored day published yet.</td></tr>')
            continue
        cells = (f'<td>{r["delivery_day"]}</td><td class="nw">{esc(r["pass"])}</td>' + value_cells(r) +
                 f'<td class="n">{r["ptu"]} / {r["ptu_with_action"]}</td>'
                 f'<td>{data_link(rel, r["source_file"], "score")}</td>')
        for s in score_statements(r, ctx.zones[z]["timezone"]):
            notes.append(f"<li><strong>{z} {r['delivery_day']}.</strong> {s}</li>")
        rows.append(f'<tr><th>{z}</th>{cells}</tr>')
    note_html = f'<ul class="notes">{"".join(notes)}</ul>' if notes else ""
    return (f'<div class="scroll"><table><caption>{UNIT}.</caption>'
            f'<thead><tr><th>Zone</th><th>Delivery day</th><th>Pass</th>{head}'
            f'<th class="n">15-minute intervals<br>scored / forecasted</th><th>File</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>{note_html}')


def latest_forecasts_table(ctx, rel):
    rows = []
    for z in ctx.zone_codes:
        r = ctx.latest_forecast.get(z)
        if r is None:
            rows.append(f'<tr><th>{z}</th><td colspan="6" class="muted">No forecast published yet.</td></tr>')
            continue
        rows.append(
            f'<tr><th>{z}</th><td>{r["delivery_day"]}</td>'
            f'<td class="n">{r["ptu_buy"]}</td><td class="n">{r["ptu_sell"]}</td>'
            f'<td class="n">{r["ptu_no_action"]}</td><td>{ts(r["knownby_ts"])}</td>'
            f'<td>{data_link(rel, r["source_file"], "forecast")}</td></tr>')
        note = forecast_statement(r)
        if note:
            rows.append(f'<tr class="sub"><td></td><td colspan="6">{note}</td></tr>')
    return ('<div class="scroll"><table><caption>Forecast action of the &ldquo;simplest trading strategy&rdquo; '
            'for each interval: +1 means buy on DA, &minus;1 means sell on DA, NA means there is not enough '
            'data for a decision.</caption>'
            '<thead><tr><th>Zone</th><th>Delivery day</th><th class="n">Buy</th><th class="n">Sell</th>'
            '<th class="n">No action</th><th>Published</th><th>File</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def method_note(ctx, rows, what):
    old = [r for r in rows if r["methodology_version"] != ctx.m]
    if not old:
        return ""
    cur = [r for r in rows if r["methodology_version"] == ctx.m]
    olds = ", ".join(sorted({r["methodology_version"] for r in old}))
    since = f" since {min(r['delivery_day'] for r in cur)}" if cur else ""
    span = f"{min(r['delivery_day'] for r in old)} to {max(r['delivery_day'] for r in old)}"
    return (f'<p class="note">{what}: methodology {ctx.m}{since}. Days {span} were computed under '
            f'methodology {olds} and are not comparable; they stay in the CSV files. '
            f'See <a href="NEWS">News</a>.</p>')


def zone_days_table(ctx, z, rel):
    tzname = ctx.zones[z]["timezone"]
    scores = {r["delivery_day"]: r for r in ctx.scores[z]}
    fcs = {r["delivery_day"]: r for r in ctx.forecasts[z]}
    # All methodologies are shown; each row names its own (owner, 2026-11-02).
    cur_scores = sorted(scores)
    cur_fcs = sorted(fcs)
    if not cur_scores and not cur_fcs:
        return '<p class="muted">No delivery day yet.</p>'
    last_score = cur_scores[-1] if cur_scores else None
    end = max(([last_score] if last_score else []) + ([cur_fcs[-1]] if cur_fcs else []))
    first_cur = min(cur_scores + cur_fcs)
    start = date.fromisoformat(last_score or end) - timedelta(days=2)
    start = max(start, date.fromisoformat(first_cur))
    days = []
    d = date.fromisoformat(end)
    while d >= start:
        days.append(d.isoformat())
        d -= timedelta(days=1)

    head = "".join(f'<th class="n">{lbl}</th>' for _, lbl in VALUES)
    rows = []
    for day in days:
        notes, files = [], []
        f = fcs.get(day)
        if f is None:
            fcell = '<td class="muted">none</td>'
            notes.append("No forecast was published for this day.")
        else:
            fcell = (f'<td class="n">{f["ptu_buy"]} / {f["ptu_sell"]} / {f["ptu_no_action"]}</td>')
            if forecast_statement(f):
                notes.append(forecast_statement(f))
            files.append(data_link(rel, f["source_file"], "forecast"))
        s = scores.get(day)
        if s is None:
            if last_score is None or day > last_score:
                scell = '<td colspan="6" class="muted">Not scored yet.</td>'
            else:
                scell = '<td colspan="6" class="muted">Not scored: no score was published for this day.</td>'
        else:
            scell = value_cells(s) + f'<td class="n">{s["ptu"]} / {s["ptu_with_action"]}</td>'
            notes.extend(score_statements(s, tzname))
            notes.append(f"Pass: {esc(s['pass'])}.")
            files.append(data_link(rel, s["source_file"], "score"))
        mf, msc = (f or {}).get("methodology_version"), (s or {}).get("methodology_version")
        if mf and msc and mf != msc:
            notes.append(f"Forecast under methodology {mf}, score under methodology {msc}.")
        elif mf or msc:
            notes.append(f"Methodology {mf or msc}.")
        rows.append(f'<tr><th>{day}</th>{fcell}{scell}</tr>'
                    f'<tr class="sub"><td></td><td colspan="7">{" ".join(notes)} '
                    f'{" · ".join(files)}</td></tr>')
    return (f'<div class="scroll"><table><caption>Newest days first. Decision: number of 15-minute intervals buy / sell / '
            f'no action. Values: {UNIT}.</caption>'
            f'<thead><tr><th>Delivery day</th><th class="n">Decision</th>{head}'
            f'<th class="n">15-minute intervals<br>scored / forecasted</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def month_name(m):
    """2026-09 -> September 2026"""
    y, mo = m.split("-")
    return date(int(y), int(mo), 1).strftime("%B %Y")


def monthly_th(ctx, key, label, n=True):
    """A header cell whose tooltip comes from index.json, never written here."""
    tip = ctx.index.get("monthly_columns", {}).get(key) or ctx.index.get("benchmarks", {}).get(key, "")
    cls = ' class="n"' if n else ""
    title = f' title="{esc(tip)}"' if tip else ""
    return f"<th{cls}{title}>{label}</th>"


def monthly_value(v):
    if v == "":
        return '<td class="n muted">&mdash;</td>'
    sign = "pos" if float(v) > 0 else "neg" if float(v) < 0 else ""
    return f'<td class="n {sign}">{num(v)}</td>'


def monthly_status(ctx, r):
    """open + month before the server run's month = ended, waiting for the final pass on the 20th.
    The run time comes from status.xml, not the build clock, so builds stay reproducible."""
    if r["status"] == "final":
        return "<td>settled</td>"
    if r["month"] < ctx.status["generated_ts"][:7]:
        y, mo = map(int, r["month"].split("-"))
        settle = date(y + mo // 12, mo % 12 + 1, 20).strftime("%-d %B")
        return f'<td class="running">ended, settles on {settle}</td>'
    return '<td class="running">running, not settled</td>'


# ---------------------------------------------------------------- chart
# PREVIEW: the cumulative series is summed here from <ZONE>_scores.csv. Under
# SITE.md the server should publish it (a cumulative file in v1) and the site
# should only draw it. Replace cumulative_series() with a reader of that file.

ZONE_COLOURS = ["#157A7F", "#0E2A33", "#E39B2F"]
SHOW_CUMULATIVE_CHART = False   # off until the owner decides (2026-10-21)


def home_chart(ctx):
    if not SHOW_CUMULATIVE_CHART:
        return ""
    return ('<h2>Accumulated &ldquo;Simplest trading strategy&rdquo; PnL</h2>'
            '<p class="caption">EUR per 1 MW, summed from the first published day; days without a decision '
            'add nothing. Dashed lines mark methodology changes.</p>'
            + cumulative_chart(ctx, "trailing_bias_value", "Accumulated simplest trading strategy PnL by zone"))


def cumulative_series(rows, key):
    out, total = [], 0.0
    for r in sorted(rows, key=lambda r: r["delivery_day"]):
        if r[key] != "":
            total += float(r[key])
        out.append((r["delivery_day"], total, r["methodology_version"]))
    return out


def methodology_changes(series):
    marks, prev = [], None
    for day, _, m in series:
        if prev is not None and m != prev:
            marks.append((day, m))
        prev = m
    return marks


def cumulative_chart(ctx, key, title):
    W, H = 900, 300
    L, R, T, B = 70, 120, 28, 34
    series = {z: cumulative_series(ctx.scores[z], key) for z in ctx.zone_codes if ctx.scores[z]}
    if not series:
        return ""
    days = sorted({d for s_ in series.values() for d, _, _ in s_})
    d0, d1 = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    span = max((d1 - d0).days, 1)
    vals = [v for s_ in series.values() for _, v, _ in s_] + [0.0]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1.0
    lo, hi = lo - pad, hi + pad

    def x(day):
        return L + (date.fromisoformat(day) - d0).days / span * (W - L - R)

    def y(v):
        return T + (hi - v) / (hi - lo) * (H - T - B)

    parts = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{esc(title)}" class="chart">']
    # y grid: about 5 round steps
    raw = (hi - lo) / 5
    mag = 10 ** len(str(int(abs(raw)))) / 10 if raw >= 1 else 1
    step = min((m * mag for m in (1, 2, 2.5, 5, 10)), key=lambda st: abs(st - raw))
    v = (lo // step + 1) * step
    while v < hi:
        yy = y(v)
        stroke = "#6B7780" if abs(v) < 1e-9 else "#D8DEE0"
        parts.append(f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{stroke}" stroke-width="1"/>')
        parts.append(f'<text x="{L - 8}" y="{yy + 4:.1f}" text-anchor="end" class="ax">{num(v)[:-3]}</text>')
        v += step
    # x ticks: the first published day, then the first day of each month
    parts.append(f'<text x="{L}" y="{H - 10}" text-anchor="start" class="ax">{d0.day} {d0.strftime("%b %Y")}</text>')
    d = date(d0.year, d0.month, 1)
    while d <= d1:
        if d >= d0 and x(d.isoformat()) - L > 90:
            xx = x(d.isoformat())
            parts.append(f'<text x="{xx:.1f}" y="{H - 10}" text-anchor="middle" class="ax">{d.strftime("%b %Y")}</text>')
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    # methodology changes
    marks = {}
    for z, s_ in series.items():
        for day, m in methodology_changes(s_):
            marks.setdefault(day, []).append(f"{z}: methodology {m} since {day}")
    last_x = -1e9
    for day in sorted(marks):
        xx = x(day)
        tip = "; ".join(marks[day])
        parts.append(f'<g><title>{esc(tip)}</title>'
                     f'<line x1="{xx:.1f}" x2="{xx:.1f}" y1="{T - 6}" y2="{H - B}" stroke="#6B7780" stroke-width="1" stroke-dasharray="3 3"/>')
        if xx - last_x > 40:
            label = "m" + marks[day][0].split("methodology ")[1].split(" ")[0]
            parts.append(f'<text x="{xx + 3:.1f}" y="{T - 10}" class="ax mark">{label}</text>')
            last_x = xx
        parts.append('</g>')
    # lines, direct labels at the end
    for i, (z, s_) in enumerate(series.items()):
        col = ZONE_COLOURS[i % len(ZONE_COLOURS)]
        pts = " ".join(f"{x(dd):.1f},{y(vv):.1f}" for dd, vv, _ in s_)
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="2"/>')
        ld, lv, _ = s_[-1]
        parts.append(f'<text x="{x(ld) + 6:.1f}" y="{y(lv) + 4:.1f}" class="lab" fill="{col}">{z} {num(lv)[:-3]}</text>')
    parts.append('</svg>')
    return "".join(parts)


def home_monthly_table(ctx, rel):
    rows = []
    for z in ctx.zone_codes:
        r = ctx.monthly_latest.get(z)
        if r is None:
            rows.append(f'<tr><th>{zone_link(rel, z)}</th><td colspan="4" class="muted">No settled month yet.</td></tr>')
            continue
        rows.append(f'<tr><th>{zone_link(rel, z)}</th><td>{month_name(r["month"])}</td>'
                    f'{monthly_value(r["extractable_value"])}{monthly_value(r["trailing_bias_value"])}'
                    f'<td class="n">{r["days_scored"]} / {r["days_in_month"]}</td></tr>')
    return (f'<div class="scroll"><table><caption>EUR per 1 MW of trading quantity, summed over the '
            f'scored days of the month. Settled: every day has its final pass and the values will not change. '
            f'{data_link(rel, "v1/scores-monthly-latest.csv", "File")}.</caption>'
            f'<thead><tr><th>Zone</th>{monthly_th(ctx, "month", "Month", False)}'
            f'{monthly_th(ctx, "extractable_value", "&ldquo;Speculative Fat&rdquo;<br>(Extractable)")}'
            f'{monthly_th(ctx, "trailing_bias_value", "&ldquo;Simplest trading strategy&rdquo; PnL<br>(Trailing bias)")}'
            f'{monthly_th(ctx, "days_scored", "Days scored /<br>days in month")}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def home_current_month_table(ctx, rel):
    """Each zone's running month: the open row of <ZONE>_scores-monthly.csv, shown as published."""
    rows = []
    for z in ctx.zone_codes:
        # Up to the 20th two months can be open (the previous one not yet settled): take the newest.
        r = max((x for x in ctx.monthly.get(z, []) if x["status"] == "open"),
                key=lambda x: x["month"], default=None)
        if r is None:
            rows.append(f'<tr><th>{zone_link(rel, z)}</th><td colspan="5" class="muted">No running month.</td></tr>')
            continue
        rows.append(f'<tr><th>{zone_link(rel, z)}</th><td>{month_name(r["month"])}</td>'
                    f'{monthly_value(r["extractable_value"])}{monthly_value(r["trailing_bias_value"])}'
                    f'<td class="n">{r["days_scored"]} / {r["days_in_month"]}</td>'
                    f'<td>{data_link(rel, "v1/" + z + "_scores-monthly.csv", "monthly")}</td></tr>')
    return (f'<div class="scroll"><table><caption>EUR per 1 MW of trading quantity, summed over the '
            f'scored days of the month so far. Running: the values change every day until the month '
            f'settles on the 20th of the following month.</caption>'
            f'<thead><tr><th>Zone</th>{monthly_th(ctx, "month", "Month", False)}'
            f'{monthly_th(ctx, "extractable_value", "&ldquo;Speculative Fat&rdquo;<br>(Extractable)")}'
            f'{monthly_th(ctx, "trailing_bias_value", "&ldquo;Simplest trading strategy&rdquo; PnL<br>(Trailing bias)")}'
            f'{monthly_th(ctx, "days_scored", "Days scored /<br>days in month")}<th>File</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def latest_monthly_table(ctx, rel):
    """All five benchmarks of each zone's last settled month (scores-monthly-latest.csv)."""
    head = "".join(monthly_th(ctx, k, lbl) for k, lbl in VALUES)
    rows = []
    for z in ctx.zone_codes:
        r = ctx.monthly_latest.get(z)
        if r is None:
            rows.append(f'<tr><th>{z}</th><td colspan="8" class="muted">No settled month yet.</td></tr>')
            continue
        rows.append(f'<tr><th>{z}</th><td>{month_name(r["month"])}</td>'
                    + "".join(monthly_value(r[k]) for k, _ in VALUES) +
                    f'<td class="n">{r["days_scored"]} / {r["days_in_month"]}</td>'
                    f'<td class="n">{r["days_with_decision"]}</td></tr>')
    return (f'<div class="scroll"><table><caption>EUR per 1 MW of trading quantity, summed over the scored '
            f'days of the month. Settled: the values will not change. '
            f'{data_link(rel, "v1/scores-monthly-latest.csv", "File")}.</caption>'
            f'<thead><tr><th>Zone</th>{monthly_th(ctx, "month", "Month", False)}{head}'
            f'{monthly_th(ctx, "days_scored", "Days scored /<br>days in month")}'
            f'{monthly_th(ctx, "days_with_decision", "Days with<br>decision")}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def zone_monthly_table(ctx, z, rel):
    rows = sorted(ctx.monthly.get(z, []), key=lambda r: r["month"], reverse=True)
    if not rows:
        return '<p class="muted">No monthly totals yet.</p>'
    head = "".join(monthly_th(ctx, k, lbl) for k, lbl in VALUES)
    body = []
    for r in rows:
        cls = "" if r["status"] == "final" else ' class="open"'
        body.append(f'<tr{cls}><th>{month_name(r["month"])}</th>{monthly_status(ctx, r)}'
                    + "".join(monthly_value(r[k]) for k, _ in VALUES) +
                    f'<td class="n">{r["days_scored"]} / {r["days_in_month"]}</td>'
                    f'<td class="n">{r["days_with_decision"]}</td></tr>')
    return (f'<div class="scroll"><table><caption>Newest month first. {UNIT.replace("delivery day", "scored days of the month")}. '
            f'Running months change every day until they settle on the 20th of the following month. '
            f'{data_link(rel, "v1/" + z + "_scores-monthly.csv", "File")}.</caption>'
            f'<thead><tr>{monthly_th(ctx, "month", "Month", False)}{monthly_th(ctx, "status", "Status", False)}{head}'
            f'{monthly_th(ctx, "days_scored", "Days scored /<br>days in month")}'
            f'{monthly_th(ctx, "days_with_decision", "Days with<br>decision")}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def downloads(ctx, z, rel):
    sizes = {f["name"]: f["bytes"] for f in ctx.index["files"]}
    items = []
    for kind in ("scores", "forecasts"):
        for suffix, what in (("", "full history"), ("-90d", "last 90 days"), ("-latest", "latest day"),
                             ("-monthly", "monthly totals")):
            name = f"{z}_{kind}{suffix}.csv"
            if name in sizes:
                items.append(f'<li>{data_link(rel, "v1/" + name, name)} — {kind}, {what}, '
                             f'{sizes[name]:,} bytes</li>')
    return f'<ul class="files">{"".join(items)}</ul>'


def definitions(ctx):
    b = ctx.index["benchmarks"]
    return "<dl>" + "".join(
        f"<dt>{lbl} <code>{key}</code></dt><dd>{esc(b.get(key, ''))}</dd>" for key, lbl in VALUES
    ) + "</dl>"


# ---------------------------------------------------------------- pages

def latest_news(ctx, rel):
    if not ctx.news:
        return ""
    e = ctx.news[0]
    return (f'<h2>Latest news</h2><article class="news-latest"><p class="meta">{e["date"]}</p>'
            f'{md(chr(10).join(e["lines"]), rel)}'
            f'<p><a href="{rel("news/")}#{e["date"]}">All news</a></p></article>')


KEY_DEFINITIONS = """<dl class="defs">
<dt>&ldquo;Speculative Fat&rdquo;: how much a market holds &mdash; <code>extractable_value</code></dt>
<dd>Imagine a trader with a crystal ball who knows in advance both the day-ahead (DA) and the imbalance (IM) prices. For every 15-minute interval this trader buys or sells 1 MW at DA and closes the position at the IM price. The profit of such a trader is <code>extractable_value</code>.</dd>
<dt>&ldquo;Simplest trading strategy&rdquo;: how much of market fat is repeatable &mdash; <code>trailing_bias_value</code></dt>
<dd>Imagine a trader with no model, only a habit. For each hour of the day the trader looks at the previous three days, sees whether buying or selling at DA paid better in that hour, and follows the same pattern bidding for tomorrow. The profit of such a trader is <code>trailing_bias_value</code>.</dd>
</dl>"""

EXTRA_DEFINITIONS = """<dl class="defs">
<dt>Passive DA buy &mdash; <code>passive_da_buy_value</code></dt>
<dd>Imagine a trader who always buys 1 MW at DA in every 15-minute interval and closes the position at the IM price. The profit of such a trader is <code>passive_da_buy_value</code>.</dd>
<dt>Passive DA sell &mdash; <code>passive_da_sell_value</code></dt>
<dd>Imagine a trader who always sells 1 MW at DA in every 15-minute interval and closes the position at the IM price. The profit of such a trader is <code>passive_da_sell_value</code>. Read together with <code>passive_da_buy_value</code>, it shows whether there is a persistent bias between DA and IM prices.</dd>
<dt>Adverse &mdash; <code>adverse_value</code></dt>
<dd>Imagine the trader with the crystal ball again, now choosing the wrong side in every interval to lose as much as possible. The profit of such a trader is <code>adverse_value</code>. Where a zone settles imbalance at a single price, it is the exact mirror of <code>extractable_value</code>.</dd>
</dl>"""


def next_run(generated_ts):
    """The next scheduled run after the last one, from RUN_TIMES (local clock times -> UTC)."""
    if not generated_ts:
        return ""
    last = datetime.fromisoformat(generated_ts.replace("Z", "+00:00"))
    day = last.date()
    for k in range(3):
        d = day + timedelta(days=k)
        runs = sorted(
            datetime(d.year, d.month, d.day, int(t[:2]), int(t[3:]), tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)
            for t, tz in RUN_TIMES)
        for r in runs:
            if r > last:
                return r.strftime("%Y-%m-%dT%H:%M:%SZ")
    return ""


def utc_time(x):
    """A UTC instant; a small script adds the viewer's local time beside it.
    Without JavaScript the UTC value stands alone, which is complete."""
    return f'<time class="lt" datetime="{x}">{ts(x)}</time>'


LOCAL_TIME_JS = """<script>
document.querySelectorAll("time.lt").forEach(function (t) {
  var d = new Date(t.getAttribute("datetime"));
  if (isNaN(d)) return;
  t.insertAdjacentText("beforeend", " (" + d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}) + " local time)");
});
function openZone() {
  var d = location.hash && document.getElementById(location.hash.slice(1));
  if (d && d.tagName === "DETAILS") { d.open = true; d.scrollIntoView(); }
}
openZone();
window.addEventListener("hashchange", openZone);
</script>"""


def zone_link(rel, z):
    return f'<a href="{rel("benchmarks/")}#{z}">{z}</a>'


def home_scores_table(ctx, rel):
    rows = []
    for z in ctx.zone_codes:
        r = ctx.latest_score.get(z)
        if r is None:
            rows.append(f'<tr><th>{zone_link(rel, z)}</th><td colspan="5" class="muted">No scored day yet.</td></tr>')
            continue
        cells = []
        for key in ("extractable_value", "trailing_bias_value"):
            v = r[key]
            if v == "":
                cells.append('<td class="n muted">no decision</td>')
            else:
                sign = "pos" if float(v) > 0 else "neg" if float(v) < 0 else ""
                cells.append(f'<td class="n {sign}">{num(v)}</td>')
        rows.append(f'<tr><th>{zone_link(rel, z)}</th><td>{r["delivery_day"]}</td>{"".join(cells)}'
                    f'<td class="n">{r["ptu"]} / {r["ptu_with_action"]}</td>'
                    f'<td>{data_link(rel, r["source_file"], "score")}</td></tr>')
    return (f'<div class="scroll"><table><caption>{UNIT}.</caption>'
            '<thead><tr><th>Zone</th><th>Delivery day</th>'
            '<th class="n">Daily &ldquo;Speculative Fat&rdquo;<br>(Extractable)</th>'
            '<th class="n">Daily &ldquo;Simplest trading strategy&rdquo; PnL<br>(Trailing bias)</th>'
            '<th class="n">15-minute intervals<br>scored / forecasted</th><th>File</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def home_forecasts_table(ctx, rel):
    rows = []
    for z in ctx.zone_codes:
        r = ctx.latest_forecast.get(z)
        if r is None:
            rows.append(f'<tr><th>{zone_link(rel, z)}</th><td colspan="5" class="muted">No forecast yet.</td></tr>')
            continue
        rows.append(f'<tr><th>{zone_link(rel, z)}</th><td>{r["delivery_day"]}</td><td>{ts(r["knownby_ts"])}</td>'
                    f'<td class="n">{r["ptu_buy"]}</td><td class="n">{r["ptu_sell"]}</td>'
                    f'<td>{data_link(rel, r["source_file"], "forecast")}</td></tr>')
    return ('<div class="scroll"><table><caption>Forecast action of the &ldquo;simplest trading strategy&rdquo; '
            'for each interval: +1 means buy on DA, &minus;1 means sell on DA, NA means there is not enough '
            'data for a decision.</caption>'
            '<thead><tr><th>Zone</th><th>Delivery day</th><th>Published</th>'
            '<th class="n">Buy</th><th class="n">Sell</th><th>File</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def page_home(ctx):
    def body(rel):
        st = ctx.status
        b = ctx.index["benchmarks"]
        return f"""<div class="intro">{md(content('home.md'), rel)}</div>
<h2>Next trading action (Trailing Bias Value)</h2>
{home_forecasts_table(ctx, rel)}
<h2>Latest scored day</h2>
{home_scores_table(ctx, rel)}
<h2>Current month, running total</h2>
{home_current_month_table(ctx, rel)}
<h2>Last settled month</h2>
{home_monthly_table(ctx, rel)}
{home_chart(ctx)}
<h2>Two key benchmarks</h2>
{KEY_DEFINITIONS}
<p><a href="{rel('benchmarks/')}">Zones details</a> · <a href="{rel('docs/')}">Methodology and Data Interface</a></p>
{latest_news(ctx, rel)}"""
    return layout(ctx, "", "", body)


def page_benchmarks(ctx):
    def body(rel):
        st = ctx.status
        srows = "".join(
            f"<tr><th>{z}</th><td>{ts(st['areas'].get(z, {}).get('da_through', ''))}</td>"
            f"<td>{ts(st['areas'].get(z, {}).get('im_through', ''))}</td>"
            f"<td>{ts(st['areas'].get(z, {}).get('last_poll', ''))}</td></tr>"
            for z in ctx.zone_codes)
        zone_index = " · ".join(f'<a href="#{z}">{zone_name(ctx, z)}</a>' for z in ctx.zone_codes)
        zone_blocks = []
        for z in ctx.zone_codes:
            zi = ctx.zones[z]
            meta = (f'<span class="h-meta">EIC <code>{esc(zi.get("eic", ""))}</code> · '
                    f'{esc(zi.get("timezone", ""))}</span>')
            # method_note() is kept for later: at launch the page says nothing about
            # earlier methodologies (owner's call, 2026-10-02).
            ls, lf = ctx.latest_score.get(z), ctx.latest_forecast.get(z)
            brief = (f'Last scored day {ls["delivery_day"] if ls else "none yet"} · '
                     f'Next action {lf["delivery_day"] if lf else "none yet"}')
            # Collapsed by default; the script below opens the zone named in the URL hash.
            zone_blocks.append(
                f'<details class="zone" id="{z}"><summary><h2>{zone_name(ctx, z)} {meta}</h2>'
                f'<span class="z-brief">{brief}</span></summary>'
                f'{zone_days_table(ctx, z, rel)}<h3>Monthly totals</h3>{zone_monthly_table(ctx, z, rel)}'
                f'<h3>Archive</h3>{downloads(ctx, z, rel)}</details>')
        return f"""<h1>Benchmarks</h1>
<p class="version">Schema {esc(st['schema'])} · Methodology {esc(st['methodology'])}</p>
<p class="zones">Zones: {zone_index}</p>
<h2>Status</h2>
<p>Last run {ts(st['generated_ts'])}. Data through {ts(ctx.index['generated_from'])}.</p>
<div class="scroll"><table><thead><tr><th>Zone</th><th>Day-ahead through</th><th>Imbalance through</th><th>Last poll</th></tr></thead><tbody>{srows}</tbody></table></div>
<h2>Next trading action (Trailing Bias Value)</h2>
{latest_forecasts_table(ctx, rel)}
<h2>All zones, latest scored day</h2>
{latest_scores_table(ctx, rel)}
<h2>All zones, last settled month</h2>
{latest_monthly_table(ctx, rel)}
{''.join(zone_blocks)}
<h2>Definitions</h2>
<h3>Key</h3>
{KEY_DEFINITIONS}
<h3>Extra</h3>
{EXTRA_DEFINITIONS}"""
    return layout(ctx, "benchmarks/", "Benchmarks", body)


# ---------------------------------------------------------------- portfolio
# All numbers come from portfolio-daily.csv, portfolio-monthly.csv and
# index.json "portfolio" (zones, start day). The site only selects rows and sorts:
# zones in the order of index.json, strategies in the order below, ALL last.

STRATEGIES = [
    ("trailing_bias", "Trailing bias"),
    ("logistic_regression_always_trades", "Logistic regression, always trades"),
    ("logistic_regression_sens", "Logistic regression, sensitive"),
]
STRATEGY_COLOURS = ["#6B7780", "#157A7F", "#E39B2F"]
PORTFOLIO_UNIT = "EUR per 1 MW of trading capacity"


def trailing_bias_only(rows):
    """Schema 7 has one forecast row per strategy; the benchmark pages show trailing bias.
    Rows written before schema 7 have no strategy column."""
    return [r for r in rows if r.get("strategy", "") in ("", "trailing_bias")]


def line_chart(series, title):
    """series: [(label, colour, [(day, value), ...])]. Draws published values as they are."""
    W, H = 900, 300
    L, R, T, B = 70, 90, 16, 34
    series = [s_ for s_ in series if s_[2]]
    if not series:
        return '<p class="muted">No scored day yet.</p>'
    days = sorted({d for _, _, pts in series for d, _ in pts})
    d0, d1 = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    span = max((d1 - d0).days, 1)
    vals = [v for _, _, pts in series for _, v in pts] + [0.0]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1.0
    lo, hi = lo - pad, hi + pad

    def x(day):
        return L + (date.fromisoformat(day) - d0).days / span * (W - L - R)

    def y(v):
        return T + (hi - v) / (hi - lo) * (H - T - B)

    parts = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{esc(title)}" class="chart">']
    raw = (hi - lo) / 5
    mag = 10 ** len(str(int(abs(raw)))) / 10 if raw >= 1 else 1
    step = min((m * mag for m in (1, 2, 2.5, 5, 10)), key=lambda st: abs(st - raw))
    v = (lo // step + 1) * step
    while v < hi:
        yy = y(v)
        stroke = "#6B7780" if abs(v) < 1e-9 else "#D8DEE0"
        parts.append(f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{stroke}" stroke-width="1"/>')
        parts.append(f'<text x="{L - 8}" y="{yy + 4:.1f}" text-anchor="end" class="ax">{num(v)[:-3]}</text>')
        v += step
    parts.append(f'<text x="{L}" y="{H - 10}" text-anchor="start" class="ax">{d0.day} {d0.strftime("%b %Y")}</text>')
    if d1 != d0:
        parts.append(f'<text x="{W - R}" y="{H - 10}" text-anchor="end" class="ax">{d1.day} {d1.strftime("%b %Y")}</text>')
    # end labels: values only (names are in the legend), pushed apart if they overlap
    ends = []
    for label, col, pts in series:
        poly = " ".join(f"{x(dd):.1f},{y(vv):.1f}" for dd, vv in pts)
        if len(pts) == 1:
            parts.append(f'<circle cx="{x(pts[0][0]):.1f}" cy="{y(pts[0][1]):.1f}" r="3" fill="{col}"/>')
        parts.append(f'<polyline points="{poly}" fill="none" stroke="{col}" stroke-width="2"><title>{esc(label)}</title></polyline>')
        ends.append([y(pts[-1][1]) + 4, x(pts[-1][0]) + 6, col, pts[-1][1]])
    ends.sort()
    for i in range(1, len(ends)):
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 15)
    for yy, xx, col, vv in ends:
        parts.append(f'<text x="{xx:.1f}" y="{yy:.1f}" class="lab" fill="{col}">{num(vv)[:-3]}</text>')
    parts.append('</svg>')
    legend = "".join(f'<span class="key"><span class="swatch" style="background:{col}"></span>{esc(label)}</span>'
                     for label, col, _ in series)
    return f'<p class="legend">{legend}</p>' + "".join(parts)


def portfolio_chart(ctx):
    series = []
    for (key, label), col in zip(STRATEGIES, STRATEGY_COLOURS):
        pts = sorted((r["delivery_day"], float(r["value_cumulative"])) for r in ctx.portfolio_daily
                     if r["zone"] == "ALL" and r["strategy"] == key and r["value_cumulative"] != "")
        if pts:
            # value_cumulative is the total at the end of a day; the line starts at 0
            # at the end of the day before start_day (a start point, not a computed value)
            start = (date.fromisoformat(ctx.portfolio["start_day"]) - timedelta(days=1)).isoformat()
            if pts[0][0] > start:
                pts.insert(0, (start, 0.0))
        series.append((label, col, pts))
    return line_chart(series, "Running paper profit total, all Portfolio zones, by strategy")


def portfolio_forecasts_table(ctx, rel):
    top = "".join(f'<th colspan="2" class="grp">{label.replace(", ", ",<br>")}</th>' for _, label in STRATEGIES)
    sub_ = '<th class="n">Buy</th><th class="n">Sell</th>' * len(STRATEGIES)
    rows = []
    groups = [(label, block) for _, label, members in PORTFOLIO_GROUPS
              for block in [[zc for zc in ctx.portfolio["zones"] if zc in members]] if block]
    grouped = {zc for _, block in groups for zc in block}
    rest = [zc for zc in ctx.portfolio["zones"] if zc not in grouped]
    order = [(label, zc) for label, block in groups for zc in block] + [(None, zc) for zc in rest]
    current = None
    for label, zc in order:
        if label and label != current:
            rows.append(f'<tr class="grp-head"><th colspan="{3 + 2 * len(STRATEGIES)}">{label}</th></tr>')
            current = label
        rs = [ctx.portfolio_forecasts.get((zc, key)) for key, _ in STRATEGIES]
        days = sorted({r["delivery_day"] for r in rs if r})
        cells = "".join(f'<td class="n">{r["ptu_buy"]}</td><td class="n">{r["ptu_sell"]}</td>' if r
                        else '<td class="n muted">&mdash;</td>' * 2 for r in rs)
        src = next((r["source_file"] for r in rs if r and r["source_file"]), "")
        file_cell = data_link(rel, src, "forecast") if src else '<span class="muted">forecast</span>'
        rows.append(f'<tr><th>{zone_link(rel, zc)}</th><td>{" / ".join(days) or "none"}</td>{cells}'
                    f'<td>{file_cell}</td></tr>')
    cols = ('<colgroup><col class="c-zone"><col class="c-day">' + '<col class="c-num">' * (2 * len(STRATEGIES))
            + '<col class="c-file"></colgroup>')
    return ('<div class="scroll"><table class="pf-actions"><caption>Number of 15-minute intervals with each decision. '
            'Buy, +1: the strategy buys on the day-ahead auction and later sells on the imbalance market. '
            'Sell, &minus;1: the strategy sells on the day-ahead auction and later buys on the imbalance market. '
            'The other intervals of the day are 0, no trading action, or NA (not available): not enough data '
            'for a decision, because of data gaps or a model inconsistency. '
            f'{data_link(rel, "v1/forecasts-latest.csv", "File")}.</caption>'
            f'{cols}<thead><tr><th rowspan="2">Zone</th><th rowspan="2">Delivery day</th>{top}'
            f'<th rowspan="2">File</th></tr>'
            f'<tr>{sub_}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


# Fixed by the owner (2026-12-23); not a parameter in index.json. The sums per group come
# from the server as rows zone=extractable / zone=repeatable in portfolio-daily.csv.
PORTFOLIO_GROUPS = [
    ("extractable", "Extractable", ("RO", "CH", "EE", "DE_LU", "HR")),
    ("repeatable", "Repeatable", ("SI", "SE1", "FI", "LV", "BE")),
]


def portfolio_zone_table(ctx, rel):
    last = {}
    for r in ctx.portfolio_daily:
        k = (r["zone"], r["strategy"])
        if r["value_cumulative"] != "" and (k not in last or r["delivery_day"] > last[k]["delivery_day"]):
            last[k] = r
    n_cols = 2 + len(STRATEGIES)

    def row(key, name, cls=""):
        rs = [last.get((key, sk)) for sk, _ in STRATEGIES]
        days = sorted({r["delivery_day"] for r in rs if r})
        cells = "".join(monthly_value(r["value_cumulative"] if r else "") for r in rs)
        return f'<tr{cls}><th>{name}</th><td>{" / ".join(days) or "none"}</td>{cells}</tr>'

    zones = ctx.portfolio["zones"]
    rows, placed = [], set()
    for key, label, members in PORTFOLIO_GROUPS:
        block = [zc for zc in zones if zc in members]
        if not block:
            continue
        rows.append(f'<tr class="grp-head"><th colspan="{n_cols}">{label}</th></tr>')
        rows += [row(zc, zone_link(rel, zc)) for zc in block]
        rows.append(row(key, f"{label}, total", ' class="subtotal"'))
        placed.update(block)
    rows += [row(zc, zone_link(rel, zc)) for zc in zones if zc not in placed]   # a zone outside both groups
    rows.append(row("ALL", "All zones", ' class="total"'))

    head = "".join(f'<th class="n">{label}</th>' for _, label in STRATEGIES)
    return (f'<div class="scroll"><table><caption>Running total since {esc(ctx.portfolio["start_day"])}, '
            f'{PORTFOLIO_UNIT}. {data_link(rel, "v1/portfolio-daily.csv", "File")}.</caption>'
            f'<thead><tr><th>Zone</th><th>Through</th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def page_portfolio(ctx):
    def body(rel):
        pf = ctx.portfolio
        zones = "<br>".join(f'{label}: ' + " · ".join(zc for zc in pf["zones"] if zc in members)
                            for _, label, members in PORTFOLIO_GROUPS)
        intro = md(content("portfolio.md"), rel)
        return f"""<h1>Portfolio 2027–2029</h1>
{f'<div class="intro">{intro}</div>' if intro else ''}
<p class="version">Start day {esc(pf["start_day"])} · End day {esc(pf.get("end_day", ""))}</p>
<p class="zones">{zones}</p>
<h2>Running paper profit total, all zones</h2>
{portfolio_chart(ctx)}
<h2>Next trading action</h2>
{portfolio_forecasts_table(ctx, rel)}
{md(content("portfolio-strategies.md"), rel)}
<h2>Running paper profit total</h2>
{portfolio_zone_table(ctx, rel)}"""
    return layout(ctx, "portfolio/", "Portfolio 2027–2029", body)


def demote(text):
    """Shift markdown headings one level down, for a file shown as a section."""
    return re.sub(r"^(#{1,5})(\s)", r"#\1\2", text, flags=re.M)


def data_section(ctx, rel):
    idx = ctx.index
    base = f"{SITE_URL}/{DATA_PATH}"
    files = "".join(
        f'<tr><td>{data_link(rel, "v1/" + f["name"], f["name"])}</td><td class="n">{f["bytes"]:,}</td>'
        f'<td><code>{f["sha256"]}</code></td></tr>' for f in idx["files"])

    def cols(d):
        return "<dl>" + "".join(f"<dt><code>{esc(k)}</code></dt><dd>{esc(v)}</dd>" for k, v in d.items()) + "</dl>"
    return f"""<p class="lead">Files over HTTPS. There is no query interface.</p>
<p>Base address: <code>{base}</code></p>
<ul>
<li>Unit: {esc(idx['unit'])}.</li>
<li>Granularity: {esc(idx['granularity'])}.</li>
<li>Terms: {esc(idx['terms'])}</li>
<li>Heartbeat: {data_link(rel, 'status.xml', 'status.xml')}, rewritten by every run.</li>
</ul>
{md(demote(content('data.md')), rel)}
<h3>Files</h3>
<div class="scroll"><table><thead><tr><th>File</th><th class="n">Bytes</th><th>sha256</th></tr></thead><tbody>
<tr><td>{data_link(rel, 'v1/index.json', 'index.json')}</td><td></td><td>the map: vocabulary, definitions, files</td></tr>
<tr><td>{data_link(rel, 'v1/zones.json', 'zones.json')}</td><td></td><td>per zone: EIC, timezone, currencies, first and last day</td></tr>
{files}</tbody></table></div>
<h3>Score columns</h3>
{cols(idx.get('columns', {}))}
<h3>Benchmark columns</h3>
<p>As stated in <code>index.json</code>, which travels with the data. Plain-language definitions are under <a href="#methodology">Methodology</a>.</p>
{definitions(ctx)}
<h3>Forecast columns</h3>
{cols(idx.get('forecast_columns', {}))}
<h3>Monthly columns</h3>
{cols(idx.get('monthly_columns', {}))}"""


def page_docs(ctx, has_report):
    def body(rel):
        title = "A Retrospective Look at 2020–2026 Short-Term Power Trading Opportunities in Europe"
        report = (f'Report: <a href="{rel("docs/" + REPORT)}"><em>{title}</em></a> by Irina Chuchueva (PDF)'
                  if has_report else f"Report: <em>{title}</em> (PDF) is not published yet.")
        method = re.sub(r"^#\s+.*\n?", "", content("methodology.md"), count=1)
        return f"""<h1>Docs</h1>
<ul>
<li><a href="#methodology">Methodology</a></li>
<li><a href="#data">Data interface</a></li>
<li>{report}</li>
</ul>
<section id="methodology"><h2>Methodology</h2>
{md(demote(method), rel)}
<h3>The five benchmarks</h3>
<h4>Key</h4>
{KEY_DEFINITIONS}
<h4>Extra</h4>
{EXTRA_DEFINITIONS}
</section>
<section id="data"><h2>Data interface</h2>
{data_section(ctx, rel)}
</section>"""
    return layout(ctx, "docs/", "Docs", body)


def redirect(path, target):
    """A permanent address that moved inside another page. Works without JS."""
    depth = path.count("/")
    url = "../" * depth + target
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Moved</title>
<link rel="canonical" href="{SITE_URL}/{target}">
<meta http-equiv="refresh" content="0; url={url}">
</head>
<body><p><a href="{url}">This page is now part of Docs.</a></p></body>
</html>
"""


def page_news(ctx):
    def body(rel):
        parts = ["<h1>News</h1>"]
        for e in ctx.news:
            v = e["versions"]
            tag = ""
            if v:
                tag = '<p class="version">' + " · ".join(
                    f"{k.capitalize()} {v[k]}" for k in ("schema", "methodology") if k in v) + "</p>"
            parts.append(f'<article id="{e["date"]}"><h2>{e["date"]}</h2>{tag}'
                         f'{md(chr(10).join(e["lines"]), rel)}</article>')
        return "\n".join(parts)
    return layout(ctx, "news/", "News", body)


def page_content(ctx, path, name, title):
    cls = "page-" + name.rsplit(".", 1)[0]
    def body(rel):
        html_ = md(content(name), rel)
        # a line "{{definitions}}" in any content page is replaced by the shared definitions
        html_ = html_.replace("<p>{{definitions}}</p>",
                              f"<h3>Key</h3>\n{KEY_DEFINITIONS}\n<h3>Extra</h3>\n{EXTRA_DEFINITIONS}")
        return f'<div class="{cls}">{html_}</div>'
    return layout(ctx, path, title, body)


def sitemap(paths):
    urls = "".join(f"<url><loc>{SITE_URL}/{p}</loc></url>" for p in paths)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n')


# ---------------------------------------------------------------- build

def build(out):
    ctx = Ctx()
    ctx.status = read_status()
    ctx.m = ctx.status["methodology"]
    ctx.index = json.loads((DATA / "v1" / "index.json").read_text(encoding="utf-8"))
    verify_files(ctx.index)
    ctx.zones = json.loads((DATA / "v1" / "zones.json").read_text(encoding="utf-8"))
    ctx.zone_codes = sorted(ctx.zones)
    ctx.scores = {z: read_csv(f"{z}_scores.csv") for z in ctx.zone_codes}
    ctx.forecasts = {z: trailing_bias_only(read_csv(f"{z}_forecasts.csv")) for z in ctx.zone_codes}
    ctx.latest_score = {r["zone"]: r for r in read_csv("scores-latest.csv")}
    forecasts_latest = read_csv("forecasts-latest.csv")
    ctx.latest_forecast = {r["zone"]: r for r in trailing_bias_only(forecasts_latest)}
    ctx.portfolio = ctx.index.get("portfolio")
    ctx.portfolio_forecasts = {(r["zone"], r.get("strategy") or "trailing_bias"): r for r in forecasts_latest}
    ctx.portfolio_daily = read_csv("portfolio-daily.csv")
    ctx.monthly = {z: read_csv(f"{z}_scores-monthly.csv") for z in ctx.zone_codes}
    ctx.monthly_latest = {r["zone"]: r for r in read_csv("scores-monthly-latest.csv")}
    ctx.news = read_news()
    check_versions(ctx.news, ctx.status)

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    has_report = (CONTENT / REPORT).exists()
    pages = {
        "": page_home(ctx),
        "benchmarks/": page_benchmarks(ctx),
        "docs/": page_docs(ctx, has_report),
        "news/": page_news(ctx),
        "about/": page_content(ctx, "about/", "about.md", "About"),
        "chuchueva/": page_content(ctx, "chuchueva/", "chuchueva.md", "Irina Chuchueva"),
        "contact/": page_content(ctx, "contact/", "contact.md", "Contact"),
    }
    moved = {
        "docs/methodology/": redirect("docs/methodology/", "docs/#methodology"),
        "docs/data/": redirect("docs/data/", "docs/#data"),
        "support/": redirect("support/", "contact/#support"),   # merged into Contact, 2026-11-16
    }
    if ctx.portfolio:
        pages["portfolio/"] = page_portfolio(ctx)
    for path, text in list(pages.items()) + list(moved.items()):
        target = out / path / "index.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    shutil.copyfile(SRC / "style.css", out / "style.css")
    (out / "img").mkdir()
    for f in sorted((SRC / "img").iterdir()):
        if f.is_file() and f.name not in NOT_COPIED and not f.name.startswith("."):
            shutil.copyfile(f, out / "img" / f.name)
    shutil.copyfile(SRC / "img" / "og.png", out / "og.png")
    if has_report:
        shutil.copyfile(CONTENT / REPORT, out / "docs" / REPORT)
    shutil.copytree(DATA, out / DATA_PATH)
    (out / "sitemap.xml").write_text(sitemap(sorted(pages)), encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}/sitemap.xml\n",
                                    encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="_site")
    ap.add_argument("--data", default=None, help="data folder for a local check (default: data/)")
    args = ap.parse_args()
    if args.data:
        global DATA
        DATA = Path(args.data).resolve()
    try:
        build(Path(args.out))
    except BuildError as e:
        print(f"BUILD FAILED: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
