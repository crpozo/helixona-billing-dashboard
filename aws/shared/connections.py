"""Connections from the dashboard's own AWS account to two outside services, used by both functions.

    QuickBooks Online   reports: Profit and Loss, Balance Sheet, A/R aging summary      -> the Finance tab
    Microsoft 365       one workbook in SharePoint / OneDrive: the admissions tracker   -> the Marketing tab

How a connection is made (the standard "sign in with ..." handshake, OAuth 2.0 authorization code):
  1. An administrator registers the dashboard once with each service and stores the two values that registration
     gives (an id and a secret) with aws/connect_setup.sh. They never pass through a chat, an e-mail or the repository.
  2. A person who has access (to the QuickBooks company, to the workbook) presses "Connect" on the dashboard's
     Connections page and signs in on the service's own page. The dashboard never sees their password.
  3. The service hands back a renewable permission. It is kept in AWS Secrets Manager; the daily job uses it to read
     the reports, and stores the renewed one each time.
Either side can end it: "Disconnect" here, or revoking the app in QuickBooks / Microsoft.

Everything is read-only: the QuickBooks reports API, Microsoft's Files.Read.All (what that person can already open) and Mail.Read,
used only to pick up the bank's weekly deposit report from that person's inbox (pulls.deposit_reports).
"""
import base64, datetime, json, os, urllib.error, urllib.parse, urllib.request

import boto3
from botocore.exceptions import ClientError

PREFIX = os.environ.get("CONNECT_PREFIX", "")            # e.g. "helixona-dashboard/connect-"
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
SECRETS = boto3.client("secretsmanager", endpoint_url=os.environ.get("SECRETS_ENDPOINT_URL") or None)

PROVIDERS = {
    "quickbooks": {"label": "QuickBooks", "authorize": "https://appcenter.intuit.com/connect/oauth2",
                   "token": "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer", "scope": "com.intuit.quickbooks.accounting", "basic": True},
    "microsoft": {"label": "Microsoft 365", "authorize": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
                  "token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", "scope": "offline_access Files.Read.All Mail.Read", "basic": False},
}


class ConnectError(Exception):
    """Something a person can act on. The message is safe to show: it never carries a secret."""


def redirect_uri(provider): return f"{SITE_URL}/connect/{provider}/callback"


def load(provider):
    try:
        return json.loads(SECRETS.get_secret_value(SecretId=PREFIX + provider)["SecretString"] or "{}")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException": return {}
        raise


def save(provider, data):
    try:
        SECRETS.put_secret_value(SecretId=PREFIX + provider, SecretString=json.dumps(data))
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            raise ConnectError("Connections are not set up yet. An administrator runs aws/connect_setup.sh once; then this works")
        raise


def configured(cfg, provider):
    return bool(cfg.get("clientId") and cfg.get("clientSecret") and (provider != "microsoft" or cfg.get("tenantId")))


def http(method, url, headers=None, form=None, timeout=20):
    """One HTTPS request. Returns (status, headers, body bytes). Never follows a redirect by itself."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k): return None
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()
    except Exception as e:
        raise ConnectError(f"could not be reached ({type(e).__name__})")


def token_request(provider, cfg, form):
    p = PROVIDERS[provider]; url = p["token"].format(tenant=cfg.get("tenantId", ""))
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if p["basic"]: headers["Authorization"] = "Basic " + base64.b64encode(f"{cfg['clientId']}:{cfg['clientSecret']}".encode()).decode()
    else: form = {**form, "client_id": cfg["clientId"], "client_secret": cfg["clientSecret"], "scope": p["scope"]}
    status, _, body = http("POST", url, headers, form)
    try: out = json.loads(body or b"{}")
    except ValueError: out = {}
    if status != 200 or not out.get("access_token"):
        reason = str(out.get("error") or status)[:60]          # e.g. invalid_grant: the permission was revoked or has expired
        raise ConnectError(f"{p['label']} did not accept the sign-in ({reason})")
    return out


def authorize_url(provider, cfg, state):
    p = PROVIDERS[provider]
    q = {"client_id": cfg["clientId"], "response_type": "code", "scope": p["scope"], "redirect_uri": redirect_uri(provider), "state": state}
    if provider == "microsoft": q["response_mode"] = "query"
    return p["authorize"].format(tenant=cfg.get("tenantId", "")) + "?" + urllib.parse.urlencode(q)


def complete(provider, code, who, extra=None):
    """Second half of "Connect": swap the one-time code for the renewable permission and keep it."""
    cfg = load(provider)
    if not configured(cfg, provider): raise ConnectError(f"{PROVIDERS[provider]['label']} has not been registered yet")
    t = token_request(provider, cfg, {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(provider)})
    if not t.get("refresh_token"): raise ConnectError(f"{PROVIDERS[provider]['label']} gave no renewable permission; nothing was saved")
    cfg.update(refreshToken=t["refresh_token"], connectedBy=who, connectedAt=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), **(extra or {}))
    cfg.pop("lastError", None); save(provider, cfg)


def access_token(provider):
    """A short-lived key for one run of the job. The renewed permission that comes with it replaces the stored one."""
    cfg = load(provider)
    if not configured(cfg, provider) or not cfg.get("refreshToken"): return None, cfg
    t = token_request(provider, cfg, {"grant_type": "refresh_token", "refresh_token": cfg["refreshToken"]})
    if t.get("refresh_token") and t["refresh_token"] != cfg["refreshToken"]:
        cfg["refreshToken"] = t["refresh_token"]; save(provider, cfg)
    return t["access_token"], cfg


def disconnect(provider):
    cfg = load(provider)
    for k in ("refreshToken", "realmId", "connectedBy", "connectedAt", "lastError"): cfg.pop(k, None)
    save(provider, cfg)


def status():
    """What the Connections page shows. No id, secret or permission is included."""
    out = {}
    for name, p in PROVIDERS.items():
        cfg = load(name)
        out[name] = {"label": p["label"], "registered": configured(cfg, name), "connected": bool(cfg.get("refreshToken")),
                     "by": cfg.get("connectedBy"), "at": cfg.get("connectedAt"), "problem": cfg.get("lastError")}
        if name == "microsoft": out[name]["fileUrl"] = cfg.get("fileUrl", "")
    return out
