"""Downloads the eCW reports the dashboard uses from the practice's eBO (eCW's report portal), with no person involved.

It signs in to eBO with a user kept in AWS Secrets Manager, asks eBO's report service for each report with the same
answers a person would give on the prompt page, and gets back the same columns as the Excel "data" export, as text.

    361.05  Financial analysis at claim level      -> claims
    31.01   A/R aging                              -> aging
    36.22   Denials                                -> denials
    13.07   Visit counts (all dates together)      -> visits
    13.07   Visit counts by appointment date       -> visits_daily

In AWS the nightly schedule starts one run per report (handler.py, modes "ecw" and "ecw-report"); each leaves its file in
the bucket's inbox/, where the usual refresh reads it. By hand, for a test:

    ECW_EBO_URL=... ECW_BOT_USER=... ECW_BOT_PASSWORD=... python3 aws/pipeline/ecw.py <folder> [report]

The files contain patient information. Nothing from them is printed: only report names, periods and row counts.
"""
import concurrent.futures, datetime, http.cookiejar, json, os, sys, threading, time, urllib.error, urllib.parse, urllib.request

AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
SLOW = 210          # eBO's gateway drops a request after a few minutes: a period that takes longer is asked for in two halves


class EcwError(Exception):
    """Something a person can act on. The message never carries the user name, the password or report content."""


def multi(k, vs): return [(k, v) for v in vs]
def dates(a, b): return [("Filter Date Type", "Custom Date"), ("BeginDate", a), ("EndDate", b), ("X", "0")]
def groups(gs, n, subtotals=None):
    out = [("g%d" % (i + 1), g) for i, g in enumerate(list(gs) + ["None"] * (n - len(gs)))]
    return out + [("sub_total_%d" % (i + 1), "No") for i in range(min(n, 5) if subtotals is None else subtotals)]


VISIT_BASE = multi("locked", ["Locked", "Unlocked"]) + multi("billable", ["Yes", "No"]) + multi("done", ["Done", " "]) + [("enctype", "1")]
BUCKETS = ["0 - 30 Days", "31 - 60 Days", "61 - 90 Days", "91 - 120 Days", "121 - 150 Days", "151 - 180 Days", "> 180 Days", "181 - 210 Days",
           "211 - 240 Days", "241 - 270 Days", "271 - 300 Days", "301 - 330 Days", "331 - 360 Days", "> 360 Days", "Claims Not Submitted"]


# Every visit status eBO offers in 13.04 (Dec 15, 2026). "Block" is the red "do not book" entry on the schedule.
SLOT_STATUSES = ["CANC", "R/S", "N/S", "ANSPH", "ARR", "CANCFEE", "CANCPHONE", "CANCSMS", "CHK", "CONFPHONE", "CONFSMS", "FAILEDMSG", "IV Comp", "IV in Serv",
                 "IV in sess", "IV Locked", "LAB", "N/A", "PAID", "PEN", "PEN_CHKIN", "PEN_PAY", "QR_ARR", "REF", "RSPHONE", "VOICEMSG"]
SLOT_BASE = [("Report Type", "Detail"), ("visittype", "Search By Duration"), ("duration", "30"), ("userule", "1"), ("slotcount", "500"), ("g1", "Provider/Resource")]


def reports(today, start="2021-01-01"):
    """What is asked of eBO. `range`: the period, asked for in pieces; `whole`: one request, with these fixed dates."""
    return {
        "claims": {"id": "iCA3BFA55AF6248F4867C0D816CD4C2B2", "range": (start, today), "params":
                   [("filter_charges", "Service Date"), ("tran_type", "Unassociated")] + groups(["Facility", "Visit Status", "Patient Name", "Payer Name"], 4, 3)
                   + [("facts_type", "Claim Level")] + multi("facts_date", ["Service Date", "Claim Date"])
                   + multi("facts_fin", ["Billed Charge", "Payer Charge", "Self Charge", "Payments", "Payer Payment", "Patient Payment", "Contractual Adjustment",
                                         "Payer Withheld", "Writeoff Adjustment", "Refund", "Change"])
                   + multi("add_columns", ["Current Claim Status", "Claim Status Group", "Visit Type", "Facility", "Facility POS", "Appointment / Servicing Provider",
                                           "Rendering Provider", "Resource Provider", "Claim No", "Claim Voided"])
                   + multi("info_patient", ["Patient Name", "Patient Acct No"])},
        "aging": {"id": "i8714C0325C3D46D89F02C5550818DA0E", "params":
                  [("UseDate", "No"), ("FilterClaimsBy", "Claim Date")] + dates("2000-01-01", today)
                  + [("aging_date", "Claim Date"), ("Collection Status", "All"), ("balance_type", "All Balances"), ("Ins Type", "All")]
                  + groups(["Patient Name", "Payer", "Appointment / Servicing Provider", "Visit Type"], 4, 3) + multi("facts", BUCKETS)},
        "denials": {"id": "i29B521667343490DAFAAC98F2044DF0C", "range": (start, today), "params":
                    [("filter_charges", "Service Date"), ("tran_type", "Unassociated")] + groups(["Month", "Payer Name", "Visit Type", "Patient Name"], 4, 3)
                    + [("facts", "Denial Amount"), ("facts_type", "Summary")] + multi("Code", ["CAS Code", "Remark Code"])
                    + multi("MEP", ["Manual Posting", "ERA Posting"]) + [("IncludeVoidedClaims", "Yes")]},
        "visits": {"id": "i18E382EF36654DE48AA464B53585EC33", "range": (start, today), "params": VISIT_BASE
                   + multi("count", ["Visit Count", "Patient Count", "Office Visits", "Out of Office Visits", "Recurring Visits (Visits requiring follow-up)",
                                     "Locked Visits", "Unlocked Visits", "Marked Done Visits"])
                   + groups(["Facility", "Visit Status", "Visit Type", "Patient Name"], 6)},
        "visits_daily": {"id": "i18E382EF36654DE48AA464B53585EC33", "range": (start, today), "params": VISIT_BASE
                         + multi("count", ["Visit Count", "Recurring Visits (Visits requiring follow-up)", "Locked Visits", "Unlocked Visits", "Marked Done Visits"])
                         + groups(["Appointment Date", "Visit Status", "Visit Type", "Patient Name"], 6)},
        # every payment posted in eCW with its own dates, so money can be counted by the day it was paid and not only by the date of service
        "payments": {"id": "i99DB750D958B4A9DA2BD6C9A70C050D1", "range": (start, today), "params":
                     [("filter_charges", "Service Date"), ("tran_type", "Unassociated")] + groups(["Payer Name", "Visit Type"], 4, 3)},
        # every time a claim was sent to a payer (123.06): the day it was first and last submitted, electronic or on paper
        "submissions": {"id": "i8DFA30A079B8497D806B452CB8D70BEE", "range": (start, today), "params":
                        [("Date Filter", "Submission Date")] + groups(["Facility"], 4, 3) + multi("submissiontype", ["Electronic", "Paper"]) + [("ED Variable", "No")]},
        # who was booked where: one line per day, room or provider, type, status, booked the same day or not, and who created it. No patient.
        "schedule": {"id": "i18E382EF36654DE48AA464B53585EC33", "range": (max(start, "2026-01-01"), today), "params": VISIT_BASE + [("count", "Visit Count")]
                     + groups(["Appointment Date", "Resource Provider", "Visit Type", "Visit Status", "Same Day Visit", "Created By / User"], 6)},
        # half-hour slots per room or provider, asked three ways: every appointment and block ignored (working time), appointments ignored
        # (working time without the blocks), and only cancelled, rescheduled and no-show ignored (what was really left open)
        # eBO answers this one quickly only for short periods: one week per request, the last four weeks and the next two every night
        # (the days already stored stay in the dashboard data). ECW_SLOTS_DAYS loads further back, by hand.
        "slots": {"id": "i9502A35F59134A39AF25434BCCB311B0", "piece_days": 7, "params": SLOT_BASE,
                  "range": (max(start, _day(today, -int(os.environ.get("ECW_SLOTS_DAYS", "28")))), _day(today, 14)),
                  "variants": {"working": multi("ExcludeVisitStatus", SLOT_STATUSES + ["Block"]), "bookable": multi("ExcludeVisitStatus", SLOT_STATUSES),
                               "open": multi("ExcludeVisitStatus", ["CANC", "R/S", "N/S"])}},
    }


def california_today():
    import zoneinfo
    return datetime.datetime.now(zoneinfo.ZoneInfo("America/Los_Angeles")).date().isoformat()


def _day(d, n): return (datetime.date.fromisoformat(d) + datetime.timedelta(days=n)).isoformat()
def _span(a, b): return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days


def pieces(a, b, days):
    out, s = [], a
    while s <= b:
        e = min(_day(s, days - 1), b); out.append((s, e)); s = _day(e, 1)
    return out


class Session:
    def __init__(self, url, user, password):
        if not (url and user and password): raise EcwError("the eBO address, user or password is missing")
        self.base = url.rstrip("/"); self.jar = http.cookiejar.CookieJar(); self.lock = threading.Lock()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        first, _, page = self._call("GET", "/")
        if first >= 400:        # the service itself is not answering: nothing was typed yet, so it is not the password
            down = b"Under Maintenance" in (page or b"")
            raise EcwError(f"eBO is not answering{' (it shows its “under maintenance” page)' if down else ''} (answer {first}), before any sign-in. The user and password were not tried")
        body = {"parameters": [{"name": "CAMNamespace", "value": "eBO"}, {"name": "h_CAM_action", "value": "logonAs"},
                               {"name": "CAMUsername", "value": user}, {"name": "CAMPassword", "value": password}]}
        status, _, _ = self._call("POST", "/v1/login", body)
        if status != 200:       # the answer is not quoted: it can repeat what was typed
            raise EcwError(f"eBO did not accept the sign-in (answer {status}). Check the user and password stored for eCW")

    def _call(self, method, path, body=None, timeout=120):
        """One request. eBO's gateway answers 'under maintenance' (400) at random; the same request a moment later works."""
        for attempt in range(10):
            headers = {"User-Agent": AGENT, "Accept": "application/json, text/plain, */*"}
            with self.lock:
                token = next((c.value for c in self.jar if c.name == "XSRF-TOKEN"), None)
            if token: headers["X-XSRF-TOKEN"] = token
            if body is not None: headers["Content-Type"] = "application/json; charset=UTF-8"
            req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method)
            try:
                with self.opener.open(req, timeout=timeout) as r:
                    return r.status, r.headers.get("Content-Type", ""), r.read()
            except urllib.error.HTTPError as e:
                data = e.read()
                if e.code in (400, 502, 503) and attempt < 9: time.sleep(1 + attempt); continue
                return e.code, e.headers.get("Content-Type", ""), data
            except (TimeoutError, OSError) as e:
                if "timed out" in str(e).lower() or isinstance(e, TimeoutError): return 0, "", b""
                if attempt < 9: time.sleep(1 + attempt); continue
                raise EcwError(f"eBO could not be reached ({type(e).__name__})")
        return 400, "", b""

    def report(self, report_id, params):
        """The report as text (tab separated, first line the column names), or None when eBO took too long."""
        q = urllib.parse.urlencode([("fmt", "CSV"), ("v", "3"), ("async", "OFF")] + [("p_" + k, v) for k, v in params], quote_via=urllib.parse.quote)
        for _ in range(2):
            status, ctype, data = self._call("GET", f"/v1/disp/rds/reportData/report/{report_id}?{q}", timeout=SLOW)
            if status == 200 and "text/plain" in ctype: return data.decode("utf-8-sig")
            if status == 0: return None
        if status in (502, 503, 504): raise EcwError(f"eBO was not available (answer {status}): its report service was busy or down. Nothing is wrong with the report or the user")
        raise EcwError(f"eBO refused the report (answer {status}). Its prompts may have changed, or this user may not be allowed to run it")


def download(session, spec, workers=3, piece_days=92, log=print, name="report"):
    """The whole report as one text, with what was asked. A period is asked for in pieces, a few at a time.
    A report with `variants` is asked once per variant; each line then starts with the variant's name (column "Variant")."""
    t0 = time.time()
    spans = pieces(spec["range"][0], spec["range"][1], spec.get("piece_days", piece_days)) if spec.get("range") else [None]
    variants = spec.get("variants") or {"": []}
    todo = [(v, pc) for v in variants for pc in spans]
    done, header = {}, None
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        while todo:
            batch, todo = todo, []
            asked = {pool.submit(session.report, spec["id"], (dates(*pc) if pc else []) + spec["params"] + variants[v]): (v, pc) for v, pc in batch}
            for f in concurrent.futures.as_completed(asked):
                v, pc = asked[f]; text = f.result()
                if text is None:
                    if not pc or _span(*pc) < 2: raise EcwError(f"eBO took too long to answer for {name}")
                    mid = _day(pc[0], _span(*pc) // 2); todo += [(v, (pc[0], mid)), (v, (_day(mid, 1), pc[1]))]
                    log(f"{name}: {pc[0]}..{pc[1]} was too slow, asking for it in two halves"); continue
                lines = [l for l in text.splitlines() if l]
                if not lines: raise EcwError(f"eBO returned an empty answer for {name}")
                if header is None: header = lines[0]
                if lines[0] != header: raise EcwError(f"the columns of {name} changed between two periods")
                done[(v,) + (pc or ("", ""))] = [v + "\t" + l for l in lines[1:]] if v else lines[1:]
    rows = [l for k in sorted(done) for l in done[k]]
    if spec.get("variants"): header = "Variant\t" + header
    info = {"rows": len(rows), "pieces": len(done), "seconds": round(time.time() - t0), "from": (spec.get("range") or (None, None))[0], "to": (spec.get("range") or (None, None))[1]}
    log(f"{name}: {json.dumps(info)}")
    return header + "\n" + "\n".join(rows) + "\n", info


def file_name(name, info):
    """The period goes in the name: a report by appointment date does not carry it inside."""
    return f"ecw_{name}_{info['from']}..{info['to']}.csv" if info.get("from") else f"ecw_{name}.csv"


def main(argv):
    out = argv[1] if len(argv) > 1 else "out"; only = argv[2] if len(argv) > 2 else None
    today = os.environ.get("ECW_TODAY") or california_today()
    os.makedirs(out, exist_ok=True)
    s = Session(os.environ.get("ECW_EBO_URL", ""), os.environ.get("ECW_BOT_USER", ""), os.environ.get("ECW_BOT_PASSWORD", ""))
    result = {"asOf": today}
    for name, spec in reports(today, os.environ.get("ECW_FROM", "2021-01-01")).items():
        if only and only != name: continue
        text, info = download(s, spec, workers=int(os.environ.get("ECW_WORKERS", "3")), name=name)
        with open(os.path.join(out, name + ".csv"), "w", encoding="utf-8") as f: f.write(text)
        result[name] = info
    with open(os.path.join(out, "result.json"), "w") as f: json.dump(result, f, indent=1)


if __name__ == "__main__":
    try: main(sys.argv)
    except EcwError as e: sys.exit(f"eCW: {e}")
