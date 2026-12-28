#!/usr/bin/env python3
"""Build billing-dashboard/data.js from an eCW "361.05 Financial Analysis at
Claim Level - Detail" export.

Usage:
    python3 scripts/build_data.py <export.xlsx> [--as-of YYYY-MM-DD] [--out data.js]

Everything patient-identifying (patient name, account number, claim number) is
dropped. The output only contains aggregated sums per
service month x payer x provider x visit type x claim status x aging bucket.
Patient counts are kept only as distinct counts at the overall / payer / month level.
"""
import argparse, collections, datetime, json, re, sys
import openpyxl

COLS = dict(payer=0, patient=1, visit=2, vstatus=3, service=4, claim=5, status=6,
            facility=8, provider=10, resource=12, claimno=13, acct=15,
            billed=16, payer_charge=17, self_charge=18, payments=19,
            payer_pay=20, patient_pay=21, contractual=22, withheld=23,
            writeoff=24, refund=25, ar=26)
AGING = [(30, "0-30 days"), (60, "31-60 days"), (90, "61-90 days"),
         (120, "91-120 days"), (180, "121-180 days"), (10**6, "Over 180 days")]


def clean(s):
    return " ".join(str(s).replace(",  ", "").split()).strip(" ,")


def visit_label(s):
    s = clean(s)
    return s.split(" : ", 1)[1] if " : " in s else s


def status_label(s):
    """'CHK : Check Out' -> 'Check Out'. Codes whose label is only the channel keep the code: 'Voice (CANCSMS)'."""
    s = clean(s)
    if " : " not in s: return s
    code, lbl = s.split(" : ", 1)
    return f"{lbl} ({code})" if lbl in ("Voice", "SMS") else lbl


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(T[\d:.]+)?$")
_NUM = re.compile(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$")
_TEXT_COLS = ("Zip", "ZIP", "Phone", "Subscriber", "Acct No")      # digits that are not amounts


def first_rows(path):
    """Rows of a report file. An .xlsx export: the first sheet. A .csv from eBO's report service (tab separated, the same
    columns as the Excel 'data' export): text turned back into dates and numbers the way the Excel export carries them."""
    if not str(path).lower().endswith(".csv"):
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        return list(wb.worksheets[0].iter_rows(values_only=True))
    import csv
    with open(path, encoding="utf-8-sig", newline="") as f:
        raw = list(csv.reader(f, delimiter="\t"))
    if not raw: return []
    head = raw[0]; keep_text = [any(k in h for k in _TEXT_COLS) for h in head]
    def cell(v, i):
        if v == "": return None
        if i < len(keep_text) and keep_text[i]: return v
        if _DATE.match(v): return datetime.datetime.fromisoformat(v[:10])
        if _NUM.match(v): return float(v) if ("." in v or "e" in v.lower()) else int(v)
        return v
    return [tuple(head)] + [tuple(cell(v, i) for i, v in enumerate(r)) for r in raw[1:]]


def sheet(path):
    """Rows of the first sheet, the index of the header row (first cell 'Facility' or 'Patient Name') and the cleaned header."""
    rows = first_rows(path)
    hi = next(i for i, r in enumerate(rows) if r and r[0] in ("Facility", "Patient Name"))
    return rows, hi, [clean(x) if x is not None else "" for x in rows[hi]]


AGING_BUCKETS = ["0 - 30 Days", "31 - 60 Days", "61 - 90 Days", "91 - 120 Days", "121 - 150 Days", "151 - 180 Days", "> 180 Days"]
AGING_OVER180 = ["181 - 210 Days", "211 - 240 Days", "241 - 270 Days", "271 - 300 Days", "301 - 330 Days", "331 - 360 Days", "> 360 Days"]


def build_aging(path, as_of=None):
    """Aggregate the eCW 31.01 Aging Summary. Two layouts are exported: patient x visit type x visit status
    (with title rows and a run date in the footer) and patient x payer x visit status (header in the first row)."""
    rows, header_idx, H = sheet(path)
    c_pat, c_amt, c_bal = H.index("Patient Name"), H.index("Claim Amount"), H.index("Balance")
    c_b = [H.index(x) for x in AGING_BUCKETS]
    group = {H[i]: i for i in range(c_pat + 1, c_amt)}  # 'Visit Type' / 'Payer' / 'Visit Status'
    params = " ".join(str(x) for x in rows[1] if x) if header_idx > 1 else ""
    run_date = None
    for r in rows[::-1]:
        if isinstance(r[0], datetime.datetime):
            run_date = r[0].date(); break
    if run_date is None:  # this layout carries no run date
        run_date = datetime.date.fromisoformat(as_of) if as_of else datetime.date.today()
    ff = [None] * c_amt
    recs = []
    for r in rows[header_idx + 1:]:
        if r[c_amt] is None or isinstance(r[0], str) and r[0].startswith(("Overall", "Summary", "/content")):
            continue
        r = list(r)
        for i in range(c_amt):
            if r[i] is None: r[i] = ff[i]
            else: ff[i] = r[i]
        recs.append(r)
    def agg(keyfn):
        d = collections.defaultdict(lambda: [0.0] * 10)  # claimAmount, claims, b0..b6, balance
        for r in recs:
            c = d[keyfn(r)]
            c[0] += r[c_amt] or 0; c[1] += r[c_amt + 1] or 0
            for i in range(7): c[2 + i] += r[c_b[i]] or 0
            c[9] += r[c_bal] or 0
        return {k: [round(x, 2) for x in v] for k, v in d.items()}
    total = agg(lambda r: "all")["all"]
    # Patient concentration, without identities: balance per patient account -> bands + top shares.
    per_patient = collections.defaultdict(float)
    for r in recs: per_patient[r[c_pat]] += r[c_bal] or 0
    bal = sorted((v for v in per_patient.values()), reverse=True)
    pos = [v for v in bal if v > 0.5]
    neg = [v for v in bal if v < -0.5]
    bands = [(1000, "Under $1,000"), (5000, "$1,000 – $5,000"), (20000, "$5,000 – $20,000"), (50000, "$20,000 – $50,000"), (10**9, "Over $50,000")]
    band_rows = []
    for lim, lbl in bands:
        vals = [v for v in pos if v <= lim]
        pos = [v for v in pos if v > lim]
        band_rows.append({"band": lbl, "patients": len(vals), "balance": round(sum(vals), 2)})
    pos_all = [v for v in bal if v > 0.5]
    tot_pos = sum(pos_all)
    top = lambda n: round(sum(pos_all[:n]) / tot_pos, 4) if tot_pos else 0
    out = {
        "source": rows[0][0] if header_idx > 0 else "31.01 - Aging Summary Analysis Report", "params": params, "asOf": run_date.isoformat(),
        "buckets": AGING_BUCKETS, "measures": ["claimAmount", "claims"] + [f"b{i}" for i in range(7)] + ["balance"],
        "total": total,
        "patients": {"withBalance": len(pos_all), "withCredit": len(neg), "creditTotal": round(sum(neg), 2),
                      "top10Share": top(10), "top25Share": top(25), "top50Share": top(50), "bands": band_rows},
    }
    if "Visit Type" in group: out["byVisit"] = agg(lambda r: visit_label(r[group["Visit Type"]]))
    if "Payer" in group: out["byPayer"] = agg(lambda r: clean(r[group["Payer"]]))
    if "Visit Status" in group: out["byStatus"] = agg(lambda r: status_label(r[group["Visit Status"]]))
    # payer x provider x service, so the page can apply its payer, provider and service filters to this snapshot
    prov = next((group[k] for k in group if "Provider" in k), None)
    if "Payer" in group and "Visit Type" in group:
        nm = lambda r, i: clean(r[i]) if i is not None and r[i] else ""
        cells = agg(lambda r: (nm(r, group["Payer"]), nm(r, prov), visit_label(r[group["Visit Type"]])))
        out["keys"] = ["payer", "provider", "visit"]; out["cells"] = [[*k, *v] for k, v in sorted(cells.items())]
    col_sum = lambda name: round(sum(r[H.index(name)] or 0 for r in recs), 2)
    if "Claims Not Submitted" in H:  # an "of which" figure: already inside the age buckets
        out["notSubmitted"] = col_sum("Claims Not Submitted")
        if "Claims Not Submitted Count" in H:  # report totals sit on the last data row
            out["notSubmittedClaims"] = int(recs[-1][H.index("Claims Not Submitted Count")] or 0)
    if all(x in H for x in AGING_OVER180):
        out["over180"] = {"buckets": AGING_OVER180, "values": [col_sum(x) for x in AGING_OVER180]}
    return out


# The same grouping the page uses (MODALITY and kindOf in index.html), so patients can be counted once per kind of appointment.
_FAMILY = [("Mito Boost", r"^(mini )?mito"), ("Foundational Flow", r"foundational flow"), ("Vitamin C IV", r"vit c"), ("EBOO", r"eboo"),
           ("Other IVs", r"essential amino|cellular boost|core restore|chelation|mast cell|detox prime|hydration|iron blend|iv cash add on|migraine|myers|nad"),
           ("Erchonia Laser", r"erchonia|laser"), ("Trigger Point", r"trigger point"), ("Acupuncture", r"acupuncture"), ("Chiropractic", r"chiro"),
           ("Pellets", r"pellets"), ("PRP", r"\bprp\b"), ("Nano Bath", r"nano"), ("Energetics", r"scenar|microcurrent|biocharger|lymph|biomod"),
           ("Diagnostics & labs", r"diagnostic|lab draw|blood draw|mead"),
           ("Office visits", r"follow ?up|new patient|baseline|telemedicine|transfer of care|level 2|cognitive")]


JOURNEY_TYPES = {"New Patient", "Diagnostics", "MEAD Assessment", "New Patient 1 hour Follow Up", "Functional Initial Baseline"}   # JOURNEY in index.html


def visit_kind(t):
    if re.search("eboo", t, re.I): return "eboo"
    if re.search("cash add on", t, re.I): return "other"
    f = next((n for n, rx in _FAMILY if re.search(rx, t, re.I)), "Other")
    if f in ("Mito Boost", "Foundational Flow", "Vitamin C IV", "EBOO", "Other IVs"): return "iv"
    if re.search("new patient|initial visit", t, re.I) and not re.search("follow", t, re.I): return "newpt"
    if f == "Office visits": return "office"
    if f == "Diagnostics & labs": return "dx"
    if f in ("Trigger Point", "Acupuncture", "Chiropractic", "Pellets", "PRP"): return "proc"
    if f in ("Erchonia Laser", "Energetics", "Nano Bath"): return "energy"
    return "other"


def build_visits(path, as_of=None):
    """Aggregate the eCW 13.07 Visit Counts (one row per encounter) by visit status and by visit type."""
    rows, hi, H = sheet(path)
    c = {k: H.index(n) for k, n in dict(pat="Patient Name", st="Visit Status", vt="Visit Type", n="Visit Count", locked="Locked Visits",
                                         unlocked="Unlocked Visits", done="Marked Done Visits").items()}
    c["rec"] = next(i for i, x in enumerate(H) if x.startswith("Recurring Visits"))
    recs = [r for r in rows[hi + 1:] if r[c["st"]] and r[c["vt"]] and r[c["n"]]]
    def kind(st):
        code = clean(st).split(" : ")[0]
        return "cancelled" if code.startswith("CANC") else "noShow" if code == "N/S" else "rescheduled" if code == "R/S" else "kept"
    M = ["visits", "locked", "unlocked", "markedDone", "followUp", "cancelled", "noShow", "rescheduled"]
    def agg(keyfn):
        d = collections.defaultdict(lambda: [0] * len(M))
        for r in recs:
            v = d[keyfn(r)]; n = int(r[c["n"]]); k = kind(r[c["st"]])
            v[0] += n; v[1] += int(r[c["locked"]] or 0); v[2] += int(r[c["unlocked"]] or 0); v[3] += int(r[c["done"]] or 0); v[4] += int(r[c["rec"]] or 0)
            if k != "kept": v[M.index(k)] += n
        return dict(d)
    by_status = agg(lambda r: status_label(r[c["st"]]))
    bts = collections.defaultdict(collections.Counter)
    ATTENDED = {"IV Locked", "Check Out", "IV Complete", "IV in session", "Check-In"}
    pset = collections.defaultdict(lambda: [set(), set(), set()])   # per visit type: patients scheduled, attended, with a cancelled / missed visit
    att = collections.defaultdict(lambda: [0, 0])      # per visit type: visits attended, and how many of those have the note locked
    for r in recs:
        vt_, st_, k_ = visit_label(r[c["vt"]]), status_label(r[c["st"]]), kind(r[c["st"]])
        if k_ == "kept": bts[vt_][st_] += int(r[c["n"]])
        ps = pset[vt_]; ps[0].add(r[c["pat"]])
        # attended: the status says so, or the note is locked (office visits are often locked while the status still reads
        # Pending or shows the reminder that was sent)
        lk = int(r[c["locked"]] or 0)
        if k_ == "kept" and (st_ in ATTENDED or lk):
            ps[1].add(r[c["pat"]]); att[vt_][0] += int(r[c["n"]]); att[vt_][1] += min(lk, int(r[c["n"]]))
        if k_ != "kept": ps[2].add(r[c["pat"]])
    return {"source": "13.07 - Visit Counts", "asOf": as_of or datetime.date.today().isoformat(), "measures": M,
            "total": agg(lambda r: "all")["all"], "patients": len({r[c["pat"]] for r in recs}),
            "byStatus": by_status, "statusKind": {status_label(r[c["st"]]): kind(r[c["st"]]) for r in recs},
            "byType": agg(lambda r: visit_label(r[c["vt"]])),
            # appointments that were kept, by visit type and status: shows visits attended but never locked (no claim yet)
            "byTypeStatus": {k: dict(v) for k, v in bts.items()},
            # visits attended per visit type: [attended, of those with the note locked]
            "byTypeAttended": {k: list(v) for k, v in att.items()},
            # distinct patients per visit type: [on the schedule, attended at least once, never attended and at least one cancelled/no-show]
            "byTypePatients": {k: [len(v[0]), len(v[1]), len((v[0] - v[1]) & v[2])] for k, v in pset.items()}}


def visits_delta(prev_path, new_path, prev_as_of, new_as_of):
    """Visits that became attended between two runs of the 13.07 report, per visit type: [attended, of those with the note locked].
    The report carries no appointment date, so comparing two runs is the only exact way to place a visit in time."""
    def load(path):
        rows, hi, H = sheet(path); e, st, vt, lk = (H.index(x) for x in ("Encounter ID", "Visit Status", "Visit Type", "Locked Visits"))
        ATT = {"IV Locked", "Check Out", "IV Complete", "IV in session", "Check-In"}
        return {str(r[e]): (visit_label(r[vt]), int(r[lk] or 0), status_label(r[st]) in ATT or bool(int(r[lk] or 0)))
                for r in rows[hi + 1:] if r[e] is not None and r[st] and r[vt]}
    A, B = load(prev_path), load(new_path); d = collections.defaultdict(lambda: [0, 0])
    for k, (vt_, lk_, att_) in B.items():
        if att_ and not (k in A and A[k][2]): d[vt_][0] += 1; d[vt_][1] += 1 if lk_ else 0
    return {"from": prev_as_of, "to": new_as_of, "byType": {k: v for k, v in sorted(d.items())}}


def visits_range(path):
    """A 13.07 report run for a date range and grouped by status, type and patient (group cells are filled only on the
    first row of each group). Returns {"from", "to", "range": True, "byType": {type: [attended, note locked]}}."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb.worksheets[0].iter_rows(values_only=True))
    head = " ".join(str(c) for r in rows[:6] for c in r if c is not None)
    m = re.search(r"from\s+(\w+ \d+, \d{4}).*?until\s+(\w+ \d+, \d{4})", head)
    if not m: raise SystemExit(f"{path}: no date range in the report heading")
    d0, d1 = (datetime.datetime.strptime(x, "%b %d, %Y").date().isoformat() for x in m.groups())
    hi = next(i for i, r in enumerate(rows) if r and r[0] == "Facility" and "Patient Name" in [clean(x) for x in r if x is not None])
    H = [clean(x) if x is not None else "" for x in rows[hi]]
    st, vt, pat, n, lk = (H.index(x) for x in ("Visit Status", "Visit Type", "Patient Name", "Visit Count", "Locked Visits"))
    ATT = {"IV Locked", "Check Out", "IV Complete", "IV in session", "Check-In"}
    d = collections.defaultdict(lambda: [0, 0]); cs = ct = None; who = collections.defaultdict(set)
    for r in rows[hi + 1:]:
        if r and r[0] == "Summary": break
        if not r or len(r) <= n: continue
        if r[st]: cs = r[st]
        if r[vt]: ct = r[vt]
        if not (r[pat] and r[n] and cs and ct): continue
        code = clean(cs).split(" : ")[0]; locked = int(r[lk] or 0)
        if code.startswith("CANC") or code in ("N/S", "R/S"): continue
        if status_label(cs) in ATT or locked:
            t = visit_label(ct); v = d[t]; v[0] += int(r[n]); v[1] += locked
            for k in ("a", "k:" + visit_kind(t), "t:" + t): who[k].add(r[pat])
    return {"from": d0, "to": d1, "range": True, "byType": {k: v for k, v in sorted(d.items())},
            "patients": {k: len(v) for k, v in sorted(who.items())}}      # individuals attended: all, per kind, per visit type

RESOURCE_ALIAS = {"ADr. Thomas Bakman": "Bakman, Thomas"}      # eCW has the same person twice: once as a provider, once as a resource


def resource_label(s):
    """'IV - 3,  ' -> 'IV-3'; 'EBOO - 1' -> 'EBOO-1'. People keep their name."""
    s = clean(s); s = re.sub(r"\s+-\s+(\d+)$", r"-\1", s)
    return RESOURCE_ALIAS.get(s, s)


def _iso(v):
    return v.date().isoformat() if isinstance(v, datetime.datetime) else v.isoformat() if isinstance(v, datetime.date) else str(v)[:10] if v and _DATE.match(str(v)) else None


def build_booking(path):
    """13.07 grouped by appointment date, resource, visit type, visit status, same-day flag and the user who created it.
    One line per day x room or provider x type x status x booked the same day x created without a staff user. No patient."""
    rows = first_rows(path); H = [clean(x) if x is not None else "" for x in rows[0]]
    dt, rs, vt, st, sd, cb, n = (H.index(x) for x in ("Appointment Date", "Resource Provider", "Visit Type", "Visit Status", "Same Day Visit", "Created By / User", "Visit Count"))
    dims = {k: {} for k in ("resource", "type", "status")}; kind = {}
    def idx(d, v): return dims[d].setdefault(v, len(dims[d]))
    cells = collections.defaultdict(int)
    for r in rows[1:]:
        if not r or len(r) <= n: continue
        day = _iso(r[dt])
        if not day or not r[n] or not r[st] or not r[vt]: continue
        code = clean(r[st]).split(" : ")[0]; label = status_label(r[st])
        kind[label] = "cancelled" if code.startswith("CANC") else "noShow" if code == "N/S" else "rescheduled" if code == "R/S" else "kept"
        who = clean(r[cb] or "")
        cells[(day, idx("resource", resource_label(r[rs] or "No resource")), idx("type", visit_label(r[vt])), idx("status", label),
               1 if clean(r[sd] or "") == "Yes" else 0, 1 if (not who or who.lower().startswith("unknown")) else 0)] += int(r[n])
    if not cells: raise SystemExit(f"{path}: no appointments found")
    days = sorted(k[0] for k in cells)
    return {"from": days[0], "to": days[-1], "resources": list(dims["resource"]), "types": list(dims["type"]), "statuses": list(dims["status"]),
            "statusKind": [kind[x] for x in dims["status"]], "keys": ["day", "resource", "type", "status", "sameDay", "noUser"],
            "cells": [list(k) + [v] for k, v in sorted(cells.items())]}


def build_payments(path):
    """361.03 (payments at claim level), one line per payment. Added up by the week and month of the payment date
    (the posted date when eCW has no payment date), payer, provider and service. No patient, claim or check number is kept."""
    rows = first_rows(path); H = [clean(x) if x is not None else "" for x in rows[0]]
    c = {k: H.index(k) for k in ("Payment Date", "Payment Posted Date", "Appointment Provider", "Payment", "Payer Payment", "Patient Payment")}
    payer, visit = H.index("Payer Name"), H.index("Visit Type")
    dims = {k: {} for k in ("payer", "provider", "visit")}
    def idx(d, v): return dims[d].setdefault(v, len(dims[d]))
    cells = collections.defaultdict(lambda: [0, 0.0, 0.0]); last = None
    for r in rows[1:]:
        if not r or len(r) <= c["Patient Payment"] or not isinstance(r[c["Payment"]], (int, float)): continue
        day = _iso(r[c["Payment Date"]]) or _iso(r[c["Payment Posted Date"]])
        if not day: continue
        d = datetime.date.fromisoformat(day); last = max(last or day, day)
        q = cells[(day[:7], (d - datetime.timedelta(days=d.weekday())).isoformat(), idx("payer", clean(r[payer] or "No payer")),
                   idx("provider", clean(r[c["Appointment Provider"]] or "No provider")), idx("visit", visit_label(r[visit] or "No Visit Type")))]
        q[0] += 1; q[1] += r[c["Payer Payment"]] or 0; q[2] += r[c["Patient Payment"]] or 0
    if not cells: raise SystemExit(f"{path}: no payments found")
    return {"to": last, "dims": {k: list(v) for k, v in dims.items()}, "keys": ["month", "week", "payer", "provider", "visit"], "measures": ["payments", "payer", "patient"],
            "cells": [list(k) + [v[0], round(v[1], 2), round(v[2], 2)] for k, v in sorted(cells.items())]}


def build_capacity(path, before=None):
    """13.04 (available slots, 30 minutes) asked three ways by the nightly download: 'working' (every appointment and block ignored),
    'bookable' (appointments ignored, blocks kept) and 'open' (what was really left free). One line per day x room or provider."""
    rows = first_rows(path); H = [clean(x) if x is not None else "" for x in rows[0]]
    v, rs, dt = H.index("Variant"), H.index("Provider/Resource"), H.index("Date")
    res = {}; cells = collections.defaultdict(lambda: [0, 0, 0]); col = {"working": 0, "bookable": 1, "open": 2}
    for r in rows[1:]:
        if not r or len(r) <= dt or r[v] not in col: continue
        day = _iso(r[dt])
        if not day or not r[rs]: continue
        cells[(day, res.setdefault(resource_label(r[rs]), len(res)))][col[r[v]]] += 1
    if not cells: raise SystemExit(f"{path}: no slots found")
    # The nightly download covers a few weeks: days stored before and not in this file are kept.
    new_days = {k[0] for k in cells}
    for c in (before or {}).get("cells", []):
        if c[0] not in new_days: cells[(c[0], res.setdefault(before["resources"][c[1]], len(res)))] = list(c[2:5])
    days = sorted(k[0] for k in cells)
    return {"from": days[0], "to": days[-1], "slotMinutes": 30, "resources": list(res), "keys": ["day", "resource", "working", "bookable", "open"],
            "cells": [list(k) + v for k, v in sorted(cells.items())]}


def claim_pay(path):
    """Who pays for each visit, from the claim report: returns pay(patient, day, visit type) -> 1 insurance, 2 cash, 0 no claim.
    The claim of that patient, day and type of visit decides: its payer is an insurer, or the patient. Another visit of the
    same day (a laser session next to an IV) does not borrow that claim. A visit with no claim is a cash service that never gets one, or an insurance visit that was not billed yet."""
    rows = first_rows(path)
    hi = next(i for i, r in enumerate(rows) if "Payer Name" in r and "Claim No" in r); H = list(rows[hi])
    c = {k: H.index(v) for k, v in dict(payer="Payer Name", pat="Patient Name", vt="Visit Type", sd="Service Date", no="Claim No", billed="Billed Charge").items()}
    ff = {}; best = {}
    for r in rows[hi + 1:]:
        if r[c["no"]] is None or not hasattr(r[c["sd"]], "date"): continue
        for k in ("payer", "pat", "vt"):
            if r[c[k]] is not None: ff[k] = r[c[k]]
        b = r[c["billed"]] or 0
        if r[c["no"]] not in best or b > best[r[c["no"]]][0]: best[r[c["no"]]] = (b, clean(ff.get("payer")), person(ff.get("pat")), r[c["sd"]].date(), visit_label(ff.get("vt")))
    fine = {}
    for _, payer, who, d, t in best.values():
        k = 2 if payer in ("Patient", "Self-Pay") else 1
        fine[(who, d, t)] = min(fine.get((who, d, t), 2), k)      # an insurer claim outweighs a cash one
    return lambda who, d, t: fine.get((person(who), d, t), 0)


def visits_daily(path, span=None, pay=None):
    """A 13.07 report run for a date range and grouped by appointment date, status, type and patient (group cells are
    filled only on the first row of each group). Returns {"from", "to", "days": {date: {type: [attended, note locked]}},
    "patients": {period: {group: individuals attended}}} with the same period keys as patientsBy and the groups
    'a' (all), 'k:<kind>' and 't:<visit type>'."""
    rows = first_rows(path)
    head = " ".join(str(c) for r in rows[:6] for c in r if c is not None)
    m = re.search(r"from\s+(\w+ \d+, \d{4}).*?until\s+(\w+ \d+, \d{4})", head)
    if m: d0, d1 = (datetime.datetime.strptime(x, "%b %d, %Y").date().isoformat() for x in m.groups())
    elif span: d0, d1 = span          # the report service sends no heading: the caller says which days were asked for
    else: raise SystemExit(f"{path}: no date range in the report heading")
    hi = next(i for i, r in enumerate(rows) if r and r[0] is not None and clean(r[0]) == "Appointment Date")
    H = [clean(x) if x is not None else "" for x in rows[hi]]
    dt, st, vt, pat, n, lk = (H.index(x) for x in ("Appointment Date", "Visit Status", "Visit Type", "Patient Name", "Visit Count", "Locked Visits"))
    ATT = {"IV Locked", "Check Out", "IV Complete", "IV in session", "Check-In"}
    days = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0])); who = collections.defaultdict(lambda: collections.defaultdict(set))
    seen = collections.defaultdict(set)      # day -> individuals attended, for the "active patients" count
    c_fu = next((i for i, x in enumerate(H) if x.startswith("Recurring Visits")), None)
    c_done = H.index("Marked Done Visits") if "Marked Done Visits" in H else None
    cube = collections.defaultdict(lambda: [0, 0, 0, 0])      # (day, visit type, status[, who pays]) -> appointments, note locked, follow-up, marked done: every status
    jour = collections.defaultdict(lambda: collections.defaultdict(lambda: [set(), set(), set()]))   # period -> A&P visit type -> patients scheduled, attended, missed
    allp = collections.defaultdict(set)      # period -> everyone with an appointment, any status
    kinds = {}
    cd = cs = ct = None
    for r in rows[hi + 1:]:
        if not r or len(r) <= n: continue
        if r[dt] is not None:
            if not isinstance(r[dt], (datetime.datetime, datetime.date)): break      # the Summary line
            cd = r[dt].date() if isinstance(r[dt], datetime.datetime) else r[dt]
        if r[st]: cs = r[st]
        if r[vt]: ct = r[vt]
        if not (r[pat] and r[n] and cd and cs and ct): continue
        code = clean(cs).split(" : ")[0]; locked = int(r[lk] or 0)
        t = visit_label(ct); gone = code.startswith("CANC") or code in ("N/S", "R/S"); came = not gone and (status_label(cs) in ATT or bool(locked))
        kinds[status_label(cs)] = "cancelled" if code.startswith("CANC") else "noShow" if code == "N/S" else "rescheduled" if code == "R/S" else "kept"
        q = cube[(cd.isoformat(), t, status_label(cs)) + ((pay(r[pat], cd, t),) if pay else ())]; q[0] += int(r[n]); q[1] += locked
        if c_fu is not None: q[2] += int(r[c_fu] or 0)
        if c_done is not None: q[3] += int(r[c_done] or 0)
        week = (cd - datetime.timedelta(days=cd.weekday())).isoformat()
        periods = (cd.isoformat()[:7], f"{cd.year}-Q{(cd.month - 1) // 3 + 1}", str(cd.year), week, "all")
        for per in periods:
            allp[per].add(r[pat])
            if t in JOURNEY_TYPES:
                j = jour[per][t]; j[0].add(r[pat])
                if came: j[1].add(r[pat])
                if gone: j[2].add(r[pat])
        if not came: continue
        v = days[cd.isoformat()][t]; v[0] += int(r[n]); v[1] += locked
        seen[cd.isoformat()].add(r[pat])
        for per in periods:
            for g in ("a", "k:" + visit_kind(t), "t:" + t): who[per][g].add(r[pat])
    # active = attended at least one appointment in the 90 days up to the last day of the report
    since = (datetime.date.fromisoformat(d1) - datetime.timedelta(days=89)).isoformat()
    active = {"days": 90, "from": max(since, d0), "to": d1, "count": len(set().union(*[v for d, v in seen.items() if since <= d <= d1]))}
    if cube: d0 = max(d0, min(k[0] for k in cube))      # the period asked for can start long before the first appointment
    types = sorted({k[1] for k in cube}); statuses = sorted({k[2] for k in cube}); ti = {x: i for i, x in enumerate(types)}; si = {x: i for i, x in enumerate(statuses)}
    return {"from": d0, "to": d1, "active": active, "days": {d: dict(sorted(v.items())) for d, v in sorted(days.items())},
            "patients": {p: {g: len(x) for g, x in sorted(v.items())} for p, v in sorted(who.items())},
            # every appointment, any status: [day, visit type, status, appointments, note locked, follow-up, marked done]
            # and, when the claim report was at hand, who pays: 1 a claim to an insurer, 2 a claim to the patient, 0 no claim for the visit
            "pay": bool(pay),
            "types": types, "statuses": statuses, "statusKind": [kinds[x] for x in statuses],
            "cells": [[k[0], ti[k[1]], si[k[2]], *v, *k[3:]] for k, v in sorted(cube.items())],
            "scheduled": {p: len(v) for p, v in sorted(allp.items())},
            # A&P steps per period: patients on the schedule, attended at least once, never attended and cancelled or missed
            "journey": {p: {t: [len(x[0]), len(x[1]), len((x[0] - x[1]) & x[2])] for t, x in sorted(v.items())} for p, v in sorted(jour.items())}}


def submission_dates(path):
    """eCW 123.06, every time a claim was sent to a payer: {claim number: (first day sent, last day sent, times sent)}."""
    rows = first_rows(path); hi = next(i for i, r in enumerate(rows) if "Claim No" in r and "Submission Date" in r); H = list(rows[hi])
    no, sd = H.index("Claim No"), H.index("Submission Date"); out = {}
    for r in rows[hi + 1:]:
        if len(r) <= max(no, sd) or r[no] is None or not hasattr(r[sd], "date"): continue
        d = r[sd].date(); k = str(r[no]); o = out.get(k)
        out[k] = (min(o[0], d), max(o[1], d), o[2] + 1) if o else (d, d, 1)
    return out


def build_submissions(path, claims_path, as_of=None):
    """How long claims take to go out: insurance claims with a charge, by month of service and payer -
    [month, payer, claims, sent to the payer, days from service to first submission (sum), sent more than 30 days after the service,
    sent more than once]. No claim or patient identity."""
    sub = submission_dates(path)
    rows = first_rows(claims_path); hi = next(i for i, r in enumerate(rows) if "Payer Name" in r and "Claim No" in r); H = list(rows[hi])
    c = {k: H.index(v) for k, v in dict(payer="Payer Name", sd="Service Date", no="Claim No", billed="Billed Charge").items()}
    ff = None; best = {}
    for r in rows[hi + 1:]:
        if r[c["payer"]] is not None: ff = r[c["payer"]]
        if r[c["no"]] is None or not hasattr(r[c["sd"]], "date"): continue
        b = r[c["billed"]] or 0; k = str(r[c["no"]])
        if k not in best or b > best[k][0]: best[k] = (b, clean(ff), r[c["sd"]].date())
    cells = collections.defaultdict(lambda: [0, 0, 0, 0, 0])
    for k, (b, payer, d) in best.items():
        if b <= 0 or payer in ("Patient", "Self-Pay"): continue
        v = cells[(d.strftime("%Y-%m"), payer)]; v[0] += 1; s = sub.get(k)
        if s:
            lag = max(0, (s[0] - d).days); v[1] += 1; v[2] += lag; v[3] += lag > 30; v[4] += s[2] > 1
    return {"asOf": as_of or datetime.date.today().isoformat(), "source": "eCW 123.06 Claim Submission Report",
            "keys": ["month", "payer", "claims", "sent", "lagDays", "late", "resent"], "cells": [[m, p, *v] for (m, p), v in sorted(cells.items())]}


def build_denials(path, as_of=None):
    """Aggregate the eCW 36.22 Claim Level Denials. Two layouts: month x payer x visit type x patient (the nightly download:
    the figures can then follow the period, payer and service filters), or patient x payer x visit status (older exports)."""
    rows = first_rows(path)
    hi = next(i for i, r in enumerate(rows) if r and "Denial Count" in [clean(x) for x in r if x is not None])
    H = [clean(x) if x is not None else "" for x in rows[hi]]
    c_pat, c_pay, c_amt, c_n = (H.index(x) for x in ("Patient Name", "Payer Name", "Denial Amount", "Denial Count"))
    num = lambda v: float(v or 0)
    recs = [r for r in rows[hi + 1:] if len(r) > c_n and r[c_pay] and r[c_n] not in (None, "")]
    def agg(keyfn):
        d = collections.defaultdict(lambda: [0.0, 0, set()])
        for r in recs:
            v = d[keyfn(r)]; v[0] += num(r[c_amt]); v[1] += int(num(r[c_n])); v[2].add(r[c_pat])
        return {k: [round(v[0], 2), v[1], len(v[2])] for k, v in d.items()}
    out = {"source": "36.22 - Claim Level Denials", "asOf": as_of or datetime.date.today().isoformat(), "measures": ["amount", "denials", "patients"],
           "total": agg(lambda r: "all")["all"] if recs else [0.0, 0, 0], "byPayer": agg(lambda r: clean(r[c_pay]))}
    if "Month" in H and "Visit Type" in H:
        c_mo, c_vt = H.index("Month"), H.index("Visit Type")
        def month(v):
            if isinstance(v, (datetime.datetime, datetime.date)): return v.strftime("%Y-%m")
            return datetime.datetime.strptime(clean(v).replace("_", " "), "%B %Y").strftime("%Y-%m")
        cells = collections.defaultdict(lambda: [0.0, 0])
        for r in recs:
            v = cells[(month(r[c_mo]), clean(r[c_pay]), visit_label(r[c_vt]))]; v[0] += num(r[c_amt]); v[1] += int(num(r[c_n]))
        out.update(byVisit=agg(lambda r: visit_label(r[c_vt])), byMonth=agg(lambda r: month(r[c_mo])), byStatus={},
                   keys=["month", "payer", "visit"], cells=[[k[0], k[1], k[2], round(v[0], 2), v[1]] for k, v in sorted(cells.items())])
    else:
        c_st = H.index("Visit Status"); out["byStatus"] = agg(lambda r: status_label(r[c_st]))
    return out


FAMILY = {"Anthem Blue Cross": "Anthem Blue Cross / Blue Cross CA", "Blue Cross California": "Anthem Blue Cross / Blue Cross CA",
          "BlueCross BlueShield": "Anthem Blue Cross / Blue Cross CA", "CA Medicare Part B South J1 - PGBA": "Medicare Part B (Noridian)",
          "United Healthcare": "United / UMR", "United Health Care Of All States": "United / UMR", "UMR": "United / UMR",
          "UHC MEDICARE HMO": "United / UMR", "UHC Select Plus": "United / UMR", "UHC CHOICE PLUS": "United / UMR",
          "Cigna Healthcare": "Cigna", "AETNA": "Aetna", "Patient": "Patient", "Self-Pay": "Patient"}


def note_locks(path):
    """eCW's own note-locked flag, from the 13.07 report by appointment date, status, type and patient: three lookups
    (patient, day, status, type), (patient, day, type) and (patient, day), each -> [locked visits, unlocked visits].
    The visit status is not that flag: a visit can sit at Check-In with its note locked, or at Check Out with it open."""
    rows = first_rows(path)
    hi = next(i for i, r in enumerate(rows) if r and r[0] is not None and clean(r[0]) == "Appointment Date")
    H = [clean(x) if x is not None else "" for x in rows[hi]]
    dt, st, vt, pat, lk, ul = (H.index(x) for x in ("Appointment Date", "Visit Status", "Visit Type", "Patient Name", "Locked Visits", "Unlocked Visits"))
    out = [collections.defaultdict(lambda: [0, 0]) for _ in range(3)]
    cur = {}
    for r in rows[hi + 1:]:
        if not r or len(r) <= max(lk, ul): continue
        if r[dt] is not None and not isinstance(r[dt], (datetime.datetime, datetime.date)): break      # the Summary line
        for i in (dt, st, vt, pat):
            if r[i] is not None: cur[i] = r[i]
        if len(cur) < 4: continue
        d = cur[dt].date() if isinstance(cur[dt], datetime.datetime) else cur[dt]
        who = person(cur[pat]); s, t = visit_label(cur[st]), visit_label(cur[vt]); n = (int(r[lk] or 0), int(r[ul] or 0))
        for o, k in zip(out, ((who, d, s, t), (who, d, t), (who, d))):
            o[k][0] += n[0]; o[k][1] += n[1]
    return out


def person(name):
    return re.sub(r"\s+", " ", str(name or "")).strip().lower()


def build_open_work(by_claim, as_of, locks=None):
    """Claims that still need work, one line per week x team x provider x payer x service x status (no patient identity).
    unlocked: the visit note is not locked, by eCW's flag in the visit report when it is given (locks), else by the visit status
    (other than IV Locked / Check Out); cancelled and no-show left out.
    nocharge: no row of the claim carries a billed charge. cash: the claim's payer is the patient (cash-pay / program visit).
    sameDay: the same patient has another claim with a charge on the same day (the visit was billed under that one)."""
    CASH = {"Patient", "Self-Pay"}; LOCKED = {"IV Locked", "Check Out"}; GONE = {"Cancelled", "No-Show", "Rescheduled"}
    charged_days = set()
    for rs in by_claim.values():
        if any((r[COLS["billed"]] or 0) > 0 for r in rs): charged_days.add((rs[0][COLS["acct"]], rs[0][COLS["service"]].date()))
    dims = {k: [] for k in ("resource", "provider", "payer", "visit", "vstatus", "status")}
    def ix(d, v):
        if v not in dims[d]: dims[d].append(v)
        return dims[d].index(v)
    cells = collections.defaultdict(lambda: [0, 0.0, 0.0])
    for rs in by_claim.values():
        p = max(rs, key=lambda x: x[COLS["billed"]] or 0)
        vst = visit_label(p[COLS["vstatus"]])
        if vst in GONE or vst.startswith("Voice (CANC") or vst.startswith("Cancel"): continue
        billed = sum(r[COLS["billed"]] or 0 for r in rs)
        unlocked = vst not in LOCKED; nocharge = billed <= 0
        if locks:      # eCW's flag for this patient, day and visit; the status only where the visit report has no clear answer
            who, d0, vt = person(p[COLS["patient"]]), p[COLS["service"]].date(), visit_label(p[COLS["visit"]])
            for o, k in zip(locks, ((who, d0, vst, vt), (who, d0, vt), (who, d0))):
                n = o.get(k)
                if n and (n[0] > 0) != (n[1] > 0): unlocked = n[1] > 0; break
        if not (unlocked or nocharge): continue
        sd = p[COLS["service"]].date(); week = (sd - datetime.timedelta(days=sd.weekday())).isoformat()
        payer = clean(p[COLS["payer"]])
        key = (week, ix("resource", clean(p[COLS["resource"]])), ix("provider", clean(p[COLS["provider"]])), ix("payer", payer),
               ix("visit", visit_label(p[COLS["visit"]])), ix("vstatus", vst), ix("status", clean(p[COLS["status"]])),
               int(unlocked), int(nocharge), int(payer in CASH), int((p[COLS["acct"]], sd) in charged_days and nocharge))
        c = cells[key]; c[0] += 1; c[1] += billed; c[2] += sum(r[COLS["ar"]] or 0 for r in rs)
    return {"asOf": as_of.isoformat(), "dims": dims, "lockFlag": bool(locks),
            "keys": ["week", "resource", "provider", "payer", "visit", "vstatus", "status", "unlocked", "nocharge", "cash", "sameDay"],
            "measures": ["claims", "billed", "balance"],
            "cells": [list(k) + [v[0], round(v[1], 2), round(v[2], 2)] for k, v in sorted(cells.items())]}


def ecw_by_family(claims):
    """eCW payments posted to date, grouped the way the bank statements name the payers."""
    out = collections.defaultdict(lambda: [0.0, 0.0, 0.0])
    for r in claims:
        p = clean(r[COLS["payer"]]); f = FAMILY.get(p, p)
        out[f][0] += r[COLS["payer_pay"]] or 0; out[f][1] += r[COLS["patient_pay"]] or 0; out[f][2] += r[COLS["billed"]] or 0
    return {k: [round(x, 2) for x in v] for k, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xlsx", nargs="?", help="eCW 361.05 claim-level export; leave it out to keep the claim figures already in --out and only refresh the reports below")
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--out", default="data.js")
    ap.add_argument("--aging", default=None, help="optional eCW 31.01 Aging Summary Analysis export")
    ap.add_argument("--visits", default=None, help="optional eCW 13.07 Visit Counts export")
    ap.add_argument("--visits-prev", default=None, help="the previous 13.07 export, to record which visits became attended since then")
    ap.add_argument("--visits-prev-as-of", default=None, help="run date (YYYY-MM-DD) of --visits-prev")
    ap.add_argument("--visits-range", default=None, help="a 13.07 export run for a date range (status x type x patient): dated attended visits, note locked or open")
    ap.add_argument("--visits-daily", default=None, help="a 13.07 export run for a date range and grouped by appointment date, status, type and patient")
    ap.add_argument("--visits-daily-span", default=None, help="FROM..TO (YYYY-MM-DD) of --visits-daily when the file has no heading")
    ap.add_argument("--pay-from", default=None, help="with --visits-daily: the claim export, to say for each appointment whether insurance or the patient pays")
    ap.add_argument("--submissions", default=None, help="123.06 claim submission report (nightly download); needs the claim export too (the first argument, or --pay-from)")
    ap.add_argument("--lock-from", default=None, help="with the claim export: the 13.07 report by appointment date, status, type and patient, for eCW's note-locked flag on each claim")
    ap.add_argument("--denials", default=None, help="optional eCW 36.22 Claim Level Denials export")
    ap.add_argument("--reports-as-of", default=None, help="run date (YYYY-MM-DD) of the --aging/--visits/--denials exports when the file carries none; default today")
    ap.add_argument("--payments", default=None, help="361.03 payments at claim level, grouped by payer and visit type (nightly download)")
    ap.add_argument("--schedule", default=None, help="13.07 by appointment date, resource, type, status, same-day flag and creating user (nightly download)")
    ap.add_argument("--slots", default=None, help="13.04 available slots asked three ways (nightly download): working time, bookable time and open slots")
    ap.add_argument("--bank", default=None, help="optional bank.json produced by scripts/build_bank.py")
    a = ap.parse_args()

    stored = {}       # the capacity days already in the file being replaced
    try:
        txt = open(a.out).read(); stored = (json.loads(txt[txt.index("window.BILLING_DATA = ") + 22:txt.rindex(";")]).get("visits") or {}).get("capacity") or {}
    except (OSError, ValueError): pass

    def extras(out):
        if a.aging: out["aging"] = build_aging(a.aging, a.reports_as_of)
        if a.visits:
            log = (out.get("visits") or {}).get("log", [])
            out["visits"] = build_visits(a.visits, a.reports_as_of)
            if a.visits_prev and a.visits_prev_as_of:
                step = visits_delta(a.visits_prev, a.visits, a.visits_prev_as_of, out["visits"]["asOf"])
                log = [x for x in log if x["to"] != step["to"]] + [step]
            if log: out["visits"]["log"] = sorted(log, key=lambda x: x["to"])
        if a.visits_range and out.get("visits"):
            step = visits_range(a.visits_range)      # a dated report replaces what was pieced together for the same days
            log = [x for x in out["visits"].get("log", []) if x["to"] < step["from"] or x["from"] > step["to"]] + [step]
            out["visits"]["log"] = sorted(log, key=lambda x: x["to"])
        if a.visits_daily and not out.get("visits"): raise SystemExit("load the 13.07 visit counts without dates first")
        if a.visits_daily:
            out["visits"]["daily"] = visits_daily(a.visits_daily, a.visits_daily_span.split("..") if a.visits_daily_span else None, claim_pay(a.pay_from or a.xlsx) if (a.pay_from or a.xlsx) else None)
            out["visits"]["log"] = [x for x in out["visits"].get("log", []) if x["from"] > out["visits"]["daily"]["to"]]      # the dated report replaces the comparisons for its days
        if a.bank and not a.xlsx:      # new bank figures alone: what was matched to the claims before stays
            b = json.load(open(a.bank)); b.setdefault("ecwByFamily", (out.get("bank") or {}).get("ecwByFamily")); out["bank"] = b
        if a.denials: out["denials"] = build_denials(a.denials, a.reports_as_of)
        if a.submissions and (a.pay_from or a.xlsx): out["submissions"] = build_submissions(a.submissions, a.pay_from or a.xlsx, a.reports_as_of)
        if a.payments: out["payments"] = dict(build_payments(a.payments), asOf=a.reports_as_of or datetime.date.today().isoformat())
        if (a.schedule or a.slots) and not out.get("visits"): raise SystemExit("load the 13.07 visit counts without dates first")
        if a.schedule: out["visits"]["booking"] = build_booking(a.schedule)
        if a.slots: out["visits"]["capacity"] = build_capacity(a.slots, stored)
        elif stored and out.get("visits") and "capacity" not in out["visits"]: out["visits"]["capacity"] = stored

    def write(out):
        with open(a.out, "w") as f:
            f.write("// Generated by scripts/build_data.py - do not edit by hand.\n")
            f.write("window.BILLING_DATA = ")
            json.dump(out, f, separators=(",", ":"))
            f.write(";\n")

    if not a.xlsx:  # no new claim export: refresh only the supplementary reports
        txt = open(a.out).read(); i = txt.index("window.BILLING_DATA = ") + 22
        out = json.loads(txt[i:txt.rindex(";")])
        extras(out); write(out)
        print(f"updated {a.out}: " + ", ".join(k for k in ("aging", "visits", "denials") if getattr(a, k)) + " (claim figures unchanged)")
        return

    rows = first_rows(a.xlsx)
    header_idx = next(i for i, r in enumerate(rows) if "Payer Name" in r and "Claim No" in r)
    header = list(rows[header_idx])
    title = rows[0][0] if header_idx > 0 and rows[0][0] else "361.05 Financial Analysis at Claim Level"
    period = " ".join(str(x) for x in rows[1][1:4] if x) if header_idx > 1 else ""
    # Column lookup by header name: eCW exports the same report with different layouts.
    def col(name, *alts):
        for n in (name,) + alts:
            if n in header:
                return header.index(n)
        raise SystemExit(f"column not found: {name}")
    C = dict(payer=col("Payer Name"), patient=col("Patient Name"), visit=col("Visit Type"), vstatus=col("Visit Status"),
             service=col("Service Date"), claim=col("Claim Date"), status=col("Current Claim Status"), facility=col("Facility"),
             provider=col("Appointment / Servicing Provider"), resource=col("Resource Provider"), claimno=col("Claim No"),
             acct=col("Patient Acct No"), billed=col("Billed Charge"), payments=col("Payments"), payer_pay=col("Payer Payment"),
             patient_pay=col("Patient Payment"), contractual=col("Contractual Adjustment"), writeoff=col("Writeoff Adjustment"), ar=col("Change in A/R"))
    COLS.update(C)
    body = rows[header_idx + 1:]

    # Forward-fill the merged "group" columns (older layout) and drop footer/total rows.
    group_cols = [C["payer"], C["patient"], C["visit"], C["vstatus"]]
    ff = {i: None for i in group_cols}
    claims = []
    for r in body:
        if r[C["claimno"]] is None or r[C["service"]] is None or not hasattr(r[C["service"]], "date"):
            continue
        r = list(r)
        for i in group_cols:
            if r[i] is None:
                r[i] = ff[i]
            else:
                ff[i] = r[i]
        claims.append(r)
    if not period:
        lo = min(r[C["service"]] for r in claims).date(); hi = max(r[C["service"]] for r in claims).date()
        period = f"service dates {lo:%b %d, %Y} to {hi:%b %d, %Y}"

    as_of = (datetime.date.fromisoformat(a.as_of) if a.as_of
             else max(r[COLS["claim"]] for r in claims).date())

    dims = {k: {} for k in ("payer", "provider", "visit", "status", "resource", "vstatus")}

    def idx(dim, value):
        d = dims[dim]
        if value not in d:
            d[value] = len(d)
        return d[value]

    # eCW writes one row per claim and responsible payer (the insurer row carries the charge, the Patient row the copay...).
    # A claim is counted once, on its primary row: the row with the largest billed charge, else its first row.
    by_claim = collections.defaultdict(list)
    for r in claims: by_claim[r[COLS["claimno"]]].append(r)
    primary = {id(max(rs, key=lambda x: x[COLS["billed"]] or 0)) for rs in by_claim.values()}
    cells = collections.defaultdict(lambda: [0.0] * 15)
    pts_overall, pts_payer, pts_month, pts_week = set(), collections.defaultdict(set), collections.defaultdict(set), collections.defaultdict(set)
    pts_by = collections.defaultdict(lambda: collections.defaultdict(set))
    ATTENDED_STATUS = {"IV Locked", "Check Out", "IV Complete", "IV in session", "Check-In"}
    for r in claims:
        sd = r[COLS["service"]].date()
        month = sd.strftime("%Y-%m")
        week = (sd - datetime.timedelta(days=sd.weekday())).isoformat()  # Monday of the service week
        age = (as_of - sd).days
        aging = next(i for i, (lim, _) in enumerate(AGING) if age <= lim)
        key = (month, week, idx("payer", clean(r[COLS["payer"]])),
               idx("provider", clean(r[COLS["provider"]])),
               idx("visit", visit_label(r[COLS["visit"]])),
               idx("status", clean(r[COLS["status"]])),
               idx("resource", clean(r[COLS["resource"]])), aging,
               idx("vstatus", visit_label(r[COLS["vstatus"]])))
        c = cells[key]
        ar = r[COLS["ar"]] or 0
        c[0] += 1 if id(r) in primary else 0
        c[1] += r[COLS["billed"]] or 0
        c[2] += r[COLS["payments"]] or 0
        c[3] += r[COLS["payer_pay"]] or 0
        c[4] += r[COLS["patient_pay"]] or 0
        c[5] += r[COLS["contractual"]] or 0
        c[6] += r[COLS["writeoff"]] or 0
        c[7] += ar
        # Open balance is the claim's net across its rows (insurer row +, patient-payment row -).
        # A positive net is shared among the rows that hold a positive balance (so insurer vs. patient stays right);
        # a net credit is booked on the primary row.
        rs_ = by_claim[r[COLS["claimno"]]]
        net = sum(x[COLS["ar"]] or 0 for x in rs_)
        if net > 0 and ar > 0:
            c[8] += net * ar / sum((x[COLS["ar"]] or 0) for x in rs_ if (x[COLS["ar"]] or 0) > 0)
        elif net < 0 and id(r) in primary:
            c[9] += net
        # Open-balance funnel: has the insurer answered this claim at all? "No response" = no insurer payment,
        # no contractual adjustment and no write-off posted on any row of the claim.
        if net > 0:
            noresp = not any((x[COLS["payer_pay"]] or 0) or (x[COLS["contractual"]] or 0) or (x[COLS["writeoff"]] or 0) for x in rs_)
            if noresp and ar > 0:
                c[10] += net * ar / sum((x[COLS["ar"]] or 0) for x in rs_ if (x[COLS["ar"]] or 0) > 0)
            # answered, but the insurer paid nothing on the claim (only an adjustment or a write-off was posted): at risk of being lost
            zero = not noresp and not any((x[COLS["payer_pay"]] or 0) for x in rs_)
            if zero and ar > 0:
                c[13] += net * ar / sum((x[COLS["ar"]] or 0) for x in rs_ if (x[COLS["ar"]] or 0) > 0)
            if id(r) in primary:
                c[11] += 1
                c[12] += 1 if noresp else 0
                c[14] += 1 if zero else 0
        pid = r[COLS["acct"]]
        pts_overall.add(pid)
        pts_payer[key[2]].add(pid)          # key: month, week, payer, ...
        pts_month[month].add(pid)
        pts_week[week].add(pid)
        # distinct patients per period (month, quarter, year, week, everything): all claims, and attended visits per
        # visit type and per kind of appointment. Counts only; no patient is identifiable from them.
        vl = visit_label(r[COLS["visit"]]); attended = visit_label(r[COLS["vstatus"]]) in ATTENDED_STATUS
        for per in (month, f"{sd.year}-Q{(sd.month - 1) // 3 + 1}", str(sd.year), week, "all"):
            g = pts_by[per]; g[""].add(pid)
            if attended:
                g["a"].add(pid); g["k:" + visit_kind(vl)].add(pid); g["v:" + str(dims["visit"][vl])].add(pid)

    out = {
        "source": title,
        "reportPeriod": period,
        "asOf": as_of.isoformat(),
        "generated": datetime.date.today().isoformat(),
        "claimCount": len(by_claim),
        "patientCount": len(pts_overall),
        "facility": clean(claims[0][COLS["facility"]]),
        "dims": {k: list(v.keys()) for k, v in dims.items()},
        "agingBuckets": [lbl for _, lbl in AGING],
        "measures": ["claims", "billed", "payments", "payerPayments", "patientPayments",
                     "contractual", "writeoff", "arChange", "balanceDue", "credits",
                     "balanceNoResp", "openClaims", "openNoResp", "balanceZeroPaid", "openZeroPaid"],
        "patientsByPayer": {str(k): len(v) for k, v in pts_payer.items()},
        "patientsByMonth": {k: len(v) for k, v in pts_month.items()},
        "patientsByWeek": {k: len(v) for k, v in pts_week.items()},
        "patientsBy": {per: {k: len(v) for k, v in g.items()} for per, g in sorted(pts_by.items())},
        "keys": ["month", "week", "payer", "provider", "visit", "status", "resource", "aging", "vstatus"],
        "cells": [list(k) + [round(x, 2) for x in v] for k, v in sorted(cells.items())],
    }
    # Sections fed by other reports are carried over from the existing file unless a new export is given.
    try:
        txt = open(a.out).read(); old = json.loads(txt[txt.index("window.BILLING_DATA = ") + 22:txt.rindex(";")])
    except (OSError, ValueError):
        old = {}
    for k in ("aging", "visits", "denials", "bank", "payments", "submissions"):
        if k in old: out[k] = old[k]
    out["openWork"] = build_open_work(by_claim, as_of, note_locks(a.lock_from) if a.lock_from else None)
    extras(out)
    if a.bank:
        out["bank"] = json.load(open(a.bank))
    if "bank" in out:
        out["bank"]["ecwByFamily"] = ecw_by_family(claims)

    write(out)
    print(f"wrote {a.out}: {len(by_claim)} claims ({len(claims)} rows) -> {len(cells)} cells, as of {as_of}")


if __name__ == "__main__":
    main()
