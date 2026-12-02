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
