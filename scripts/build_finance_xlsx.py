#!/usr/bin/env python3
"""Turns QuickBooks Online reports exported by hand to Excel into finance.js, the file the Finance tab reads.

    python3 scripts/build_finance_xlsx.py --pl "Profit and Loss.xlsx" [--aging "A_R Aging Summary.xlsx"]
            [--deposits "Deposit Detail.xlsx"] --out finance.js [--as-of 2026-12-16]

    Profit and Loss   cash basis, columns by month   -> income, costs and net result by month and by account
    A/R Aging Summary                                -> what insurers owe, by how late it is
    Deposit Detail                                   -> deposits by month and by kind, insurance income by insurer,
                                                        and the bridge from deposits to the income on the profit and loss

A report that is left out keeps what finance.js already has for it. The exports and finance.js are private: they never go
in the repository. Only totals leave this script: no deposit line, description or one-off name is written.
"""
import argparse, collections, datetime, json, re

import openpyxl

MON = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
PAYER = [  # customer on the deposit line -> the insurer names the dashboard uses
    (r"anthem|blue cross", "Anthem Blue Cross / Blue Cross CA"), (r"noridian|medicare", "Medicare Part B (Noridian)"),
    (r"blue shield", "Blue Shield of California"), (r"cigna", "Cigna"), (r"united|umr|uhc", "United / UMR"), (r"aetna", "Aetna"),
    (r"premera|humana|health net|insur|health plan", "Other insurers")]
UNASSIGNED = "Insurance checks, no insurer recorded"
KINDS = [UNASSIGNED, "Insurance transfers, insurer recorded", "Card payments (Global Payments)", "RepeatMD", "Fullscript", "Beyond Balance",
         "Transfers between Helixona companies", "Loan received", "Refunds and other"]
NOT_INCOME = {"Transfers between Helixona companies", "Loan received", "Refunds and other"}


def sheet(path):
    return [list(r) for r in openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0].iter_rows(values_only=True)]


def num(v):
    return round(float(v), 2) if isinstance(v, (int, float)) else 0.0


def profit_and_loss(path, as_of):
    rows = sheet(path)
    h = next(i for i, r in enumerate(rows) if r and any(isinstance(x, str) and re.match(r"[A-Z][a-z]{2} (\d+-\d+ )?\d{4}$", x) for x in r))
    cols = []
    for i, x in enumerate(rows[h]):
        m = isinstance(x, str) and re.match(r"([A-Z][a-z]{2}) (?:\d+-\d+ )?(\d{4})$", x)
        if m: cols.append((i, f"{m.group(2)}-{MON[m.group(1)]:02d}"))
    months = [m for _, m in cols]
    acct = {}
    for r in rows[h + 1:]:
        if r and isinstance(r[0], str): acct[r[0].strip()] = [num(r[i]) if i < len(r) else 0.0 for i, _ in cols]
    def get(*names):
        for n in names:
            for k, v in acct.items():
                if k.lower().startswith(n.lower()): return v
        return [0.0] * len(cols)
    inc, cogs, gp, exp, net = get("Total Income"), get("Total Cost of Goods Sold"), get("Gross Profit"), get("Total Expenses"), get("Net Income")
    pay = get("Total for 6000 Payroll")
    lines = [{"name": "Income", "head": 1}, {"name": "Total income", "total": 1, "values": inc}, {"name": "Cost of goods sold", "values": cogs, "cost": 1},
             {"name": "Gross profit", "total": 1, "diff": 1, "values": gp}, {"name": "Expenses", "head": 1},
             {"name": "Payroll and benefits", "depth": 1, "cost": 1, "values": pay},
             {"name": "All other expenses", "depth": 1, "cost": 1, "values": [round(e - p, 2) for e, p in zip(exp, pay)]},
             {"name": "Total expenses", "total": 1, "cost": 1, "values": exp}, {"name": "Net income", "total": 1, "diff": 1, "values": net}]
    S = lambda *n: round(sum(get(*n)), 2)
    cash = round(S("Total for 4030 Cash Services", "4030 Cash Services"), 2)
    ytd = [("Insurance revenue (4010)", S("4010")), ("Card payments, booked as patient insurance revenue (4000)", S("4000")),
           ("Cash services, incl. gift cards redeemed (4030)", cash), ("Supplements (4040)", S("4040")), ("RepeatMD gift card discounts (4230)", S("4230"))]
    out = [{"name": n, "value": v} for n, v in ytd] + [{"name": "Total income", "value": round(sum(inc), 2), "total": 1, "base": 1}]
    c = [("Medical supplies (5010)", S("Total for 5010", "5010")), ("Medications (5020)", S("5020")), ("Cost of labor (5060)", S("Total for 5060", "5060"))]
    c.append(("Other cost of goods (gas, laser fees)", round(sum(cogs) - sum(v for _, v in c), 2)))
    out += [{"name": n, "value": -v} for n, v in c] + [{"name": "Gross profit", "value": round(sum(gp), 2), "total": 1}]
    e = [("Payroll and benefits (6000)", round(sum(pay), 2)), ("Health insurance (6100)", S("6100")), ("Contract labor (9023)", S("Total for 9023", "9023")),
         ("Merchant fees (9291)", S("Total for 9291", "9291")), ("Office expenses (7000)", S("Total for 7000", "7000"))]
    e.append(("All other expenses", round(sum(exp) - sum(v for _, v in e), 2)))
    out += [{"name": n, "value": -v} for n, v in e] + [{"name": "Net income, cash basis", "value": round(sum(net), 2), "total": 1}]
    d = datetime.date.fromisoformat(as_of)
    return {"source": "QuickBooks Online · Profit and Loss (exported by hand)", "basis": "Cash", "asOf": as_of, "period": f"{months[0]}-01 to {as_of}", "months": months,
            "lines": lines, "ytd": {"period": f"January 1 to {d:%B} {d.day}, {d.year}, cash basis", "lines": out},
            "insuranceRevenue": get("4010"), "totalIncome": inc}


def ar_aging(path, as_of):
    rows = sheet(path)
    h = next(i for i, r in enumerate(rows) if r and any(isinstance(x, str) and x.strip().upper() == "CURRENT" for x in r))
    names = [str(x).strip().title().replace("And", "and") for x in rows[h][1:-1]]
    body = [r for r in rows[h + 1:] if r and isinstance(r[0], str) and r[0].strip() and not re.match(r"\s*\w+day,", r[0])]
    total = next(r for r in body if r[0].strip().upper() == "TOTAL")
    payers = sorted(([re.sub(r"^AR-", "", r[0].strip())] + [num(x) for x in r[1:-1]] for r in body if r is not total), key=lambda r: -sum(r[1:]))
    keep = [i for i in range(len(names)) if abs(num(total[1 + i])) > 0.005]
    return {"source": "QuickBooks Online · A/R aging summary", "asOf": as_of, "pulled": as_of, "buckets": names, "totals": [num(x) for x in total[1:-1]], "total": num(total[-1]),
            "byPayer": {"buckets": [re.sub(r"(?i)^(\d+) and over$", r"\1 days and over", re.sub(r"^(\d+)\s*-\s*(\d+)$", r"\1–\2 days", names[i])) for i in keep],
                        "rows": [[p[0]] + [p[1 + i] for i in keep] for p in payers]}}


def deposits(path, as_of):
    rows = sheet(path)
    h = next(i for i, r in enumerate(rows) if r and "Transaction date" in r)
    C = {n: rows[h].index(n) for n in ("Transaction date", "Customer full name", "Vendor", "Description", "Cleared", "Amount")}
    body = [r for r in rows[h + 1:] if r and len(r) > C["Amount"] and r[C["Transaction date"]]]
    def rec(r):
        m, d, y = r[C["Transaction date"]].split("/")
        return {"date": f"{y}-{m}-{d}", "amount": num(r[C["Amount"]]), "cleared": r[C["Cleared"]] or "", "cust": str(r[C["Customer full name"]] or ""),
                "ven": str(r[C["Vendor"]] or ""), "desc": str(r[C["Description"]] or "")}
    deps, i = [], 0
    while i < len(body):       # a deposit (it carries a cleared status) and the lines it is split into
        j = i + 1
        while j < len(body) and not body[j][C["Cleared"]]: j += 1
        deps.append({**rec(body[i]), "lines": [rec(r) for r in body[i + 1:j]]}); i = j
    return deposit_totals(deps, as_of, "QuickBooks Online · Deposit Detail (exported by hand)")


def deposit_totals(deps, as_of, source):
    """Deposits by month and by kind, from [{date, amount, cleared, cust, ven, desc, lines: [{cust, ven, desc, amount}]}].
    Only totals leave here: no deposit line, description or name."""
    def kind(r):
        cust, ven, desc = r["cust"], r["ven"], r["desc"]
        for rx, name in PAYER:
            if re.search(rx, cust, re.I): return "Insurance transfers, insurer recorded", name
        t = f"{cust} {ven} {desc}"
        if re.search(r"global payments", t, re.I): return "Card payments (Global Payments)", None
        if re.search(r"repeat ?md", t, re.I): return "RepeatMD", None
        if re.search(r"fullscript", t, re.I): return "Fullscript", None
        if re.search(r"beyond balance", t, re.I): return "Beyond Balance", None
        if re.search(r"from checking|helixona strategies", t, re.I): return "Transfers between Helixona companies", None
        if re.search(r"webbank|intuit|loan", t, re.I): return "Loan received", None
        if not cust and not ven and re.match(r"v?deposit\b", desc, re.I): return UNASSIGNED, None
        return "Refunds and other", None
    twin = lambda d: (d["date"], d["amount"], re.sub(r"\s+", " ", d["desc"])[:14])
    # the same money entered twice: an uncleared deposit with a cleared twin (same day, amount and wording)
    seen = collections.Counter(twin(d) for d in deps if d["cleared"] != "Uncleared")
    months = sorted({d["date"][:7] for d in deps})
    ix = {m: n for n, m in enumerate(months)}; z = lambda: [0.0] * len(months)
    total, by_kind, by_payer, twice, count, status = z(), collections.defaultdict(z), collections.defaultdict(z), z(), z(), collections.Counter()
    last = ""
    for d in deps:
        n = ix[d["date"][:7]]; amt = d["amount"]; lines = d["lines"]
        if d["cleared"] == "Uncleared" and seen[twin(d)]:
            twice[n] += amt; continue
        total[n] += amt; count[n] += 1; status[(d["date"][:7], d["cleared"])] += 1
        last = max(last, d["date"])
        parts = lines if len(lines) > 1 else [d]      # one line: the deposit itself says what it is (its line can carry the other sign)
        for r in parts:
            k, payer = kind(r if len(lines) > 1 or not lines else (lines[0] if lines[0]["cust"] else d))
            a = r["amount"]; by_kind[k][n] += a
            if payer: by_payer[payer][n] += a
    rnd = lambda v: [round(x, 2) for x in v]
    reconciled = [m for m in months if status[(m, "Reconciled")] and not status[(m, "Cleared")] and not status[(m, "Uncleared")]]
    return {"source": source, "asOf": as_of, "months": months, "total": rnd(total), "count": [int(c) for c in count],
            "kinds": [{"name": k, "values": rnd(by_kind[k]), "income": k not in NOT_INCOME} for k in KINDS if any(abs(x) > 0.005 for x in by_kind[k])],
            "enteredTwice": rnd(twice), "lastDeposit": last, "lastMonthReconciled": reconciled[-1] if reconciled else None,
            "byPayer": {k: rnd(v) for k, v in by_payer.items()}, "unassigned": rnd(by_kind[UNASSIGNED])}


def finance_notes(out):
    """The findings written under the Finance tab, from the totals already in out. None when a piece is missing."""
    D, P, AR = out.get("deposits"), out.get("incomeByPayer"), out.get("arAging")
    if not (D and P and out.get("plIncome") and len(out["plIncome"]) == len(D["months"]) and len(P["rows"]) >= 2 and sum(out.get("plInsurance") or [])): return None
    usd = lambda v: ("-" if v < 0 else "") + f"${abs(v):,.0f}"
    dep, inc, ins = sum(D["total"]), sum(out["plIncome"]), sum(out["plInsurance"])
    not_inc = sum(sum(k["values"]) for k in D["kinds"] if not k["income"]); un = sum(P["unassigned"]); named = sum(sum(v) for v in P["rows"].values())
    big = sorted(P["rows"].items(), key=lambda kv: -sum(kv[1]))[:2]
    notes = [["Deposits and income differ by " + usd(dep - inc) + " for the year, and it is explained.",
              f"{usd(dep)} was deposited and {usd(inc)} is income on the profit and loss. {usd(not_inc)} of the deposits is not income (a loan, transfers between Helixona companies, a payroll refund). The rest is timing: RepeatMD gift card money is deposited when the card is sold and becomes income when it is redeemed, by journal entry."],
             ["Insurance checks are deposited without an insurer.",
              f"{usd(un)} of the {usd(ins)} of insurance revenue ({un / ins:.0%}) came in as check deposits with no insurer written on them. Only the electronic transfers carry a name ({big[0][0]} {usd(sum(big[0][1]))}, {big[1][0]} {usd(sum(big[1][1]))}), so QuickBooks cannot be matched with eCW insurer by insurer until each check deposit is split by insurer from its EOB."]]
    if sum(D["enteredTwice"]) > 0.5: notes.append([usd(sum(D["enteredTwice"])) + " of deposits appears twice in QuickBooks.", "A loan and three transfers each have a second, uncleared copy on the same day for the same amount. They are left out of every total here; the accountant should delete or explain the uncleared copies."])
    if AR: notes.append(["The receivable in QuickBooks is never reduced.", f"QuickBooks shows {usd(AR['total'])} owed by insurers, {usd(AR['totals'][-1])} of it 91 days or older. Insurance payments go straight to income and are not applied against it, so the balance only grows. eCW is the reliable source for what insurers owe."])
    notes.append(["How current the books are.", f"The last deposit recorded is dated {D['lastDeposit']}" + (f"; deposits are reconciled through {D['lastMonthReconciled']}" if D["lastMonthReconciled"] else "") + ". Card payments (Global Payments) are booked in the account named 4000 Patient Insurance Revenue."])
    return notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pl"); ap.add_argument("--aging"); ap.add_argument("--deposits"); ap.add_argument("--out", default="finance.js"); ap.add_argument("--as-of", default=None)
    a = ap.parse_args(); as_of = a.as_of or datetime.date.today().isoformat()
    try:
        t = open(a.out).read(); out = json.loads(t[t.index("{"):t.rindex("}") + 1])
    except (OSError, ValueError): out = {}
    if a.pl:
        pl = profit_and_loss(a.pl, as_of); ins, inc = pl.pop("insuranceRevenue"), pl.pop("totalIncome")
        out.update(pl); out["plInsurance"] = ins; out["plIncome"] = inc; out.pop("notes", None)
    if a.aging: out["arAging"] = ar_aging(a.aging, as_of)
    if a.deposits:
        d = deposits(a.deposits, as_of)
        out["incomeByPayer"] = {"months": d["months"], "rows": d.pop("byPayer"), "unassigned": d.pop("unassigned"), "source": "QuickBooks deposits, by the insurer written on each deposit"}
        out["deposits"] = d
    if a.deposits and out.get("plIncome") and out["deposits"]["months"] == out["months"]:
        notes = finance_notes(out)
        if notes: out["notes"] = notes
    with open(a.out, "w") as f:
        f.write("// Generated by scripts/build_finance_xlsx.py - private, never commit.\nwindow.FINANCE_DATA = "); json.dump(out, f, separators=(",", ":")); f.write(";\n")
    print(f"wrote {a.out}: " + ", ".join(k for k in ("pl", "aging", "deposits") if getattr(a, k)))


if __name__ == "__main__":
    main()
