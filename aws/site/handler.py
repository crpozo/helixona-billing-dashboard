"""Serves the dashboard to signed-in users.

This function sits behind the load balancer. The load balancer signs every visitor in with Cognito before the
request gets here, and it is the only thing allowed to invoke this function, so nothing in the bucket is public.

Routes
  /                     the dashboard (site/index.html)
  /upload               the page where staff drop the eCW exports
  /<file>               any file under site/ (data.js, checks.js, logos...)
  /private/<file>       files with patient detail, such as the worklist workbook
  /reports/<file>       the weekly emails that were sent
  /api/status           when the data was last refreshed and from which files
  /api/upload-url       a one-time form for uploading one file to the inbox
  /api/me               who is signed in
  /logout               ends the session and returns to the sign-in page
"""
import base64, datetime, gzip, json, os, re, urllib.parse

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

BUCKET = os.environ["DATA_BUCKET"]
REGION = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-west-2"
LOCAL = os.environ.get("S3_ENDPOINT_URL")       # only set by the local demo
# The regional address is spelled out so that upload forms and download links point straight at the bucket's own region.
S3 = boto3.client("s3", region_name=REGION, endpoint_url=LOCAL or f"https://s3.{REGION}.amazonaws.com",
                  config=Config(signature_version="s3v4", s3={"addressing_style": "path" if LOCAL else "virtual"}))
_u = urllib.parse.urlsplit(S3.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": "x"}))
BUCKET_ORIGIN = f"{_u.scheme}://{_u.netloc}"    # where the browser sends uploads and fetches the occasional large file
COOKIE = os.environ.get("SESSION_COOKIE", "AWSELBAuthSessionCookie")
# When the dashboard shares its accounts with other Helixona tools, only members of these groups may open it.
ALLOWED_GROUPS = {g.strip() for g in os.environ.get("ALLOWED_GROUPS", "").split(",") if g.strip()}

TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
         ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".pdf": "application/pdf",
         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
TEXT = (".html", ".js", ".css", ".json", ".txt", ".md", ".svg")
UPLOAD_TYPES = (".xlsx", ".xls", ".csv", ".pdf", ".json")
MAX_UPLOAD = 60 * 1024 * 1024
MAX_INLINE = 900_000          # a Lambda behind a load balancer may answer with at most 1 MB
SAFE_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ /()-]*$")
SECURITY = {"Strict-Transport-Security": "max-age=31536000; includeSubDomains", "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow"}
# Pages may load their own files, the two web fonts, and talk to the bucket. Nothing else.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' {b}; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self' {b}; form-action 'self' {b}; "
       "frame-ancestors 'none'; base-uri 'self'; object-src 'none'").format(b=BUCKET_ORIGIN)


def respond(status, body=b"", ctype="text/plain; charset=utf-8", headers=None, encoded=False):
    names = {200: "OK", 204: "No Content", 302: "Found", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 500: "Server Error"}
    if isinstance(body, str): body = body.encode("utf-8")
    h = {"Content-Type": ctype, "Cache-Control": "no-store", **SECURITY, **(headers or {})}
    if ctype.startswith("text/html"): h["Content-Security-Policy"] = CSP
    return {"statusCode": status, "statusDescription": f"{status} {names.get(status, '')}".strip(), "headers": h,
            "isBase64Encoded": True, "body": body if encoded else base64.b64encode(body).decode("ascii")}


def as_json(obj, status=200):
    return respond(status, json.dumps(obj), "application/json; charset=utf-8")


def claims_of(token):
    """What a token says, without checking its signature again: only the load balancer can call this function,
    and it has already checked the sign-in and replaces these headers on every request."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        return {}


def who(headers):
    """E-mail of the signed-in person, from the token the load balancer adds."""
    c = claims_of(headers.get("x-amzn-oidc-data", ""))
    return str(c.get("email") or c.get("username") or c.get("sub") or "unknown")


def allowed(headers):
    """True when the signed-in person belongs to one of the groups that may open the dashboard."""
    if not ALLOWED_GROUPS: return True
    groups = claims_of(headers.get("x-amzn-oidc-accesstoken", "")).get("cognito:groups") or []
    return bool(ALLOWED_GROUPS & set(groups if isinstance(groups, list) else [groups]))


NO_ACCESS = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Helixona Company Overview</title><style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#050505;color:#151515;font:16px/1.55 "Segoe UI",system-ui,sans-serif;padding:16px;box-sizing:border-box}
main{background:#fff;border-radius:14px;padding:36px 32px;max-width:440px;text-align:center}
h1{font:400 26px Georgia,serif;margin:0 0 12px}p{margin:0 0 14px;color:#4b4a46}
a{display:inline-block;margin-top:8px;background:#d4b77a;color:#121212;text-decoration:none;font-weight:600;font-size:13px;letter-spacing:.08em;text-transform:uppercase;border-radius:10px;padding:11px 18px}
</style></head><body><main><h1>No access to the company overview</h1>
<p>You are signed in as <strong>__EMAIL__</strong>, but this account has not been given access to the company overview.</p>
<p>Ask an administrator to add it. Your Helixona account works as usual everywhere else.</p>
<a href="/logout">Sign out</a></main></body></html>"""


def send_object(key, headers, download_name=None, head=False):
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
    if ext in (".png", ".jpg", ".svg", ".ico"): extra["Cache-Control"] = "private, max-age=86400"
    if head: return respond(200, b"", ctype, extra)
    if ext in TEXT and "gzip" in headers.get("accept-encoding", ""):
        data = gzip.compress(data, 6); extra["Content-Encoding"] = "gzip"
    payload = base64.b64encode(data).decode("ascii")
    if len(payload) > MAX_INLINE:   # too large to pass through the load balancer: hand out a one-minute private link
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
    return as_json({"url": form["url"], "fields": form["fields"], "key": key, "maxBytes": MAX_UPLOAD})


def logout():
    """Drops the load balancer's session cookies and signs the person out of Cognito, which sends them back to the sign-in page."""
    gone = [f"{COOKIE}-{i}=; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Secure; HttpOnly" for i in range(4)]
    domain, client, home = (os.environ.get(k, "") for k in ("COGNITO_DOMAIN", "COGNITO_CLIENT_ID", "SITE_URL"))
    to = f"https://{domain}/logout?client_id={client}&logout_uri={urllib.parse.quote(home + '/', safe='')}" if domain and client and home else "/"
    return respond(302, b"", headers={"Location": to, "Set-Cookie": gone})


def handler(event, context=None):
    """The load balancer sends every header as a list (that setting is on so that /logout can clear several cookies);
    a plain test event sends single values. Both are accepted, and the answer goes back in the same shape."""
    multi = "multiValueHeaders" in event
    last = lambda d: {k: (v[-1] if isinstance(v, list) and v else "" if isinstance(v, list) else v) for k, v in (d or {}).items()}
    event = {**event, "headers": last(event.get("multiValueHeaders") or event.get("headers")),
             "queryStringParameters": last(event.get("multiValueQueryStringParameters") or event.get("queryStringParameters"))}
    out = route(event)
    h = out.pop("headers")
    if multi: out["multiValueHeaders"] = {k: (v if isinstance(v, list) else [v]) for k, v in h.items()}
    else: out["headers"] = {k: (v[0] if isinstance(v, list) else v) for k, v in h.items()}
    return out


def route(event):
    method = (event.get("httpMethod") or "GET").upper()
    headers = {k.lower(): v for k, v in event["headers"].items()}
    query = event["queryStringParameters"]
    path = urllib.parse.unquote(event.get("path") or "/")
    if method not in ("GET", "HEAD"):
        return respond(405, "Method not allowed", headers={"Allow": "GET, HEAD"})
    head = method == "HEAD"
    try:
        if path == "/logout": return logout()
        if not allowed(headers):        # signed in, but not one of the people this dashboard is for: nothing else is served
            if path.startswith("/api/"): return as_json({"error": "This account has no access to the company overview."}, 403)
            safe = re.sub(r"[^A-Za-z0-9@._+-]", "", who(headers))[:120]
            return respond(403, NO_ACCESS.replace("__EMAIL__", safe), "text/html; charset=utf-8")
        if path in ("", "/", "/index.html"): return send_object("site/index.html", headers, head=head)
        if path in ("/upload", "/upload/", "/upload.html"): return send_object("site/upload.html", headers, head=head)
        if path == "/api/me": return as_json({"email": who(headers)})
        if path == "/api/upload-url": return upload_form(query, who(headers))
        if path == "/api/status":
            try: return respond(200, S3.get_object(Bucket=BUCKET, Key="status.json")["Body"].read(), "application/json; charset=utf-8")
            except ClientError: return as_json({"refreshedAt": None, "messages": ["No refresh has run yet."]})
        rel = path.lstrip("/")
        if not SAFE_PATH.match(rel) or ".." in rel or "//" in rel:
            return respond(400, "Bad request")
        if rel.startswith(("private/", "reports/")):
            return send_object(rel, headers, download_name=os.path.basename(rel) if rel.endswith(".xlsx") else None, head=head)
        if rel.startswith(("inbox/", "current/", "archive/", "rejected/", "locks/", "site/")) or rel == "status.json":
            return respond(404, "Not found")
        return send_object("site/" + rel, headers, head=head)
    except Exception as e:   # never leak details to the browser; the full error is in the function's log
        print("ERROR", repr(e))
        return respond(500, "Something went wrong. Please try again.")
