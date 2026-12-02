#!/usr/bin/env python3
"""Turns QuickBooks Online reports into finance.js, the file the Finance tab reads.

    python3 scripts/build_finance.py --pl ProfitAndLoss.json [--balance BalanceSheet.json] [--aging AgedReceivables.json] --out finance.js

The inputs are the reports exactly as the QuickBooks Online reports API returns them (JSON):
    ProfitAndLoss     accounting_method=Cash, summarize_column_by=Month   -> income by source, expenses by category, net result
    BalanceSheet      summarize_column_by=Month                           -> what the company owns and owes at each month end
    AgedReceivables   (the "A/R aging summary")                           -> money customers owe, by how late it is

A report that is left out keeps what finance.js already has for it. The A/R aging report lists customers by name;
only the totals by age and the number of customers leave this script, never a name.
"""
import argparse, datetime, json, re, sys

NET_GROUPS = {"GrossProfit", "NetOperatingIncome", "NetOtherIncome", "NetIncome"}       # results: shown as a change in dollars
COST_GROUPS = {"COGS", "Expenses", "OtherExpenses"}                                     # an increase is bad news


def num(v):
    try: return round(float(str(v).replace(",", "")), 2)
    except (TypeError, ValueError): return 0.0


def columns(report):
    """Index and month of every month column (the account column and the grand-total column are left out)."""
    cols = []
    for i, c in enumerate(report.get("Columns", {}).get("Column", [])):
        meta = {m.get("Name"): m.get("Value") for m in c.get("MetaData", [])}
        end = meta.get("EndDate") or meta.get("StartDate")
        if c.get("ColType") == "Money" and end and re.match(r"\d{4}-\d{2}", end): cols.append((i, end[:7]))
    return cols


def lines_of(report, cols, cost_groups=COST_GROUPS, net_groups=NET_GROUPS):
    out = []
    vals = lambda cd: [num(cd[i].get("value")) if i < len(cd) else 0.0 for i, _ in cols]
    def walk(rows, depth, cost):
        for r in rows:
            group = r.get("group"); c = cost or group in cost_groups or bool(re.search("liabilit", str(group or ""), re.I))
            head, kids, summary, data = r.get("Header"), (r.get("Rows") or {}).get("Row"), r.get("Summary"), r.get("ColData")
            if head and head.get("ColData") and (head["ColData"][0].get("value") or "").strip():
                line = {"name": head["ColData"][0]["value"].strip(), "head": 1}
                if depth: line["depth"] = min(depth, 3)
                out.append(line)
            if kids: walk(kids, depth + 1 if head else depth, c)
            if data and (data[0].get("value") or "").strip():
                line = {"name": data[0]["value"].strip(), "values": vals(data)}
                if depth: line["depth"] = min(depth, 3)
                if c: line["cost"] = 1
                out.append(line)
            if summary and summary.get("ColData") and (summary["ColData"][0].get("value") or "").strip():
                line = {"name": summary["ColData"][0]["value"].strip(), "total": 1, "values": vals(summary["ColData"])}
                if depth and not group: line["depth"] = min(depth, 3)
                if group in net_groups: line["diff"] = 1
                elif c: line["cost"] = 1
                out.append(line)
    walk(report.get("Rows", {}).get("Row", []), 0, False)
    return out


def statement(report):
    cols = columns(report)
    if not cols: raise SystemExit(f"{report.get('Header', {}).get('ReportName', 'report')}: no month columns. Ask QuickBooks for one column per month.")
    return [m for _, m in cols], lines_of(report, cols)


def aging(report):
    """Totals by age and how many customers owe something. No customer name is kept."""
    cols = [(i, (c.get("ColTitle") or "").strip()) for i, c in enumerate(report.get("Columns", {}).get("Column", [])) if c.get("ColType") == "Money" or i > 0]
    buckets = [(i, t) for i, t in cols if t and t.lower() != "total"]; total_col = next((i for i, t in cols if t.lower() == "total"), None)
    sums = [0.0] * len(buckets); customers = with_balance = 0; grand = None; biggest = []
    def walk(rows):
        nonlocal customers, with_balance, grand
        for r in rows:
            if (r.get("Rows") or {}).get("Row"): walk(r["Rows"]["Row"])
            cd = r.get("ColData")
            if cd and r.get("type", "Data") == "Data":
                customers += 1; row = [num(cd[i].get("value")) if i < len(cd) else 0.0 for i, _ in buckets]
                t = sum(row)
                if abs(t) > 0.005: with_balance += 1; biggest.append(t)
                for k, v in enumerate(row): sums[k] += v
            if r.get("group") == "GrandTotal" and (r.get("Summary") or {}).get("ColData") and total_col is not None:
                grand = num(r["Summary"]["ColData"][total_col].get("value"))
    walk(report.get("Rows", {}).get("Row", []))
    total = round(sum(sums), 2); biggest.sort(reverse=True)
    share = lambda n: round(sum(biggest[:n]) / total, 4) if total > 0 else 0
    return {"asOf": (report.get("Header", {}).get("EndPeriod") or report.get("Header", {}).get("Time", ""))[:10],
            "buckets": [t for _, t in buckets], "totals": [round(x, 2) for x in sums], "total": total, "reportTotal": grand,
            "customers": customers, "customersWithBalance": with_balance, "top5Share": share(5), "top10Share": share(10)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pl"); ap.add_argument("--balance"); ap.add_argument("--aging"); ap.add_argument("--out", default="finance.js"); ap.add_argument("--as-of", default=None)
    a = ap.parse_args()
    try:
        txt = open(a.out).read(); old = json.loads(txt[txt.index("window.FINANCE_DATA = ") + 22:txt.rindex(";")]) or {}
    except (OSError, ValueError):
        old = {}
    out = dict(old); today = a.as_of or datetime.date.today().isoformat()
    if a.pl:
        r = json.load(open(a.pl)); months, lines = statement(r); h = r.get("Header", {})
        out.update(source="QuickBooks Online · Profit and Loss", basis=h.get("ReportBasis") or "Cash", asOf=today, months=months, lines=lines,
                   period=f"{h.get('StartPeriod', '')} to {h.get('EndPeriod', '')}")
    if a.balance:
        r = json.load(open(a.balance)); months, lines = statement(r)
        out["balanceSheet"] = {"source": "QuickBooks Online · Balance Sheet", "basis": r.get("Header", {}).get("ReportBasis") or "Cash", "asOf": today, "months": months, "lines": lines, "stock": 1}
    if a.aging:
        out["arAging"] = {"source": "QuickBooks Online · A/R aging summary", **aging(json.load(open(a.aging))), "pulled": today}
    if not out.get("months"): raise SystemExit("nothing to write: give at least --pl the first time")
    with open(a.out, "w") as f:
        f.write("// Generated by scripts/build_finance.py from QuickBooks Online - do not edit by hand. No customer names.\n")
        f.write("window.FINANCE_DATA = "); json.dump(out, f, separators=(",", ":")); f.write(";\n")
    print(f"wrote {a.out}: profit and loss {out['months'][0]} to {out['months'][-1]} ({len(out['lines'])} lines)" + (", balance sheet" if a.balance else "") + (", A/R aging" if a.aging else ""))


if __name__ == "__main__":
    main()
