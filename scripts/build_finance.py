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
import argparse, collections, datetime, json, re, sys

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


CLEARED = {"r": "Reconciled", "reconciled": "Reconciled", "c": "Cleared", "cleared": "Cleared", "": "Uncleared", "uncleared": "Uncleared", "u": "Uncleared"}


def deposit_records(path):
    """The Deposit records and the Transaction List report that pulls.py saved, as the plain list deposit_totals() reads:
    [{date, amount, cleared, cust, ven, desc, lines}]. Also returns counts for the log (no names)."""
    d = json.load(open(path)); tx = d.get("transactions") or {}
    cols = [next((m.get("Value") for m in c.get("MetaData", []) if m.get("Name") == "ColKey"), c.get("ColTitle") or "") for c in (tx.get("Columns") or {}).get("Column", [])]
    ci = next((i for i, k in enumerate(cols) if re.search("clear|clr", str(k), re.I)), None)
    cleared, seen = {}, collections.Counter()
    def walk(rows):
        for r in rows:
            if (r.get("Rows") or {}).get("Row"): walk(r["Rows"]["Row"])
            cd = r.get("ColData")
            if not cd or ci is None or ci >= len(cd): continue
            tid = next((c.get("id") for c in cd if c.get("id")), None)
            v = CLEARED.get(str(cd[ci].get("value") or "").strip().lower(), str(cd[ci].get("value") or "").strip())
            seen[v] += 1
            if tid: cleared[str(tid)] = v
    walk((tx.get("Rows") or {}).get("Row", []))
    out, n_lines, n_named, n_status = [], 0, 0, 0
    for x in d.get("deposits") or []:
        lines = []
        for l in x.get("Line") or []:
            det = l.get("DepositLineDetail") or {}; ent = det.get("Entity") or {}; name = str(ent.get("name") or "")
            vendor = str(ent.get("type") or "").lower() == "vendor"
            lines.append({"cust": "" if vendor else name, "ven": name if vendor else "", "desc": str(l.get("Description") or ""), "amount": num(l.get("Amount"))})
            n_lines += 1; n_named += bool(name)
        note = str(x.get("PrivateNote") or "") or (lines[0]["desc"] if lines else "")
        st = cleared.get(str(x.get("Id")))
        n_status += st is not None
        out.append({"date": str(x.get("TxnDate") or "")[:10], "amount": num(x.get("TotalAmt")), "cleared": st or "", "cust": "", "ven": "", "desc": note, "lines": lines})
    info = {"deposits": len(out), "lines": n_lines, "linesWithName": n_named, "withStatus": n_status, "statusColumn": cols[ci] if ci is not None else None, "statuses": dict(seen)}
    return [o for o in out if re.match(r"\d{4}-\d{2}-\d{2}$", o["date"])], info


def add_deposits(out, path, pl_report, today):
    """Deposits by month, kind and insurer, and the findings that depend on them. The new totals replace the ones on file only
    when they agree with them for the months both cover: a reading that came out different is reported in the log instead."""
    from build_finance_xlsx import deposit_totals, finance_notes
    deps, info = deposit_records(path)
    if not deps or not info["withStatus"]:
        print("NOTE deposits not used: " + json.dumps(info)); return
    d = deposit_totals(deps, today, "QuickBooks Online · deposits, read every morning")
    old = out.get("deposits")
    if old and old.get("months"):
        both = [m for m in old["months"] if m in d["months"] and m < str(old.get("asOf") or "")[:7]]
        a = sum(old["total"][old["months"].index(m)] for m in both); b = sum(d["total"][d["months"].index(m)] for m in both)
        ta, tb = sum(old.get("enteredTwice") or []), sum(d["enteredTwice"])
        print("NOTE deposits compared " + json.dumps({**info, "months": len(both), "onFile": round(a), "read": round(b), "twiceOnFile": round(ta), "twiceRead": round(tb),
                                                      "kinds": {k["name"]: round(sum(k["values"])) for k in d["kinds"]}}))
        if both and a and abs(a - b) > 0.02 * abs(a) and str(old.get("source", "")).find("read every morning") < 0:
            print("NOTE deposits kept as they were: the reading differs from the totals on file by more than 2%"); return
    months, lines = statement(pl_report); ix = {m: i for i, m in enumerate(months)}
    def row(test):
        v = next((l["values"] for l in lines if l.get("values") and test(l)), None)
        return [round(v[ix[m]], 2) if v and m in ix else 0.0 for m in d["months"]]
    income = row(lambda l: l.get("total") and re.match(r"total income$", l["name"], re.I))
    insurance = row(lambda l: l.get("total") and re.match(r"total (for )?4010\b", l["name"], re.I))
    if not any(insurance): insurance = row(lambda l: re.match(r"4010\b", l["name"]))
    if not any(income):
        print("NOTE deposits not used: the profit and loss has no Total Income line"); return
    out["incomeByPayer"] = {"months": d["months"], "rows": d.pop("byPayer"), "unassigned": d.pop("unassigned"), "source": "QuickBooks deposits, by the insurer written on each deposit"}
    out["deposits"] = d; out["plIncome"] = income; out["plInsurance"] = insurance
    notes = finance_notes(out)
    if notes: out["notes"] = notes
    print("NOTE deposits updated through " + d["lastDeposit"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deposits", help="the deposits and transaction list saved by the nightly read (pulls.py)")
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
    if a.deposits and a.pl:
        try: add_deposits(out, a.deposits, json.load(open(a.pl)), today)
        except Exception as e: print("NOTE deposits not used: " + type(e).__name__ + " " + str(e)[:200])      # the three reports above are still written
    if not out.get("months"): raise SystemExit("nothing to write: give at least --pl the first time")
    with open(a.out, "w") as f:
        f.write("// Generated by scripts/build_finance.py from QuickBooks Online - do not edit by hand. No customer names.\n")
        f.write("window.FINANCE_DATA = "); json.dump(out, f, separators=(",", ":")); f.write(";\n")
    print(f"wrote {a.out}: profit and loss {out['months'][0]} to {out['months'][-1]} ({len(out['lines'])} lines)" + (", balance sheet" if a.balance else "") + (", A/R aging" if a.aging else ""))


if __name__ == "__main__":
    main()
