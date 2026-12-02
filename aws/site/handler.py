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
"""
import base64, datetime, gzip, json, os, re, urllib.parse

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

import auth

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
PAGES = ("", "/", "/index.html", "/upload", "/upload/", "/upload.html")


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
        return as_json({"ok": True}, headers={"Set-Cookie": auth.sign_out(headers)})
    status, out, cookie = auth.handle(path, body, client_ip(headers))
    return as_json(out, status, {"Set-Cookie": cookie} if cookie else None)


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
        return respond(405, "Method not allowed", headers={"Allow": "GET, HEAD"})
    if method not in ("GET", "HEAD"):
        return respond(405, "Method not allowed", headers={"Allow": "GET, HEAD"})
    if path == "/logout":
        why = query.get("reason")
        return respond(302, b"", headers={"Location": "/login" + (f"?reason={why}" if why in ("idle", "expired") else ""), "Set-Cookie": auth.sign_out(headers)})
    if path.startswith("/public/"):
        rel = path[len("/public/"):]
        if not SAFE_PATH.match(rel) or ".." in rel or "//" in rel: return respond(400, "Bad request")
        return send_object("site/public/" + rel, headers, head=head, public=True)

    session = auth.resolve(headers)
    if path in ("/login", "/login/", "/login.html"):
        if session: return respond(302, b"", headers={"Location": safe_next(query.get("next"))})
        return send_object("site/public/login.html", headers, head=head, public=True)
    if path == "/api/auth/session":
        if not session: return as_json({"error": {"code": "unauthenticated", "message": "Not signed in"}}, 401)
        return as_json({"email": session["email"], "name": session["name"], "expiresAt": session["expires"], "idleTimeoutSeconds": auth.IDLE})

    # ---- everything below needs a session ----
    if not session:
        if path in PAGES:
            to = "/login" + ("" if path in ("", "/", "/index.html") else "?next=" + urllib.parse.quote(path, safe=""))
            return respond(302, b"", headers={"Location": to})
        return as_json({"error": {"code": "unauthenticated", "message": "Not signed in"}}, 401)
    email = session["email"]
    if path in ("", "/", "/index.html"): return send_object("site/index.html", headers, head=head)
    if path in ("/upload", "/upload/", "/upload.html"): return send_object("site/upload.html", headers, head=head)
    if path == "/api/me": return as_json({"email": email, "name": session["name"]})
    if path == "/api/upload-url": return upload_form(query, email)
    if path == "/api/status":
        try: return respond(200, S3.get_object(Bucket=BUCKET, Key="status.json")["Body"].read(), "application/json; charset=utf-8")
        except ClientError: return as_json({"refreshedAt": None, "messages": ["No refresh has run yet."]})
    rel = path.lstrip("/")
    if not SAFE_PATH.match(rel) or ".." in rel or "//" in rel:
        return respond(400, "Bad request")
    if rel.startswith(("private/", "reports/")):
        if rel.startswith("private/") and not head: auth.audit("download", email=email, file=rel)
        return send_object(rel, headers, download_name=os.path.basename(rel) if rel.endswith(".xlsx") else None, head=head)
    if rel.startswith(("inbox/", "current/", "archive/", "rejected/", "pending/", "locks/", "site/", "public/", "api/")) or rel == "status.json":
        return respond(404, "Not found")
    return send_object("site/" + rel, headers, head=head)
