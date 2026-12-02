#!/usr/bin/env python3
"""Turns the admissions tracker (the "MF Patient Tracker" workbook kept by the patient advisor) into inquiries.js.

    python3 scripts/build_tracker.py "MF Patient Tracker.xlsx" --out inquiries.js [--as-of 2026-12-02]

The workbook has one row per inquiry, with the person's name, phone, e-mail and notes. NONE of that leaves this
script: inquiries.js holds only counts (by month, by outcome, by how they heard about Helixona, by step reached).
Columns are found by their heading, so the order can change. Headings this script reads, on the sheet "Patient Info":

    Inquiry Received · Qualification · How did they hear about us? · Insurance · County · Level · Priority · RH PT
    NPP Sent · NPP Complete · Consent Form Sent · Consent Form Received · Screening · Scheduling Complete
    First App't Date · EOC Requested · EOC Receiv ed · Driver Contract Sent · Driver Contract Received
"""
import argparse, collections, datetime, json, re, statistics, sys

import openpyxl

SHEET = "Patient Info"
# The steps, in the order the tracker lists them. Labels are the tracker's own words.
STEPS = [("npp_sent", "NPP sent", "NPP Sent"), ("npp_done", "NPP complete", "NPP Complete"),
         ("consent_sent", "Consent form sent", "Consent Form Sent"), ("consent_done", "Consent form received", "Consent Form Received"),
         ("screening", "Screening", "Screening"), ("scheduled", "Scheduling complete", "Scheduling Complete"), ("first_appt", "First appointment", "First App't Date"),
         ("eoc_req", "EOC requested", "EOC Requested"), ("eoc_rec", "EOC received", "EOC Received"),
         ("contract_sent", "Driver contract sent", "Driver Contract Sent"), ("contract_rec", "Driver contract received", "Driver Contract Received")]
OUTCOME_ORDER = ["Approved", "Review Committee", "Pending Information", "Pending Screening", "Paused- Pt Requested", "Abandoned", "Rejected"]
EARLIEST = datetime.date(2025, 1, 1)        # an inquiry dated before this is a typing slip, counted apart


def norm(s): return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def as_date(v):
    """A date cell, or text such as 11.24.26 or 11/24/2026. None when there is nothing usable."""
    if isinstance(v, datetime.datetime): return v.date()
    if isinstance(v, datetime.date): return v
    m = re.fullmatch(r"\s*(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\s*", str(v or ""))
    if not m: return None
    mo, d, y = (int(x) for x in m.groups()); y += 2000 if y < 100 else 0
    try: return datetime.date(y, mo, d)
    except ValueError: return None


def insurance_group(v):
    s = str(v or "").strip(); low = s.lower()
    if not s: return "Not recorded"
    if "medi- medi" in low or "medi-medi" in low: return "Medi-Medi"
    if "cash" in low: return "Cash (plan not accepted or no plan)"
    if low.startswith("medicare"): return "Medicare"
    if low.startswith("cov cal"): return "Blue Shield (Covered California)"
    if low.startswith("blue shield"): return "Blue Shield"
    if low.startswith(("anthem", "bluecross", "blue cross")): return "Anthem / Blue Cross"
    if low.startswith(("cigna", "united", "aetna")): return s.split("-")[0].strip().title()
    return "Other or unknown"


def county_group(v):
    s = str(v or "").strip().title()
    if not s: return "Not recorded"
    return s if s in ("Orange", "Los Angeles", "San Diego", "Riverside", "San Bernardino", "Ventura") else "Elsewhere"


def label(v, blank="Not recorded"):
    s = " ".join(str(v).split()) if v not in (None, "") else ""
    return s or blank


def priority(v):
    s = label(v)
    return s if s.isupper() or s == "Not recorded" else s.title()


def median(xs): return int(round(statistics.median(xs))) if xs else None


def build(path, as_of=None):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if SHEET not in wb.sheetnames: raise SystemExit(f'sheet "{SHEET}" not found')
    rows = list(wb[SHEET].iter_rows(values_only=True)); wb.close()
    H = {norm(c): i for i, c in enumerate(rows[0]) if c}
    def col(name, required=True):
        if norm(name) in H: return H[norm(name)]
        if required: raise SystemExit(f"column not found: {name}")
        return None
    C = dict(inq=col("Inquiry Received"), q=col("Qualification"), src=col("How did they hear about us?", False), ins=col("Insurance", False),
             county=col("County", False), level=col("Level", False), prio=col("Priority", False), rh=col("RH PT", False))
    S = {key: col(head, False) for key, _, head in STEPS}
    get = lambda r, i: r[i] if i is not None and i < len(r) else None
    body = [r for r in rows[1:] if get(r, C["inq"]) not in (None, "") or get(r, C["q"]) not in (None, "")]
    today = datetime.date.fromisoformat(as_of) if as_of else datetime.date.today()

    cnt = collections.Counter
    by_month_outcome, by_month_source, steps_by_month = collections.defaultdict(cnt), collections.defaultdict(cnt), collections.defaultdict(cnt)
    cross = {k: collections.defaultdict(cnt) for k in ("source", "insurance", "county", "level", "priority", "rh")}
    cells = {k: cnt() for k in cross}          # (inquiry month, value, outcome) -> inquiries, so every table follows the period filter
    days_first = collections.defaultdict(list)
    outcome_total, step_total, first_by_month, sched_by_month = cnt(), cnt(), cnt(), cnt()
    to_first, to_npp, npp_turn, to_decision_proxy = [], [], [], []
    undated = future_first = 0
    for r in body:
        d = as_date(get(r, C["inq"])); q = label(get(r, C["q"]), "Not set")
        month = d.strftime("%Y-%m") if d and EARLIEST <= d <= today + datetime.timedelta(days=31) else None
        if month is None: undated += 1
        key = month or "unknown"
        outcome_total[q] += 1; by_month_outcome[key][q] += 1
        src = label(get(r, C["src"])); by_month_source[key][src] += 1
        lv = get(r, C["level"])
        values = {"source": src, "insurance": insurance_group(get(r, C["ins"])), "county": county_group(get(r, C["county"])),
                  "level": "Level " + str(int(lv)) if isinstance(lv, (int, float)) else "Not recorded",
                  "priority": priority(get(r, C["prio"])), "rh": label(get(r, C["rh"]))}
        for k, v in values.items():
            cross[k][v][q] += 1; cells[k][(key, v, q)] += 1
        dates = {}
        for k, i in S.items():
            v = get(r, i)
            if v in (None, ""): continue
            step_total[k] += 1; steps_by_month[key][k] += 1; dates[k] = as_date(v)
        fa = dates.get("first_appt")
        if fa:
            first_by_month[fa.strftime("%Y-%m")] += 1
            if fa > today: future_first += 1
            if d and month and 0 <= (fa - d).days <= 400: to_first.append((fa - d).days); days_first[month].append((fa - d).days)
        if dates.get("scheduled"): sched_by_month[dates["scheduled"].strftime("%Y-%m")] += 1
        if dates.get("npp_sent") and d and month and 0 <= (dates["npp_sent"] - d).days <= 400: to_npp.append((dates["npp_sent"] - d).days)
        if dates.get("npp_sent") and dates.get("npp_done") and 0 <= (dates["npp_done"] - dates["npp_sent"]).days <= 400: npp_turn.append((dates["npp_done"] - dates["npp_sent"]).days)

    outcomes = [o for o in OUTCOME_ORDER if o in outcome_total] + sorted(o for o in outcome_total if o not in OUTCOME_ORDER)
    months = sorted(m for m in by_month_outcome if m != "unknown")
    sources = [s for s, _ in sorted(((s, sum(v.values())) for s, v in cross["source"].items()), key=lambda x: (x[0] == "Not recorded", -x[1]))]
    table = lambda d, keys=None: {k: dict(v) for k, v in d.items()}
    return {
        "source": "Admissions tracker (MF Patient Tracker workbook)", "asOf": today.isoformat(), "inquiries": len(body),
        "outcomes": outcomes, "outcomeTotal": dict(outcome_total), "months": months,
        "byMonthOutcome": table(by_month_outcome), "sources": sources, "byMonthSource": table(by_month_source),
        "steps": [{"key": k, "label": lbl, "count": step_total.get(k, 0)} for k, lbl, _ in STEPS if S[k] is not None],
        "stepsByMonth": table(steps_by_month), "firstApptByMonth": dict(sorted(first_by_month.items())), "scheduledByMonth": dict(sorted(sched_by_month.items())),
        "by": {k: table(v) for k, v in cross.items()},
        "cells": {k: [[m, v, q, n] for (m, v, q), n in sorted(c.items())] for k, c in cells.items()},
        "daysToFirstAppt": {m: sorted(v) for m, v in sorted(days_first.items())},
        "timing": {"inquiryToFirstAppt": {"n": len(to_first), "medianDays": median(to_first)}, "inquiryToNppSent": {"n": len(to_npp), "medianDays": median(to_npp)},
                   "nppSentToComplete": {"n": len(npp_turn), "medianDays": median(npp_turn)}},
        "quality": {"inquiryDateToCheck": undated, "sourceNotRecorded": cross["source"].get("Not recorded") and sum(cross["source"]["Not recorded"].values()) or 0,
                    "firstAppointmentsStillAhead": future_first},
    }


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("xlsx"); ap.add_argument("--out", default="inquiries.js"); ap.add_argument("--as-of", default=None)
    a = ap.parse_args()
    out = build(a.xlsx, a.as_of)
    with open(a.out, "w") as f:
        f.write("// Generated by scripts/build_tracker.py - do not edit by hand. Counts only: no names, phones, e-mails or notes.\n")
        f.write("window.INQUIRIES_DATA = "); json.dump(out, f, separators=(",", ":")); f.write(";\n")
    print(f"wrote {a.out}: {out['inquiries']} inquiries, {out['outcomeTotal'].get('Approved', 0)} approved, months {out['months'][0] if out['months'] else '-'} to {out['months'][-1] if out['months'] else '-'}")


if __name__ == "__main__":
    main()
