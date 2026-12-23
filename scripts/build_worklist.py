#!/usr/bin/env python3
"""Private worklist from the eCW 361.05 claim-level export: one row per claim, WITH patient names and claim numbers.

Usage: python3 scripts/build_worklist.py "361.05 - ... Detail.xlsx" --out worklist.xlsx [--as-of YYYY-MM-DD] [--visits "13.07 - Visit Counts.xlsx"]
Sheets: Unlocked claims, Unbilled claims, Cash no charge, Not paid, Summary; with --visits also Visits without claim
(completed visits in eCW 13.07 that have no claim in 361.05 for the same patient and service) and Not locked, no claim
(visits attended but left in IV Complete / IV in session / Check-In, so no claim was created). --prev-visits flags the new ones.
The output contains patient information: keep it out of the repository and out of the public dashboard.
"""
import argparse, collections, datetime, json, os, re, statistics, sys
import openpyxl
from build_data import first_rows, note_locks, person, submission_dates        # an .xlsx export or the .csv that comes from eBO's report service
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

LOCKED = {"IV Locked", "Check Out"}; CASH = {"Patient", "Self-Pay"}
lab = lambda s: str(s or "").split(" : ")[-1].strip()
# Who must act on a claim in each status: the billing team's own sheet (column Category), the part received so far.
RESP = {"277A": "Payer", "277F": "Payer", "277P": "Payer", "277RV": "Payer", "997A": "Payer", "72CL": "Payer", "CHA": "Payer", "42CR": "Payer",
        "277R": "Billing team", "277T": "Billing team", "997": "Billing team", "74UN": "Billing team", "CHR": "Billing team", "EPD": "Billing team", "PAT": "Patient"}


STATUS_NAMES = {"277A":"277 Accepted","277F":"277 Finalized","277P":"277 Pending","277R":"277 Rejected","277RV":"277 Review","277T":"277 Timeout","42CR":"Crossover","43PA":"Partial Payment","52IN":"In Process","54IN":"In Appeal","55PA":"Payment Posting","59PA":"Paper Claim Mailed","64RE":"Ready to Submit to Symplisend","66RE":"Requires Further Review","67BS":"BS of CA appeals- underpayment","68RE":"Ready to Bill - Symplisend CC","71SE":"Settled","72CL":"Claim sent via Symplisend","73PA":"Paid to Patient","74UN":"Underpayment","75PR":"Provider Assistance","76AP":"Appeals sent via Portal","77AP":"Appeals sent via Fax","78AP":"Appeals sent via paper","79CL":"Claim / Notes sent via Portal","80CL":"Claim / Notes sent via Fax","81CL":"Claim / Notes sent via paper","82PA":"Paid to Provider Wrong Address","83PA":"Paid to Provider - Not cleared","84PA":"Paid in Full","86IN":"Insur Sent Check to Pt","87PA":"Payer Contact","997":"997 Rejected","997A":"997 Accepted","9CCPE":"Code Correct Error","9PE":"Pending With Errors","CC":"Consolidated Claim","CCC":"Claim Consolidation Completed","CHA":"Clearinghouse Accepted","CHR":"Clearinghouse Rejected","CMC":"Ready to Submit (Electronic)","CMS":"Submitted","EPD":"Denied by the payer (ERA)","INA":"Insurance Accepted","INR":"Insurance Rejected","PAT":"Patient","PCC":"Pending Claim Consolidation","PCM":"Print HCFA","PEN":"Pending","RULE":"Rule Engine Error","SAE":"Sliding Adjustment Error"}


def status_log(path, claims, as_of):
    """Keeps, claim by claim, the day its status was first seen as it is now: eCW's report gives the status but not the date it
    changed, so the date is taken by comparing one night's report with the next. A claim already in its status when the log
    began has no date ("before <start>"). Returns the day the log began."""
    old = {}
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f: old = json.load(f)
    start = old.get("_started") or as_of.isoformat(); first = "_started" not in old; new = {"_started": start}
    for d in claims:
        was = old.get(str(d["no"]))
        since = was[1] if was and was[0] == d["status"] else (None if first else as_of.isoformat())
        new[str(d["no"])] = [d["status"], since]
        d["since"] = datetime.date.fromisoformat(since) if since else None
        d["in_status"] = (as_of - d["since"]).days if d["since"] else None
        d["since_note"] = "" if since else f"before {datetime.date.fromisoformat(start):%m/%d/%Y}"
    if path:
        with open(path, "w", encoding="utf-8") as f: json.dump(new, f, separators=(",", ":"))
    return datetime.date.fromisoformat(start)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("xlsx"); ap.add_argument("--out", default="worklist.xlsx"); ap.add_argument("--as-of"); ap.add_argument("--visits"); ap.add_argument("--status-log", help="private JSON kept between runs: the day each claim took its present status"); ap.add_argument("--submissions", help="123.06 claim submission report: the day each claim was first and last sent to the payer"); ap.add_argument("--claims-json", help="write every claim with a balance, one line per claim WITH patient and claim number, for the billing team's page (private, behind sign-in)"); ap.add_argument("--summary", help="write the counts by status and time in that status (no patient or claim identity) to this JSON"); ap.add_argument("--lock-from", help="13.07 by appointment date, status, type and patient: eCW's note-locked flag"); ap.add_argument("--prev-visits", help="previous 13.07 export, to flag visits that are new since then")
    a = ap.parse_args()
    rows = first_rows(a.xlsx)
    hi = next(i for i, r in enumerate(rows) if "Payer Name" in r and "Claim No" in r); H = list(rows[hi])
    c = {k: H.index(n) for k, n in dict(payer="Payer Name", patient="Patient Name", visit="Visit Type", vstatus="Visit Status", service="Service Date",
         claim="Claim Date", status="Current Claim Status", provider="Appointment / Servicing Provider", resource="Resource Provider", no="Claim No",
         acct="Patient Acct No", primary="Primary Payer", billed="Billed Charge", pay="Payments", ppay="Payer Payment", ptpay="Patient Payment",
         contr="Contractual Adjustment", wo="Writeoff Adjustment", ar="Change in A/R").items()}
    body = [r for r in rows[hi + 1:] if r[c["no"]] is not None and hasattr(r[c["service"]], "date")]
    by = collections.defaultdict(list)
    for r in body: by[r[c["no"]]].append(r)
    as_of = datetime.date.fromisoformat(a.as_of) if a.as_of else max(r[c["claim"]] for r in body if r[c["claim"]]).date()
    f = lambda r, k: r[c[k]] or 0
    claims = []; charged_days = set()
    for no, rs in by.items():
        p = max(rs, key=lambda x: x[c["billed"]] or 0); sd = p[c["service"]].date()
        d = dict(no=no, patient=str(p[c["patient"]] or "").strip(), acct=p[c["acct"]], service=sd, claim=p[c["claim"]].date() if p[c["claim"]] else None,
                 payer=str(p[c["payer"]] or "").strip(), primary=str(p[c["primary"]] or "").strip(), visit=lab(p[c["visit"]]), vstatus=lab(p[c["vstatus"]]),
                 status=str(p[c["status"]] or "").strip(), resource=str(p[c["resource"]] or "").strip(), provider=str(p[c["provider"]] or "").strip(),
                 billed=sum(f(r, "billed") for r in rs), paid=sum(f(r, "pay") for r in rs), ins_paid=sum(f(r, "ppay") for r in rs), pt_paid=sum(f(r, "ptpay") for r in rs),
                 contr=sum(f(r, "contr") for r in rs), wo=sum(f(r, "wo") for r in rs), bal=sum(f(r, "ar") for r in rs), age=(as_of - sd).days)
        claims.append(d)
        if d["billed"] > 0: charged_days.add((d["acct"], sd))
    for d in claims: d["who"] = RESP.get(d["status"], "Not on the sheet yet")
    subs = submission_dates(a.submissions) if a.submissions else {}
    for d in claims:
        x = subs.get(str(d["no"])); d["sent1"], d["sent2"], d["sentn"] = x if x else (None, None, None)
    started = status_log(a.status_log, claims, as_of)
    locks = note_locks(a.lock_from) if a.lock_from else None
    def is_unlocked(d):       # eCW's own flag for the note when the visit report is given; the visit status otherwise
        if locks:
            who = person(d["patient"])
            for o, k in zip(locks, ((who, d["service"], d["vstatus"], d["visit"]), (who, d["service"], d["visit"]), (who, d["service"]))):
                n = o.get(k)
                if n and (n[0] > 0) != (n[1] > 0): return n[1] > 0
        return d["vstatus"] not in LOCKED
    gone = lambda d: d["vstatus"] in ("Cancelled", "No-Show", "Rescheduled") or d["vstatus"].startswith("Voice (CANC") or d["vstatus"].startswith("Cancel")
    live = [d for d in claims if not gone(d)]
    for d in live: d["same"] = "Yes" if d["billed"] <= 0 and (d["acct"], d["service"]) in charged_days else ""
    unlocked = sorted([d for d in live if is_unlocked(d)], key=lambda d: (d["resource"], d["service"]))
    unbilled = sorted([d for d in live if d["billed"] <= 0 and d["payer"] not in CASH], key=lambda d: d["service"], reverse=True)
    cash0 = sorted([d for d in live if d["billed"] <= 0 and d["payer"] in CASH], key=lambda d: d["service"], reverse=True)
    notpaid = sorted([d for d in claims if d["bal"] > 0.005], key=lambda d: -d["bal"])
    team = sorted([d for d in notpaid if d["who"] == "Billing team"], key=lambda d: (-(d["in_status"] if d["in_status"] is not None else 10**6), -d["bal"]))
    if a.summary:       # counts only: by status, who must act and how long the claims have sat in that status
        g = {}
        for d in notpaid:
            o = g.setdefault(d["status"], dict(code=d["status"], name=STATUS_NAMES.get(d["status"], d["status"]), who=d["who"], claims=0, balance=0.0, dated=0, over14=0, over30=0, over90service=0, notSubmitted=0, oldestService=None))
            o["claims"] += 1; o["balance"] += d["bal"]; n = d["in_status"]
            if n is not None: o["dated"] += 1; o["over14"] += n > 14; o["over30"] += n > 30
            if d["age"] > 90: o["over90service"] += 1
            if a.submissions and d["payer"] not in CASH and d["billed"] > 0 and not d["sent1"]: o["notSubmitted"] += 1
            if not o["oldestService"] or d["service"].isoformat() < o["oldestService"]: o["oldestService"] = d["service"].isoformat()
        for o in g.values(): o["balance"] = round(o["balance"], 2)
        with open(a.summary, "w", encoding="utf-8") as f:
            json.dump({"asOf": as_of.isoformat(), "statusDatesSince": started.isoformat(), "statuses": sorted(g.values(), key=lambda o: -o["balance"])}, f)
    if a.claims_json:      # the same lines as the "Not paid" sheet, for the page of the billing team
        iso = lambda x: x.isoformat() if x else None
        keys = ["no", "patient", "acct", "service", "claim", "sent1", "sent2", "sentn", "payer", "visit", "status", "who", "since", "in_status", "provider", "billed", "ins_paid", "pt_paid", "bal", "age"]
        with open(a.claims_json, "w", encoding="utf-8") as f:
            f.write("window.CLAIMS_OPEN = ")
            json.dump({"asOf": as_of.isoformat(), "statusDatesSince": started.isoformat(), "names": {k: v for k, v in STATUS_NAMES.items()}, "keys": keys,
                       "rows": [[iso(d[k]) if k in ("service", "claim", "sent1", "sent2", "since") else round(d[k], 2) if k in ("billed", "ins_paid", "pt_paid", "bal") else d[k] for k in keys] for d in notpaid]}, f, separators=(",", ":"))
            f.write(";\n")
    wb = openpyxl.Workbook(); head = Font(bold=True, color="FFFFFF"); fill = PatternFill("solid", fgColor="1A1A1A")
    COLS = [("Claim No", "no", 10), ("Patient", "patient", 26), ("Acct No", "acct", 10), ("Service date", "service", 13), ("Claim date", "claim", 13), ("First submitted", "sent1", 13), ("Last submitted", "sent2", 13), ("Times submitted", "sentn", 10), ("Age (days)", "age", 10),
            ("Payer", "payer", 30), ("Service", "visit", 26), ("Visit status", "vstatus", 14), ("Claim status", "status", 12), ("Who must act", "who", 16), ("In this status since", "since", 13), ("Days in this status", "in_status", 10), ("Status date note", "since_note", 18), ("Resource / team", "resource", 24),
            ("Provider", "provider", 22), ("Billed", "billed", 12), ("Insurance paid", "ins_paid", 14), ("Patient paid", "pt_paid", 12), ("Contractual", "contr", 12),
            ("Write-off", "wo", 11), ("Balance due", "bal", 13)]
    def sheet(title, data, extra=()):
        w = wb.create_sheet(title); cols = COLS + list(extra)
        for j, (h, _, wd) in enumerate(cols, 1):
            x = w.cell(row=1, column=j, value=h); x.font = head; x.fill = fill; x.alignment = Alignment(wrap_text=True, vertical="center")
            w.column_dimensions[get_column_letter(j)].width = wd
        for i, d in enumerate(data, 2):
            for j, (_, k, _) in enumerate(cols, 1):
                x = w.cell(row=i, column=j, value=d.get(k))
                if k in ("billed", "ins_paid", "pt_paid", "contr", "wo", "bal"): x.number_format = '$#,##0.00;[Red]-$#,##0.00'
                if k in ("service", "claim", "since", "sent1", "sent2"): x.number_format = "mm/dd/yyyy"
        w.freeze_panes = "C2"; w.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(len(data) + 1, 2)}"
    s = wb.active; s.title = "Summary"; s.column_dimensions["A"].width = 46; s.column_dimensions["B"].width = 14; s.column_dimensions["C"].width = 16; s.column_dimensions["D"].width = 90
    lines = [("Helixona worklist from eCW report 361.05", "", "", ""), (f"Export as of {as_of:%b %d, %Y}. One row per claim. CONTAINS PATIENT INFORMATION: do not share outside the billing team.", "", "", ""), ("", "", "", ""),
             ("Sheet", "Claims", "Amount", "What it is"),
             ("Billing team to act", len(team), sum(d["bal"] for d in team), f"Claims with a balance whose status is the billing team's to work (denied, rejected, underpaid, timed out), longest in the same status first. Status dates are recorded since {started:%b %d, %Y}; a claim already in its status that day shows 'before' that date."),
             ("Unlocked claims", len(unlocked), sum(d["billed"] for d in unlocked), "Visit note not locked in eCW" + (" (eCW's own flag for the note)" if locks else " (visit status other than IV Locked / Check Out)") + ". Cancelled and no-show left out. Amount = already billed."),
             ("Unbilled claims", len(unbilled), "", "Insurance payer, no charge on any line of the claim. 'Another claim billed that day' = Yes means the visit was probably billed under another claim."),
             ("Cash no charge", len(cash0), "", "Patient / self-pay claims with no charge: cash add-ons and program visits paid outside eCW. Not counted as unbilled."),
             ("Not paid", len(notpaid), sum(d["bal"] for d in notpaid), "Every claim with a balance still due, largest first. Amount = balance due.")]
    for i, r in enumerate(lines, 1):
        for j, v in enumerate(r, 1):
            x = s.cell(row=i, column=j, value=v)
            if i in (1, 4): x.font = Font(bold=True)
            if j == 3 and isinstance(v, (int, float)): x.number_format = '$#,##0'
    sheet("Billing team to act", team); sheet("Unlocked claims", unlocked); sheet("Unbilled claims", unbilled, [("Another claim billed that day", "same", 16)])
    sheet("Cash no charge", cash0, [("Another claim billed that day", "same", 16)]); sheet("Not paid", notpaid)
    gap_note = ""
    if a.visits:
        # Services that are support steps, cash-pay or complimentary: no insurance claim is expected for them.
        SUPPORT = re.compile(r"vitals|erchonia|cash add on|complimentary|semaglutide|blood draw|lab draw|prp prep|biocharger|lymph|biomod|scenar|innerflow|financial review|mead|microcurrent|pellet|nano|tirzepatide|b12", re.I)
        norm = lambda x: " ".join(str(x or "").lower().replace(",", " ").split())
        vrows = first_rows(a.visits)
        vh = next(i for i, r in enumerate(vrows) if "Visit Status" in r and "Visit Count" in r); VH = list(vrows[vh])
        vp, vs_, vt, ve = VH.index("Patient Name"), VH.index("Visit Status"), VH.index("Visit Type"), VH.index("Encounter ID")
        done = collections.defaultdict(list); shown = {}; openv = collections.defaultdict(list)
        OPEN = ("IV Complete", "IV in session", "Check-In")
        for r in vrows[vh + 1:]:
            if r[vs_] and r[vt] and lab(r[vs_]) in LOCKED:
                done[(norm(r[vp]), lab(r[vt]))].append(r[ve]); shown[norm(r[vp])] = str(r[vp]).strip()
            elif r[vs_] and r[vt] and lab(r[vs_]) in OPEN:
                openv[(norm(r[vp]), lab(r[vt]))].append((r[ve], lab(r[vs_]))); shown[norm(r[vp])] = str(r[vp]).strip()
        have = collections.Counter((norm(d["patient"]), d["visit"]) for d in claims if d["vstatus"] in LOCKED)
        charges = collections.defaultdict(list); insn = collections.Counter(); alln = collections.Counter()
        for d in claims:
            alln[d["visit"]] += 1
            if d["payer"] not in CASH: insn[d["visit"]] += 1
            if d["billed"] > 0: charges[d["visit"]].append(d["billed"])
        gaps = []
        for (pn, svc), encs in done.items():
            g = len(encs) - have.get((pn, svc), 0)
            if g <= 0: continue
            med = statistics.median(charges[svc]) if charges[svc] else 0
            kind = "Support / cash / complimentary" if SUPPORT.search(svc) else ("Normally billed to insurance" if alln[svc] and insn[svc] / alln[svc] >= 0.5 else "No claims on file for this service")
            gaps.append(dict(patient=shown[pn], visit=svc, done=len(encs), claims=have.get((pn, svc), 0), gap=g, kind=kind, med=med, value=g * med if kind.startswith("Normally") else 0,
                             encs=", ".join(str(e) for e in sorted(encs)), certain="All of these visits" if have.get((pn, svc), 0) == 0 else f"{g} of these {len(encs)} visits"))
        order = {"Normally billed to insurance": 0, "No claims on file for this service": 1, "Support / cash / complimentary": 2}
        gaps.sort(key=lambda d: (order[d["kind"]], -d["value"], -d["gap"]))
        w = wb.create_sheet("Visits without claim")
        gcols = [("Patient", "patient", 26), ("Service", "visit", 30), ("Type of service", "kind", 30), ("Completed visits (13.07)", "done", 12), ("Claims (361.05)", "claims", 10),
                 ("Visits without a claim", "gap", 12), ("Which ones", "certain", 22), ("Typical charge", "med", 12), ("Estimated value", "value", 13), ("Encounter IDs of the completed visits", "encs", 70)]
        for j, (h, _, wd) in enumerate(gcols, 1):
            x = w.cell(row=1, column=j, value=h); x.font = head; x.fill = fill; x.alignment = Alignment(wrap_text=True, vertical="center"); w.column_dimensions[get_column_letter(j)].width = wd
        for i, d in enumerate(gaps, 2):
            for j, (_, k, _) in enumerate(gcols, 1):
                x = w.cell(row=i, column=j, value=d[k])
                if k in ("med", "value"): x.number_format = '$#,##0'
        w.freeze_panes = "C2"; w.auto_filter.ref = f"A1:{get_column_letter(len(gcols))}{max(len(gaps) + 1, 2)}"
        # Attended but not locked: claims on file are matched to locked visits first, then to the oldest open ones.
        prev = None
        if a.prev_visits:
            prows = first_rows(a.prev_visits)
            ph = next(i for i, r in enumerate(prows) if "Visit Status" in r and "Visit Count" in r); PH = list(prows[ph])
            prev = {r[PH.index("Encounter ID")]: lab(r[PH.index("Visit Status")]) for r in prows[ph + 1:] if r[PH.index("Visit Status")]}
        IVRX = re.compile(r"mito|foundational flow|vit c|eboo|essential amino|cellular boost|core restore|chelation|mast cell|detox prime|hydration|iron blend|migraine|myers|nad", re.I)
        have_all = collections.Counter((norm(d["patient"]), d["visit"]) for d in live)
        opens = []
        for (pn, svc), lst in openv.items():
            spare = max(0, have_all.get((pn, svc), 0) - len(done.get((pn, svc), [])))
            for enc, st in sorted(lst)[spare:]:
                kind = "Cash add-on" if re.search(r"cash add on", svc, re.I) else "EBOO" if re.search(r"eboo", svc, re.I) else "IV" if IVRX.search(svc) else "Support / cash / complimentary" if SUPPORT.search(svc) else "Other visit"
                med = statistics.median(charges[svc]) if charges[svc] else 0
                opens.append(dict(patient=shown[pn], visit=svc, vstatus=st, enc=enc, kind=kind, med=med,
                                  new=("" if prev is None else "New this week" if enc not in prev else f"Was {prev[enc]}" if prev[enc] != st else "")))
        korder = {"IV": 0, "EBOO": 1, "Other visit": 2, "Cash add-on": 3, "Support / cash / complimentary": 4}
        opens.sort(key=lambda d: (korder[d["kind"]], 0 if d["new"] else 1, -d["enc"]))
        w = wb.create_sheet("Not locked, no claim")
        ocols = [("Patient", "patient", 26), ("Service", "visit", 30), ("Visit status in eCW", "vstatus", 16), ("Encounter ID", "enc", 12), ("Type", "kind", 28), ("Typical charge", "med", 12), ("Change since previous export", "new", 26)]
        for j, (h, _, wd) in enumerate(ocols, 1):
            x = w.cell(row=1, column=j, value=h); x.font = head; x.fill = fill; x.alignment = Alignment(wrap_text=True, vertical="center"); w.column_dimensions[get_column_letter(j)].width = wd
        for i, d in enumerate(opens, 2):
            for j, (_, k, _) in enumerate(ocols, 1):
                x = w.cell(row=i, column=j, value=d[k])
                if k == "med": x.number_format = '$#,##0'
        w.freeze_panes = "C2"; w.auto_filter.ref = f"A1:{get_column_letter(len(ocols))}{max(len(opens) + 1, 2)}"
        ok = collections.Counter(d["kind"] for d in opens); oval = sum(d["med"] for d in opens if d["kind"] == "IV")
        onew = collections.Counter(d["kind"] for d in opens if d["new"])
        tot = collections.Counter(); val = 0
        for d in gaps: tot[d["kind"]] += d["gap"]; val += d["value"]
        r0 = s.max_row + 1
        for off, (lbl, n, amt, what) in enumerate([
                ("Visits without claim: normally billed to insurance", tot["Normally billed to insurance"], val, "Completed visits (Check Out / IV Locked in report 13.07) with no claim in 361.05 for the same patient and service. Amount = count x typical charge, at fee schedule."),
                ("Visits without claim: service with no claims on file", tot["No claims on file for this service"], "", "Services that never appear in the claim report at all. Billing should say whether they are billable."),
                ("Visits without claim: support / cash / complimentary", tot["Support / cash / complimentary"], "", "Vitals, laser, cash add-ons, blood draws, semaglutide and similar. No insurance claim is expected.")]):
            for j, v in enumerate((lbl, n, amt, what), 1):
                x = s.cell(row=r0 + off, column=j, value=v)
                if j == 3 and isinstance(v, (int, float)): x.number_format = '$#,##0'
        for off, (lbl, n, amt, what) in enumerate([
                ("Not locked, no claim: IV visits", ok["IV"], oval, "IV visits left in IV Complete / IV in session / Check-In with no claim. eCW creates the claim when the note is locked, so these are not billed. Amount = typical charge at fee schedule."),
                ("Not locked, no claim: EBOO sessions", ok["EBOO"], "", "EBOO sessions never locked. No claim exists for them."),
                ("Not locked, no claim: other visits", ok["Other visit"] + ok["Cash add-on"] + ok["Support / cash / complimentary"], "", "Office visits, add-ons and support services in the same situation.")], 5):
            for j, v in enumerate((lbl, n, amt, what), 1):
                x = s.cell(row=r0 + off, column=j, value=v)
                if j == 3 and isinstance(v, (int, float)): x.number_format = '$#,##0'
        s.cell(row=r0 + 9, column=1, value="Report 13.07 carries no dates, so the match is by patient and service count, not visit by visit. Use the encounter IDs to open the visits in eCW.")
        gap_note = (f", visits without claim {sum(tot.values())} ({tot['Normally billed to insurance']} normally billed to insurance, about ${val:,.0f} at fee schedule)"
                    f", not locked and no claim {len(opens)} (IV {ok['IV']} worth about ${oval:,.0f}, EBOO {ok['EBOO']}, other {len(opens) - ok['IV'] - ok['EBOO']}; new this week: IV {onew['IV']}, EBOO {onew['EBOO']})")
    wb.save(a.out)
    print(f"wrote {a.out}: unlocked {len(unlocked)}, unbilled {len(unbilled)}, cash no charge {len(cash0)}, not paid {len(notpaid)} (${sum(d['bal'] for d in notpaid):,.0f}){gap_note}")

if __name__ == "__main__":
    main()
