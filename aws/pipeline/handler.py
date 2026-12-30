"""Turns the report files staff upload into the dashboard's data, and sends the weekly email.

What starts it
  a file lands in  s3://<bucket>/inbox/     -> refresh
  every morning (schedule)                  -> refresh                          {"mode": "refresh"}
  Sunday 6:00 pm (schedule)                 -> refresh, then the weekly email   {"mode": "weekly"}
  every midnight (schedule)                 -> download the eCW reports from eBO {"mode": "ecw"}; each one lands in inbox/

Where things live in the bucket
  inbox/            files just uploaded, waiting to be read
  current/          the latest accepted file of each kind (claims, visits, aging, denials as .xlsx or .csv; tracker.xlsx)
  archive/<kind>/   every file that was accepted, by date
  pending/          files that are recognised but not processed yet (bank statements, QuickBooks)
  rejected/         files that could not be recognised
  site/             what the dashboard serves: index.html, data.js, checks.js ...
  private/          patient-level files for signed-in users only (worklist.xlsx)
  reports/          the weekly emails that were sent
  status.json       when the data was last refreshed and from which files

The files in inbox/, current/, archive/ and private/ contain patient information. data.js and checks.js do not:
the scripts in scripts/ keep only totals.
"""
import csv, datetime, io, json, os, re, shutil, subprocess, sys, time, traceback, urllib.error, urllib.request

import boto3
from botocore.exceptions import ClientError

BUCKET = os.environ["DATA_BUCKET"]
SCRIPTS = os.environ.get("SCRIPTS_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts")
WORK = os.environ.get("WORK_DIR", "/tmp/work")
TZ_NAME = os.environ.get("TZ_NAME", "America/Los_Angeles")
S3 = boto3.client("s3", endpoint_url=os.environ.get("S3_ENDPOINT_URL") or None)    # the override is only used by the local demo
HERE = os.path.dirname(os.path.abspath(__file__))
LOCK = "locks/pipeline"
REPORT_KINDS = ("claims", "aging", "visits", "visits_daily", "denials", "payments", "schedule", "slots", "submissions")     # the eCW reports build_data.py understands, in the order they are read
LABEL = {"claims": "eCW 361.05 claims", "aging": "eCW 31.01 aging", "visits": "eCW 13.07 visit counts", "visits_daily": "eCW 13.07 visit counts by appointment date", "denials": "eCW 36.22 denials",
         "payments": "eCW 361.03 payments", "schedule": "eCW 13.07 appointments by room or provider", "slots": "eCW 13.04 available slots", "submissions": "eCW 123.06 claim submissions",
         "checks": "insurance checks feed", "bank_statement": "bank statement", "quickbooks_pl": "QuickBooks profit and loss",
         "tracker": "the admissions tracker", "quickbooks": "QuickBooks", "bank_report": "the bank's weekly deposit report"}


def local_now():
    try:
        import zoneinfo
        return datetime.datetime.now(zoneinfo.ZoneInfo(TZ_NAME))
    except Exception:
        return datetime.datetime.now(datetime.timezone.utc)


def run(*args, env=None):
    """Runs one of the repository's scripts, the same ones a person runs by hand, so both ways give the same numbers."""
    path = os.pathsep.join(x for x in (HERE, os.environ.get("PYTHONPATH", "")) if x)     # openpyxl is packaged next to this file
    r = subprocess.run([sys.executable, *args], capture_output=True, text=True, cwd=WORK, env={**os.environ, **(env or {}), "PYTHONPATH": path})
    if r.returncode:
        print("SCRIPT FAILED", os.path.basename(args[0]), (r.stderr or r.stdout)[-3000:])      # full detail stays in the log
        last = ((r.stderr or r.stdout).strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"{os.path.basename(args[0])}: {last[:200]}")       # goes to the log, not to the screen
    return r.stdout


def exists(key):
    try:
        S3.head_object(Bucket=BUCKET, Key=key); return True
    except ClientError:
        return False


def fetch(key, path):
    try:
        S3.download_file(BUCKET, key, path); return True
    except ClientError:
        return False


def load_js(path, var):
    with open(path, encoding="utf-8") as f: s = f.read()
    i = s.index(var + " = ") + len(var) + 3
    return json.loads(s[i:s.rindex(";")])


# ---------- one run at a time ----------
def acquire_lock(wait_seconds=540):
    """Several files uploaded together start several runs. Only one works; the others wait and then find nothing left to do."""
    deadline = time.time() + wait_seconds
    while True:
        try:
            S3.put_object(Bucket=BUCKET, Key=LOCK, Body=str(time.time()).encode(), IfNoneMatch="*")
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] not in ("PreconditionFailed", "ConditionalRequestConflict", "412", "409"):
                raise
        try:   # a lock older than 20 minutes belongs to a run that died
            age = time.time() - S3.head_object(Bucket=BUCKET, Key=LOCK)["LastModified"].timestamp()
            if age > 1200:
                S3.delete_object(Bucket=BUCKET, Key=LOCK); continue
        except ClientError:
            continue
        if time.time() > deadline:
            return False
        time.sleep(10)


def release_lock():
    try: S3.delete_object(Bucket=BUCKET, Key=LOCK)
    except ClientError: pass


# ---------- recognising a file by what is inside it, not by its name ----------
def classify(path):
    low = path.lower()
    if low.endswith(".pdf"): return "bank_statement"
    if low.endswith(".json"):
        try:
            with open(path, encoding="utf-8") as f: d = json.load(f)
            return "checks" if isinstance(d, dict) and isinstance(d.get("rows"), list) and d["rows"] else "unknown"
        except Exception:
            return "unknown"
    if low.endswith(".csv"):         # what the nightly download from eBO leaves: tab separated, the column names on the first line
        try:
            with open(path, encoding="utf-8-sig") as f: first = f.readline(); top = first + f.read(3000)
            seen = {c.strip() for c in first.split("\t")}
        except Exception:
            return "unknown"
        if "CR Amount" in top and "BAI" in top: return "bank_report"        # the bank's weekly deposit report (comma separated)
        return _report_kind(seen)
    if low.endswith(".xlsx"):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            if "Patient Info" in wb.sheetnames:       # the admissions tracker keeps its rows on this sheet, behind a summary sheet
                head = {str(c).strip() for c in next(wb["Patient Info"].iter_rows(values_only=True), ()) if c is not None}
                if {"Inquiry Received", "Qualification"} <= head: wb.close(); return "tracker"
            seen, first = set(), []
            for i, row in enumerate(wb.worksheets[0].iter_rows(values_only=True)):
                if i >= 15: break
                vals = [str(c).strip() for c in row if c is not None]
                first.append(vals); seen.update(vals)
            wb.close()
        except Exception:
            return "unknown"
        kind = _report_kind(seen)
        if kind != "unknown": return kind
        if any(v and v[0] in ("Profit and Loss", "Profit & Loss") for v in first[:5]): return "quickbooks_pl"
    return "unknown"


def _report_kind(seen):
    if {"Claim No", "Submission Date", "Submission Type"} <= seen: return "submissions"
    if {"Claim No", "Payer Name", "Billed Charge"} <= seen: return "claims"
    if {"Payment ID", "Payment Posted Date", "Payer Payment"} <= seen: return "payments"
    if {"Claim Amount", "Balance"} <= seen: return "aging"
    if {"Variant", "Provider/Resource", "Slot Duration (Mins)"} <= seen: return "slots"
    if {"Appointment Date", "Resource Provider", "Same Day Visit", "Visit Count"} <= seen: return "schedule"
    if {"Appointment Date", "Visit Count", "Locked Visits"} <= seen: return "visits_daily"
    if {"Visit Count", "Locked Visits"} <= seen: return "visits"
    if "Denial Count" in seen: return "denials"
    return "unknown"


def current(kind, path):
    """Finds the latest accepted file of a kind (an Excel export, or the text file from the nightly download) and copies it to path + its ending."""
    found = [o for o in S3.list_objects_v2(Bucket=BUCKET, Prefix=f"current/{kind}.").get("Contents", []) if o["Key"].rsplit(".", 1)[-1] in ("xlsx", "csv")]
    if not found: return None
    key = max(found, key=lambda o: o["LastModified"])["Key"]; dest = path + "." + key.rsplit(".", 1)[-1]
    S3.download_file(BUCKET, key, dest); return dest


RAW_NAME = {"claims": "eCW_361.05_claims", "aging": "eCW_31.01_aging", "visits": "eCW_13.07_visits", "visits_daily": "eCW_13.07_visits_by_date", "denials": "eCW_36.22_denials",
            "payments": "eCW_361.03_payments", "schedule": "eCW_13.07_appointments_by_resource", "slots": "eCW_13.04_available_slots", "submissions": "eCW_123.06_claim_submissions"}


def publish_raw(changed, messages):
    """The eCW reports exactly as received, for signed-in users only (private/raw/): a report from the nightly download is
    rewritten as a comma-separated file that Excel opens directly; an uploaded Excel export is copied as it is.
    Returns what is available: [{"kind", "label", "file", "received"}]."""
    have = {o["Key"]: o for o in S3.list_objects_v2(Bucket=BUCKET, Prefix="private/raw/").get("Contents", [])}
    out = []
    for kind in REPORT_KINDS:
        found = [o for o in S3.list_objects_v2(Bucket=BUCKET, Prefix=f"current/{kind}.").get("Contents", []) if o["Key"].rsplit(".", 1)[-1] in ("xlsx", "csv")]
        if not found: continue
        src = max(found, key=lambda o: o["LastModified"]); ext = src["Key"].rsplit(".", 1)[-1]; key = f"private/raw/{RAW_NAME[kind]}.{ext}"
        if key not in have or have[key]["LastModified"] < src["LastModified"] or kind in changed:
            try:
                if ext == "csv":
                    text = S3.get_object(Bucket=BUCKET, Key=src["Key"])["Body"].read().decode("utf-8-sig")
                    buf = io.StringIO(); w = csv.writer(buf, lineterminator="\r\n")
                    for line in text.splitlines(): w.writerow(line.split("\t"))
                    S3.put_object(Bucket=BUCKET, Key=key, Body=("\ufeff" + buf.getvalue()).encode("utf-8"), ContentType="text/csv; charset=utf-8", ServerSideEncryption="AES256")
                else:
                    S3.copy_object(Bucket=BUCKET, Key=key, CopySource={"Bucket": BUCKET, "Key": src["Key"]}, ServerSideEncryption="AES256")
                for old in have:      # the same report in the other format is no longer the current one
                    if old != key and old.rsplit(".", 1)[0] == key.rsplit(".", 1)[0]: S3.delete_object(Bucket=BUCKET, Key=old)
            except Exception as e:
                print("RAW NOT PUBLISHED", kind, e); messages.append(f"The {LABEL[kind]} report could not be offered for download ({str(e)[:120]}). The dashboard figures are not affected.")
                continue
        out.append({"kind": kind, "label": LABEL[kind], "file": key, "received": src["LastModified"].astimezone(local_now().tzinfo).strftime("%Y-%m-%d %H:%M")})
    return out


def ecw_download(event, context=None):
    """The nightly download from eBO. "ecw" starts one run per report; "ecw-report" fetches one and leaves it in inbox/,
    where the refresh reads it like a file a person uploaded."""
    import connections, ecw
    cfg = connections.load("ecw")
    if not (cfg.get("url") and cfg.get("user") and cfg.get("password")):
        print("eCW: no user stored yet (aws/ecw_setup.sh); nothing was downloaded"); return {"mode": event["mode"], "skipped": "eCW is not connected"}
    today = local_now().date().isoformat(); specs = ecw.reports(today)
    if event["mode"] == "ecw":
        names = [n for n in specs if not event.get("only") or n in event["only"]]
        client = boto3.client("lambda")
        for n in names:
            client.invoke(FunctionName=context.invoked_function_arn, InvocationType="Event", Payload=json.dumps({"mode": "ecw-report", "report": n}).encode())
        return {"mode": "ecw", "started": names}
    name = event["report"]
    try:
        text, info = ecw.download(ecw.Session(cfg["url"], cfg["user"], cfg["password"]), specs[name], name=name)
        if info["rows"] < int(event.get("minRows", 20)): raise ecw.EcwError(f"the {name} report came back almost empty ({info['rows']} rows)")
    except Exception as e:
        safe = str(e) if isinstance(e, ecw.EcwError) else type(e).__name__
        print("ECW FAILED", name, safe)
        alert("Helixona dashboard: a report could not be downloaded from eCW", f"The nightly download of the {LABEL.get(name, name)} report did not work at {local_now():%Y-%m-%d %H:%M}: {safe}.\n\n"
              "The dashboard keeps showing the last good data. The next download is tomorrow night; a report exported by hand can be uploaded meanwhile.")
        raise
    key = f"inbox/{local_now():%Y%m%dT%H%M%S}_{ecw.file_name(name, info)}"
    S3.put_object(Bucket=BUCKET, Key=key, Body=text.encode("utf-8"), ContentType="text/plain; charset=utf-8", ServerSideEncryption="AES256", Metadata={"uploaded-by": "nightly download from eCW"})
    out = {"mode": "ecw-report", "report": name, **info}; print(json.dumps(out)); return out


def checks_feed(messages):
    """Optional: read the insurance-checks feed straight from its server. A refusal is reported, never worked around."""
    url = os.environ.get("CHECKS_FEED_URL", "").strip()
    if not url: return None
    path = os.path.join(WORK, "in", "checks_feed.json")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=60) as r, open(path, "wb") as f:
            f.write(r.read())
    except urllib.error.HTTPError as e:
        messages.append(f"The checks server answered {e.code}; the checks on the dashboard were not refreshed."); return None
    except Exception as e:
        messages.append(f"The checks server could not be reached ({type(e).__name__}); the checks on the dashboard were not refreshed."); return None
    if classify(path) != "checks":
        messages.append("The checks server did not return the expected data; the checks on the dashboard were not refreshed."); return None
    return path


def refresh(event):
    shutil.rmtree(WORK, ignore_errors=True); os.makedirs(os.path.join(WORK, "in"))
    now = local_now(); today = now.date().isoformat(); messages = []
    try: previous = json.loads(S3.get_object(Bucket=BUCKET, Key="status.json")["Body"].read())
    except ClientError: previous = {}
    sources = previous.get("sources", {})
    have_data = fetch("site/data.js", os.path.join(WORK, "data.js"))
    have_checks = fetch("site/checks.js", os.path.join(WORK, "checks.js"))
    changed = set()

    data_js = os.path.join(WORK, "data.js"); checks_js = os.path.join(WORK, "checks.js"); inquiries_js = os.path.join(WORK, "inquiries.js")
    have_inquiries = fetch("site/inquiries.js", inquiries_js)
    finance_js = os.path.join(WORK, "finance.js"); fetch("site/finance.js", finance_js)
    checks_todo = os.path.join(WORK, "checks_to_enter.csv")      # one line per check that needs work: private, it carries check numbers

    def bank_merge(paths):
        """Adds weekly bank reports to the bank figures in data.js (scripts/build_bank.py keeps the days they do not cover)."""
        out = os.path.join(WORK, "bank.json")
        run(os.path.join(SCRIPTS, "build_bank.py"), *paths, "--merge", data_js, "--out", out)
        build(data_js, "window.BILLING_DATA", os.path.join(SCRIPTS, "build_data.py"), "--bank", out)

    def build(js, var, *args):
        """Runs a build script over js. If the script fails or writes something unreadable, js is put back as it was."""
        keep = js + ".keep"
        if os.path.exists(js): shutil.copy(js, keep)
        try:
            said = run(*args, "--out", js); load_js(js, var)
            for line in (said or "").splitlines():
                if line.startswith("NOTE "): print(line[:600])        # what a script wants kept in the log: counts and totals, never a name
        except Exception:
            if os.path.exists(keep): shutil.copy(keep, js)
            elif os.path.exists(js): os.remove(js)
            raise

    for _ in range(3):      # a second look catches files that finished uploading while the first batch was being read
        listing = S3.list_objects_v2(Bucket=BUCKET, Prefix="inbox/").get("Contents", [])
        items = sorted((o for o in listing if not o["Key"].endswith("/")), key=lambda o: o["LastModified"])
        if not items: break
        batch, newest, failed, bank_files = [], {}, set(), []
        for o in items:
            name = os.path.basename(o["Key"]); path = os.path.join(WORK, "in", name)
            S3.download_file(BUCKET, o["Key"], path)
            kind = classify(path)
            try: by = S3.head_object(Bucket=BUCKET, Key=o["Key"]).get("Metadata", {}).get("uploaded-by", "")
            except ClientError: by = ""
            info = {"file": re.sub(r"^\d{8}T\d{6}_", "", name), "received": o["LastModified"].astimezone(now.tzinfo).strftime("%Y-%m-%d %H:%M"), "by": by}
            batch.append((o["Key"], name, kind, info))
            if kind in REPORT_KINDS or kind in ("checks", "tracker"): newest[kind] = (path, info)     # the latest file of each kind wins
            if kind == "bank_report": bank_files.append((path, info))                                   # every weekly bank report counts, not only the last

        for k in REPORT_KINDS:      # the claim report first: the other three are added on top of it
            if k not in newest: continue
            path, info = newest[k]
            if k != "claims" and not have_data:
                failed.add(k); messages.append(f"{info['file']}: upload the claim report (361.05) first, then this file again."); continue
            script = os.path.join(SCRIPTS, "build_data.py")
            args = [script, path] if k == "claims" else [script, "--" + k.replace("_", "-"), path, "--reports-as-of", info["received"][:10]]
            if k == "claims":      # whether each note is locked comes from eCW's own flag in the visit report, not from the visit status
                lock = newest["visits_daily"][0] if "visits_daily" in newest else current("visits_daily", os.path.join(WORK, "lock"))
                if lock: args += ["--lock-from", lock]
            span = re.search(r"_(\d{4}-\d\d-\d\d\.\.\d{4}-\d\d-\d\d)\.csv$", name) if k == "visits_daily" else None
            if span: args += ["--visits-daily-span", span.group(1)]      # the nightly download carries its period in the name
            if k == "submissions":      # which claims are insurance claims with a charge comes from the claim report
                cl = newest["claims"][0] if "claims" in newest else current("claims", os.path.join(WORK, "subpay"))
                if cl: args += ["--pay-from", cl]
            if k == "visits_daily":      # cash or insurance for each appointment comes from the claims
                cl = newest["claims"][0] if "claims" in newest else current("claims", os.path.join(WORK, "pay"))
                if cl: args += ["--pay-from", cl]
            try:
                build(data_js, "window.BILLING_DATA", *args)
            except Exception as e:
                print("NOT READ", k, e)
                failed.add(k); messages.append(f"{info['file']}: recognised as {LABEL[k]} but it could not be read. The dashboard keeps the previous figures. Export the report from eCW again and upload it.")
                continue
            have_data = True; changed.update(("data", k)); sources[k] = info
            if k == "visits_daily" and "claims" not in newest:      # new locks: the claims already loaded are read again against them
                cl = current("claims", os.path.join(WORK, "relock"))
                try:
                    if cl: build(data_js, "window.BILLING_DATA", script, cl, "--lock-from", path)
                except Exception as e: print("LOCKS NOT APPLIED", e)
            S3.upload_file(path, BUCKET, f"current/{k}.{path.rsplit('.', 1)[-1].lower()}", ExtraArgs={"ServerSideEncryption": "AES256"})
        if "checks" in newest:
            path, info = newest["checks"]
            try:
                build(checks_js, "window.CHECKS_DATA", os.path.join(SCRIPTS, "build_checks.py"), path, "--detail", checks_todo)
                have_checks = True; changed.add("checks"); sources["checks"] = info
            except Exception as e:
                print("NOT READ checks", e)
                failed.add("checks"); messages.append(f"{info['file']}: recognised as the {LABEL['checks']} but it could not be read. The checks on the dashboard were not changed.")

        if "tracker" in newest:
            path, info = newest["tracker"]
            try:
                build(inquiries_js, "window.INQUIRIES_DATA", os.path.join(SCRIPTS, "build_tracker.py"), path, "--as-of", info["received"][:10])
                changed.add("tracker"); sources["tracker"] = info
                S3.upload_file(path, BUCKET, "current/tracker.xlsx", ExtraArgs={"ServerSideEncryption": "AES256"})
            except Exception as e:
                print("NOT READ tracker", e)
                failed.add("tracker"); messages.append(f"{info['file']}: recognised as {LABEL['tracker']} but it could not be read. The Marketing tab keeps the previous figures.")

        if bank_files:      # the bank's weekly deposit report: its days are added to the bank figures, the earlier weeks stay
            try:
                if not have_data: raise RuntimeError("no claim report yet")
                bank_merge([p for p, _ in bank_files]); changed.update(("data", "bank")); sources["bank_report"] = bank_files[-1][1]
            except Exception as e:
                print("NOT READ bank_report", repr(e)[:300]); failed.add("bank_report")
                messages.append(f"{bank_files[-1][1]['file']}: recognised as {LABEL['bank_report']} but it could not be read. The bank figures were not changed.")

        for key, name, kind, info in batch:     # every file leaves the inbox, whatever happened to it
            if kind in failed:
                dest = f"rejected/{name}"
            elif kind in REPORT_KINDS or kind in ("checks", "tracker", "bank_report"):
                dest = f"archive/{kind}/{name}"
            elif kind in ("bank_statement", "quickbooks_pl"):
                dest = f"pending/{kind}/{name}"; sources[kind] = {**info, "note": "received, not read automatically yet"}
                messages.append(f"{info['file']}: recognised as a {LABEL[kind]}. It is stored, but this kind of file is not read automatically yet.")
            else:
                dest = f"rejected/{name}"
                messages.append(f"{info['file']}: not recognised as one of the reports the dashboard uses. Nothing was changed.")
            S3.copy_object(Bucket=BUCKET, Key=dest, CopySource={"Bucket": BUCKET, "Key": key}, ServerSideEncryption="AES256", MetadataDirective="COPY")
            S3.delete_object(Bucket=BUCKET, Key=key)

    if "Records" not in event:        # scheduled run: also try the checks server, if one is configured
        feed = checks_feed(messages)
        if feed:
            try:
                build(checks_js, "window.CHECKS_DATA", os.path.join(SCRIPTS, "build_checks.py"), feed, "--detail", checks_todo)
                have_checks = True; changed.add("checks"); sources["checks"] = {"file": "checks server", "received": now.strftime("%Y-%m-%d %H:%M"), "by": "schedule"}
            except Exception as e:
                print("NOT READ checks feed", e)
                messages.append("The data from the checks server could not be read; the checks on the dashboard were not refreshed.")

    if "Records" not in event:        # scheduled run, or "bring the data now": read what the dashboard is connected to
        stamp = {"received": now.strftime("%Y-%m-%d %H:%M"), "by": "connection"}
        try:
            import pulls, connections
        except ImportError:                 # an older package without the connections: nothing to fetch
            pulls = None
        if pulls:
            try:
                got = pulls.quickbooks(WORK, now.date())
                if got:
                    build(finance_js, "window.FINANCE_DATA", os.path.join(SCRIPTS, "build_finance.py"), "--pl", got["pl"], "--balance", got["balance"], "--aging", got["aging"], "--as-of", today,
                          *(["--deposits", got["deposits"]] if got.get("deposits") else []))
                    S3.upload_file(finance_js, BUCKET, "site/finance.js", ExtraArgs={"ContentType": "application/javascript; charset=utf-8", "CacheControl": "no-store", "ServerSideEncryption": "AES256"})
                    for k in ("pl", "balance"):         # the A/R report lists customers by name and is not kept
                        S3.upload_file(got[k], BUCKET, f"current/quickbooks/{os.path.basename(got[k])}", ExtraArgs={"ServerSideEncryption": "AES256"})
                    changed.add("quickbooks"); sources["quickbooks"] = {"file": "Profit and Loss, Balance Sheet, A/R aging", **stamp}
            except connections.ConnectError as e:
                pulls._note_problem("quickbooks", str(e)); messages.append(f"QuickBooks: {e}. The Finance tab keeps the previous figures; see the Connections page.")
            except Exception as e:
                print("QUICKBOOKS FAILED", repr(e)[:300]); messages.append("QuickBooks: the reports could not be read this time. The Finance tab keeps the previous figures.")
            try:        # the bank's weekly deposit report, e-mailed every Sunday to the person who connected Microsoft 365
                got = pulls.deposit_reports(WORK, now.date()) if have_data else None
                if got:
                    before = (load_js(data_js, "window.BILLING_DATA").get("bank") or {})
                    bank_merge(got); after = (load_js(data_js, "window.BILLING_DATA").get("bank") or {})
                    if (after.get("reportThrough"), after.get("lastDate"), len(after.get("cells") or [])) != (before.get("reportThrough"), before.get("lastDate"), len(before.get("cells") or [])):
                        changed.update(("data", "bank")); sources["bank_report"] = {"file": "weekly deposit report from the inbox", **stamp}
                        for p in got: S3.upload_file(p, BUCKET, f"archive/bank_report/{now:%Y%m%dT%H%M%S}_{os.path.basename(p)}", ExtraArgs={"ServerSideEncryption": "AES256"})
            except connections.ConnectError as e:
                pulls._note_problem("microsoft", str(e)); messages.append(f"Bank deposit report: {e}. The bank figures keep the previous days; see the Connections page.")
            except Exception as e:
                print("BANK MAIL FAILED", repr(e)[:300]); messages.append("Bank deposit report: it could not be read from the inbox this time. The bank figures keep the previous days.")
            try:
                path = pulls.tracker(WORK)
                if path:
                    if classify(path) != "tracker": raise connections.ConnectError("the linked file is not the admissions tracker")
                    build(inquiries_js, "window.INQUIRIES_DATA", os.path.join(SCRIPTS, "build_tracker.py"), path, "--as-of", today)
                    S3.upload_file(inquiries_js, BUCKET, "site/inquiries.js", ExtraArgs={"ContentType": "application/javascript; charset=utf-8", "CacheControl": "no-store", "ServerSideEncryption": "AES256"})
                    S3.upload_file(path, BUCKET, "current/tracker.xlsx", ExtraArgs={"ServerSideEncryption": "AES256"})
                    changed.add("tracker"); have_inquiries = True; sources["tracker"] = {"file": "tracker in SharePoint", **stamp}
            except connections.ConnectError as e:
                pulls._note_problem("microsoft", str(e)); messages.append(f"Admissions tracker: {e}. The Marketing tab keeps the previous figures; see the Connections page.")
            except Exception as e:
                print("TRACKER PULL FAILED", repr(e)[:300]); messages.append("Admissions tracker: it could not be read from SharePoint this time. The Marketing tab keeps the previous figures.")

    js = {"ContentType": "application/javascript; charset=utf-8", "CacheControl": "no-store", "ServerSideEncryption": "AES256"}
    if "data" in changed: S3.upload_file(data_js, BUCKET, "site/data.js", ExtraArgs=js)
    if "checks" in changed: S3.upload_file(checks_js, BUCKET, "site/checks.js", ExtraArgs=js)
    if "checks" in changed and os.path.exists(checks_todo):
        S3.upload_file(checks_todo, BUCKET, "private/checks_to_enter.csv", ExtraArgs={"ServerSideEncryption": "AES256", "ContentType": "text/csv; charset=utf-8"})
    if "tracker" in changed: S3.upload_file(inquiries_js, BUCKET, "site/inquiries.js", ExtraArgs=js)       # (again, harmlessly, when it came from SharePoint)

    if changed & {"claims", "visits", "submissions"}:      # the patient-level worklist, for signed-in users only
        # The visit sheets need one row per visit (Encounter ID): only the Excel export has that, so they follow the last one uploaded.
        claims = current("claims", os.path.join(WORK, "claims")); visits = os.path.join(WORK, "visits.xlsx")
        if not fetch("current/visits.xlsx", visits): visits = None
        if claims:
            try:
                args = [os.path.join(SCRIPTS, "build_worklist.py"), claims, "--out", os.path.join(WORK, "worklist.xlsx")]
                if visits: args += ["--visits", visits]
                log = os.path.join(WORK, "claim_status.json"); fetch("private/claim_status.json", log)      # the day each claim took its status, kept from night to night
                summary = os.path.join(WORK, "claims_summary.json")
                lines = os.path.join(WORK, "claims_open.js")
                args += ["--status-log", log, "--summary", summary, "--claims-json", lines]
                lock = current("visits_daily", os.path.join(WORK, "wl_lock"))
                if lock: args += ["--lock-from", lock]
                sent = current("submissions", os.path.join(WORK, "wl_sent"))
                if sent: args += ["--submissions", sent]
                run(*args)
                S3.upload_file(os.path.join(WORK, "worklist.xlsx"), BUCKET, "private/worklist.xlsx", ExtraArgs={"ServerSideEncryption": "AES256"})
                if os.path.exists(log): S3.upload_file(log, BUCKET, "private/claim_status.json", ExtraArgs={"ServerSideEncryption": "AES256", "ContentType": "application/json"})
                if os.path.exists(lines): S3.upload_file(lines, BUCKET, "private/claims_open.js", ExtraArgs={"ServerSideEncryption": "AES256", "ContentType": "application/javascript; charset=utf-8", "CacheControl": "no-store"})
                if os.path.exists(summary): S3.upload_file(summary, BUCKET, "reports/claims_summary.json", ExtraArgs={"ServerSideEncryption": "AES256", "ContentType": "application/json"})
            except Exception as e:
                messages.append(f"The worklist workbook could not be rebuilt ({str(e)[:160]}). The dashboard figures are not affected.")

    raw = publish_raw(changed, messages)

    dates = {}
    if have_data:
        D = load_js(data_js, "window.BILLING_DATA")
        dates = {"claims": D.get("asOf"), "aging": (D.get("aging") or {}).get("asOf"), "visits": (D.get("visits") or {}).get("asOf"),
                 "denials": (D.get("denials") or {}).get("asOf"), "bank": (D.get("bank") or {}).get("lastDate")}
    if have_inquiries or "tracker" in changed:
        dates["tracker"] = (load_js(inquiries_js, "window.INQUIRIES_DATA") or {}).get("asOf")
    try: dates["quickbooks"] = (load_js(finance_js, "window.FINANCE_DATA") or {}).get("asOf")
    except (OSError, ValueError): pass
    if have_checks:
        dates["checks"] = (load_js(checks_js, "window.CHECKS_DATA").get("reconciledAt") or "")[:10]
    status = {"refreshedAt": now.strftime("%Y-%m-%d %H:%M"), "timezone": TZ_NAME, "changed": sorted(changed), "dataThrough": dates,
              "sources": sources, "messages": messages[-20:], "worklist": exists("private/worklist.xlsx"), "checksToEnter": exists("private/checks_to_enter.csv"), "raw": raw}
    if changed or messages or not previous:     # a quiet scheduled run leaves the last status as it is
        S3.put_object(Bucket=BUCKET, Key="status.json", Body=json.dumps(status, indent=1).encode(), ContentType="application/json", CacheControl="no-store", ServerSideEncryption="AES256")
    return {"changed": sorted(changed), "messages": messages, "dataThrough": dates, "haveData": have_data}


def report_week(today):
    """Monday of the week the report is about: this week on a Sunday, otherwise the last full week."""
    return today - datetime.timedelta(days=today.weekday() + (0 if today.weekday() == 6 else 7))


def weekly(event):
    """The weekly email, sent on Sunday evening for the Monday-to-Sunday week that ends that day (on any other
    day: for the last full week). Sent once per week, even if the schedule fires twice."""
    monday = event.get("week") or report_week(local_now().date()).isoformat()
    marker = f"reports/weekly_{monday}.sent"
    if exists(marker) and not event.get("force"):
        return {"week": monday, "sent": False, "reason": "already sent"}
    if not os.path.exists(os.path.join(WORK, "data.js")):
        raise RuntimeError("There is no data.js to report from.")
    # The bank's weekly deposit report arrives on Sunday evening (uploaded on the upload page, or picked up from the connected
    # inbox). The e-mail waits for it: the schedule tries again later that evening, and the Monday morning run ("last") sends
    # whatever there is.
    if not event.get("force") and not event.get("last") and not event.get("dryRun"):
        saturday = (datetime.date.fromisoformat(monday) + datetime.timedelta(days=5)).isoformat()
        through = (load_js(os.path.join(WORK, "data.js"), "window.BILLING_DATA").get("bank") or {}).get("reportThrough") or ""
        if through < saturday:
            return {"week": monday, "sent": False, "reason": f"waiting for the bank's weekly deposit report (bank figures reach {through or 'no report yet'})"}
    md = os.path.join(WORK, f"weekly_{monday}.md")
    env = {k: os.environ[k] for k in ("HELIXONA_REPORT_TO", "HELIXONA_DASHBOARD_URL") if os.environ.get(k)}
    run(os.path.join(SCRIPTS, "weekly_report.py"), "--week", monday, "--data-dir", WORK, "--out", md, env=env)
    html = run(os.path.join(SCRIPTS, "report_to_html.py"), md)
    lines = html.split("\n"); to, subject, i = [], None, 0
    while i < len(lines) and re.match(r"^(To|Subject):", lines[i]):
        k, v = lines[i].split(":", 1)
        if k == "To": to = [x.strip() for x in v.split(",") if x.strip()]
        else: subject = v.strip()
        i += 1
    body = "\n".join(lines[i:]).strip()
    if not to or not subject: raise RuntimeError("The report has no recipients or no subject.")
    out = {"week": monday, "to": to, "subject": subject}
    if event.get("dryRun"):
        out.update(sent=False, reason="dry run")
    else:
        ses = boto3.client("sesv2", region_name=os.environ.get("SES_REGION") or None)
        r = ses.send_email(FromEmailAddress=os.environ["SES_FROM"], Destination={"ToAddresses": to},
                           Content={"Simple": {"Subject": {"Data": subject}, "Body": {"Html": {"Data": body}}}})
        out.update(sent=True, messageId=r["MessageId"])
        S3.put_object(Bucket=BUCKET, Key=marker, Body=json.dumps(out).encode(), ServerSideEncryption="AES256")
    S3.upload_file(md, BUCKET, f"reports/weekly_{monday}.md", ExtraArgs={"ContentType": "text/plain; charset=utf-8", "ServerSideEncryption": "AES256"})
    S3.put_object(Bucket=BUCKET, Key=f"reports/weekly_{monday}.html", Body=body.encode("utf-8"), ContentType="text/html; charset=utf-8", ServerSideEncryption="AES256")
    return out


def reminder_mail(summary, url=""):
    """Subject and HTML of the reminder for the billing team: counts and balances by claim status, never a patient or a claim
    number (the claim-by-claim list stays in the worklist, behind sign-in). None when the team has nothing to work."""
    money = lambda v: f"${v:,.0f}"; esc = lambda t: str(t).replace("&", "&amp;").replace("<", "&lt;")
    team = [o for o in summary.get("statuses", []) if o["who"] == "Billing team" and o["claims"]]
    if not team: return None
    n = sum(o["claims"] for o in team); bal = sum(o["balance"] for o in team); stuck = sum(o["over14"] for o in team)
    since = datetime.date.fromisoformat(summary["statusDatesSince"])
    cell = 'style="padding:6px 12px;border-bottom:1px solid #e7e2d8;text-align:right"'; left = cell.replace("text-align:right", "text-align:left")
    rows = "".join(f"<tr><td {left}>{esc(o['code'])} · {esc(o['name'])}</td><td {cell}>{o['claims']:,}</td><td {cell}>{money(o['balance'])}</td>"
                   f"<td {cell}>{o['over14']:,}</td><td {cell}>{o['over30']:,}</td><td {cell}>{o['over90service']:,}</td></tr>" for o in team)
    others = [o for o in summary.get("statuses", []) if o["who"] == "Payer" and o["over30"]]
    wait = (f"<p>Waiting on the payer for more than 30 days in the same status: {sum(o['over30'] for o in others):,} claims "
            f"({', '.join(esc(o['name']) for o in others[:6])}). Worth a follow-up call.</p>") if others else ""
    base = esc(url.rstrip('/'))
    link = (f'<p><strong>The claims themselves</strong> (patient, date of service, eCW claim number, insurance, billed charges, balance) are not in this e-mail, '
            f'because e-mail is not a safe place for patient information. They are one click away, behind your sign-in:</p>'
            f'<p><a href="{base}/claims#respClaims">See the claims, filter them and export them</a><br>'
            f'<a href="{base}/private/worklist.xlsx">Download the Excel workbook</a> (sheet “Billing team to act”)</p>') if url else ""
    html = (f"<div style=\"font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#1a1a1a\"><p>Claims waiting for the billing team, from the eCW report of {datetime.date.fromisoformat(summary['asOf']):%b %d, %Y}.</p>"
            f"<p><strong>{n:,} claims</strong> with <strong>{money(bal)}</strong> still due are in a status that is the billing team’s to work (denied, rejected, underpaid or timed out)."
            + (f" <strong>{stuck:,}</strong> of them have not changed status in more than 14 days." if stuck else "") + "</p>"
            f"<table style=\"border-collapse:collapse;font-size:13px\"><tr><th {left}>Claim status</th><th {cell}>Claims</th><th {cell}>Balance due</th><th {cell}>Same status over 14 days</th>"
            f"<th {cell}>Same status over 30 days</th><th {cell}>Over 90 days since service</th></tr>{rows}</table>"
            f"<p style=\"color:#6b6b6b;font-size:12px\">Status changes are recorded since {since:%b %d, %Y}: a claim that was already in its status that day is not counted in the “same status” columns yet.</p>"
            f"{wait}{link}<p style=\"color:#6b6b6b;font-size:12px\">This message carries totals only. It is sent automatically every morning.</p></div>")
    return f"Helixona claims to work: {n:,} claims, {money(bal)} with the billing team", html


def claims_reminder(event):
    """The morning reminder to the billing team. Once per day, even if the schedule fires twice."""
    to = [x.strip() for x in os.environ.get("CLAIMS_REMINDER_TO", "").split(",") if x.strip()]
    today = local_now().date().isoformat(); marker = f"reports/claims_reminder_{today}.sent"
    if not to or not os.environ.get("SES_FROM"): return {"mode": "claims-reminder", "sent": False, "reason": "no recipient set"}
    if exists(marker) and not event.get("force"): return {"mode": "claims-reminder", "sent": False, "reason": "already sent today"}
    os.makedirs(WORK, exist_ok=True); path = os.path.join(WORK, "claims_summary_mail.json")
    if not fetch("reports/claims_summary.json", path): return {"mode": "claims-reminder", "sent": False, "reason": "no claim summary yet"}
    with open(path, encoding="utf-8") as f: mail = reminder_mail(json.load(f), os.environ.get("HELIXONA_DASHBOARD_URL", ""))
    if not mail: return {"mode": "claims-reminder", "sent": False, "reason": "nothing for the billing team to work"}
    out = {"mode": "claims-reminder", "recipients": len(to), "subject": mail[0]}
    if event.get("dryRun"): out.update(sent=False, reason="dry run")
    else:
        r = boto3.client("sesv2", region_name=os.environ.get("SES_REGION") or None).send_email(FromEmailAddress=os.environ["SES_FROM"], Destination={"ToAddresses": to},
                Content={"Simple": {"Subject": {"Data": mail[0]}, "Body": {"Html": {"Data": mail[1]}}}})
        out.update(sent=True, messageId=r["MessageId"])
        S3.put_object(Bucket=BUCKET, Key=marker, Body=json.dumps(out).encode(), ServerSideEncryption="AES256")
    print(json.dumps(out)); return out


def alert(subject, text):
    to = [x.strip() for x in os.environ.get("ALERT_TO", "").split(",") if x.strip()]
    if not to or not os.environ.get("SES_FROM"): return
    try:
        boto3.client("sesv2", region_name=os.environ.get("SES_REGION") or None).send_email(
            FromEmailAddress=os.environ["SES_FROM"], Destination={"ToAddresses": to},
            Content={"Simple": {"Subject": {"Data": subject}, "Body": {"Text": {"Data": text}}}})
    except Exception as e:
        print("ALERT NOT SENT", repr(e))


def handler(event, context=None):
    event = event or {}
    mode = event.get("mode") or "refresh"
    if mode in ("ecw", "ecw-report"):       # the download takes minutes and changes nothing by itself: it does not hold the lock
        return ecw_download(event, context)
    if mode == "claims-reminder":       # reads the summary the last refresh left; it changes nothing
        return claims_reminder(event)
    if not acquire_lock(int(os.environ.get("LOCK_WAIT_SECONDS", "540"))):
        if mode == "weekly":        # a skipped refresh is harmless; a skipped weekly e-mail is not, so somebody is told
            alert("Helixona dashboard: the weekly e-mail was not sent", "Another refresh was still running when the weekly e-mail was due, so it was not sent. "
                  "Start it by hand from the Lambda console (function ending in -pipeline) with the test event {\"mode\": \"weekly\"}.")
            raise RuntimeError("The weekly e-mail was not sent: another run held the lock.")
        return {"mode": mode, "skipped": "another run is still working"}
    try:
        out = {"mode": mode, "refresh": refresh(event)}
        if mode == "weekly":
            out["weekly"] = weekly(event)
        print(json.dumps(out))
        return out
    except Exception as e:
        print("ERROR", traceback.format_exc())
        alert("Helixona dashboard: the data refresh failed", f"The job that refreshes the dashboard ({mode}) stopped with an error ({type(e).__name__}) at {local_now():%Y-%m-%d %H:%M}.\n\n"
              "The dashboard keeps showing the last good data. The detail is in the function's log in CloudWatch; it is not included here because it can quote the uploaded files.")
        raise
    finally:
        release_lock()
