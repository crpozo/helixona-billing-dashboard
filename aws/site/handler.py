"""Serves the dashboard to people who have signed in with their Helixona account.

This function sits behind the load balancer (HTTPS) and is the only thing that can read the bucket. It shows its
own sign-in screen (auth.py) and gives nothing else to anyone without a valid session.

Open to everyone
  /login                  the sign-in screen
  /public/<file>          what that screen needs: logo, fonts, the QR-code script
  /api/auth/...           the requests the sign-in screen makes
  /logout                 ends the session

Only with a session (members of the allowed groups)
  /                       the dashboard (site/index.html)
  /upload                 the page where staff drop the eCW exports
  /<file>                 any file under site/ (data.js, checks.js, ...)
  /private/<file>         files with patient detail, such as the worklist workbook
  /reports/<file>         the weekly e-mails that were sent
  /api/status             when the data was last refreshed and from which files
  /api/upload-url         a one-time form for uploading one file to the inbox
  /api/me                 who is signed in
  /connections            connect QuickBooks and Microsoft 365, see their state (connections.py explains how it works)
  /connect/<service>      start the sign-in with that service; /connect/<service>/callback is where it returns
  /api/connections/...    state, the link to the tracker, disconnect, bring the data now
"""
import base64, datetime, gzip, hashlib, json, os, re, secrets, urllib.parse

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

import auth
import connections

BUCKET = os.environ["DATA_BUCKET"]
REGION = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-west-2"
LOCAL = os.environ.get("S3_ENDPOINT_URL")       # only set by the local demo
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
# The regional address is spelled out so that upload forms and download links point straight at the bucket's own region.
S3 = boto3.client("s3", region_name=REGION, endpoint_url=LOCAL or f"https://s3.{REGION}.amazonaws.com",
                  config=Config(signature_version="s3v4", s3={"addressing_style": "path" if LOCAL else "virtual"}))
_u = urllib.parse.urlsplit(S3.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": "x"}))
BUCKET_ORIGIN = f"{_u.scheme}://{_u.netloc}"    # where the browser sends uploads and fetches the occasional large file

TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
         ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".pdf": "application/pdf",
         ".woff2": "font/woff2", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
TEXT = (".html", ".js", ".css", ".json", ".txt", ".md", ".svg")
UPLOAD_TYPES = (".xlsx", ".xls", ".csv", ".pdf", ".json")
MAX_UPLOAD = 60 * 1024 * 1024
MAX_INLINE = 900_000          # a Lambda behind a load balancer may answer with at most 1 MB
SAFE_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ /()-]*$")
SECURITY = {"Strict-Transport-Security": "max-age=31536000; includeSubDomains", "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()"}
# Pages may load their own files, the two web fonts, and talk to the bucket. Nothing else.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' {b}; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self' {b}; form-action 'self' {b}; "
       "frame-ancestors 'none'; base-uri 'self'; object-src 'none'").format(b=BUCKET_ORIGIN)
# what a member of the claims group may ask for: the page, its figures, the logo and the claim-by-claim workbook
CLAIMS_MAY = ("/claims", "/api/me", "/api/status", "/data.js", "/checks.js", "/finance.js", "/inquiries.js", "/logo-on-dark.png", "/logo-on-light.png",
              "/reports/claims_summary.json", "/private/worklist.xlsx", "/private/claims_open.js")
CLAIMS_RAW = ("/private/raw/eCW_361.05_claims.", "/private/raw/eCW_123.06_claim_submissions.")      # the two eCW reports behind that page, as received
PAGES = ("", "/", "/index.html", "/upload", "/upload/", "/upload.html", "/connections", "/claims")
PIPELINE = os.environ.get("PIPELINE_FUNCTION", "")
LAMBDA = boto3.client("lambda", endpoint_url=os.environ.get("LAMBDA_ENDPOINT_URL") or None)


def respond(status, body=b"", ctype="text/plain; charset=utf-8", headers=None, encoded=False):
    names = {200: "OK", 204: "No Content", 302: "Found", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
             405: "Method Not Allowed", 413: "Payload Too Large", 429: "Too Many Requests", 500: "Server Error", 502: "Bad Gateway"}
    if isinstance(body, str): body = body.encode("utf-8")
    h = {"Content-Type": ctype, "Cache-Control": "no-store", **SECURITY, **(headers or {})}
    if ctype.startswith("text/html"): h["Content-Security-Policy"] = CSP
    return {"statusCode": status, "statusDescription": f"{status} {names.get(status, '')}".strip(), "headers": h,
            "isBase64Encoded": True, "body": body if encoded else base64.b64encode(body).decode("ascii")}


def as_json(obj, status=200, headers=None):
    return respond(status, json.dumps(obj), "application/json; charset=utf-8", headers)


def send_object(key, headers, download_name=None, head=False, public=False):
    ext = os.path.splitext(key)[1].lower()
    ctype = TYPES.get(ext, "application/octet-stream")
    try:
        obj = S3.get_object(Bucket=BUCKET, Key=key)
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404", "AccessDenied"):
            return respond(404, "Not found")
        raise
    data = obj["Body"].read()
    extra = {"Last-Modified": obj["LastModified"].strftime("%a, %d %b %Y %H:%M:%S GMT")}
    if download_name: extra["Content-Disposition"] = f'attachment; filename="{download_name}"'
    if ext in (".png", ".jpg", ".svg", ".ico", ".woff2"): extra["Cache-Control"] = "public, max-age=86400" if public else "private, max-age=86400"
    if head: return respond(200, b"", ctype, extra)
    if ext in TEXT and "gzip" in headers.get("accept-encoding", ""):
        data = gzip.compress(data, 6); extra["Content-Encoding"] = "gzip"
    payload = base64.b64encode(data).decode("ascii")
    if len(payload) > MAX_INLINE:   # too large to pass through the load balancer: hand out a one-minute private link
        if public: return respond(404, "Not found")
        params = {"Bucket": BUCKET, "Key": key, "ResponseContentType": ctype}
        if download_name: params["ResponseContentDisposition"] = f'attachment; filename="{download_name}"'
        return respond(302, b"", ctype, {"Location": S3.generate_presigned_url("get_object", Params=params, ExpiresIn=60)})
    return respond(200, payload, ctype, extra, encoded=True)


def upload_form(query, email):
    name = os.path.basename(urllib.parse.unquote(query.get("name", "")).replace("\\", "/"))
    safe = re.sub(r"[^A-Za-z0-9._ ()-]", "_", name).strip(" .")[:150]
    if not safe or not safe.lower().endswith(UPLOAD_TYPES):
        return as_json({"error": "Only Excel, CSV, PDF or JSON files can be uploaded."}, 400)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S")
    key = f"inbox/{stamp}_{safe}"
    by = re.sub(r"[^A-Za-z0-9@._+-]", "_", email)[:120]
    form = S3.generate_presigned_post(BUCKET, key, Fields={"x-amz-meta-uploaded-by": by},
                                      Conditions=[["content-length-range", 1, MAX_UPLOAD], {"x-amz-meta-uploaded-by": by}], ExpiresIn=600)
    auth.audit("upload_started", email=email, file=safe)
    return as_json({"url": form["url"], "fields": form["fields"], "key": key, "maxBytes": MAX_UPLOAD})


def safe_next(value):
    """Where to go after signing in: only a path on this site."""
    v = urllib.parse.unquote(value or "")
    return v if re.fullmatch(r"/[A-Za-z0-9._/-]{0,80}", v) and "//" not in v and ".." not in v else "/"


_QUERY_PART = re.compile(r"[A-Za-z0-9._~%+!*'()-]*")


def same_place(path, query):
    """The address that was asked for, as a path on this site only, to come back to once a remembered browser is let in."""
    p = path if re.fullmatch(r"/[A-Za-z0-9._/-]{0,200}", path) and "//" not in path and ".." not in path else "/"
    if p == "/index.html": p = "/"
    if query and all(isinstance(v, str) and _QUERY_PART.fullmatch(k) and _QUERY_PART.fullmatch(v) for k, v in query.items()):
        p += "?" + "&".join(f"{k}={v}" for k, v in query.items())      # the load balancer hands these over still encoded
    return p


def client_ip(headers):
    """The address the load balancer saw. It appends it last; anything before that was written by the sender."""
    return (headers.get("x-forwarded-for") or "unknown").split(",")[-1].strip()[:64] or "unknown"


def auth_request(event, path, headers):
    """A request from the sign-in screen. It must come from this site's own page, as JSON, with the marker header."""
    if headers.get("x-requested-with") != "helixona":
        return as_json({"error": {"code": "csrf", "message": "X-Requested-With header is required"}}, 403)
    origin = headers.get("origin")
    if origin and SITE_URL and origin.rstrip("/") != SITE_URL:
        return as_json({"error": {"code": "csrf", "message": "Request from another site"}}, 403)
    raw = event.get("body") or ""
    if len(raw) > 20_000: return as_json({"error": {"code": "bad_request", "message": "Invalid request"}}, 413)
    try:
        body = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
        if not isinstance(body, dict): raise ValueError
    except Exception:
        return as_json({"error": {"code": "bad_request", "message": "Invalid request"}}, 400)
    if path == "/api/auth/logout":
        return as_json({"ok": True}, headers={"Set-Cookie": [auth.sign_out(headers), auth.revoke_trust(headers)]})
    status, out, cookies = auth.handle(path, body, client_ip(headers))
    return as_json(out, status, {"Set-Cookie": cookies} if cookies else None)


def _digest(v): return hashlib.sha256(v.encode()).hexdigest()


def connect_route(provider, back, query, session):
    """The round trip of "Connect": out to the service's own sign-in page, and back with a one-time code.
    The code is only accepted for the session that started the trip, within ten minutes, once."""
    label = connections.PROVIDERS[provider]["label"]; go = lambda q: respond(302, b"", headers={"Location": "/connections?" + urllib.parse.urlencode(q)})
    try:
        if not back:
            cfg = connections.load(provider)
            if not connections.configured(cfg, provider): return go({"problem": f"{label} has not been registered yet. An administrator does that once with aws/connect_setup.sh."})
            state = secrets.token_urlsafe(24)
            auth.DDB.put_item(TableName=auth.TABLE, Item={"id": {"S": "st#" + _digest(state)}, "sid": {"S": _digest(session["sid"])}, "provider": {"S": provider},
                                                          "ttl": {"N": str(auth.now() + 600)}})
            return respond(302, b"", headers={"Location": connections.authorize_url(provider, cfg, state)})
        get = lambda k: urllib.parse.unquote_plus(query.get(k) or "")
        key = {"id": {"S": "st#" + _digest(get("state"))}}
        item = auth.DDB.get_item(TableName=auth.TABLE, Key=key, ConsistentRead=True).get("Item"); auth.DDB.delete_item(TableName=auth.TABLE, Key=key)
        if not item or item["provider"]["S"] != provider or item["sid"]["S"] != _digest(session["sid"]) or int(item["ttl"]["N"]) < auth.now():
            return go({"problem": "That sign-in did not start from this session or took too long. Press Connect again."})
        if query.get("error") or not get("code"): return go({"problem": f"{label} was not connected: the sign-in was cancelled or refused."})
        extra = {}
        if provider == "quickbooks":
            if not re.fullmatch(r"\d{6,25}", get("realmId")): return go({"problem": "QuickBooks did not say which company was chosen. Press Connect again and pick the company."})
            extra["realmId"] = get("realmId")
        connections.complete(provider, get("code"), session["email"], extra)
        auth.audit("connected", service=provider, email=session["email"])
        return go({"ok": provider})
    except connections.ConnectError as e:
        auth.audit("connect_failed", service=provider, email=session["email"])
        return go({"problem": str(e)})


def connections_request(event, path, headers):
    """The small actions of the Connections page. Signed-in people only, from this site's own page."""
    session = auth.resolve(headers)
    if not session: return as_json({"error": {"code": "unauthenticated", "message": "Not signed in"}}, 401)
    if headers.get("x-requested-with") != "helixona" or (headers.get("origin") and SITE_URL and headers["origin"].rstrip("/") != SITE_URL):
        return as_json({"error": {"code": "csrf", "message": "Request from another page"}}, 403)
    try:
        raw = event.get("body") or "{}"; body = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
        if not isinstance(body, dict) or len(raw) > 20_000: raise ValueError
    except Exception:
        return as_json({"error": {"code": "bad_request", "message": "Invalid request"}}, 400)
    who = session["email"]
    try:
        return _connections_action(path, body, who)
    except connections.ConnectError as e:
        return as_json({"error": {"code": "not_ready", "message": str(e) + "."}}, 400)


def _connections_action(path, body, who):
    if path == "/api/connections/tracker-link":
        url = str(body.get("url") or "").strip(); u = urllib.parse.urlsplit(url)
        if url and not (u.scheme == "https" and u.netloc.lower().endswith(".sharepoint.com") and len(url) <= 800):
            return as_json({"error": {"code": "bad_link", "message": "Paste the link to the workbook in SharePoint or OneDrive (it starts with https:// and contains sharepoint.com)."}}, 400)
        cfg = connections.load("microsoft"); cfg["fileUrl"] = url; cfg.pop("lastError", None); connections.save("microsoft", cfg)
        auth.audit("tracker_link_saved", email=who); return as_json({"ok": True})
    if path == "/api/connections/disconnect":
        provider = body.get("service")
        if provider not in connections.PROVIDERS: return as_json({"error": {"code": "bad_request", "message": "Invalid request"}}, 400)
        connections.disconnect(provider); auth.audit("disconnected", service=provider, email=who); return as_json({"ok": True})
    if path == "/api/connections/pull":
        if not PIPELINE: return as_json({"error": {"code": "unavailable", "message": "The refresh job is not set up."}}, 502)
        LAMBDA.invoke(FunctionName=PIPELINE, InvocationType="Event", Payload=json.dumps({"mode": "refresh"}).encode())
        auth.audit("pull_requested", email=who); return as_json({"ok": True})
    return as_json({"error": {"code": "not_found", "message": "Resource not found"}}, 404)


def handler(event, context=None):
    """The load balancer sends every header as a list; a plain test event sends single values. Both are accepted,
    and the answer goes back in the same shape."""
    multi = "multiValueHeaders" in event
    last = lambda d: {k: (v[-1] if isinstance(v, list) and v else "" if isinstance(v, list) else v) for k, v in (d or {}).items()}
    event = {**event, "headers": last(event.get("multiValueHeaders") or event.get("headers")),
             "queryStringParameters": last(event.get("multiValueQueryStringParameters") or event.get("queryStringParameters"))}
    try:
        out = route(event)
    except Exception as e:   # never leak details to the browser; the full error is in the function's log
        print("ERROR", repr(e))
        out = respond(500, "Something went wrong. Please try again.")
    h = out.pop("headers")
    if multi: out["multiValueHeaders"] = {k: (v if isinstance(v, list) else [v]) for k, v in h.items()}
    else: out["headers"] = {k: (v[0] if isinstance(v, list) else v) for k, v in h.items()}
    return out


def route(event):
    method = (event.get("httpMethod") or "GET").upper()
    headers = {k.lower(): v for k, v in event["headers"].items()}
    query = event["queryStringParameters"]
    path = urllib.parse.unquote(event.get("path") or "/")
    head = method == "HEAD"

    # ---- open to everyone: the sign-in screen and what it needs ----
    if method == "POST":
        if path.startswith("/api/auth/"): return auth_request(event, path, headers)
        if path.startswith("/api/connections/"): return connections_request(event, path, headers)
        return respond(405, "Method not allowed", headers={"Allow": "GET, HEAD"})
    if method not in ("GET", "HEAD"):
        return respond(405, "Method not allowed", headers={"Allow": "GET, HEAD"})
    if path == "/logout":
        why = query.get("reason"); timed_out = why in ("idle", "expired")
        cookies = [auth.sign_out(headers)]
        if not timed_out: cookies.append(auth.revoke_trust(headers))     # "Sign out" forgets this browser; a session that just ran out does not
        return respond(302, b"", headers={"Location": "/login" + (f"?reason={why}" if timed_out else ""), "Set-Cookie": cookies})
    if path.startswith("/public/"):
        rel = path[len("/public/"):]
        if not SAFE_PATH.match(rel) or ".." in rel or "//" in rel: return respond(400, "Bad request")
        return send_object("site/public/" + rel, headers, head=head, public=True)

    session = auth.resolve(headers)
    if not session and method in ("GET", "HEAD"):
        who, renewed = auth.resolve_trust(headers)       # a browser that signed in here before: let it in by itself, nothing asked
        if who:
            auth.audit("login_remembered", email=who["email"], ip=client_ip(headers))
            return respond(302, b"", headers={"Location": same_place(path, query), "Set-Cookie": [auth.create_session(who), renewed]})
    if path in ("/login", "/login/", "/login.html"):
        if session: return respond(302, b"", headers={"Location": safe_next(query.get("next"))})
        return send_object("site/public/login.html", headers, head=head, public=True)
    if path == "/api/auth/session":
        if not session: return as_json({"error": {"code": "unauthenticated", "message": "Not signed in"}}, 401)
        return as_json({"email": session["email"], "name": session["name"], "expiresAt": session["expires"], "idleTimeoutSeconds": auth.IDLE,
                        "finance": auth.may_see_finance(session.get("groups") or []), "claimsOnly": auth.claims_only(session.get("groups") or [])})

    # ---- everything below needs a session ----
    if not session:
        if path in PAGES:
            to = "/login" + ("" if path in ("", "/", "/index.html") else "?next=" + urllib.parse.quote(path, safe=""))
            return respond(302, b"", headers={"Location": to})
        return as_json({"error": {"code": "unauthenticated", "message": "Not signed in"}}, 401)
    email = session["email"]
    if auth.claims_only(session.get("groups") or []):       # the billing team: the claims page, what it reads and the worklist; nothing else
        if path in PAGES and path != "/claims" or path in ("/claims/", "/claims.html"): return respond(302, b"", headers={"Location": "/claims"})
        if path not in CLAIMS_MAY and not path.startswith(CLAIMS_RAW): return as_json({"error": {"code": "forbidden", "message": "Not available to this account"}}, 403)
    if path in ("", "/", "/index.html"): return send_object("site/index.html", headers, head=head)
    if path == "/claims": return send_object("site/index.html", headers, head=head)      # the billing team's page: the same file shows only the claims to work; nothing links to it
    if path in ("/claims/", "/claims.html"): return respond(302, b"", headers={"Location": "/claims"})
    if path in ("/upload", "/upload/", "/upload.html"): return send_object("site/upload.html", headers, head=head)
    if path == "/api/me": return as_json({"email": email, "name": session["name"]})
    if path == "/connections": return send_object("site/connections.html", headers, head=head)
    if path == "/api/connections": return as_json(connections.status())
    m = re.fullmatch(r"/connect/(quickbooks|microsoft)(/callback)?", path)
    if m: return connect_route(m.group(1), bool(m.group(2)), query, session)
    if path == "/api/upload-url": return upload_form(query, email)
    if path == "/api/status":
        try: return respond(200, S3.get_object(Bucket=BUCKET, Key="status.json")["Body"].read(), "application/json; charset=utf-8")
        except ClientError: return as_json({"refreshedAt": None, "messages": ["No refresh has run yet."]})
    rel = path.lstrip("/")
    if rel == "inquiries.js" and auth.claims_only(session.get("groups") or []):       # the page asks for it; the billing team gets none of it
        return respond(200, b"window.INQUIRIES_DATA = null;", "application/javascript; charset=utf-8", headers={"Cache-Control": "no-store"})
    if rel == "finance.js" and not auth.may_see_finance(session.get("groups") or []):       # the Finance tab is for its own group only
        return respond(200, b"window.FINANCE_DATA = null; window.FINANCE_HIDDEN = true;", "application/javascript; charset=utf-8", headers={"Cache-Control": "no-store"})
    if not SAFE_PATH.match(rel) or ".." in rel or "//" in rel:
        return respond(400, "Bad request")
    if rel.startswith(("private/", "reports/")):
        if rel.startswith("private/") and not head: auth.audit("download", email=email, file=rel)
        return send_object(rel, headers, download_name=os.path.basename(rel) if rel.endswith((".xlsx", ".csv")) else None, head=head)
    if rel.startswith(("inbox/", "current/", "archive/", "rejected/", "pending/", "locks/", "site/", "public/", "api/", "connect/")) or rel == "status.json":
        return respond(404, "Not found")
    return send_object("site/" + rel, headers, head=head)
