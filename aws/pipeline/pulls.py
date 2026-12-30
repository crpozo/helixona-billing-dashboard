"""What the refresh job fetches by itself from the services the dashboard is connected to (see connections.py).

    QuickBooks Online  ->  three reports as JSON  ->  scripts/build_finance.py  ->  finance.js
    Microsoft 365      ->  the admissions tracker workbook  ->  scripts/build_tracker.py  ->  inquiries.js
    Microsoft 365      ->  the bank's weekly deposit report, e-mailed every Sunday  ->  scripts/build_bank.py  ->  data.js

Nothing is fetched for a service nobody has connected. A refused or expired permission is reported in plain words
on the upload page and the Connections page; it never stops the rest of the refresh.
"""
import base64, datetime, json, os, re, urllib.parse

import connections as C

QBO = os.environ.get("QUICKBOOKS_API", "https://quickbooks.api.intuit.com")
GRAPH = os.environ.get("GRAPH_API", "https://graph.microsoft.com/v1.0")


def _note_problem(provider, message):
    cfg = C.load(provider)
    if cfg.get("lastError") != message:
        cfg["lastError"] = message; C.save(provider, cfg)


def _clear_problem(provider, cfg):
    if cfg.get("lastError"):
        cfg = C.load(provider); cfg.pop("lastError", None); C.save(provider, cfg)


def quickbooks(work, today):
    """Returns {"pl": path, "balance": path, "aging": path} or None when QuickBooks is not connected."""
    token, cfg = C.access_token("quickbooks")
    if not token: return None
    realm = cfg.get("realmId")
    if not realm: raise C.ConnectError("QuickBooks is connected but no company was chosen; connect it again")
    start = datetime.date(today.year - 1, 1, 1).isoformat(); end = today.isoformat()
    wanted = {"pl": ("ProfitAndLoss", {"start_date": start, "end_date": end, "accounting_method": "Cash", "summarize_column_by": "Month"}),
              "balance": ("BalanceSheet", {"start_date": start, "end_date": end, "accounting_method": "Cash", "summarize_column_by": "Month"}),
              "aging": ("AgedReceivables", {"report_date": end})}
    out = {}
    for key, (name, params) in wanted.items():
        url = f"{QBO}/v3/company/{urllib.parse.quote(str(realm))}/reports/{name}?" + urllib.parse.urlencode({**params, "minorversion": "75"})
        status, heads, body = C.http("GET", url, {"Authorization": "Bearer " + token}, timeout=60)
        tid = next((v for k, v in (heads or {}).items() if k.lower() == "intuit_tid"), "")      # Intuit's own id for the request: what their support asks for
        print(json.dumps({"quickbooks": name, "status": status, "intuit_tid": tid}))
        if status != 200: raise C.ConnectError(f"QuickBooks refused the {name} report ({status})")
        path = os.path.join(work, "in", f"quickbooks_{name}.json")
        with open(path, "wb") as f: f.write(body)
        json.loads(body)                                    # an answer that is not a report stops here
        out[key] = path
    try:        # the deposits one by one, for the totals by kind and by insurer; without them the Finance tab keeps what it had
        out["deposits"] = _deposits(work, token, realm, today)
    except Exception as e:
        print("QUICKBOOKS DEPOSITS NOT READ", type(e).__name__, str(e)[:200])
    _clear_problem("quickbooks", cfg)
    return out


def _deposits(work, token, realm, today):
    """Every deposit of the year with its lines (the Deposit records) and whether each one is reconciled, cleared or neither
    (the Transaction List report). Saved for scripts/build_finance.py; only counts and field names are logged."""
    auth = {"Authorization": "Bearer " + token}; base = f"{QBO}/v3/company/{urllib.parse.quote(str(realm))}"
    start = datetime.date(today.year if today.month > 1 else today.year - 1, 1, 1).isoformat()
    deps, pos = [], 1
    while True:
        sql = f"SELECT * FROM Deposit WHERE TxnDate >= '{start}' ORDERBY TxnDate STARTPOSITION {pos} MAXRESULTS 1000"
        status, heads, body = C.http("GET", f"{base}/query?" + urllib.parse.urlencode({"query": sql, "minorversion": "75"}), auth, timeout=60)
        if status != 200: raise C.ConnectError(f"QuickBooks refused the list of deposits ({status})")
        page = (json.loads(body).get("QueryResponse") or {}).get("Deposit") or []
        deps += page; pos += len(page)
        if len(page) < 1000 or pos > 20000: break
    cols = "tx_date,txn_type,doc_num,name,memo,account_name,is_cleared,subt_nat_amount"
    q = {"start_date": start, "end_date": today.isoformat(), "transaction_type": "Deposit", "minorversion": "75"}
    status, heads, body = C.http("GET", f"{base}/reports/TransactionList?" + urllib.parse.urlencode({**q, "columns": cols}), auth, timeout=60)
    if status != 200:       # the report as QuickBooks gives it by default, to see which columns it has
        print(json.dumps({"quickbooks": "TransactionList", "status": status, "note": "asked again without choosing columns"}))
        status, heads, body = C.http("GET", f"{base}/reports/TransactionList?" + urllib.parse.urlencode(q), auth, timeout=60)
    tx = json.loads(body) if status == 200 else None
    keys = lambda d: sorted(d.keys()) if isinstance(d, dict) else []
    line = next((l for d in deps for l in (d.get("Line") or [])), {})
    print(json.dumps({"quickbooks": "Deposit", "status": 200, "deposits": len(deps), "fields": keys(deps[0] if deps else {}), "lineFields": keys(line),
                      "lineDetailFields": keys(line.get("DepositLineDetail")), "entityFields": keys((line.get("DepositLineDetail") or {}).get("Entity")),
                      "transactionList": status, "transactionListColumns": [[m.get("Value") for m in c.get("MetaData", []) if m.get("Name") == "ColKey"] or [c.get("ColTitle")] for c in ((tx or {}).get("Columns") or {}).get("Column", [])]}))
    path = os.path.join(work, "in", "quickbooks_deposits.json")
    with open(path, "w", encoding="utf-8") as f: json.dump({"deposits": deps, "transactions": tx, "from": start, "to": today.isoformat()}, f)
    return path


def _share_id(url):
    return "u!" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def _download(url, token):
    """Asks Microsoft for the file. Its answer is a one-time download address, fetched without the key."""
    status, headers, body = C.http("GET", url, {"Authorization": "Bearer " + token}, timeout=60)
    if status in (301, 302, 303, 307, 308):
        where = headers.get("Location") or headers.get("location")
        status, headers, body = C.http("GET", where, {"Accept": "*/*"}, timeout=120)
    return status, body


def tracker_addresses(file_url):
    """The ways Microsoft lets one workbook be addressed, most specific first: the sharing link itself, then its place
    in the owner's OneDrive, then the same file name in the connected person's own OneDrive."""
    u = urllib.parse.urlsplit(file_url); path = urllib.parse.unquote(u.path)
    clean = urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, "", ""))
    out = [f"{GRAPH}/shares/{_share_id(file_url)}/driveItem/content", f"{GRAPH}/shares/{_share_id(clean)}/driveItem/content"]
    m = re.search(r"/(personal|sites)/([^/]+)/(?:Documents|Shared Documents)/(.+)$", path)
    if m:
        kind, site, rest = m.groups(); rest = urllib.parse.quote(rest)
        out.append(f"{GRAPH}/sites/{u.netloc}:/{kind}/{site}:/drive/root:/{rest}:/content")
        out.append(f"{GRAPH}/me/drive/root:/{rest}:/content")
    return out


MAIL_SUBJECT = os.environ.get("BANK_MAIL_SUBJECT", "deposit report")      # the weekly e-mail is titled "Weekly FMB Deposit Report"


def deposit_reports(work, today, days=15):
    """The bank's weekly deposit report from the connected person's inbox: the .csv attached to the recent messages whose
    subject carries MAIL_SUBJECT. Returns the paths saved, oldest first; [] when there is none; None when Microsoft 365 is
    not connected. Only those messages are opened, only their .csv attachments are kept, and nothing is changed in the mailbox."""
    token, cfg = C.access_token("microsoft")
    if not token: return None
    auth = {"Authorization": "Bearer " + token}
    since = (today - datetime.timedelta(days=days)).isoformat() + "T00:00:00Z"
    q = urllib.parse.urlencode({"$filter": f"receivedDateTime ge {since} and hasAttachments eq true", "$select": "id,subject,receivedDateTime", "$orderby": "receivedDateTime asc", "$top": "200"})
    status, _, body = C.http("GET", f"{GRAPH}/me/messages?{q}", auth, timeout=60)
    if status in (401, 403): raise C.ConnectError("Microsoft 365 does not let the dashboard read the inbox. Connect it again on the Connections page so the permission to read mail is granted")
    if status != 200: raise C.ConnectError(f"Microsoft 365 did not list the inbox ({status})")
    out = []
    for m in json.loads(body).get("value", []):
        if MAIL_SUBJECT.lower() not in str(m.get("subject") or "").lower(): continue
        status, _, body = C.http("GET", f"{GRAPH}/me/messages/{urllib.parse.quote(m['id'], safe='')}/attachments", auth, timeout=120)
        if status != 200: raise C.ConnectError(f"Microsoft 365 did not hand over the attachment of the deposit report ({status})")
        for a in json.loads(body).get("value", []):
            name = str(a.get("name") or "")
            if not name.lower().endswith(".csv") or not a.get("contentBytes"): continue
            data = base64.b64decode(a["contentBytes"])
            if b"CR Amount" not in data[:4000]: continue            # not the bank's report
            path = os.path.join(work, "in", f"bank_mail_{str(m.get('receivedDateTime') or '')[:10]}_{len(out)}.csv")
            with open(path, "wb") as f: f.write(data)
            out.append(path)
    _clear_problem("microsoft", cfg)
    return out


def tracker(work):
    """Returns the path of the downloaded workbook, or None when Microsoft 365 is not connected or no link is set."""
    token, cfg = C.access_token("microsoft")
    if not token or not cfg.get("fileUrl"): return None
    last = None
    for url in tracker_addresses(cfg["fileUrl"]):
        status, body = _download(url, token)
        if status == 200 and body[:2] == b"PK":            # an .xlsx file is a zip archive
            path = os.path.join(work, "in", "tracker_from_sharepoint.xlsx")
            with open(path, "wb") as f: f.write(body)
            _clear_problem("microsoft", cfg)
            return path
        last = status
    raise C.ConnectError(f"Microsoft 365 did not hand over the tracker ({last}). The connected account must be able to open that link")
