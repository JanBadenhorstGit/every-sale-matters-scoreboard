#!/usr/bin/env python3
"""Every-sale-matters scoreboard pipeline.

Downloads the team's Google Sheets (public "anyone with link" access),
applies the same counting rules as the comparison report, and writes
scoreboard.json for the widget.

Counting rules (from the scoreboard / comparison report Method tab):
- A registration = a named registrar row with a student name OR CRM ID.
- Status "Cancelled" excluded; "Confirmed" and "Docs Received" count.
- August baseline: person's August total / 20 recorded days.
- Expected for a period = August per-day * recorded days in that period.
- Personal best = best single day since (and including) August.
- Christa and ChristaB are separate people; ClarenceB excluded.
"""

import json, os
import re
import sys
import urllib.request
from datetime import datetime, date
from pathlib import Path

import openpyxl

BASE = Path(__file__).resolve().parent
CACHE = BASE / "sheets"
OUT = BASE / "scoreboard.json"

# One entry per month, oldest first. "reg" = that month's Registration
# Spreadsheet, "incentive" = that month's incentive spreadsheet (weekly
# incentives + cash). All sheets must be shared "anyone with the link: viewer".
# The pipeline picks the entry for the current month (South Africa time) as
# "current", the entry before it as "previous", and loads every earlier month
# as well for the personal-best-since-August figure. Add next month's two IDs
# here before the 1st; if the current month is missing, the latest entry is
# used and the run prints a loud WARNING so the page is not silently stale.
MONTH_SHEETS = {
    "2026-08": {"reg": "1HEe6HTjmz1knhvp02DliHapCqtM0pZuJasK9pYXb034"},
    "2026-09": {"reg": "1KBcTzi88HrO1kVoTHOvM8ZRv52oOjgE-kPIgIg22J_A",
                "incentive": "1A8aqIF5etGw2CelyXDqCfnSlgCshGw3a0VqV80CvfL8"},
    "2026-10": {"reg": "124OiuQRk9COQPzMdhSMNvSK5DgOumIQB_DKtw4fcIiY",
                "incentive": "1Bb017mci3fYz7X_jj8m_Rhz8d6tzwU6P0_YyUdObzrw"},
}
COMPARISON_SHEET = "1j0DhPZkcBRQgGxKtbEOWNSKNXkqqhUh16BWgYeHTst8"  # roster + August baselines + Method

# month_sheets.json is maintained by v2/discover_sheets.py (finds each month's sheets by name in Drive).
# Entries there extend/override MONTH_SHEETS so new months need no code change.
_MS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "month_sheets.json")
if os.path.exists(_MS):
    try:
        for _k, _v in json.load(open(_MS)).get("months", {}).items():
            MONTH_SHEETS.setdefault(_k, {}).update({a: b for a, b in _v.items() if b})
    except Exception as _e:  # never let a bad config file stop the refresh
        print(f"WARNING: could not read month_sheets.json: {_e}", file=sys.stderr)


def pick_months(today=None):
    """Return (current_key, previous_key, earlier_keys, config_is_stale)."""
    from datetime import timezone, timedelta
    today = today or datetime.now(timezone(timedelta(hours=2))).date()  # SAST
    want = f"{today.year:04d}-{today.month:02d}"
    keys = sorted(MONTH_SHEETS)
    usable = [k for k in keys if k <= want]
    if not usable:
        raise SystemExit(f"MONTH_SHEETS has no entry on or before {want}")
    cur = usable[-1]
    stale = cur != want
    prev = usable[-2] if len(usable) >= 2 else None
    earlier = usable[:-2] if len(usable) >= 2 else []
    return cur, prev, earlier, stale


def build_sheets():
    cur, prev, earlier, stale = pick_months()
    if stale:
        print(f"WARNING: no MONTH_SHEETS entry for the current month; using {cur}. "
              f"Add this month's Registration and incentive sheet IDs to MONTH_SHEETS.", file=sys.stderr)
    sheets = {"current": MONTH_SHEETS[cur]["reg"], "comparison": COMPARISON_SHEET}
    inc = MONTH_SHEETS[cur].get("incentive")
    if not inc:
        raise SystemExit(f"MONTH_SHEETS[{cur!r}] has no incentive sheet ID")
    sheets["incentive"] = inc
    if prev:
        sheets["previous"] = MONTH_SHEETS[prev]["reg"]
    for k in earlier:
        sheets[f"earlier_{k}"] = MONTH_SHEETS[k]["reg"]
    return sheets, cur, stale


SHEETS, CURRENT_MONTH, CONFIG_STALE = build_sheets()

AUG_RECORDED_DAYS = 20  # per the Method tab

ENROLMENT_LEVELS = [  # (min qualifying debit orders, rand amount)
    (25, 400), (30, 550), (35, 650), (40, 750), (45, 850), (50, 1000),
    (55, 1100), (60, 1200), (65, 1300), (70, 1400), (75, 1500),
    (80, 1600), (85, 1700), (90, 1800), (95, 1900), (100, 2000),
]

CASH_BRACKETS = [  # (min amount, incentive) — applied per row/payment
    (40000, 1000), (30000, 700), (20000, 500), (10000, 300),
    (5000, 200), (2500, 100), (700, 50), (0, 0),
]

DAY_TAB_RE = re.compile(r"^\s*(\d{1,2})\s*([A-Za-z]{3,})\s*$")


def month_num(mon):
    months = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sept": 9, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    return months.get(mon.lower())


def parse_day_tab(title):
    m = DAY_TAB_RE.match(title.strip())
    if not m:
        return None
    n = month_num(m.group(2))
    if not n:
        return None
    return date(2026, n, int(m.group(1)))


def download(sheet_id, dest):
    """Public xlsx export (works in GitHub Actions); falls back to the gws CLI export when the public
    endpoint stalls, which happens from the automation sandbox."""
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read()
        dest.write_bytes(data)
        return dest
    except Exception as e:  # noqa: BLE001
        import json, shutil, subprocess
        if not shutil.which("gws"):
            raise
        print(f"public export failed for {sheet_id} ({e}); using gws export", file=sys.stderr)
        params = {"fileId": sheet_id, "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        rel = os.path.relpath(dest, os.getcwd())  # gws refuses output paths outside the working directory
        r = subprocess.run(["gws", "drive", "files", "export", "--params", json.dumps(params), "-o", rel],
                           capture_output=True, text=True, timeout=180)
        if r.returncode != 0 or not dest.exists():
            raise RuntimeError(f"gws export failed: {r.stderr.strip()[:200]}")
        return dest


def norm(name):
    return re.sub(r"\s+", " ", str(name or "").strip()).lower()


def g(row, i):
    """Safe column access: '' for missing/short rows."""
    return row[i] if i < len(row) and row[i] is not None else ""


# ---- sheet layout -------------------------------------------------------------------------------
# The Registration Spreadsheet's columns move: December 2026 dropped "EFT Front Money" and "0 EFT" and replaced
# the "D/O" X-column with "Payment Structure". Every reader therefore goes through sale_rows(), which finds the
# columns by heading and hands back rows in ONE fixed layout (the original one, below), whatever the sheet looks like.
LAYOUT = ["registrar", "calculator", "crm id", "id number", "student name", "acc. phone no.", "guarantor number", "course",
          "eft front money", "0 eft", "paid", "d/o", "comments", "1st pay date", "1st payment", "2nd pay date", "2nd payment", "pargo"]
STRUCTURE = "payment structure"
_BOOK_LAYOUT = {}  # id(workbook) -> column map of the last tab with readable headings


def is_debit_order(v):
    """'X' (old layout) or a Payment Structure naming a debit order ('D/O', 'Front Money(D/O)')."""
    t = str(v or "").strip().upper()
    return t == "X" or "D/O" in t


def column_map(header):
    """{layout position: sheet position}, or None when the header row is blank or unreadable."""
    names = [re.sub(r"\s+", " ", str(h or "")).strip().lower() for h in header]
    known = {}
    for i, h in enumerate(LAYOUT):
        if h in names:
            known[i] = names.index(h)
    if STRUCTURE in names:
        known[11] = names.index(STRUCTURE)
    if len(known) < 8 or 12 not in known or 11 not in known:
        return None
    used = set(known.values())
    out = dict(known)
    for i in range(len(LAYOUT)):  # a heading typed over by accident: take the free column next to its neighbour
        if i not in out and i not in (8, 9):
            left = max((k for k in known if k < i), default=None)
            pos = i if left is None else known[left] + (i - left)
            if pos not in used:
                out[i] = pos
    return out


def sale_rows(ws):
    """Data rows of a daily tab in LAYOUT order. The debit-order column always reads 'X' or ''."""
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None) or ()
    cmap = column_map(header)
    book = id(ws.parent)
    if cmap:
        _BOOK_LAYOUT[book] = cmap
    else:
        cmap = _BOOK_LAYOUT.get(book) or {i: i for i in range(len(LAYOUT))}
    for r in rows:
        out = [r[cmap[i]] if i in cmap and cmap[i] < len(r) else None for i in range(len(LAYOUT))]
        out[11] = "X" if is_debit_order(out[11]) else ""
        yield out


def drop_empty_days(days):
    """A tab with no registrations at all is a closed or not-yet-captured day, not a day of zero sales."""
    kept = {d: v for d, v in days.items() if v["reg"]}
    return kept or days


def count_daily_tab(ws):
    """Return {registrar_norm: count} of qualifying registrations in one daily tab."""
    counts = {}
    for r in sale_rows(ws):
        registrar = str(g(r, 0)).strip()
        if not registrar or registrar.startswith("="):
            continue
        crm = str(g(r, 2)).strip()
        student = str(g(r, 4)).strip()
        status = str(g(r, 12)).strip().lower()
        if not (crm or student):
            continue  # no student name and no CRM ID
        if status == "cancelled":
            continue
        key = norm(registrar)
        counts[key] = counts.get(key, 0) + 1
    return counts


def count_daily_debit_orders(ws):
    """{registrar_norm: count} of qualifying D/O ('X' in col L) rows."""
    counts = {}
    for r in sale_rows(ws):
        registrar = str(g(r, 0)).strip()
        if not registrar or registrar.startswith("="):
            continue
        crm = str(g(r, 2)).strip()
        student = str(g(r, 4)).strip()
        status = str(g(r, 12)).strip().lower()
        do = str(g(r, 11)).strip().upper()
        if not (crm or student) or status == "cancelled":
            continue
        if do != "X":
            continue
        key = norm(registrar)
        counts[key] = counts.get(key, 0) + 1
    return counts


def count_incentive_do(ws):
    """Incentive-sheet daily tabs have their own layout; the debit-order and comments columns are found by heading."""
    counts = {}
    rows = ws.iter_rows(values_only=True)
    names = [str(h or "").strip().lower() for h in (next(rows, None) or ())]
    c_do = names.index(STRUCTURE) if STRUCTURE in names else names.index("d/o") if "d/o" in names else 4
    c_status = names.index("comments") if "comments" in names else 5
    for r in rows:
        registrar = str(g(r, 0)).strip()
        if not registrar or registrar.startswith("="):
            continue
        status = str(g(r, c_status)).strip().lower()
        if not is_debit_order(g(r, c_do)) or status == "cancelled":
            continue
        key = norm(registrar)
        counts[key] = counts.get(key, 0) + 1
    return counts


def load_daily_book(path, do_counter=count_daily_debit_orders, data_only=False):
    """{date: {'reg': {name: n}, 'do': {name: n}}} for every day tab in a workbook.

    data_only=True reads the cached values of formula cells. The incentive
    sheet's daily tabs are IMPORTRANGE formulas from October 2026 onwards, so
    without it every cell reads as "=IFERROR(..." and no debit order is counted.
    """
    wb = openpyxl.load_workbook(path, read_only=True, data_only=data_only)
    days = {}
    for ws in wb.worksheets:
        d = parse_day_tab(ws.title)
        if not d:
            continue
        days[d] = {"reg": count_daily_tab(ws), "do": do_counter(ws)}
    wb.close()
    return dict(sorted(days.items()))


def cash_incentive_for(amount):
    for floor, inc in CASH_BRACKETS:
        if amount >= floor:
            return inc
    return 0


def enrolment_incentive_for(n):
    best = 0
    for floor, amt in ENROLMENT_LEVELS:
        if n >= floor:
            best = amt
    return best


def next_enrolment_level(n):
    for floor, amt in ENROLMENT_LEVELS:
        if n < floor:
            return floor, amt
    return None, None


def week_of(d):
    """Monday of the work week containing d."""
    return d.fromordinal(d.toordinal() - d.weekday())


def main():
    CACHE.mkdir(exist_ok=True)
    files = {}
    for key, sid in SHEETS.items():
        dest = CACHE / f"{key}_{sid}.xlsx"
        try:
            download(sid, dest)
            files[key] = dest
            print(f"downloaded {key}: {dest.stat().st_size} bytes", file=sys.stderr)
        except Exception as e:
            if dest.exists():
                files[key] = dest
                print(f"download failed for {key}, using cache: {e}", file=sys.stderr)
            else:
                raise

    # ---- roster from comparison report ----
    wb = openpyxl.load_workbook(files["comparison"], read_only=True)
    ws = wb["All Colleges"]
    roster = []  # {name, college, aug_total, aug_per_day}
    for r in ws.iter_rows(min_row=9, values_only=True):
        name = str(g(r, 1)).strip()
        if not name or name.upper() == "TOTAL" or name.lower() == "registrar":
            continue
        roster.append({
            "name": name,
            "college": str(g(r, 2)).strip(),
            "aug_total": float(g(r, 3) or 0),
            "aug_per_day": float(g(r, 4) or 0),
        })
    wb.close()
    roster_keys = {norm(p["name"]) for p in roster}

    # ---- daily data ----
    prev_days = drop_empty_days(load_daily_book(files["previous"])) if "previous" in files else {}   # previous month
    curr_days = drop_empty_days(load_daily_book(files["current"]))    # current month
    inc_days = load_daily_book(files["incentive"], do_counter=count_incentive_do, data_only=True)  # incentive sheet's own daily tabs

    all_days = {}
    for key in sorted(k for k in files if k.startswith("earlier_")):
        all_days.update(load_daily_book(files[key]))  # months before "previous", for personal best since August
    all_days.update(prev_days)
    all_days.update(curr_days)
    if not curr_days:
        print("WARNING: no daily tabs in current month sheet", file=sys.stderr)
        curr_days = prev_days
    # the month's sheet is created with every working day's tab up front, so 'latest' must be the last tab
    # on or before today, not the last tab in the book (otherwise an empty 30 Nov tab becomes 'today' on 2 Nov)
    _today = date.today()
    latest = max([d for d in curr_days if d <= _today] or [min(curr_days)])
    today_counts = curr_days[latest]["reg"]

    day_list = sorted(d for d in curr_days if d <= latest)  # future tabs (empty) are not part of any period
    _before = sorted(d for d in all_days if d < latest)
    yesterday = _before[-1] if _before else None  # may fall in the previous month on the 1st working day

    def period_days(period):
        if period == "today":
            return [latest]
        if period == "yesterday":
            return [yesterday] if yesterday else []
        if period == "week":
            wk = week_of(latest)
            return [d for d in day_list if week_of(d) == wk]
        if period == "month":
            return day_list
        return []

    def sum_period(days, source):
        total = {}
        for d in days:
            for k, v in source.get(d, {"reg": {}})["reg"].items():
                total[k] = total.get(k, 0) + v
        return total

    periods = {}
    for p in ("today", "yesterday", "week", "month"):
        days = period_days(p)
        counts = sum_period(days, all_days if p == "yesterday" else curr_days)
        periods[p] = {
            "recorded_days": len(days),
            "days": [d.isoformat() for d in days],
            "counts": {k: counts.get(k, 0) for k in roster_keys},
        }

    # ---- personal best since August (single day) ----
    best = {k: 0 for k in roster_keys}
    prev_best = {k: 0 for k in roster_keys}
    for d, data in all_days.items():
        for k, v in data["reg"].items():
            if d <= latest and k in best:
                best[k] = max(best[k], v)
            if d < latest and k in prev_best:
                prev_best[k] = max(prev_best[k], v)

    # ---- colleges: current month vs August pace ----
    month_days_n = len(periods["month"]["days"])
    colleges = {}
    for p in roster:
        c = p["college"]
        e = colleges.setdefault(c, {"now": 0, "expected": 0.0, "aug_per_day": 0.0})
        e["now"] += periods["month"]["counts"].get(norm(p["name"]), 0)
        e["expected"] += p["aug_per_day"] * month_days_n
        e["aug_per_day"] += p["aug_per_day"]
    for c, e in colleges.items():
        e["pct"] = (e["now"] / e["expected"] * 100) if e["expected"] else 0.0

    # ---- weekly incentives ----
    wk = week_of(latest)
    inc_week_days = [d for d in sorted(inc_days) if week_of(d) == wk]
    do_counts = {}
    for d in inc_week_days:
        for k, v in inc_days[d]["do"].items():
            do_counts[k] = do_counts.get(k, 0) + v

    wb = openpyxl.load_workbook(files["incentive"], read_only=True, data_only=True)
    # find the week-number of the current week from tab names like 'Week 3 Total'
    week_tabs = [t for t in wb.sheetnames if re.match(r"^Week\s+\d+\s+Total$", t.strip())]
    cash_rows = []
    paid = {}
    def week_range_dates(tabname):
        # 'Week 3 Total' -> dates from inc_days grouped by week number order
        return None
    # map week tab to its Monday via the daily tabs it references: simpler —
    # weeks are in order; compute week index of current week among all weeks present
    all_inc_days_sorted = sorted(inc_days)
    week_mondays = sorted({week_of(d) for d in all_inc_days_sorted})
    cur_week_idx = week_mondays.index(wk) if wk in week_mondays else None
    cash_by_person = {}
    ref_by_person = {}
    if cur_week_idx is not None:
        tab = f"Week {cur_week_idx + 1} Total"
        if tab in wb.sheetnames:
            ws = wb[tab]
            for r in ws.iter_rows(min_row=4, values_only=True):
                name = str(g(r, 0)).strip()
                if not name:
                    continue
                paid_flag = str(g(r, 18)).strip().lower()
                paid[norm(name)] = paid_flag in ("true", "yes", "1", "x")
        cash_tab = f"Cash Payments Week {cur_week_idx + 1}"
        if cash_tab in wb.sheetnames:
            ws = wb[cash_tab]
            for r in ws.iter_rows(min_row=3, values_only=True):
                name = str(g(r, 1)).strip()
                amt = g(r, 2)
                if not name or not isinstance(amt, (int, float)):
                    continue
                if isinstance(amt, bool):
                    continue
                amt = float(amt)
                k = norm(name)
                cash_by_person[k] = cash_by_person.get(k, 0) + amt
                ref_by_person[k] = ref_by_person.get(k, 0) + cash_incentive_for(amt)
    wb.close()

    incentives = {}
    # everyone in the incentive sheet, not only comparison-roster names (new starters earn incentives too)
    for k in sorted(roster_keys | set(do_counts) | set(cash_by_person)):
        n_do = do_counts.get(k, 0)
        cash = cash_by_person.get(k, 0.0)
        inc = {
            "debit_orders": n_do,
            "enrolment_incentive": enrolment_incentive_for(n_do),
            "cash_collected": cash,
            "cash_incentive": ref_by_person.get(k, 0),
            "paid": paid.get(k, False),
        }
        inc["total"] = inc["enrolment_incentive"] + inc["cash_incentive"]
        floor, amt = next_enrolment_level(n_do)
        inc["next_level_at"] = floor
        inc["next_level_amount"] = amt
        inc["to_next_level"] = (floor - n_do) if floor else 0
        incentives[k] = inc

    # ---- people payload ----
    people = []
    for p in roster:
        k = norm(p["name"])
        daily_best = best.get(k, 0)
        people.append({
            "name": p["name"],
            "college": p["college"],
            "aug_per_day": p["aug_per_day"],
            "today": periods["today"]["counts"].get(k, 0),
            "yesterday": periods["yesterday"]["counts"].get(k, 0) if yesterday else None,
            "week": sum(periods["week"]["counts"].get(k, 0) for _ in [0]),
            "month": periods["month"]["counts"].get(k, 0),
            "best_day": daily_best,
            "prev_best": prev_best.get(k, 0),
            "incentive": incentives[k],
        })
    for ppl in people:
        ppl["week"] = sum(
            curr_days[d]["reg"].get(norm(ppl["name"]), 0) for d in period_days("week")
        )

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "latest_day": latest.isoformat(),
        "month": CURRENT_MONTH,
        "config_stale": CONFIG_STALE,
        "month_recorded_days": month_days_n,
        "aug_recorded_days": AUG_RECORDED_DAYS,
        "people": people,
        "incentives_all": incentives,
        "colleges": colleges,
        "periods": {p: {"recorded_days": v["recorded_days"], "days": v["days"]}
                    for p, v in periods.items()},
    }
    OUT.write_text(json.dumps(payload, indent=1, default=str))
    print(f"wrote {OUT}", file=sys.stderr)
    return payload


if __name__ == "__main__":
    main()
