"""Made-up eCW exports for the tests. Same columns as the real reports; every name and number is invented."""
import datetime, random

import openpyxl

CLAIM_HEAD = ["Facility", "Visit Status", "Patient Name", "Payer Name", "Service Date", "Claim Date", "Current Claim Status",
              "Claim Status Group Name", "Visit Type", "Facility", "Facility POS", "Appointment / Servicing Provider", "Rendering Provider",
              "Resource Provider", "Claim No", "Claim Voided", "Patient Name", "Patient Acct No", "Patient Age", "Patient Gender",
              "Primary Payer", "Secondary Payer", "Billed Charge", "Payer Charge", "Self Charge", "Payments", "Payer Payment",
              "Patient Payment", "Contractual Adjustment", "Payer Withheld", "Writeoff Adjustment", "Refund", "Change in A/R"]
PAYERS = ["Sample Blue Plan", "Sample Health PPO", "CA Medicare Part B South J1 - PGBA", "Cigna Healthcare"]
VISITS = ["IV : IV Therapy", "NP : New Patient", "F/U : Follow Up Visit", "Diag : Diagnostics"]
VSTATUS = ["CHK : Check Out", "IV Locked : IV Locked", "ARR : Check-In", "CANC : Cancelled"]
STATUS = ["INA", "PEN", "PAT", "EPD"]


def visits_daily(path, days=10, per_day=6, first=datetime.date(2026, 11, 20)):
    """The 13.07 run for a date range, grouped by date, status, type and patient: group cells only on the first row of a group."""
    wb = openpyxl.Workbook(); ws = wb.active
    last = first + datetime.timedelta(days=days - 1)
    ws.append(["13.07 - Visit Counts"]); ws.append(["Report was run ", first.strftime("from  %b %-d, %Y"), last.strftime("until  %b %-d, %Y"), "(Custom Date)"])
    for _ in range(8): ws.append([])
    ws.append(["Appointment Date", "Visit Status", "Visit Type", "Patient Name", "Visit Count", "% (Visit Count)", "Locked Visits", "% (Locked Visits)", "Unlocked Visits", "% (Unlocked Visits)"])
    attended = locked = 0
    for d in range(days):
        day = datetime.datetime.combine(first + datetime.timedelta(days=d), datetime.time())
        for i in range(per_day):
            vs = VSTATUS[i % len(VSTATUS)]; lk = 1 if vs.startswith("IV Locked") else 0
            ws.append([day if i == 0 else None, vs, VISITS[i % len(VISITS)], patient(i), 1, .1, lk, .1, 1 - lk, .1])
            if not vs.startswith("CANC"): attended += 1; locked += lk
    ws.append(["Summary", None, None, None, days * per_day, 1, locked, 1, days * per_day - locked, 1])
    wb.save(path)
    return {"attended": attended, "locked": locked, "from": first.isoformat(), "to": last.isoformat()}


def _save(path, head, rows):
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(head)
    for r in rows: ws.append(r)
    wb.save(path)


def patient(i): return f"Sample, Person {i:02d} "


def claims(path, n=120, last_day=datetime.date(2026, 11, 27), seed=7):
    """n claims; every third one also has a second row for the patient's share, the way eCW writes it.
    Returns what a correct reader must find: {'claims', 'rows', 'billed', 'payments'}."""
    rnd = random.Random(seed); rows = []; billed_total = pay_total = 0
    for i in range(n):
        day = last_day - datetime.timedelta(days=rnd.randrange(0, 150))
        sd = datetime.datetime(day.year, day.month, day.day); cd = sd + datetime.timedelta(days=rnd.randrange(0, 4))
        cd = min(cd, datetime.datetime(last_day.year, last_day.month, last_day.day))
        p = i % 40; payer = PAYERS[i % len(PAYERS)]; vt = VISITS[i % len(VISITS)]; vs = VSTATUS[(i * 7) % len(VSTATUS)]
        billed = 0 if i % 17 == 0 else rnd.choice([250, 480, 1200, 3100]); paid = rnd.choice([0, 0, round(billed * .3, 2)])
        contractual = round(billed * .2, 2) if paid else 0
        base = ["Sample Clinic", vs, patient(p), payer, sd, cd, STATUS[i % len(STATUS)], "Group", vt, "Sample Clinic", 11,
                "Doctor, Sample ", "Doctor, Sample ", "Nurse, Sample " if "IV" in vt else "Doctor, Sample ", str(5000 + i), "No", patient(p),
                str(90000 + p), 40 + p, "female", payer, None, billed, billed, 0, paid, paid, 0, contractual, 0, 0, 0, billed - paid - contractual]
        rows.append(base); billed_total += billed; pay_total += paid
        if i % 3 == 0:      # the patient's share: same claim number, second row
            copay = 25.0
            rows.append(base[:3] + ["Patient"] + base[4:22] + [0, 0, 0, copay, 0, copay, 0, 0, 0, 0, -copay]); pay_total += copay
    _save(path, CLAIM_HEAD, rows)
    return {"claims": n, "rows": len(rows), "billed": billed_total, "payments": pay_total}


def visits(path, n=200, seed=3):
    rnd = random.Random(seed)
    head = ["Facility", "Patient Name", "Visit Status", "Visit Type", "Visit Status", None, "Encounter ID", "Patient Count", "% (Patient Count)",
            "Visit Count", "% (Visit Count)", "Office Visits", "% (Office Visits)", "Out of Office Visits", "% (Out of Office Visits)",
            "Recurring Visits (Visits requiring follow-up)", "% (Recurring Visits (Visits requiring follow-up))", "Locked Visits",
            "% (Locked Visits)", "Unlocked Visits", "% (Unlocked Visits)", "Marked Done Visits", "% (Marked Done Visits)"]
    rows = []
    for i in range(n):
        vs = VSTATUS[i % len(VSTATUS)]; locked = 1 if vs.startswith(("CHK", "IV Locked")) and rnd.random() < .8 else 0
        rows.append(["Sample Clinic", patient(i % 40), vs, VISITS[i % len(VISITS)], vs, None, 700000 + i, 1, .5, 1, .5, 1, .5, 0, 0, 0, 0,
                     locked, locked * 1.0, 1 - locked, 1.0 - locked, 0, 0])
    _save(path, head, rows)
    return {"visits": n}


def aging(path, n=60):
    buckets = ["0 - 30 Days", "31 - 60 Days", "61 - 90 Days", "91 - 120 Days", "121 - 150 Days", "151 - 180 Days", "> 180 Days"]
    head = ["Facility", "Patient Name", "Visit Status", "Visit Type", "Claim Amount", "Aggregated Claim Count", "Claims Not Submitted"] + buckets + ["Balance", "Balance %"]
    rows = []; total = 0
    for i in range(n):
        vals = [0] * 7; vals[i % 7] = 100.0 + i; total += vals[i % 7]
        rows.append(["Sample Clinic", patient(i % 40), VSTATUS[i % 2], VISITS[i % len(VISITS)], 400.0 + i, 1, None] + vals + [vals[i % 7], .01])
    _save(path, head, rows)
    return {"balance": total}


def denials(path, n=30):
    head = ["Facility", "Patient Name", "Payer Name", "Visit Status", "Denial Amount", "Denial Count"]
    _save(path, head, [["Sample Clinic", patient(i % 40), PAYERS[i % len(PAYERS)], VSTATUS[i % 2], 0, 1 + i % 3] for i in range(n)])
    return {"denials": sum(1 + i % 3 for i in range(n))}


def not_a_report(path):
    _save(path, ["Name", "Favourite colour"], [["Somebody", "green"]])


def broken_claims(path):
    """Looks like the claim report from its headings, but the rows cannot be read."""
    _save(path, CLAIM_HEAD, [["Sample Clinic", "CHK : Check Out", patient(1), "Sample Blue Plan", datetime.datetime(2026, 11, 2), "not a date"] + ["x"] * 27])


TRACKER_HEAD = ["Inquiry Received", "Rie's Notes", "Qualification", "Driver Contract Sent", "Driver Contract Received", "EOC Requested", "EOC Receiv ed",
                "NPP Sent", "NPP Complete", "Consent Form Sent", "Consent Form Received", "Scheduling Complete", "First App't Date", "Screening",
                "Admiss Team Notes", "Notify Pt", "Priority", "Conditions", "First Name", "Last Name", "Age", "Phone Number", "Email", "City", "County",
                "Level", "Insurance", "RH PT", "Referral", "How did they hear about us?", "Notes"]


def tracker(path, n=90, seed=5):
    """The admissions tracker: a summary sheet first, the rows on "Patient Info". Every row carries a made-up name, phone,
    e-mail and note, so a test can prove that none of them comes out the other side."""
    rnd = random.Random(seed); wb = openpyxl.Workbook(); wb.active.title = "Summary"; wb.active.append(["Count of Inquiry Received", "Column Labels"])
    ws = wb.create_sheet("Patient Info"); ws.append(TRACKER_HEAD)
    stages = ["Approved", "Rejected", "Abandoned", "Paused- Pt Requested", "Review Committee"]; sources = ["Friend", "Family", "Google", "Medical Personnel / Facility", None]
    truth = {"n": n, "approved": 0, "first": 0, "private": []}
    for i in range(n):
        d = datetime.datetime(2026, 1 + i % 11, 1 + i % 27); stage = stages[i % len(stages)]; ok = stage == "Approved"
        first = d + datetime.timedelta(days=40 + i % 30) if ok and i % 10 else None
        name, last, phone, mail, note = f"Firstname{i}", f"Lastname{i}", f"949-555-{1000 + i}", f"person{i}@private.example", f"private note about person {i}"
        truth["approved"] += ok; truth["first"] += first is not None; truth["private"] += [name, last, phone, mail, note]
        ws.append([d, note, stage, None, None, None, None, d + datetime.timedelta(days=5) if i % 2 else None, d + datetime.timedelta(days=9) if i % 4 == 1 else None,
                   "3.15.26" if i % 9 == 0 else None, None, first and first - datetime.timedelta(days=10), first, None, note, note, rnd.choice(["Mid", "low", "High", None]),
                   "condition text", name, last, 30 + i % 40, phone, mail, "Irvine", rnd.choice(["Orange", "orange", "Los Angeles", "Utah", None]), rnd.choice([1, 2, 3, None]),
                   rnd.choice(["Anthem", "Blue Shield-Gold", "HMO- Cash", "Medicare w/ BS PPO", None]), rnd.choice(["Yes", "No", None]), name + " referred", sources[i % len(sources)], note])
    ws.append([datetime.datetime(2016, 11, 13), None, "Rejected"] + [None] * 28); truth["n"] += 1      # a typing slip in the year
    wb.create_sheet("Key"); wb.create_sheet("DATA"); wb.save(path)
    return truth


def _money_cols(months, total=True):
    import calendar
    cols = [{"ColTitle": "", "ColType": "Account", "MetaData": [{"Name": "ColKey", "Value": "account"}]}]
    for m in months:
        y, mo = map(int, m.split("-")); last = calendar.monthrange(y, mo)[1]
        cols.append({"ColTitle": f"{calendar.month_abbr[mo]} {y}", "ColType": "Money", "MetaData": [{"Name": "StartDate", "Value": f"{m}-01"}, {"Name": "EndDate", "Value": f"{m}-{last:02d}"}, {"Name": "ColKey", "Value": m}]})
    if total: cols.append({"ColTitle": "Total", "ColType": "Money", "MetaData": [{"Name": "ColKey", "Value": "total"}]})
    return cols


def _cd(name, values, total=True):
    return [{"value": name}] + [{"value": f"{v:.2f}"} for v in values] + ([{"value": f"{sum(values):.2f}"}] if total else [])


def quickbooks_reports(months=("2026-09", "2026-10", "2026-11")):
    """Profit and Loss, Balance Sheet and A/R aging as QuickBooks Online returns them. All figures and names are made up."""
    n = len(months); ins = [200000.0 + 1000 * i for i in range(n)]; cash = [30000.0 + 500 * i for i in range(n)]; pay = [150000.0] * n; rent = [20000.0] * n; ads = [5000.0 + 100 * i for i in range(n)]
    income = [a + b for a, b in zip(ins, cash)]; exp = [a + b + c for a, b, c in zip(pay, rent, ads)]; net = [a - b for a, b in zip(income, exp)]
    pl = {"Header": {"ReportName": "ProfitAndLoss", "ReportBasis": "Cash", "StartPeriod": months[0] + "-01", "EndPeriod": months[-1] + "-30", "Currency": "USD"},
          "Columns": {"Column": _money_cols(months)},
          "Rows": {"Row": [
              {"Header": {"ColData": _cd("Income", [0] * n)}, "Rows": {"Row": [
                  {"ColData": _cd("4010 Insurance Revenue", ins), "type": "Data"}, {"ColData": _cd("4020 Patient Cash Revenue", cash), "type": "Data"}]},
               "Summary": {"ColData": _cd("Total Income", income)}, "type": "Section", "group": "Income"},
              {"Summary": {"ColData": _cd("Gross Profit", income)}, "type": "Section", "group": "GrossProfit"},
              {"Header": {"ColData": _cd("Expenses", [0] * n)}, "Rows": {"Row": [
                  {"Header": {"ColData": _cd("6000 Payroll and Benefits", [0] * n)}, "Rows": {"Row": [{"ColData": _cd("6010 Salaries", pay), "type": "Data"}]},
                   "Summary": {"ColData": _cd("Total 6000 Payroll and Benefits", pay)}, "type": "Section"},
                  {"ColData": _cd("6100 Rent", rent), "type": "Data"}, {"ColData": _cd("6200 Advertising", ads), "type": "Data"}]},
               "Summary": {"ColData": _cd("Total Expenses", exp)}, "type": "Section", "group": "Expenses"},
              {"Summary": {"ColData": _cd("Net Income", net)}, "type": "Section", "group": "NetIncome"}]}}
    bank = [90000.0 + 4000 * i for i in range(n)]; loan = [45000.0 - 1000 * i for i in range(n)]
    bs = {"Header": {"ReportName": "BalanceSheet", "ReportBasis": "Cash", "EndPeriod": months[-1] + "-30"}, "Columns": {"Column": _money_cols(months, total=False)},
          "Rows": {"Row": [
              {"Header": {"ColData": _cd("ASSETS", [0] * n, False)}, "Rows": {"Row": [{"ColData": _cd("1000 Operating Account", bank, False), "type": "Data"}]},
               "Summary": {"ColData": _cd("TOTAL ASSETS", bank, False)}, "type": "Section", "group": "TotalAssets"},
              {"Header": {"ColData": _cd("LIABILITIES AND EQUITY", [0] * n, False)}, "Rows": {"Row": [
                  {"Header": {"ColData": _cd("Liabilities", [0] * n, False)}, "Rows": {"Row": [{"ColData": _cd("2500 Loan Payable", loan, False), "type": "Data"}]},
                   "Summary": {"ColData": _cd("Total Liabilities", loan, False)}, "type": "Section", "group": "Liabilities"},
                  {"Header": {"ColData": _cd("Equity", [0] * n, False)}, "Rows": {"Row": [{"ColData": _cd("Retained Earnings", [a - b for a, b in zip(bank, loan)], False), "type": "Data"}]},
                   "Summary": {"ColData": _cd("Total Equity", [a - b for a, b in zip(bank, loan)], False)}, "type": "Section", "group": "Equity"}]},
               "Summary": {"ColData": _cd("TOTAL LIABILITIES AND EQUITY", bank, False)}, "type": "Section", "group": "TotalLiabilitiesAndEquity"}]}}
    buckets = ["Current", "1 - 30", "31 - 60", "61 - 90", "91 and over"]; owed = [[100.0, 0, 0, 0, 0], [0, 250.0, 0, 0, 0], [0, 0, 0, 0, 900.0], [0, 0, 0, 0, 0]]
    ar = {"Header": {"ReportName": "AgedReceivables", "EndPeriod": months[-1] + "-30"},
          "Columns": {"Column": [{"ColTitle": "", "ColType": "Customer"}] + [{"ColTitle": b, "ColType": "Money"} for b in buckets] + [{"ColTitle": "Total", "ColType": "Money"}]},
          "Rows": {"Row": [{"ColData": _cd(f"Private Customer {i}", row), "type": "Data"} for i, row in enumerate(owed)] +
                          [{"Summary": {"ColData": _cd("TOTAL", [sum(c) for c in zip(*owed)])}, "type": "Section", "group": "GrandTotal"}]}}
    return {"ProfitAndLoss": pl, "BalanceSheet": bs, "AgedReceivables": ar, "truth": {"months": list(months), "net": net, "income": income, "ar_total": 1250.0, "bank": bank}}


def ebo_text(path):
    """The same report the way eBO's report service returns it to the nightly download: tab separated text, the column names
    on the first line, dates as 2026-11-20, the group cells repeated on every row and no summary row."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True); rows = list(wb.worksheets[0].iter_rows(values_only=True)); wb.close()
    at = next(i for i, r in enumerate(rows) if "Visit Count" in r or "Claim No" in r)
    out, first = ["\t".join(str(c) for c in rows[at])], None
    for r in rows[at + 1:]:
        if r[0] == "Summary": continue
        first = r[0] if r[0] is not None else first
        cells = [first] + list(r[1:])
        out.append("\t".join("" if c is None else c.date().isoformat() if isinstance(c, datetime.datetime) else str(c) for c in cells))
    return "\n".join(out) + "\n"
