"""Sign-in for the dashboard with the Helixona account people already have for the Helixona AI Assistant.

The dashboard shows its own sign-in screen (same look and same steps as the Assistant's) and checks the e-mail,
password and authenticator code against the same directory of accounts (Amazon Cognito). It mirrors the Assistant's
packages/api/src/auth/password.ts and session.ts:

  - password sign-in through the server with the app's own registration in the directory (never from the browser);
  - the steps the directory can ask for: replace a temporary password, set up an authenticator app, enter its code;
  - "forgot your password" by e-mailed code;
  - sessions kept on the server (DynamoDB): the browser only holds a random id signed by the server, the session
    ends after a period without activity and, at the latest, after a fixed number of hours;
  - only members of the allowed groups get a session, and every few minutes an open session is checked again
    against the directory, so disabling an account or removing it from the group closes the dashboard too.

Nothing here stores a password or a code. They go straight to the directory and are never written to the log.
"""
import base64, hashlib, hmac, json, os, re, secrets, time, urllib.parse

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError

POOL_ID = os.environ.get("AUTH_POOL_ID", "")
POOL_REGION = os.environ.get("AUTH_POOL_REGION") or (POOL_ID.split("_")[0] if "_" in POOL_ID else "us-east-1")
CLIENT_ID = os.environ.get("AUTH_CLIENT_ID", "")
ALLOWED_GROUPS = {g.strip() for g in os.environ.get("ALLOWED_GROUPS", "").split(",") if g.strip()}
SECRET_ID = os.environ.get("SIGN_IN_SECRET_ID", "")                    # where this app's registration secret is kept (Secrets Manager)
TABLE = os.environ.get("SESSION_TABLE", "")
IDLE = int(os.environ.get("SESSION_IDLE_SECONDS", "900"))              # no activity for this long ends the session
ABSOLUTE = int(os.environ.get("SESSION_ABSOLUTE_SECONDS", "28800"))    # a session never lasts longer than this
RECHECK = int(os.environ.get("SESSION_RECHECK_SECONDS", "600"))        # how often an open session is checked against the directory
# Name shown in the authenticator app. The same as the Assistant's, because it is the same account and the same
# authenticator entry: someone who sets it up here for the first time gets an entry that looks exactly like everyone else's.
ISSUER = os.environ.get("TOTP_ISSUER", "Helixona Assistant")
INSECURE = os.environ.get("INSECURE_COOKIES") == "1"                   # local demo over http only
COOKIE = "hx_dash" if INSECURE else "__Host-hx_dash"
ATTEMPTS, WINDOW = 30, 300                                             # sign-in requests per address per five minutes (a whole office can share one address)

_cfg = Config(retries={"max_attempts": 2, "mode": "standard"}, connect_timeout=5, read_timeout=10)
# The sign-in calls are the directory's public ones (identified by the app's id and secret), so they are not signed.
IDP = boto3.client("cognito-idp", region_name=POOL_REGION, endpoint_url=os.environ.get("COGNITO_ENDPOINT_URL") or None,
                   config=Config(signature_version=UNSIGNED, retries={"max_attempts": 2, "mode": "standard"}, connect_timeout=5, read_timeout=10))
# Checking whether an account is still enabled and in the group needs this function's own permissions (read-only).
ADMIN = boto3.client("cognito-idp", region_name=POOL_REGION, endpoint_url=os.environ.get("COGNITO_ENDPOINT_URL") or None, config=_cfg)
SECRETS = boto3.client("secretsmanager", endpoint_url=os.environ.get("SECRETS_ENDPOINT_URL") or None, config=_cfg)
DDB = boto3.client("dynamodb", endpoint_url=os.environ.get("DYNAMODB_ENDPOINT_URL") or None, config=_cfg)
_secret = None


class AuthError(Exception):
    def __init__(self, code, status, message):
        super().__init__(message); self.code, self.status, self.message = code, status, message


def now(): return int(time.time())


def audit(action, **fields):
    """One line per sign-in event in the function's log. Never a password, a code or a session id."""
    print(json.dumps({"audit": action, "at": now(), **{k: v for k, v in fields.items() if v is not None}}))


def client_secret():
    """The secret of the dashboard's own registration in the directory. An administrator stores it once (aws/admin_setup.sh);
    this function can read that one secret and cannot read any other application's."""
    global _secret
    if _secret is None:
        _secret = json.loads(SECRETS.get_secret_value(SecretId=SECRET_ID)["SecretString"])["clientSecret"]
    return _secret


def secret_hash(username):
    return base64.b64encode(hmac.new(client_secret().encode(), (username + CLIENT_ID).encode(), hashlib.sha256).digest()).decode()


def otpauth_url(account, secret):
    """What the QR code says to the authenticator app (the directory's codes: SHA1, 6 digits, 30 seconds)."""
    q = urllib.parse.quote
    return f"otpauth://totp/{q(ISSUER)}:{q(account)}?secret={secret}&issuer={q(ISSUER)}&algorithm=SHA1&digits=6&period=30"


def map_error(e):
    """The directory's errors turned into stable codes and messages that are safe to show."""
    if isinstance(e, AuthError): return e
    name = e.response.get("Error", {}).get("Code", "") if isinstance(e, ClientError) else ""
    message = e.response.get("Error", {}).get("Message", "") if isinstance(e, ClientError) else ""
    if name == "NotAuthorizedException":
        if re.search("secret hash|client secret|client .* is not|does not exist", message, re.I):      # our registration or its secret is wrong, not the person
            print("AUTH MISCONFIGURED", message[:120]); return AuthError("auth_unavailable", 502, "Sign-in is temporarily unavailable. Please try again.")
        if re.search("session", message, re.I): return AuthError("session_expired", 401, "Your sign-in session has expired. Please start again.")
        if re.search("temporary password has expired", message, re.I):
            return AuthError("temporary_password_expired", 401, "Your temporary password has expired. Ask an administrator for a new invitation or a new temporary password.")
        if re.search("disabled", message, re.I): return AuthError("invalid_credentials", 401, "Incorrect email or password.")
        return AuthError("invalid_credentials", 401, "Incorrect email or password.")
    if name == "UserNotFoundException": return AuthError("invalid_credentials", 401, "Incorrect email or password.")
    if name == "PasswordResetRequiredException": return AuthError("password_reset_required", 400, "You need to reset your password. Use “Forgot your password?” below.")
    if name == "UserNotConfirmedException": return AuthError("user_not_confirmed", 400, "This account is not confirmed. Please contact an administrator.")
    if name == "InvalidPasswordException": return AuthError("password_policy", 400, "Use at least 12 characters with upper and lower case letters, a number and a symbol.")
    if name in ("CodeMismatchException", "ExpiredCodeException", "EnableSoftwareTokenMFAException"): return AuthError("invalid_code", 400, "The code is incorrect or has expired.")
    if name in ("LimitExceededException", "TooManyRequestsException"): return AuthError("rate_limited", 429, "Too many attempts. Please wait a few minutes and try again.")
    if name == "InvalidParameterException":
        if re.search("flow not enabled", message, re.I):
            print("AUTH MISCONFIGURED", message[:120]); return AuthError("auth_unavailable", 502, "Sign-in is temporarily unavailable. Please try again.")
        return AuthError("bad_request", 400, "Invalid request.")
    if name == "ResourceNotFoundException":
        print("AUTH MISCONFIGURED", message[:120]); return AuthError("auth_unavailable", 502, "Sign-in is temporarily unavailable. Please try again.")
    print("AUTH UNAVAILABLE", name or type(e).__name__)
    return AuthError("auth_unavailable", 502, "Sign-in is temporarily unavailable. Please try again.")


def claims_of(token):
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        return {}


def identity(id_token):
    """Who signed in, from the token the directory returned to this server over its own secure connection."""
    c = claims_of(id_token)
    if c.get("aud") != CLIENT_ID or c.get("token_use") != "id" or not str(c.get("iss", "")).endswith("/" + POOL_ID) or not c.get("sub"):
        raise AuthError("auth_unavailable", 502, "Sign-in is temporarily unavailable. Please try again.")
    groups = c.get("cognito:groups") or []
    return {"sub": str(c["sub"]), "username": str(c.get("cognito:username") or c["sub"]), "email": str(c.get("email") or ""),
            "name": str(c.get("name") or c.get("email") or ""), "groups": [str(g) for g in (groups if isinstance(groups, list) else [groups])]}


FINANCE_GROUPS = {g.strip() for g in os.environ.get("FINANCE_GROUPS", "").split(",") if g.strip()}


def may_see_finance(groups):
    """The Finance tab (bank and QuickBooks figures) is for the members of these groups only. Empty = everyone who may enter."""
    return not FINANCE_GROUPS or bool(FINANCE_GROUPS & set(groups))


CLAIMS_GROUPS = {g.strip() for g in os.environ.get("CLAIMS_GROUPS", "").split(",") if g.strip()}


def may_enter(groups):
    return not ALLOWED_GROUPS or bool((ALLOWED_GROUPS | CLAIMS_GROUPS) & set(groups))


def claims_only(groups):
    """The billing team's group: its members see the claims page and nothing else of the dashboard. Someone who is also in a
    group of the whole dashboard keeps the whole dashboard."""
    return bool(ALLOWED_GROUPS) and bool(CLAIMS_GROUPS & set(groups)) and not (ALLOWED_GROUPS & set(groups))


def outcome(email, r):
    """Either the person is in, or the directory asks for one more step."""
    token = (r.get("AuthenticationResult") or {}).get("IdToken")
    if token: return {"kind": "ok", "identity": identity(token)}
    ch, session = r.get("ChallengeName"), r.get("Session")
    if ch == "NEW_PASSWORD_REQUIRED" and session: return {"kind": "challenge", "challenge": "NEW_PASSWORD_REQUIRED", "session": session}
    if ch == "SOFTWARE_TOKEN_MFA" and session: return {"kind": "challenge", "challenge": "MFA", "session": session}
    if ch == "MFA_SETUP" and session:      # first half of setting up the authenticator: the directory makes the key
        a = IDP.associate_software_token(Session=session)
        if not a.get("SecretCode") or not a.get("Session"): raise AuthError("unsupported_challenge", 400, "Sign-in could not be completed.")
        return {"kind": "challenge", "challenge": "MFA_SETUP", "session": a["Session"], "secret": a["SecretCode"], "otpauthUrl": otpauth_url(email, a["SecretCode"])}
    raise AuthError("unsupported_challenge", 400, "Sign-in could not be completed.")


def sign_in(email, password):
    try:
        return outcome(email, IDP.initiate_auth(AuthFlow="USER_PASSWORD_AUTH", ClientId=CLIENT_ID,
                                                AuthParameters={"USERNAME": email, "PASSWORD": password, "SECRET_HASH": secret_hash(email)}))
    except Exception as e:
        raise map_error(e)


def respond(email, session, challenge, new_password=None, code=None):
    try:
        if challenge == "MFA_SETUP":       # second half: the first code proves the key reached the app
            v = IDP.verify_software_token(Session=session, UserCode=code or "", FriendlyDeviceName="Authenticator app")
            if v.get("Status") != "SUCCESS" or not v.get("Session"): raise AuthError("invalid_code", 400, "The code is incorrect or has expired.")
            return outcome(email, IDP.respond_to_auth_challenge(ClientId=CLIENT_ID, ChallengeName="MFA_SETUP", Session=v["Session"],
                                                                ChallengeResponses={"USERNAME": email, "SECRET_HASH": secret_hash(email)}))
        answers = {"USERNAME": email, "SECRET_HASH": secret_hash(email)}
        if challenge == "MFA": answers["SOFTWARE_TOKEN_MFA_CODE"] = code or ""
        else: answers["NEW_PASSWORD"] = new_password or ""
        return outcome(email, IDP.respond_to_auth_challenge(ClientId=CLIENT_ID, Session=session, ChallengeResponses=answers,
                                                            ChallengeName="SOFTWARE_TOKEN_MFA" if challenge == "MFA" else "NEW_PASSWORD_REQUIRED"))
    except Exception as e:
        raise map_error(e)


def forgot_password(email):
    """Sends a reset code by e-mail. The answer is the same whether or not the account exists."""
    try:
        IDP.forgot_password(ClientId=CLIENT_ID, Username=email, SecretHash=secret_hash(email))
    except Exception as e:
        m = map_error(e)
        if m.code != "invalid_credentials": raise m


def reset_password(email, code, new_password):
    try:
        IDP.confirm_forgot_password(ClientId=CLIENT_ID, Username=email, ConfirmationCode=code, Password=new_password, SecretHash=secret_hash(email))
    except Exception as e:
        raise map_error(e)


# ---------- sessions ----------
def _key(): return hmac.new(client_secret().encode(), b"helixona-dashboard-session-v1", hashlib.sha256).digest()
def _sign(sid): return base64.urlsafe_b64encode(hmac.new(_key(), sid.encode(), hashlib.sha256).digest()).decode().rstrip("=")
def _row(sid): return {"id": {"S": "s#" + hashlib.sha256(sid.encode()).hexdigest()}}      # the table never holds a usable session id


def cookie_header(value, max_age):
    return f"{COOKIE}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax" + ("" if INSECURE else "; Secure")


def create_session(who):
    sid = secrets.token_urlsafe(32); t = now()
    DDB.put_item(TableName=TABLE, Item={**_row(sid), "sub": {"S": who["username"]}, "email": {"S": who["email"]}, "name": {"S": who["name"]},
                                        "groups": {"S": json.dumps(who["groups"])}, "created": {"N": str(t)}, "seen": {"N": str(t)}, "checked": {"N": str(t)},
                                        "absolute": {"N": str(t + ABSOLUTE)}, "ttl": {"N": str(t + ABSOLUTE + 3600)}})
    return cookie_header(f"{sid}.{_sign(sid)}", ABSOLUTE)


def read_cookie(headers, name=COOKIE):
    for part in (headers.get("cookie") or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name: return v
    return ""


def _sid(headers):
    value = read_cookie(headers); sid, dot, sig = value.rpartition(".")
    if not dot or not sid or not hmac.compare_digest(sig.encode(), _sign(sid).encode()): return None
    return sid


def still_allowed(s):
    """Asks the directory whether the account is still enabled and still in an allowed group."""
    u = ADMIN.admin_get_user(UserPoolId=POOL_ID, Username=s["sub"])
    if not u.get("Enabled", False): return None
    groups = [g["GroupName"] for g in ADMIN.admin_list_groups_for_user(UserPoolId=POOL_ID, Username=s["sub"], Limit=60).get("Groups", [])]
    return groups if may_enter(groups) else None


def resolve(headers):
    """The valid session of this request, or None. Refreshes the inactivity clock and, every few minutes, the directory check."""
    if not read_cookie(headers): return None
    sid = _sid(headers)
    if not sid: return None
    item = DDB.get_item(TableName=TABLE, Key=_row(sid), ConsistentRead=True).get("Item")
    if not item: return None
    s = {"sub": item["sub"]["S"], "email": item["email"]["S"], "name": item["name"]["S"], "groups": json.loads(item["groups"]["S"]),
         "seen": int(item["seen"]["N"]), "checked": int(item["checked"]["N"]), "absolute": int(item["absolute"]["N"]), "sid": sid}
    t = now()
    if t >= s["absolute"] or t >= s["seen"] + IDLE:
        destroy(sid); audit("session_expired", email=s["email"]); return None
    if t - s["checked"] >= RECHECK:
        try:
            groups = still_allowed(s)
            if groups is None:
                destroy(sid); audit("session_revoked", email=s["email"]); return None
            s["groups"], s["checked"] = groups, t
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "UserNotFoundException":
                destroy(sid); audit("session_revoked", email=s["email"]); return None
            print("RECHECK FAILED", e.response.get("Error", {}).get("Code"))
            if t - s["checked"] >= 4 * RECHECK:        # the directory cannot be asked for too long: close rather than trust
                destroy(sid); audit("session_closed_unverified", email=s["email"]); return None
    if t - s["seen"] > min(30, IDLE // 4) or s["checked"] == t:        # not on every request: one write every half minute is enough
        DDB.update_item(TableName=TABLE, Key=_row(sid), UpdateExpression="SET seen = :s, checked = :c, #g = :g",
                        ExpressionAttributeNames={"#g": "groups"},
                        ExpressionAttributeValues={":s": {"N": str(t)}, ":c": {"N": str(s["checked"])}, ":g": {"S": json.dumps(s["groups"])}})
        s["seen"] = t
    s["expires"] = min(s["seen"] + IDLE, s["absolute"])
    return s


def destroy(sid):
    DDB.delete_item(TableName=TABLE, Key=_row(sid))


def sign_out(headers):
    sid = _sid(headers) if read_cookie(headers) else None
    if sid: destroy(sid)
    return cookie_header("", 0)


# ---------- trusted browser ----------
# After one full sign-in (password + authenticator code), this browser is remembered. While it is remembered, the
# dashboard signs the person in by itself, with no code and no password, so the authenticator is only needed the
# first time on each browser. Every use renews it; it is forgotten after TRUST_DAYS without opening the dashboard,
# on "Sign out", and as soon as the account is disabled or loses access. The Assistant is a separate application
# and always asks for the code; nothing here changes it. Set TRUST_DAYS to 0 to switch this off and ask every time.
TRUST_DAYS = int(os.environ.get("SESSION_TRUST_DAYS", "30"))
TRUST_COOKIE = "hx_trust" if INSECURE else "__Host-hx_trust"


def _trust_sign(tok): return base64.urlsafe_b64encode(hmac.new(_key(), b"trust:" + tok.encode(), hashlib.sha256).digest()).decode().rstrip("=")
def _trust_row(tok): return {"id": {"S": "tr#" + hashlib.sha256(tok.encode()).hexdigest()}}


def _trust_cookie_header(value, max_age):
    return f"{TRUST_COOKIE}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax" + ("" if INSECURE else "; Secure")


def create_trust(who):
    """Remember this browser. Returns the cookie to set, or None when remembering is switched off."""
    if TRUST_DAYS <= 0: return None
    tok = secrets.token_urlsafe(32); t = now(); exp = t + TRUST_DAYS * 86400; uname = who.get("username") or who["sub"]
    DDB.put_item(TableName=TABLE, Item={**_trust_row(tok), "sub": {"S": uname}, "email": {"S": who["email"]}, "name": {"S": who["name"]},
                                        "created": {"N": str(t)}, "expires": {"N": str(exp)}, "ttl": {"N": str(exp + 86400)}})
    return _trust_cookie_header(f"{tok}.{_trust_sign(tok)}", TRUST_DAYS * 86400)


def _trust_token(headers):
    value = read_cookie(headers, TRUST_COOKIE); tok, dot, sig = value.rpartition(".")
    if not dot or not tok or not hmac.compare_digest(sig.encode(), _trust_sign(tok).encode()): return None
    return tok


def resolve_trust(headers):
    """(who, cookie) when this browser is remembered and the account is still allowed, else (None, None).
    The cookie renews the remembered period, so a browser in regular use is not asked again."""
    none = (None, None)
    if TRUST_DAYS <= 0 or not read_cookie(headers, TRUST_COOKIE): return none
    tok = _trust_token(headers)
    if not tok: return none
    item = DDB.get_item(TableName=TABLE, Key=_trust_row(tok), ConsistentRead=True).get("Item")
    if not item: return none
    t = now()
    if t >= int(item["expires"]["N"]):
        DDB.delete_item(TableName=TABLE, Key=_trust_row(tok)); return none
    who = {"sub": item["sub"]["S"], "username": item["sub"]["S"], "email": item["email"]["S"], "name": item["name"]["S"]}
    try:
        groups = still_allowed(who)
    except ClientError:
        return none                       # the directory could not be asked just now: fall through to a normal sign-in
    if groups is None:                    # the account was disabled or removed from the group: forget this browser
        DDB.delete_item(TableName=TABLE, Key=_trust_row(tok)); audit("trust_revoked", email=who["email"]); return none
    who["groups"] = groups; exp = t + TRUST_DAYS * 86400
    try:
        DDB.update_item(TableName=TABLE, Key=_trust_row(tok), ConditionExpression="attribute_exists(id)",
                        UpdateExpression="SET expires = :e, #t = :t", ExpressionAttributeNames={"#t": "ttl"},
                        ExpressionAttributeValues={":e": {"N": str(exp)}, ":t": {"N": str(exp + 86400)}})
    except ClientError:
        return none                       # forgotten in the meantime (signed out in another tab)
    return who, _trust_cookie_header(f"{tok}.{_trust_sign(tok)}", TRUST_DAYS * 86400)


def revoke_trust(headers):
    tok = _trust_token(headers)
    if tok:
        try: DDB.delete_item(TableName=TABLE, Key=_trust_row(tok))
        except ClientError: pass
    return _trust_cookie_header("", 0)


def allow_attempt(ip):
    """At most ATTEMPTS sign-in requests per address in five minutes, counted in the table so every copy of this function agrees."""
    window = now() // WINDOW
    try:
        r = DDB.update_item(TableName=TABLE, Key={"id": {"S": f"rl#{ip}#{window}"}}, UpdateExpression="ADD hits :one SET #t = :ttl",
                            ExpressionAttributeNames={"#t": "ttl"}, ExpressionAttributeValues={":one": {"N": "1"}, ":ttl": {"N": str((window + 2) * WINDOW)}},
                            ReturnValues="UPDATED_NEW")
        return int(r["Attributes"]["hits"]["N"]) <= ATTEMPTS
    except ClientError as e:
        print("LIMITER FAILED", e.response.get("Error", {}).get("Code")); return True      # the directory's own lock-out still applies


# ---------- the requests the sign-in screen makes ----------
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,120}\.[^@\s]{2,}$")


def _email(body):
    e = body.get("email")
    if not isinstance(e, str): raise AuthError("bad_request", 400, "Invalid request")
    e = e.strip().lower()
    if len(e) > 120 or not EMAIL.match(e): raise AuthError("bad_request", 400, "Invalid request")
    return e


def _password(body, key):
    p = body.get(key)
    if not isinstance(p, str) or not 1 <= len(p) <= 256: raise AuthError("bad_request", 400, "Invalid request")
    return p


def handle(path, body, ip):
    """Answers one request of the sign-in screen. Returns (status, json, list of cookies to set)."""
    try:
        if not POOL_ID or not CLIENT_ID or not TABLE or not SECRET_ID: raise AuthError("auth_unavailable", 502, "Sign-in is temporarily unavailable. Please try again.")
        if not allow_attempt(ip):
            audit("rate_limited", ip=ip); raise AuthError("rate_limited", 429, "Too many attempts. Please wait a few minutes and try again.")
        email = _email(body)
        if path == "/api/auth/password/forgot":
            forgot_password(email); audit("password_reset_requested", ip=ip); return 200, {"ok": True}, []
        if path == "/api/auth/password/reset":
            code = body.get("code"); code = code.strip() if isinstance(code, str) else ""
            if not 4 <= len(code) <= 12: raise AuthError("bad_request", 400, "Invalid request")
            reset_password(email, code, _password(body, "newPassword")); audit("password_reset_completed", ip=ip); return 200, {"ok": True}, []
        if path == "/api/auth/password/signin":
            r = sign_in(email, _password(body, "password"))
        elif path == "/api/auth/password/challenge":
            session, challenge, code = body.get("session"), body.get("challenge"), body.get("code")
            code = code.strip() if isinstance(code, str) else ""
            if not isinstance(session, str) or not 1 <= len(session) <= 4096 or challenge not in ("NEW_PASSWORD_REQUIRED", "MFA", "MFA_SETUP"):
                raise AuthError("bad_request", 400, "Invalid request")
            if challenge == "NEW_PASSWORD_REQUIRED": r = respond(email, session, challenge, new_password=_password(body, "newPassword"))
            elif not re.fullmatch(r"\d{6}", code): raise AuthError("bad_request", 400, "Invalid request")
            else: r = respond(email, session, challenge, code=code)
        else:
            raise AuthError("not_found", 404, "Resource not found")
        if r["kind"] == "challenge":
            return 200, {**{k: v for k, v in r.items() if k != "kind"}, "rememberBrowser": TRUST_DAYS > 0}, []
        who = r["identity"]
        if not may_enter(who["groups"]):
            audit("login_no_access", email=who["email"], ip=ip)
            raise AuthError("no_access", 403, "Your Helixona account is correct, but it has not been given access to the company overview. Ask an administrator to add it.")
        cookies = [create_session(who)]; audit("login", email=who["email"], ip=ip)
        trust = create_trust(who)             # remember this browser so the authenticator is not asked again here
        if trust: cookies.append(trust)
        return 200, {"ok": True}, cookies
    except AuthError as e:
        if e.code not in ("bad_request", "not_found"): audit("login_failed", reason=e.code, ip=ip)
        return e.status, {"error": {"code": e.code, "message": e.message}}, []
